"""Ingebedde tekstondertitels zelf uit het originele videobestand lezen.

Bij transcoderen levert de server ingebedde ondertitels als los bestand, maar daarvoor leest hij
eerst het hele videobestand; bij grote bestanden duurt dat een minuut of langer. Deze lezer opent
het originele bestand zelf, springt naar de afspeelpositie en haalt alleen het ondertitelspoor
eruit. Zo zijn de eerste regels er binnen een paar seconden. Het tempo volgt de afspeelklok
(met wat voorsprong), zodat niet het hele bestand in één keer over het netwerk gaat.
"""

import sys
import threading

from gi.repository import GLib, Gst

from .subtitleview import ass_event_markup, text_cue_markup

LEAD_NS = 90 * Gst.SECOND        # zoveel loopt de lezer voor op de afspeelpositie
SETUP_TIMEOUT_NS = 20 * Gst.SECOND


class EmbeddedSubtitleReader:
    """Leest één ingebed ondertitelspoor vanaf een positie; callbacks lopen op de GTK-thread."""

    def __init__(self, url, text_index, start_ns, on_cues, on_ready=None, on_error=None):
        self.url = url
        self.text_index = text_index
        self.start_ns = max(0, int(start_ns))
        self._on_cues = on_cues
        self._on_ready = on_ready
        self._on_error = on_error
        self._stop = threading.Event()
        self._linked = threading.Event()
        self._text_pads = 0
        self._kind = ""
        self._format = None
        self._sink = None
        self.failed = False      # gestopt door een fout: niet steeds opnieuw proberen
        self._at_end = False     # tot het einde van het bestand gelezen
        self.pipeline = None
        self._thread = threading.Thread(target=self._run, name="gelei-subreader", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------- publiek

    def stop(self):
        self._stop.set()

    @property
    def stopped(self):
        return self._stop.is_set()

    def covers(self, position_ns):
        """Ligt deze afspeelpositie binnen het stuk dat de lezer al heeft (of zo meteen leest)?"""
        if position_ns < self.start_ns - Gst.SECOND:
            return False
        if self._at_end:
            return True
        pipeline = self.pipeline
        if pipeline is None:
            return position_ns < self.start_ns + LEAD_NS
        clock = pipeline.get_clock()
        if clock is None:
            return position_ns < self.start_ns + LEAD_NS
        running = max(0, clock.get_time() - pipeline.get_base_time())
        return position_ns <= self.start_ns + running + LEAD_NS

    # ------------------------------------------------------------- intern

    def _emit(self, fn, *args):
        if fn and not self._stop.is_set():
            GLib.idle_add(lambda: (not self._stop.is_set() and fn(*args)) and False)

    def _on_pad(self, _parsebin, pad):
        caps = pad.get_current_caps() or pad.query_caps(None)
        name = caps.get_structure(0).get_name() if caps and caps.get_size() else ""
        is_text = name.startswith(("text/", "application/x-ass", "application/x-ssa", "subpicture/",
                                   "application/x-subtitle"))
        pipeline = self.pipeline
        if pipeline is None:
            return
        chosen = is_text and self._text_pads == self.text_index and not self._linked.is_set()
        if is_text:
            self._text_pads += 1
        if chosen and not name.startswith("subpicture/"):
            sink = Gst.ElementFactory.make("appsink")
            sink.set_property("sync", True)
            sink.set_property("async", False)
            sink.set_property("ts-offset", -LEAD_NS)   # regels ruim op tijd doorgeven
            sink.set_property("emit-signals", False)
            self._kind = name
            self._format = caps.get_structure(0).get_string("format") if name == "text/x-raw" else None
            self._sink = sink
        else:
            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", False)
            sink.set_property("async", False)
        if sink is None:
            return
        pipeline.add(sink)
        sink.sync_state_with_parent()
        pad.link(sink.get_static_pad("sink"))
        if chosen:
            self._linked.set()

    def _cue(self, sample):
        buf = sample.get_buffer()
        if buf is None or buf.pts == Gst.CLOCK_TIME_NONE:
            return None
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return None
        try:
            raw = bytes(info.data).decode("utf-8", "replace").rstrip("\x00")
        finally:
            buf.unmap(info)
        if "ass" in self._kind or "ssa" in self._kind:
            markup = ass_event_markup(raw)
        else:
            markup = text_cue_markup(raw, pango=self._format == "pango-markup")
        if not markup:
            return None
        duration = buf.duration if buf.duration != Gst.CLOCK_TIME_NONE else 3 * Gst.SECOND
        return (buf.pts / Gst.SECOND, (buf.pts + duration) / Gst.SECOND, markup)

    def _run(self):
        pipeline = None
        try:
            pipeline = Gst.Pipeline.new("gelei-subreader")
            src = Gst.ElementFactory.make("urisourcebin")
            parse = Gst.ElementFactory.make("parsebin")
            if src is None or parse is None:
                raise RuntimeError("urisourcebin/parsebin ontbreekt")
            src.set_property("uri", self.url)
            pipeline.add(src)
            pipeline.add(parse)
            sink_pad = parse.get_static_pad("sink")
            src.connect("pad-added", lambda _s, pad: not sink_pad.is_linked() and pad.link(sink_pad))
            parse.connect("pad-added", self._on_pad)
            self.pipeline = pipeline
            pipeline.set_state(Gst.State.PAUSED)
            # Wachten tot het gekozen spoor aan de appsink hangt.
            deadline = Gst.util_get_timestamp() + SETUP_TIMEOUT_NS
            bus = pipeline.get_bus()
            while not self._linked.is_set():
                if self._stop.is_set() or Gst.util_get_timestamp() > deadline:
                    raise RuntimeError("ondertitelspoor niet gevonden")
                msg = bus.timed_pop_filtered(100 * Gst.MSECOND, Gst.MessageType.ERROR)
                if msg is not None:
                    raise RuntimeError(msg.parse_error()[0].message)
            if self.start_ns > 0:
                # Kan pas als de demuxer zijn sporen kent; even opnieuw proberen mag.
                for _attempt in range(100):
                    if pipeline.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                            self.start_ns):
                        break
                    if self._stop.wait(0.1):
                        return
                else:
                    raise RuntimeError("zoeken in het bestand mislukt")
            pipeline.set_state(Gst.State.PLAYING)
            self._emit(self._on_ready)
            sink = self._sink
            if sink is None:
                raise RuntimeError("geen ondertitel-sink")
            while not self._stop.is_set():
                sample = sink.emit("try-pull-sample", 250 * Gst.MSECOND)
                if sample is not None:
                    cue = self._cue(sample)
                    if cue:
                        self._emit(self._on_cues, [cue])
                elif sink.get_property("eos"):
                    self._at_end = True
                    break
                msg = bus.pop_filtered(Gst.MessageType.ERROR)
                if msg is not None:
                    raise RuntimeError(msg.parse_error()[0].message)
        except Exception as e:
            self.failed = True
            if not self._stop.is_set():
                print("Ondertitellezer:", e, file=sys.stderr)
                self._emit(self._on_error, e)
        finally:
            self.pipeline = None
            if pipeline is not None:
                pipeline.set_state(Gst.State.NULL)
