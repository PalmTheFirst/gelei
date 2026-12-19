"""GStreamer-afspeelengine die video naar een Gdk.Paintable rendert."""

import ctypes
import os
import queue
import sys
import threading
import traceback
from typing import cast

from gi.repository import GLib, GObject, Gst, GstAudio

from .i18n import _

PLAY_FLAG_VIDEO = 1 << 0
PLAY_FLAG_TEXT = 1 << 2

# decodebin: GstAutoplugSelectResult
AUTOPLUG_TRY = 0
AUTOPLUG_SKIP = 2

ANALYSIS_WIDTH, ANALYSIS_HEIGHT = 64, 36   # kleine frames voor Hue

MAX_SOFTWARE_WIDTH = 1920
MAX_SOFTWARE_HEIGHT = 1080

GL_RENDERER = 0x1F01
_SOFTWARE_RENDERERS = ("llvmpipe", "softpipe", "swrast", "lavapipe", "software rasterizer")
_gl_renderer_cache = {}


def _gl_renderer(gdk_context):
    """Naam van de OpenGL-renderer achter een Gdk.GLContext (of None)."""
    key = id(gdk_context.get_display())
    if key in _gl_renderer_cache:
        return _gl_renderer_cache[key]
    from gi.repository import Gdk

    renderer = None
    previous = Gdk.GLContext.get_current()
    try:
        gdk_context.make_current()
        for lib in ("libOpenGL.so.0", "libGL.so.1", "libGLESv2.so.2"):
            try:
                gl = ctypes.CDLL(lib)
            except OSError:
                continue
            gl.glGetString.restype = ctypes.c_char_p
            gl.glGetString.argtypes = [ctypes.c_uint]
            value = gl.glGetString(GL_RENDERER)
            if value:
                renderer = value.decode(errors="replace")
                break
    except Exception:
        traceback.print_exc()
    finally:
        if previous is not None:
            previous.make_current()
        else:
            Gdk.GLContext.clear_current()
    _gl_renderer_cache[key] = renderer
    return renderer


def _use_gl(gdk_context):
    """GL-upload alleen met hardwareversnelling: met software-GL (llvmpipe, bijv. in een VM)
    is het traag en kan GStreamer crashen of vastlopen."""
    forced = os.environ.get("GELEI_GL")
    if forced in ("0", "1"):
        return forced == "1"
    renderer = _gl_renderer(gdk_context)
    if renderer is None:
        return False
    software = any(name in renderer.lower() for name in _SOFTWARE_RENDERERS)
    if software:
        print(f"Software-OpenGL ({renderer}): video wordt zonder GL gerenderd", file=sys.stderr)
    return not software


def _static_pad(element, name):
    pad = element.get_static_pad(name)
    if pad is None:
        raise RuntimeError(f"{element.get_name()} has no {name} pad")
    return pad


def _on_autoplug_select(_bin, _pad, caps, factory):
    """ac3parse overslaan voor E-AC3 uit een container.

    Bij E-AC3 7.1 (AC-3-kern + afhankelijke substream, zoals 'DD+ 7.1') splitst ac3parse elk
    blok in twee frames met dezelfde tijdstempel en dubbele duur, en meldt het als AC-3 5.1.
    De decoder maakt daar ~2 % te veel geluid van, waardoor de audio steeds verder uit de pas
    loopt met het beeld. Matroska/MP4 leveren al complete frames (framed=true); avdec_eac3
    decodeert die direct correct, inclusief de 7.1-uitbreiding.
    """
    if factory.get_name() == "ac3parse" and caps.get_size():
        s = caps.get_structure(0)
        if s.get_name() == "audio/x-eac3" and s.has_field("framed") and s.get_value("framed"):
            return AUTOPLUG_SKIP
    return AUTOPLUG_TRY


_HAVE_EAC3_DECODER = None


def _have_eac3_decoder():
    global _HAVE_EAC3_DECODER
    if _HAVE_EAC3_DECODER is None:
        _HAVE_EAC3_DECODER = Gst.ElementFactory.find("avdec_eac3") is not None
    return _HAVE_EAC3_DECODER


class _StateWorker:
    """Voert toestandswijzigingen naar NULL uit buiten de GTK-thread.

    Naar NULL gaan wacht tot alle streamingthreads gestopt zijn; als een decoder of de
    videosink daarbij blijft hangen, mag dat nooit de interface (en afsluiten) blokkeren.
    De thread is een daemon, zodat de app altijd kan afsluiten.
    """

    def __init__(self):
        self._queue = queue.SimpleQueue()
        threading.Thread(target=self._run, name="gelei-gst-state", daemon=True).start()

    def submit(self, fn):
        self._queue.put(fn)

    def close(self):
        self._queue.put(None)

    def _run(self):
        while True:
            fn = self._queue.get()
            if fn is None:
                return
            try:
                fn()
            except Exception:  # zonder analyse gewoon afspelen
                traceback.print_exc()


class VideoEngine(GObject.Object):
    __gtype_name__ = "GeleiVideoEngine"
    __gsignals__ = {
        "started": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "eos": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "playing-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        "buffering-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self, video=True, analyze=None, spectrum=False):
        """analyze: optionele functie(bytes) die per videoframe een klein RGB-beeld krijgt
        (ANALYSIS_WIDTH×ANALYSIS_HEIGHT, op het moment dat het frame getoond wordt; voor Hue)."""
        super().__init__()
        self._analyze = analyze
        self._audio_analyze = None
        self._spectrum = None
        self.playbin = Gst.ElementFactory.make("playbin", None)
        if self.playbin is None:
            raise RuntimeError(_("GStreamer 'playbin' ontbreekt"))
        self.paintable = None
        self.software_video = False   # True = geen GPU-versnelde weergave
        if video:
            self._setup_video_sink()
        else:
            flags = self.playbin.get_property("flags")
            self.playbin.set_property("flags", type(flags)(int(flags) & ~(PLAY_FLAG_VIDEO | PLAY_FLAG_TEXT)))
            self.playbin.set_property("video-sink", Gst.ElementFactory.make("fakesink", None))

        if spectrum:
            self._setup_spectrum()

        self.headers = {}
        self.target_playing = False
        self.buffering = False
        self.playing = False
        self._prerolled = False
        self._text_after_seek = None   # ondertitelkeuze die wacht tot een seek klaar is
        self._seek_busy = False        # seek verstuurd, ASYNC_DONE nog niet ontvangen
        self._seek_target = None
        self._pending = {}
        self._serial = 0          # verhoogd bij elke load/stop; oude vervolgacties vervallen
        self._resets = 0          # aantal lopende overgangen naar NULL
        self._errored = False
        self._closed = False
        self._worker = _StateWorker()
        self.playbin.connect("source-setup", self._on_source_setup)
        if _have_eac3_decoder():
            self.playbin.connect("deep-element-added", self._on_element_added)
        bus = self.playbin.get_bus()
        bus.add_signal_watch()
        self._bus_handler = bus.connect("message", self._on_message)

    def _setup_video_sink(self):
        sink = Gst.ElementFactory.make("gtk4paintablesink", None)
        if sink is None:
            raise RuntimeError(_("GStreamer-plugin 'gtk4paintablesink' ontbreekt (gstreamer1-plugin-gtk4)"))
        self.paintable = sink.get_property("paintable")
        gl_context = None
        if self.paintable.find_property("gl-context"):
            gl_context = self.paintable.get_property("gl-context")
        if gl_context is not None and _use_gl(gl_context):
            glsink = Gst.ElementFactory.make("glsinkbin", None)
            if glsink is not None:
                glsink.set_property("sink", sink)
                self.playbin.set_property("video-sink", self._with_analysis(glsink))
                return
        self.software_video = True
        self.playbin.set_property("video-sink", self._with_analysis(self._software_sink(sink)))

    def _with_analysis(self, sink):
        """Zet naast de echte sink een tak die verkleinde RGB-frames aan self._analyze geeft."""
        if self._analyze is None:
            return sink
        try:
            return self._analysis_bin(sink)
        except Exception:  # alleen diagnose
            traceback.print_exc()
            return sink

    def _analysis_bin(self, sink):
        def make(name, **props):
            element = Gst.ElementFactory.make(name, None)
            if element is None:
                raise RuntimeError(f"GStreamer-element {name} ontbreekt")
            for key, value in props.items():
                element.set_property(key.replace("_", "-"), value)
            return element

        tee = make("tee")
        show_queue = make("queue")
        # Lekkende wachtrij: de analyse mag nooit het afspelen ophouden.
        queue = make("queue", leaky=2, max_size_buffers=2, max_size_bytes=0, max_size_time=0)
        # Lanczos middelt echt over de pixels (bilineair pikt er maar een paar uit en flikkert).
        if Gst.ElementFactory.find("videoconvertscale"):
            scale = make("videoconvertscale", method=4, add_borders=False)
            chain = [scale]
        else:
            chain = [make("videoscale", method=4, add_borders=False), make("videoconvert")]
        caps = make("capsfilter", caps=Gst.Caps.from_string(
            f"video/x-raw,format=RGB,width={ANALYSIS_WIDTH},height={ANALYSIS_HEIGHT},pixel-aspect-ratio=1/1"))
        # sync=True: de kleur hoort bij het frame dat op dat moment getoond wordt.
        appsink = make("appsink", sync=True, drop=True, max_buffers=1, emit_signals=True, qos=False)
        appsink.connect("new-sample", self._on_analysis_sample)

        bin_ = Gst.Bin.new("gelei-video-analysis")
        for element in [tee, show_queue, sink, queue, *chain, caps, appsink]:
            bin_.add(element)
        tee.link(show_queue)
        show_queue.link(sink)
        tee.link(queue)
        previous = queue
        for element in [*chain, caps, appsink]:
            previous.link(element)
            previous = element
        bin_.add_pad(Gst.GhostPad.new("sink", _static_pad(tee, "sink")))
        return bin_

    def _on_analysis_sample(self, appsink):
        sample = appsink.emit("pull-sample")
        if sample is not None and self._analyze is not None:
            buffer = sample.get_buffer()
            try:
                self._analyze(buffer.extract_dup(0, buffer.get_size()))
            except Exception:
                traceback.print_exc()
        return Gst.FlowReturn.OK

    @staticmethod
    def _software_sink(sink):
        """Zonder GPU tekent GTK grote frames erg traag (4K haalt ~8 fps): schaal vooraf naar
        hoogstens 1080p en converteer met meerdere threads."""
        scale = Gst.ElementFactory.make("videoscale", None)
        caps = Gst.ElementFactory.make("capsfilter", None)
        convert = Gst.ElementFactory.make("videoconvert", None)
        if scale is None or caps is None or convert is None:
            return sink
        for element in (scale, convert):
            if element.find_property("n-threads"):
                element.set_property("n-threads", 0)  # 0 = aantal CPU-kernen
        caps.set_property("caps", Gst.Caps.from_string(
            f"video/x-raw,width=[16,{MAX_SOFTWARE_WIDTH}],height=[16,{MAX_SOFTWARE_HEIGHT}],"
            "pixel-aspect-ratio=1/1"))
        bin_ = Gst.Bin.new("gelei-software-sink")
        for element in (scale, caps, convert, sink):
            bin_.add(element)
        scale.link(caps)
        caps.link(convert)
        convert.link(sink)
        bin_.add_pad(Gst.GhostPad.new("sink", _static_pad(scale, "sink")))
        return bin_

    @property
    def _resetting(self):
        return self._resets > 0

    def _reset(self, then=None):
        """Zet de pipeline op de achtergrond naar NULL en roep daarna then() aan op de GTK-thread."""
        self._resets += 1
        playbin = self.playbin

        def done():
            self._resets -= 1
            if then is not None and not self._closed:
                then()
            return GLib.SOURCE_REMOVE

        def work():
            playbin.set_state(Gst.State.NULL)
            GLib.idle_add(done)

        self._worker.submit(work)

    # ---------------------------------------------------------------- bediening

    def load(self, uri, suburi=None, start_ns=0, audio=None, text=-1):
        """text: -1 = uit, 'external' = suburi, of index van een ingebedde ondertitel."""
        if self._closed:
            return
        self._serial += 1
        serial = self._serial
        self._pending = {"start": start_ns, "audio": audio, "text": text}
        self._prerolled = False
        self._text_after_seek = None
        self._seek_busy = False
        self._seek_target = None
        self._errored = False
        self.buffering = False
        self.target_playing = True

        def configure():
            if serial != self._serial or self._resetting:
                return
            self.playbin.set_property("uri", uri)
            self.playbin.set_property("suburi", suburi)
            self._set_text_flag(self._pending.get("text", -1) != -1)  # kan intussen gewijzigd zijn
            self.playbin.set_state(Gst.State.PAUSED)

        self._reset(configure)

    def play(self):
        self.target_playing = True
        if not self.buffering and not self._resetting and not self._errored:
            self.playbin.set_state(Gst.State.PLAYING)

    def pause(self):
        self.target_playing = False
        if not self._resetting and not self._errored:
            self.playbin.set_state(Gst.State.PAUSED)

    def toggle(self):
        if self.target_playing:
            self.pause()
        else:
            self.play()

    def stop(self):
        self.target_playing = False
        self._serial += 1
        self._reset()
        if self.playing:
            self.playing = False
            self.emit("playing-changed", False)

    def shutdown(self):
        if self._closed:
            return
        self.stop()
        self._closed = True
        bus = self.playbin.get_bus()
        bus.disconnect(self._bus_handler)
        bus.remove_signal_watch()
        self._worker.close()

    def seek(self, ns):
        ns = max(0, int(ns))
        if not self._prerolled:
            # Nog aan het laden: begin straks op deze positie.
            self._pending["start"] = ns
            return
        if self._resetting or self._errored:
            return
        self._submit_seek(ns)

    def _submit_seek(self, ns, then_play=False):
        """Seek op de achtergrondthread: een flushende seek wacht op de streamingthreads, en de
        videosink heeft daarbij soms de GTK-thread nodig. Op de GTK-thread zou dat vastlopen."""
        playbin, serial = self.playbin, self._serial
        self._seek_busy = True
        self._seek_target = ns

        def work():
            if serial != self._serial or self._closed:
                return
            if not playbin.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, ns):
                GLib.idle_add(self._seek_finished, serial)   # geen ASYNC_DONE te verwachten
            if then_play and self.target_playing and not self.buffering:
                playbin.set_state(Gst.State.PLAYING)

        self._worker.submit(work)

    def position(self):
        if self._resetting:
            return None
        ok, pos = self.playbin.query_position(Gst.Format.TIME)
        return pos if ok and pos >= 0 else None

    def target_position(self):
        """Waar het afspelen staat of zo meteen staat: tijdens een seek het doel daarvan."""
        if not self._prerolled:
            start = self._pending.get("start", 0)
            return start if start > 0 else None
        if self._seek_busy and self._seek_target is not None:
            return self._seek_target
        return self.position()

    def duration(self):
        if self._resetting:
            return None
        ok, dur = self.playbin.query_duration(Gst.Format.TIME)
        return dur if ok and dur > 0 else None

    def set_volume(self, value):
        GstAudio.StreamVolume.set_volume(cast(GstAudio.StreamVolume, self.playbin), GstAudio.StreamVolumeFormat.CUBIC,
                                         max(0.0, min(1.0, value)))

    def get_volume(self):
        return GstAudio.StreamVolume.get_volume(cast(GstAudio.StreamVolume, self.playbin),
                                                GstAudio.StreamVolumeFormat.CUBIC)

    def set_mute(self, mute):
        self.playbin.set_property("mute", mute)

    def get_mute(self):
        return self.playbin.get_property("mute")

    def set_audio_track(self, index):
        if not self._prerolled:
            # Sporen zijn nog niet bekend: na het laden toepassen.
            self._pending["audio"] = index
            return
        if index is not None and 0 <= index < self.playbin.get_property("n-audio"):
            self.playbin.set_property("current-audio", index)

    def _setup_spectrum(self):
        """Spectrumanalyse van het geluid (voor Hue); berichten alleen als iemand meeluistert."""
        element = Gst.ElementFactory.make("spectrum", None)
        if element is None:
            print("Gelei: GStreamer-element 'spectrum' ontbreekt; Hue reageert niet op geluid", file=sys.stderr)
            return
        element.set_property("bands", 256)
        element.set_property("interval", 25_000_000)
        element.set_property("threshold", -90)
        element.set_property("post-messages", False)
        self._spectrum = element
        self.playbin.set_property("audio-filter", element)

    def set_audio_analysis(self, callback):
        """callback(looptijd_ns, [dB per band]) of None om te stoppen."""
        self._audio_analyze = callback
        if self._spectrum is not None:
            self._spectrum.set_property("post-messages", callback is not None)

    def running_time(self):
        """Huidige looptijd van de pipeline (ns), om metingen op het juiste moment toe te passen."""
        clock = self.playbin.get_clock()
        if clock is None or self.playbin.get_state(0)[1] != Gst.State.PLAYING:
            return None
        return clock.get_time() - self.playbin.get_base_time()

    def set_audio_delay(self, ns):
        """Geluid verschuiven t.o.v. beeld: positief = geluid later, negatief = eerder."""
        # playbin: positieve av-offset = geluid vóór het beeld.
        self.playbin.set_property("av-offset", -int(ns))

    def log_chain(self):
        """Welke demuxers, decoders en sinks GStreamer koos (voor foutzoeken in de console)."""
        names = []
        it = self.playbin.iterate_recurse()
        while True:
            result, element = it.next()
            if result != Gst.IteratorResult.OK:
                break
            factory = element.get_factory()
            if factory is None:
                continue
            klass = factory.get_metadata("klass") or ""
            if any(k in klass for k in ("Decoder", "Demuxer", "Sink", "Parser")) and "Bin" not in klass:
                names.append(factory.get_name())
        min_lat = 0
        query = Gst.Query.new_latency()
        if self.playbin.query(query):
            _live, min_lat, _max = query.parse_latency()
        print(f"Gelei: afspeelketen: {', '.join(sorted(set(names)))} | latentie {min_lat / 1e6:.0f} ms"
              f" | av-offset {self.playbin.get_property('av-offset') / 1e6:.0f} ms", file=sys.stderr)

    def set_text_offset(self, ns):
        """Ondertitels verschuiven: positief = later, negatief = eerder."""
        self.playbin.set_property("text-offset", int(ns))

    def set_text_track(self, index):
        """-1 = uit, 'external' = externe ondertitel, anders ingebedde index."""
        if not self._prerolled:
            # Sporen zijn nog niet bekend (n-text is dan 0): na het laden toepassen.
            self._pending["text"] = index
            return
        if self._seek_busy:
            # Ondertitels aan/uit zetten bouwt de pijplijn om; tijdens een seek kan dat vastlopen
            # of verloren gaan. Daarom pas toepassen als de seek klaar is (zie ASYNC_DONE).
            self._text_after_seek = index
            return
        if index == -1:
            self._set_text_flag(False)
            return
        n_text = self.playbin.get_property("n-text")
        if index == "external":
            index = n_text - 1
        if 0 <= index < n_text:
            self._set_text_flag(True)
            self.playbin.set_property("current-text", index)

    def _seek_finished(self, serial):
        if serial != self._serial or not self._seek_busy:
            return False
        self._seek_busy = False
        if self._text_after_seek is not None:
            text, self._text_after_seek = self._text_after_seek, None
            self.set_text_track(text)
        return False

    def _set_text_flag(self, enabled):
        flags = self.playbin.get_property("flags")
        value = int(flags)
        value = value | PLAY_FLAG_TEXT if enabled else value & ~PLAY_FLAG_TEXT
        self.playbin.set_property("flags", type(flags)(value))

    # ------------------------------------------------------------------ intern

    @staticmethod
    def _on_element_added(_playbin, _bin, element):
        # (uri)decodebin en parsebin (playbin3) kiezen hiermee hun parsers/decoders.
        if GObject.signal_lookup("autoplug-select", element.__gtype__):
            element.connect("autoplug-select", _on_autoplug_select)

    def _on_source_setup(self, _playbin, source):
        if not self.headers or not source.find_property("extra-headers"):
            return
        try:
            structure = Gst.Structure.new_empty("extra-headers")
            for key, value in self.headers.items():
                structure.set_value(key, value)
            source.set_property("extra-headers", structure)
        except Exception as e:
            print("Kon HTTP-headers niet instellen:", e, file=sys.stderr)

    def _on_prerolled(self):
        self._prerolled = True
        p = self._pending
        if p.get("audio") is not None:
            self.set_audio_track(p["audio"])
        seeking = p.get("start", 0) > 0
        if seeking:
            self._seek_busy = True   # de ondertitelkeuze volgt na de startseek
            self._seek_target = max(0, int(p["start"]))
        self.set_text_track(p.get("text", -1))
        self.emit("started")
        try:
            self.log_chain()
        except Exception:
            traceback.print_exc()
        if seeking:
            # Eerst naar de startpositie, dan pas afspelen (beide op de achtergrondthread).
            self._submit_seek(max(0, int(p["start"])), then_play=True)
        elif self.target_playing and not self.buffering:
            self.playbin.set_state(Gst.State.PLAYING)

    def _on_message(self, _bus, msg):
        # Berichten van een pipeline die net gestopt/herstart wordt of al een fout gaf negeren.
        if self._closed or self._resetting or self._errored:
            return
        t = msg.type
        if t == Gst.MessageType.ELEMENT and self._audio_analyze is not None:
            structure = msg.get_structure()
            if structure is not None and structure.get_name() == "spectrum":
                from .hue import parse_spectrum

                ok, running = structure.get_uint64("running-time")
                magnitudes = parse_spectrum(structure.to_string())
                if ok and magnitudes:
                    self._audio_analyze(running, magnitudes)
            return
        if t == Gst.MessageType.ASYNC_DONE:
            if not self._prerolled:
                self._on_prerolled()
            else:
                self._seek_finished(self._serial)
        elif t == Gst.MessageType.EOS:
            self.target_playing = False
            self.emit("eos")
        elif t == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            print("GStreamer-fout:", err.message, dbg, file=sys.stderr)
            self._errored = True
            self.target_playing = False
            self._serial += 1
            self._reset()
            if self.playing:
                self.playing = False
                self.emit("playing-changed", False)
            self.emit("error", err.message)
        elif t == Gst.MessageType.BUFFERING:
            percent = msg.parse_buffering()
            buffering = percent < 100
            if buffering != self.buffering:
                self.buffering = buffering
                self.emit("buffering-changed", buffering)
                if not self._prerolled:
                    return
                if buffering:
                    self.playbin.set_state(Gst.State.PAUSED)
                elif self.target_playing:
                    self.playbin.set_state(Gst.State.PLAYING)
        elif t == Gst.MessageType.CLOCK_LOST:
            if self.target_playing:
                self.playbin.set_state(Gst.State.PAUSED)
                self.playbin.set_state(Gst.State.PLAYING)
        elif t == Gst.MessageType.STATE_CHANGED and msg.src == self.playbin:
            _old, new, _pending = msg.parse_state_changed()
            playing = new == Gst.State.PLAYING
            if playing != self.playing:
                self.playing = playing
                self.emit("playing-changed", playing)
