import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import hue, subtitles
from .engine import VideoEngine
from .huecontrols import HueButton
from .i18n import _, decimal_sep
from .mediainfo import info_view, video_sections
from .profile import can_decode_h264, device_profile
from .substream import EmbeddedSubtitleReader
from .subtitleview import SubtitleOverlay, parse as parse_subtitles
from .utils import describe_error, episode_code, format_time, run_async, ticks_to_seconds

HIDE_DELAY_MS = 2500
MOTION_THRESHOLD_PX = 8   # zo ver moet de muis bewegen voordat verborgen bediening terugkomt
ONLINE_SUB = -2  # sub_index voor een online gevonden ondertitel (lokaal bestand)
OFFSET_STEP = 100_000_000  # 0,1 s
# Ingebedde ondertitels bij transcoderen haalt de server eerst uit het hele bestand; bij grote
# bestanden duurt dat ruim een minuut, zonder dat er intussen iets binnenkomt.
SUB_FETCH_TIMEOUT = 300
SUB_WAIT_SECONDS = 30   # zo lang wachten tot een serverdownload als spoor bij het item staat
# Eigen threads: een lang wachtende ondertitel mag gewone API-verzoeken niet ophouden.
_sub_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gelei-subs")
AUDIO_STEP = 50_000_000    # 0,05 s


def _embedded_index(streams, stream_type, index):
    """Positie van een stream tussen de ingebedde streams van hetzelfde type (= GStreamer-index)."""
    embedded = [s for s in streams if s.get("Type") == stream_type and not s.get("IsExternal")]
    for i, s in enumerate(embedded):
        if s.get("Index") == index:
            return i
    return None


def _find_stream(streams, index):
    for s in streams:
        if s.get("Index") == index:
            return s
    return None


class PlayerPage(Adw.NavigationPage):
    def __init__(self, win, item, start_ticks=0):
        super().__init__(title=item.get("Name") or "", tag="player")
        self.win = win
        self.client = win.client
        self.item = item
        self.audio_index = None
        self.sub_index = None
        self.media_source_id = None
        self.media_source = None
        self.streams = []
        self.session = None
        self._gen = 0
        self._torn = False
        self._force_transcode = False
        self._last_pos_ns = 0
        self._duration_ns = 0
        self._seek_lock_until = 0
        self._seek_timeout = 0
        self._pending_seek = None
        self._hide_timeout = 0
        self._osd_hide_id = 0
        self._last_xy = None
        self._controls_hidden = False
        self._hidden_at_xy = None   # muispositie op het moment dat de bediening verdween
        self._over_controls = False
        self._menu_open = False
        self._inhibit_cookie = 0
        self._started_reported = False
        self.online_sub = None       # {"result": Result, "path": str}
        self.online_results = None   # laatste zoekresultaten (voor 'Kiezen')
        self.sub_offset = 0
        # Geluidsvertraging t.o.v. beeld (bijv. door Bluetooth of een trage weergave); per apparaat bewaard.
        self.audio_delay = int(win.config.get("audio_delay_ms", 0)) * 1_000_000
        self._auto_subs_for = None
        self._select_sub_lang = None  # na een serverdownload: kies deze taal
        self._select_sub_known = None  # ... en dan het bestand dat er eerder nog niet was
        self._can_manage_subs = None
        self._sub_gen = 0
        self._sub_reader = None           # leest ingebedde ondertitels zelf (zie substream.py)
        self._sub_reader_stream = None
        self._sub_reader_fallback = None
        self._sub_reader_restarted = 0.0

        # Philips Hue: met een gekoppelde bridge staat de beeld- en geluidsanalyse klaar, zodat Hue
        # ook midden in een film aan kan (knop in de onderbalk). Zonder bridge verandert er niets.
        self.hue = None
        self._hue_ready = hue.is_configured(win.config)
        self.engine = VideoEngine(analyze=self._hue_feed if self._hue_ready else None, spectrum=self._hue_ready)
        self._hue_listener = hue.add_listener(self._hue_apply)
        self.engine.set_volume(win.config.get("volume", 1.0))
        self.engine.connect("started", self._on_started)
        self.engine.connect("eos", self._on_eos)
        self.engine.connect("error", self._on_engine_error)
        self.engine.connect("playing-changed", self._on_playing_changed)
        self.engine.connect("buffering-changed", self._on_buffering_changed)

        self._build_ui()
        self._update_titles()

        self._tick_id = GLib.timeout_add(250, self._tick)
        self._sub_tick_id = GLib.timeout_add(80, self._sub_tick)
        self._progress_id = GLib.timeout_add_seconds(10, self._report_progress)
        self._fs_handler = win.connect("notify::fullscreened", self._on_fullscreen_changed)
        self.connect("hidden", lambda *_: self.teardown())

        self._start(start_ticks)

    # ---------------------------------------------------------------------- UI

    def _build_ui(self):
        self.picture = Gtk.Picture(paintable=self.engine.paintable, content_fit=Gtk.ContentFit.CONTAIN,
                                   hexpand=True, vexpand=True)
        self.overlay = Gtk.Overlay(child=self.picture)
        self.overlay.add_css_class("player")
        # Externe en online ondertitels tekenen we zelf (zie subtitleview.py).
        self.sub_overlay = SubtitleOverlay()
        self.overlay.add_overlay(self.sub_overlay)
        # Zichtbaar zolang ondertitels laden: anders lijkt het alsof er niets gebeurt.
        self.sub_status_label = Gtk.Label()
        self.sub_status = Gtk.Box(spacing=8, can_target=False)
        self.sub_status.add_css_class("subtitle-status")
        self.sub_status.append(Adw.Spinner(width_request=16, height_request=16))
        self.sub_status.append(self.sub_status_label)
        self.sub_status_revealer = Gtk.Revealer(
            child=self.sub_status,
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
            margin_top=64,
            margin_end=18,
            can_target=False,
            reveal_child=False,
            transition_type=Gtk.RevealerTransitionType.CROSSFADE,
            transition_duration=240,
        )
        self.overlay.add_overlay(self.sub_status_revealer)

        # Subtiele centrale actie-feedback (afspelen/pauzeren, vooruit/terugspoelen, geluid uit).
        self._osd_icon = Gtk.Image(pixel_size=30)
        self._osd_label = Gtk.Label(visible=False)
        self._osd_label.add_css_class("player-osd-label")
        self._osd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                                halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                can_target=False, visible=False)
        self._osd_box.add_css_class("player-osd")
        self._osd_box.append(self._osd_icon)
        self._osd_box.append(self._osd_label)
        self.overlay.add_overlay(self._osd_box)
        osd_target = Adw.PropertyAnimationTarget.new(self._osd_box, "opacity")
        self._osd_anim = Adw.TimedAnimation(widget=self._osd_box, value_from=0.0, value_to=1.0,
                                            duration=160, target=osd_target,
                                            easing=Adw.Easing.EASE_OUT_CUBIC)
        self._osd_anim.connect("done", self._on_osd_anim_done)

        # Bovenbalk
        self.window_title = Adw.WindowTitle()
        header = Adw.HeaderBar(title_widget=self.window_title)
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        top.add_css_class("player-top")
        top.append(header)
        self.top_revealer = Gtk.Revealer(child=top, valign=Gtk.Align.START, reveal_child=True,
                                         transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                         transition_duration=280)
        self.overlay.add_overlay(self.top_revealer)

        # Onderbalk
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bottom.add_css_class("player-bottom")

        self.scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, hexpand=True, draw_value=False)
        self.scale.set_range(0, 1)
        self.scale.add_css_class("player-scale")
        self.scale.connect("change-value", self._on_scale_change)
        bottom.append(self.scale)

        row = Gtk.Box(spacing=6)
        self.play_button = Gtk.Button(icon_name="media-playback-pause-symbolic", tooltip_text=_("Pauzeren (spatie)"))
        self.play_button.add_css_class("circular")
        self.play_button.add_css_class("flat")
        self.play_button.connect("clicked", lambda *_: self._toggle_playback())
        row.append(self.play_button)

        back = Gtk.Button(icon_name="media-seek-backward-symbolic", tooltip_text=_("10 seconden terug (←)"))
        back.add_css_class("flat")
        back.connect("clicked", lambda *_: self._seek_relative(-10))
        row.append(back)
        fwd = Gtk.Button(icon_name="media-seek-forward-symbolic", tooltip_text=_("30 seconden vooruit (→)"))
        fwd.add_css_class("flat")
        fwd.connect("clicked", lambda *_: self._seek_relative(30))
        row.append(fwd)

        self.time_label = Gtk.Label(label="0:00 / 0:00", margin_start=6)
        self.time_label.add_css_class("numeric")
        row.append(self.time_label)

        row.append(Gtk.Box(hexpand=True))

        self.actions = Gio.SimpleActionGroup()
        self.audio_action = Gio.SimpleAction.new_stateful("audio", GLib.VariantType.new("i"), GLib.Variant("i", -1))
        self.audio_action.connect("change-state", self._on_audio_action)
        self.sub_action = Gio.SimpleAction.new_stateful("subtitle", GLib.VariantType.new("i"), GLib.Variant("i", -1))
        self.sub_action.connect("change-state", self._on_sub_action)
        self.actions.add_action(self.audio_action)
        self.actions.add_action(self.sub_action)
        for name, callback in (("search-subtitles", lambda *_: self.open_subtitle_search()),
                               ("sub-earlier", lambda *_: self._shift_subtitles(-OFFSET_STEP)),
                               ("sub-later", lambda *_: self._shift_subtitles(OFFSET_STEP)),
                               ("sub-reset", lambda *_: self._shift_subtitles(None)),
                               ("audio-earlier", lambda *_: self._shift_audio(-AUDIO_STEP)),
                               ("audio-later", lambda *_: self._shift_audio(AUDIO_STEP)),
                               ("audio-reset", lambda *_: self._shift_audio(None))):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.actions.add_action(action)
        self.insert_action_group("player", self.actions)

        self.info_popover = Gtk.Popover()
        self.info_button = Gtk.MenuButton(icon_name="help-about-symbolic", popover=self.info_popover,
                                          tooltip_text=_("Metadata en kwaliteit (I)"))
        self.info_button.add_css_class("flat")
        self.info_button.connect("notify::active", self._on_menu_active)
        self.info_button.connect("notify::active", self._on_info_active)
        row.append(self.info_button)

        self.audio_button = Gtk.MenuButton(icon_name="audio-x-generic-symbolic", tooltip_text=_("Audiospoor"),
                                           visible=False)
        self.sub_button = Gtk.MenuButton(icon_name="media-view-subtitles-symbolic", tooltip_text=_("Ondertitels"))
        self.hue_button = HueButton(self.win.config, "video")
        for b in (self.audio_button, self.sub_button, self.hue_button):
            b.add_css_class("flat")
            b.connect("notify::active", self._on_menu_active)
            row.append(b)

        self.volume_button = Gtk.ScaleButton(
            icons=["audio-volume-muted-symbolic", "audio-volume-high-symbolic",
                   "audio-volume-low-symbolic", "audio-volume-medium-symbolic"],
            adjustment=Gtk.Adjustment(lower=0, upper=1, step_increment=0.05, page_increment=0.1,
                                      value=self.engine.get_volume()),
            tooltip_text=_("Volume"),
        )
        self.volume_button.add_css_class("flat")
        self.volume_button.connect("value-changed", self._on_volume_changed)
        self.volume_button.connect("notify::active", self._on_menu_active)
        row.append(self.volume_button)

        self.fs_button = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text=_("Volledig scherm (F)"))
        self.fs_button.add_css_class("flat")
        self.fs_button.connect("clicked", lambda *_: self.toggle_fullscreen())
        row.append(self.fs_button)
        bottom.append(row)

        hover = Gtk.EventControllerMotion()
        hover.connect("enter", lambda *_: setattr(self, "_over_controls", True))
        hover.connect("leave", lambda *_: setattr(self, "_over_controls", False))
        bottom.add_controller(hover)

        self.bottom_revealer = Gtk.Revealer(child=bottom, valign=Gtk.Align.END, reveal_child=True,
                                            transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                            transition_duration=280)
        self.overlay.add_overlay(self.bottom_revealer)

        # Laden / fouten
        self.spinner = Adw.Spinner(width_request=64, height_request=64, halign=Gtk.Align.CENTER,
                                   valign=Gtk.Align.CENTER, can_target=False)
        self.overlay.add_overlay(self.spinner)
        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic", title=_("Afspelen mislukt"),
                                         visible=False)
        self.error_page.add_css_class("player-error")
        self.overlay.add_overlay(self.error_page)

        # Invoer
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.overlay.add_controller(motion)

        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        self.picture.add_controller(click)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self.set_child(self.overlay)
        self.set_can_focus(True)
        self.set_focusable(True)
        self.connect("shown", lambda *_: self.grab_focus())

    def _update_titles(self):
        item = self.item
        if item.get("Type") == "Episode":
            self.window_title.set_title(item.get("Name") or "")
            code = episode_code(item)
            self.window_title.set_subtitle(" · ".join(x for x in (item.get("SeriesName"), code) if x))
        else:
            self.window_title.set_title(item.get("Name") or "")
            self.window_title.set_subtitle(str(item.get("ProductionYear") or ""))
        self.set_title(item.get("Name") or "")

    # --------------------------------------------------------------- afspelen

    def _start(self, start_ticks=0):
        self._gen += 1
        gen = self._gen
        self.spinner.set_visible(True)
        self.error_page.set_visible(False)
        self._started_reported = False
        item_id = self.item["Id"]
        server_sub = -1 if self.sub_index == ONLINE_SUB else self.sub_index
        args = (item_id, device_profile(max_1080p=self.engine.software_video), self.audio_index, server_sub,
                self.media_source_id, not self._force_transcode)
        run_async(self.client.playback_info, *args,
                  on_done=lambda info: self._on_playback_info(gen, info, start_ticks),
                  on_error=lambda e: gen == self._gen and self._show_error(describe_error(e)))

    def _on_playback_info(self, gen, info, start_ticks):
        if gen != self._gen or self._torn:
            return
        sources = info.get("MediaSources") or []
        if not sources:
            self._show_error(_("Dit item heeft geen afspeelbare bron."))
            return
        src = sources[0]
        if self.media_source_id:
            src = next((s for s in sources if s.get("Id") == self.media_source_id), src)
        self.media_source_id = src.get("Id")
        self.media_source = src
        self.streams = src.get("MediaStreams") or []
        if self.audio_index is None:
            self.audio_index = src.get("DefaultAudioStreamIndex")
        if self._select_sub_lang:
            # Net door de server gedownload: die ondertitel kiezen.
            new = [st for st in self.streams if st.get("Type") == "Subtitle" and st.get("IsExternal")
                   and subtitles.stream_language_matches(st, self._select_sub_lang)]
            known = self._select_sub_known or set()
            new = [st for st in new if st.get("Path") not in known] or new
            if new:
                self.sub_index = new[-1]["Index"]
            self._select_sub_lang = self._select_sub_known = None
        if self.sub_index is None:
            default_sub = src.get("DefaultSubtitleStreamIndex")
            self.sub_index = -1 if default_sub is None else default_sub

        if src.get("SupportsDirectPlay") and not self._force_transcode:
            url = self.client.direct_stream_url(self.item["Id"], src)
            method = "DirectPlay"
        elif src.get("TranscodingUrl"):
            url = self.client.absolute(src["TranscodingUrl"])
            method = "DirectStream" if src.get("SupportsDirectStream") else "Transcode"
        else:
            self._show_error(_("De server kan dit item niet naar dit apparaat streamen."))
            return

        suburi, text = None, -1
        self._reset_sub_overlay()
        sub = _find_stream(self.streams, self.sub_index) if self.sub_index not in (-1, ONLINE_SUB) else None
        if self.sub_index == ONLINE_SUB:
            if self.online_sub:
                self._load_overlay(path=self.online_sub["path"])
            else:
                self.sub_index = -1
        elif sub:
            delivery = sub.get("DeliveryMethod")
            if delivery == "External" and sub.get("DeliveryUrl"):
                self._load_overlay(url=sub["DeliveryUrl"], stream=sub, start_ns=int(start_ticks * 100))
            elif method == "DirectPlay" and not sub.get("IsExternal") and sub.get("IsTextSubtitleStream"):
                text = _embedded_index(self.streams, "Subtitle", self.sub_index)
                if text is None:
                    text = -1
            elif method == "DirectPlay":
                # Beeldondertitels (PGS e.d.) kunnen we niet zelf tonen bij direct afspelen.
                self.sub_index = -1
            elif delivery == "Encode":
                # De server brandt de ondertitels in het beeld; bij grote bestanden duurt het
                # even voordat de video begint. Laten zien waarom.
                self._set_sub_status(_("Ondertitels in beeld zetten…"))

        audio = _embedded_index(self.streams, "Audio", self.audio_index) if method == "DirectPlay" else None

        self.session = {
            "ItemId": self.item["Id"],
            "MediaSourceId": self.media_source_id,
            "PlaySessionId": info.get("PlaySessionId"),
            "PlayMethod": method,
            "AudioStreamIndex": self.audio_index,
            "SubtitleStreamIndex": -1 if self.sub_index == ONLINE_SUB else self.sub_index,
            "CanSeek": True,
        }
        self._duration_ns = int((src.get("RunTimeTicks") or self.item.get("RunTimeTicks") or 0) * 100)
        self._last_pos_ns = int(start_ticks * 100)
        self.engine.headers = {"Authorization": self.client._auth_header()}
        self.engine.load(url, suburi, int(start_ticks * 100), audio, text)
        self.engine.set_text_offset(self.sub_offset)
        self.engine.set_audio_delay(self.audio_delay)
        self._build_track_menus()
        self._maybe_auto_subtitles()
        if self.info_button.get_active():
            self._fill_info()

    def _restart(self):
        """Herstart afspelen op de huidige positie (bijv. na wisselen van spoor)."""
        pos_ticks = self._last_pos_ns // 100
        self._end_session()
        self.engine.stop()
        self._start(pos_ticks)

    def _payload(self, **extra):
        payload = dict(self.session or {})
        payload["PositionTicks"] = int(self._last_pos_ns // 100)
        payload["IsPaused"] = not self.engine.target_playing
        payload["VolumeLevel"] = int(self.engine.get_volume() * 100)
        payload["IsMuted"] = self.engine.get_mute()
        payload.update(extra)
        return payload

    def _report_progress(self):
        if self._torn:
            return GLib.SOURCE_REMOVE
        if self.session and self._started_reported:
            run_async(self.client.report_progress, self._payload(), on_error=lambda e: None)
        return GLib.SOURCE_CONTINUE

    def _end_session(self):
        if not self.session:
            return
        payload = self._payload()
        session = self.session
        self.session = None
        client = self.client

        def work():
            try:
                client.report_stopped(payload)
            finally:
                if session["PlayMethod"] != "DirectPlay":
                    client.stop_encoding(session["PlaySessionId"])

        run_async(work, on_error=lambda e: None)

    def teardown(self):
        if self._torn:
            return
        self._torn = True
        self._stop_sub_reader()
        self._end_session()
        hue.remove_listener(self._hue_listener)
        self.hue_button.close()
        if self.hue is not None:
            self.hue.stop()
            self.hue = None
        self.engine.shutdown()
        for source_id in (self._tick_id, self._progress_id, self._hide_timeout, self._seek_timeout,
                          self._sub_tick_id, self._osd_hide_id):
            if source_id:
                GLib.source_remove(source_id)
        self._tick_id = self._progress_id = self._hide_timeout = self._seek_timeout = self._sub_tick_id = 0
        self._osd_hide_id = 0
        self.win.disconnect(self._fs_handler)
        self._uninhibit()
        if self.win.is_fullscreen():
            self.win.unfullscreen()
        self.win.config["volume"] = round(self.engine.get_volume(), 3)
        self.win.config.save()

    # ----------------------------------------------------------- engine-events

    def _on_started(self, _engine):
        self.spinner.set_visible(self.engine.buffering)
        if (self.sub_status_revealer.get_reveal_child()
                and self.sub_status_label.get_label() == _("Ondertitels in beeld zetten…")):
            self._set_sub_status(None)
        self._hue_apply()
        if not self._started_reported:
            self._show_controls()   # alleen bij de eerste start, niet bij een herstart van de pipeline
        if self.session and not self._started_reported:
            self._started_reported = True
            run_async(self.client.report_start, self._payload(), on_error=lambda e: None)

    def _hue_feed(self, data):
        session = self.hue
        if session is not None:
            session.feed(data)

    def _hue_feed_audio(self, running_time, magnitudes):
        session = self.hue
        if session is not None:
            session.feed_audio(running_time, magnitudes)

    def _hue_apply(self):
        """Hue-sessie starten of stoppen volgens de instellingen (knop of Voorkeuren)."""
        if self._torn:
            return
        want = self._hue_ready and hue.is_active(self.win.config) and self.session is not None
        if want and (self.hue is None or self.hue.stopped):
            session = hue.HueSync(self.win.config,
                                  on_error=lambda message: GLib.idle_add(self._on_hue_error, message))
            session.clock = self.engine.running_time
            self.hue = session
            self.engine.set_audio_analysis(self._hue_feed_audio)
            session.start()
        elif not want and self.hue is not None:
            self.hue.stop()
            self.hue = None
            self.engine.set_audio_analysis(None)

    def _on_hue_error(self, message):
        if not self._torn:
            self.win.toast(_("Hue: {error}").format(error=message))
        return GLib.SOURCE_REMOVE

    def _on_eos(self, _engine):
        # Alleen een einde vlak bij de echte eindtijd telt als 'uitgekeken'. Een stream die
        # mislukt (bijv. serverfout bij transcoderen) geeft soms ook EOS; dan niet als
        # bekeken melden.
        remaining = self._duration_ns - self._last_pos_ns if self._duration_ns else 0
        if self._duration_ns and remaining > max(120e9, self._duration_ns * 0.05):
            self._end_session()
            self._show_error(_("Het afspelen stopte onverwacht. De server kon de video "
                             "mogelijk niet leveren."))
            return
        if self._duration_ns:
            self._last_pos_ns = self._duration_ns
        self._end_session()
        if self.item.get("Type") == "Episode":
            run_async(self.client.get_next_episode, self.item, on_done=self._play_next,
                      on_error=lambda e: self._leave())
        else:
            self._leave()

    def _play_next(self, episode):
        if self._torn:
            return
        if not episode:
            self._leave()
            return
        self.item = episode
        self.audio_index = self.sub_index = self.media_source_id = None
        self.online_sub = self.online_results = None
        self.sub_offset = 0
        self._reset_sub_overlay()
        self._force_transcode = False
        self._update_titles()
        self.win.toast(_("Volgende aflevering: {name}").format(name=episode.get('Name')))
        self._start(0)

    def _leave(self):
        if not self._torn and self.win.nav.get_visible_page() is self:
            self.win.nav.pop()

    def _on_engine_error(self, _engine, message):
        if self.session and self.session.get("PlayMethod") == "DirectPlay" and not self._force_transcode:
            # Direct afspelen lukt niet (bijv. ontbrekende codec): laat de server transcoderen.
            self._force_transcode = True
            self._restart()
            return
        if not can_decode_h264():
            message = (_("Er is geen H.264-decoder geïnstalleerd, dus video die de server "
                       "transcodeert kan niet worden afgespeeld."))
        self._end_session()
        self._show_error(message)

    def _on_playing_changed(self, _engine, playing):
        self.play_button.set_icon_name("media-playback-pause-symbolic" if playing
                                       else "media-playback-start-symbolic")
        self.play_button.set_tooltip_text(_("Pauzeren (spatie)") if playing else _("Afspelen (spatie)"))
        if playing:
            self._inhibit()
            self._schedule_hide()
        else:
            self._uninhibit()
            # Alleen bij een echte pauze; even stilvallen van de pipeline (klok kwijt, seek,
            # bufferen) terwijl afspelen de bedoeling blijft, laat de bediening met rust.
            if not self.engine.target_playing and not self.engine.buffering:
                self._show_controls(autohide=False)
        if self.session and self._started_reported:
            run_async(self.client.report_progress, self._payload(), on_error=lambda e: None)

    def _on_buffering_changed(self, _engine, buffering):
        self.spinner.set_visible(buffering)

    def _show_error(self, message):
        self.spinner.set_visible(False)
        self.error_page.set_description(GLib.markup_escape_text(message))
        self.error_page.set_visible(True)
        self._show_controls(autohide=False)

    def _inhibit(self):
        if not self._inhibit_cookie:
            app = self.win.get_application()
            self._inhibit_cookie = app.inhibit(
                self.win, Gtk.ApplicationInhibitFlags.IDLE | Gtk.ApplicationInhibitFlags.SUSPEND,
                _("Video wordt afgespeeld"))

    def _uninhibit(self):
        if self._inhibit_cookie:
            self.win.get_application().uninhibit(self._inhibit_cookie)
            self._inhibit_cookie = 0

    # -------------------------------------------------------------- tijdlijn

    def _tick(self):
        if self._torn:
            return GLib.SOURCE_REMOVE
        pos = self.engine.position()
        if pos is not None and self.session:
            self._last_pos_ns = pos
        dur = self.engine.duration() or self._duration_ns
        if dur:
            self._duration_ns = dur
        if time.monotonic() > self._seek_lock_until:
            self.scale.set_range(0, max(1, self._duration_ns / 1e9))
            self.scale.set_value(self._last_pos_ns / 1e9)
            self._update_time_label(self._last_pos_ns / 1e9)
        return GLib.SOURCE_CONTINUE

    def _update_time_label(self, pos_s):
        self.time_label.set_label(f"{format_time(pos_s)} / {format_time(self._duration_ns / 1e9)}")

    def _on_scale_change(self, _scale, _scroll, value):
        value = max(0.0, min(value, self._duration_ns / 1e9 if self._duration_ns else value))
        self._seek_lock_until = time.monotonic() + 1.0
        self._pending_seek = value
        self._update_time_label(value)
        if not self._seek_timeout:
            self._seek_timeout = GLib.timeout_add(120, self._do_scale_seek)
        return False

    def _do_scale_seek(self):
        self._seek_timeout = 0
        if self._pending_seek is not None:
            self._last_pos_ns = int(self._pending_seek * 1e9)
            self.engine.seek(self._last_pos_ns)
            self._pending_seek = None
        return GLib.SOURCE_REMOVE

    def _seek_relative(self, seconds):
        target = self._last_pos_ns + seconds * 1e9
        if self._duration_ns:
            target = min(target, self._duration_ns - 1e9)
        target = max(0, target)
        self._last_pos_ns = int(target)
        self._seek_lock_until = time.monotonic() + 0.8
        self.scale.set_value(target / 1e9)
        self._update_time_label(target / 1e9)
        self.engine.seek(target)
        icon = "media-seek-forward-symbolic" if seconds > 0 else "media-seek-backward-symbolic"
        sign = "+" if seconds > 0 else "−"
        self._flash_osd(icon, f"{sign}{abs(seconds)} s")
        self._show_controls()

    def _toggle_playback(self):
        will_play = not self.engine.target_playing
        self.engine.toggle()
        self._flash_osd("media-playback-start-symbolic" if will_play else "media-playback-pause-symbolic")

    def _flash_osd(self, icon_name, label=None):
        if self._torn:
            return
        if self._osd_hide_id:
            GLib.source_remove(self._osd_hide_id)
            self._osd_hide_id = 0
        self._osd_icon.set_from_icon_name(icon_name)
        self._osd_label.set_label(label or "")
        self._osd_label.set_visible(bool(label))
        self._osd_box.remove_css_class("osd-out")
        self._osd_box.set_visible(True)
        self._osd_anim.pause()
        self._osd_anim.set_value_from(self._osd_box.get_opacity())
        self._osd_anim.set_value_to(1.0)
        self._osd_anim.set_duration(130)
        self._osd_anim.play()
        self._osd_hide_id = GLib.timeout_add(460, self._fade_out_osd)

    def _fade_out_osd(self):
        self._osd_hide_id = 0
        if self._torn:
            return GLib.SOURCE_REMOVE
        self._osd_box.add_css_class("osd-out")
        self._osd_anim.pause()
        self._osd_anim.set_value_from(self._osd_box.get_opacity())
        self._osd_anim.set_value_to(0.0)
        self._osd_anim.set_duration(260)
        self._osd_anim.play()
        return GLib.SOURCE_REMOVE

    def _on_osd_anim_done(self, anim):
        if anim.get_value_to() == 0.0:
            self._osd_box.set_visible(False)
            self._osd_box.remove_css_class("osd-out")

    # ----------------------------------------------------------------- sporen

    def _build_track_menus(self):
        audio = [s for s in self.streams if s.get("Type") == "Audio"]
        subs = [s for s in self.streams if s.get("Type") == "Subtitle"]

        menu = Gio.Menu()
        for s in audio:
            item = Gio.MenuItem.new(s.get("DisplayTitle") or s.get("Language") or _("Spoor {index}").format(
                    index=s['Index']), None)
            item.set_action_and_target_value("player.audio", GLib.Variant("i", s["Index"]))
            menu.append_item(item)
        sync = Gio.Menu()
        sync.append(_("Geluid eerder ([)"), "player.audio-earlier")
        sync.append(_("Geluid later (])"), "player.audio-later")
        if self.audio_delay:
            sync.append(_("Synchronisatie herstellen ({delay} ms)").format(delay=f"{self.audio_delay / 1e6:+.0f}"),
                        "player.audio-reset")
        menu.append_section(_("Synchronisatie"), sync)
        self.audio_button.set_menu_model(menu)
        self.audio_button.set_visible(True)
        self.audio_action.set_state(GLib.Variant("i", self.audio_index if self.audio_index is not None else -1))

        menu = Gio.Menu()
        off = Gio.MenuItem.new(_("Uit"), None)
        off.set_action_and_target_value("player.subtitle", GLib.Variant("i", -1))
        menu.append_item(off)
        section = Gio.Menu()
        for s in subs:
            label = s.get("DisplayTitle") or s.get("Language") or _("Ondertitel {index}").format(index=s['Index'])
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("player.subtitle", GLib.Variant("i", s["Index"]))
            section.append_item(item)
        if self.online_sub:
            result = self.online_sub["result"]
            label = _("{language} · online ({provider})").format(
                language=subtitles.language_name(self.online_sub["lang"]), provider=result["provider"])
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("player.subtitle", GLib.Variant("i", ONLINE_SUB))
            section.append_item(item)
        menu.append_section(None, section)
        online = Gio.Menu()
        online.append(_("Online zoeken…"), "player.search-subtitles")
        menu.append_section(None, online)
        sync = Gio.Menu()
        offset = self.sub_offset / 1e9
        sync.append(_("Eerder tonen (G)"), "player.sub-earlier")
        sync.append(_("Later tonen (H)"), "player.sub-later")
        if self.sub_offset:
            sync.append(_("Timing herstellen ({offset:+.1f} s)").format(
                    offset=offset).replace(".", decimal_sep()), "player.sub-reset")
        menu.append_section(_("Timing"), sync)
        self.sub_button.set_menu_model(menu)
        self.sub_action.set_state(GLib.Variant("i", self.sub_index if self.sub_index is not None else -1))

    def _on_audio_action(self, action, value):
        index = value.get_int32()
        if index == self.audio_index:
            return
        action.set_state(value)
        self.audio_index = index
        method = (self.session or {}).get("PlayMethod")
        gst_index = _embedded_index(self.streams, "Audio", index)
        if method == "DirectPlay" and gst_index is not None:
            self.engine.set_audio_track(gst_index)
            self.session["AudioStreamIndex"] = index
        else:
            self._restart()

    def _on_sub_action(self, action, value):
        index = value.get_int32()
        if index == self.sub_index:
            return
        action.set_state(value)
        previous = (_find_stream(self.streams, self.sub_index)
                    if self.sub_index not in (-1, ONLINE_SUB, None) else None)
        self.sub_index = index
        method = (self.session or {}).get("PlayMethod")
        if previous is not None and previous.get("DeliveryMethod") == "Encode":
            self._restart()  # ingebrand in het beeld: alleen opnieuw laden helpt
            return

        # Eerst alles uit, dan het nieuwe spoor aan.
        self._reset_sub_overlay()
        self.engine.set_text_track(-1)
        if self.session:
            self.session["SubtitleStreamIndex"] = -1
        if index == -1:
            return
        if index == ONLINE_SUB:
            if self.online_sub:
                self._load_overlay(path=self.online_sub["path"])
            return
        stream = _find_stream(self.streams, index)
        if stream and stream.get("DeliveryMethod") == "External" and stream.get("DeliveryUrl"):
            self._load_overlay(url=stream["DeliveryUrl"], stream=stream)
            if self.session:
                self.session["SubtitleStreamIndex"] = index
        elif (method == "DirectPlay" and stream and not stream.get("IsExternal")
                and stream.get("IsTextSubtitleStream")):
            self.engine.set_text_track(_embedded_index(self.streams, "Subtitle", index))
            self.session["SubtitleStreamIndex"] = index
        else:
            self._restart()

    def _reset_sub_overlay(self):
        """Getekende ondertitels weg; lopende laadacties worden daarmee ongeldig."""
        self._sub_gen += 1
        self.sub_overlay.clear()
        self._set_sub_status(None)
        self._stop_sub_reader()

    def _stop_sub_reader(self):
        reader, self._sub_reader = self._sub_reader, None
        if reader is not None:
            reader.stop()

    def _can_read_embedded(self, stream):
        """Kan Gelei dit ingebedde tekstspoor zelf uit het originele bestand lezen?"""
        if not stream or stream.get("IsExternal") or not stream.get("IsTextSubtitleStream"):
            return False
        source = self.media_source or {}
        # Transcodeert de server vanwege de bandbreedte, dan niet ook nog het originele bestand ophalen.
        if any("Bitrate" in reason for reason in source.get("TranscodeReasons") or []):
            return False
        # Alleen Matroska: MP4 met de index achteraan kan over HTTP niet naar een positie springen.
        containers = source.get("Container") or ""
        return any(c.strip() in ("mkv", "webm", "matroska") for c in containers.split(","))

    def _start_sub_reader(self, stream, start_ns, fallback):
        """Ondertitels vanaf de afspeelpositie zelf uit het videobestand lezen.

        Dat is er binnen een paar seconden; de server zou eerst het hele bestand lezen (bij grote
        bestanden een minuut of meer, en intussen loopt het transcoderen trager). Lukt het lezen
        niet, dan alsnog via de server (fallback).
        """
        self._stop_sub_reader()
        gen = self._sub_gen
        text_index = _embedded_index(self.streams, "Subtitle", stream.get("Index"))
        if text_index is None or not self.media_source:
            return
        url = self.client.direct_stream_url(self.item["Id"], self.media_source)

        def cues(new):
            if gen == self._sub_gen and not self._torn and self._sub_reader is reader:
                self.sub_overlay.add_cues(new)

        def ready():
            if gen == self._sub_gen and not self._torn and self._sub_reader is reader:
                self._set_sub_status(None)   # de regels komen nu binnen

        def error(_e):
            if gen == self._sub_gen and not self._torn and self._sub_reader is reader:
                self._sub_reader = None
                fallback()

        reader = EmbeddedSubtitleReader(url, text_index, start_ns, cues, on_ready=ready, on_error=error)
        self._sub_reader = reader
        self._sub_reader_stream = stream
        self._sub_reader_fallback = fallback
        self._sub_reader_restarted = time.monotonic()

    def _set_sub_status(self, text):
        if text:
            self.sub_status_label.set_label(text)
            self.sub_status_revealer.set_reveal_child(True)
        else:
            self.sub_status_revealer.set_reveal_child(False)

    def _load_overlay(self, path=None, url=None, stream=None, start_ns=None):
        """Ondertitelbestand (lokaal of van de server) inlezen en zelf tonen."""
        gen = self._sub_gen
        client = self.client
        started = time.monotonic()
        if url and self._can_read_embedded(stream):
            if start_ns is None:
                position = self.engine.target_position()
                start_ns = position if position is not None else self._last_pos_ns
            self._set_sub_status(_("Ondertitels laden…"))
            self._start_sub_reader(stream, start_ns, lambda: self._load_overlay(url=url))
            return

        def fetch():
            request = urllib.request.Request(client.absolute(url),
                                             headers={"Authorization": client._auth_header()})
            with urllib.request.urlopen(request, timeout=SUB_FETCH_TIMEOUT) as response:
                return parse_subtitles(response.read().decode("utf-8", "replace"))

        def work():
            if path:
                with open(path, encoding="utf-8", errors="replace") as f:
                    return parse_subtitles(f.read())
            try:
                return fetch()
            except urllib.error.HTTPError:
                raise
            except OSError:
                # Time-out of verbroken verbinding: de server gaat door met uitpakken en
                # bewaart het resultaat, dus een tweede poging lukt meestal wel (en snel).
                return fetch()

        def done(cues):
            if gen != self._sub_gen or self._torn:
                return
            self._set_sub_status(None)
            self.sub_overlay.set_cues(cues)
            if not cues:
                self.win.toast(_("Deze ondertitel kon niet gelezen worden"))
            elif time.monotonic() - started > 2:
                self.win.toast(_("Ondertitels geladen"))

        def failed(e):
            if gen != self._sub_gen or self._torn:
                return
            self._set_sub_status(None)
            self.win.toast(_("Ondertitels laden mislukt: {error}").format(error=describe_error(e)))

        if url:
            self._set_sub_status(_("Ondertitels laden…"))
        run_async(work, on_done=done, on_error=failed, pool=_sub_pool)

    def _sub_tick(self):
        if self._torn:
            return GLib.SOURCE_REMOVE
        overlay = self.sub_overlay
        reader = self._sub_reader
        if reader is not None and not reader.failed and time.monotonic() - self._sub_reader_restarted > 1:
            pos = self.engine.target_position()
            if pos is not None and not reader.covers(pos):
                # Gesprongen naar een stuk dat de lezer niet heeft: daar verder lezen.
                self._start_sub_reader(self._sub_reader_stream, pos, self._sub_reader_fallback)
        if overlay.active:
            pos = self.engine.position()
            if pos is not None:
                overlay.update(pos / 1e9, self.sub_offset / 1e9)
            paintable = self.engine.paintable
            aspect = paintable.get_intrinsic_aspect_ratio() if paintable else 0
            reserved = self.bottom_revealer.get_height() if self.bottom_revealer.get_reveal_child() else 0
            overlay.place(self.overlay.get_width(), self.overlay.get_height(), aspect, reserved)
        return GLib.SOURCE_CONTINUE

    # ------------------------------------------------------ online ondertitels

    def _subtitle_lang(self):
        return self.win.config.get("subtitle_lang", subtitles.default_language())

    def _search_subtitles(self, lang):
        """Blokkerend (achtergrondthread)."""
        if self._can_manage_subs is None:
            try:
                self._can_manage_subs = self.client.can_manage_subtitles()
            except Exception:
                self._can_manage_subs = False
        return subtitles.search(self.client, self.item, self.media_source, lang, use_server=self._can_manage_subs)

    def _maybe_auto_subtitles(self):
        item_id = self.item["Id"]
        if self._auto_subs_for == item_id:
            return
        self._auto_subs_for = item_id
        if not self.win.config.get("auto_subtitles", True) or self.item.get("Type") not in ("Movie", "Episode"):
            return
        lang = self._subtitle_lang()
        audio = _find_stream(self.streams, self.audio_index) if self.audio_index is not None else None
        if audio and subtitles.stream_language_matches(audio, lang):
            return  # het gekozen audiospoor is al in die taal
        current = _find_stream(self.streams, self.sub_index) if self.sub_index not in (-1, ONLINE_SUB) else None
        # Een geforceerd spoor (alleen anderstalige stukjes) telt niet als "staat al aan".
        if current and not current.get("IsForced") and subtitles.stream_language_matches(current, lang):
            return
        existing = subtitles.find_stream(self.streams, lang)
        if existing:
            # Staat al op de server: gewoon aanzetten.
            self.sub_action.change_state(GLib.Variant("i", existing["Index"]))
            self.win.toast(_("Ondertitels aangezet: {language}").format(language=subtitles.language_name(lang)))
            return
        gen = self._gen

        def done(results):
            if self._torn or gen != self._gen or self.item["Id"] != item_id:
                return
            self.online_results = (lang, results)
            # Geen meldingen over wel/niet gevonden: kiezen kan via de ondertitelknop.
            self._try_online([r for r in results if subtitles.is_confident(r)][:4], lang)

        run_async(self._search_subtitles, lang, on_done=done,
                  on_error=lambda e: gen == self._gen and not self._torn and self._fallback_subtitles(lang))

    def _try_online(self, candidates, lang):
        """Goede online treffers om de beurt proberen (downloads mislukken soms); anders terugvallen."""
        if not candidates:
            self._fallback_subtitles(lang)
            return
        first, rest = candidates[0], candidates[1:]
        self._apply_online(first, lang, auto=True, on_fail=lambda: self._try_online(rest, lang))

    def _fallback_subtitles(self, lang):
        """Niets (bruikbaars) online gevonden: wat de video zelf heeft zo goed mogelijk benutten."""
        if self.sub_index == ONLINE_SUB:
            return
        # 1. Ondertitel als beeld (PGS/DVD) in de gewenste taal; de server brandt die in het beeld.
        image = subtitles.find_image_stream(self.streams, lang)
        if image:
            self.sub_action.change_state(GLib.Variant("i", image["Index"]))
            self.win.toast(_("Ondertitels aangezet: {language}").format(language=subtitles.language_name(lang)))
            return
        # 2. Geforceerde ondertitel aan (alleen anderstalige stukjes)? Dan het volledige spoor.
        current = _find_stream(self.streams, self.sub_index) if self.sub_index not in (-1, None) else None
        if current and current.get("IsForced"):
            full = subtitles.full_alternative(self.streams, current)
            if full:
                self.sub_action.change_state(GLib.Variant("i", full["Index"]))
                return
        # 3. Niets in de gewenste taal en geen (volledige) ondertitel aan: dan Engels, als de video die heeft.
        if lang != "en" and (current is None or current.get("IsForced")):
            english = subtitles.find_stream(self.streams, "en")
            if english:
                self.sub_action.change_state(GLib.Variant("i", english["Index"]))
                self.win.toast(_("Geen ondertitels in het {language} gevonden; Engelse ondertitels aangezet").format(
                    language=subtitles.language_name(lang)))

    def _choice_toast(self, title, button):
        toast = Adw.Toast(title=title, button_label=button, timeout=8)
        toast.connect("button-clicked", lambda *_: self.open_subtitle_search())
        self.win.toasts.add_toast(toast)

    def _external_subtitles(self, item_id, media_source_id):
        """Blokkerend: (index, pad) van de externe ondertitels die de server nu bij het item kent."""
        item = self.client.get_item(item_id)
        sources = item.get("MediaSources") or []
        src = next((s for s in sources if s.get("Id") == media_source_id), sources[0] if sources else {})
        return {(st.get("Index"), st.get("Path")) for st in src.get("MediaStreams") or []
                if st.get("Type") == "Subtitle" and st.get("IsExternal")}

    def _apply_online(self, result, lang, auto=False, done=None, on_fail=None):
        item_id = self.item["Id"]
        media_source_id = self.media_source_id
        client = self.client
        sub_gen = self._sub_gen

        def work():
            if result["provider_kind"] == "server":
                before = self._external_subtitles(item_id, media_source_id)
                client.download_remote_subtitle(item_id, result["server_id"])
                # De server voegt het bestand pas na een (asynchrone) vernieuwing aan het item
                # toe. Eerder herstarten levert een lijst zonder de nieuwe ondertitel op.
                deadline = time.monotonic() + SUB_WAIT_SECONDS
                while time.monotonic() < deadline:
                    if self._external_subtitles(item_id, media_source_id) != before:
                        break
                    time.sleep(1)
                return {path for _index, path in before}
            return subtitles.download(result, item_id)

        def clear_status():
            if self._sub_gen == sub_gen and not self._torn:
                self._set_sub_status(None)

        def finished(path):
            clear_status()
            if self._torn or self.item["Id"] != item_id:
                return
            self.sub_offset = 0
            self.engine.set_text_offset(0)
            if result["provider_kind"] == "server":
                # Nieuw spoor op de server: opnieuw ophalen en dat spoor kiezen.
                self._select_sub_lang = lang
                self._select_sub_known = path   # paden van vóór de download
                self.sub_index = None
                self._restart()
            else:
                self.online_sub = {"result": result, "path": path, "lang": lang}
                self._build_track_menus()
                if self.sub_index == ONLINE_SUB:
                    self._reset_sub_overlay()
                    self._load_overlay(path=path)
                else:
                    self.sub_action.change_state(GLib.Variant("i", ONLINE_SUB))
            name = subtitles.language_name(lang)
            if auto:
                match = subtitles.MATCH_LABELS.get(result.get("match"), "").lower()
                text = _("Ondertitels toegevoegd: {language}").format(language=name)
                if match:
                    text += f" ({match})"
                self._choice_toast(text,
                                   _("Andere kiezen"))
            if done:
                done()

        def failed(e):
            clear_status()
            if done:
                done(e)
            elif auto:
                # Automatisch: niet stil blijven hangen, maar de volgende treffer of de video zelf proberen.
                if not self._torn and self.item["Id"] == item_id:
                    (on_fail or (lambda: self._fallback_subtitles(lang)))()
            elif not self._torn:
                self.win.toast(_("Ondertitels downloaden mislukt: {error}").format(error=describe_error(e)))

        self._set_sub_status(_("Ondertitels downloaden…"))
        run_async(work, on_done=finished, on_error=failed, pool=_sub_pool)

    def open_subtitle_search(self):
        from .subtitledialog import SubtitleDialog

        lang = self._subtitle_lang()
        cached = self.online_results[1] if self.online_results and self.online_results[0] == lang else None
        current = self.online_sub["result"]["id"] if self.online_sub and self.sub_index == ONLINE_SUB else None

        def search(chosen_lang):
            results = self._search_subtitles(chosen_lang)
            self.online_results = (chosen_lang, results)
            return results

        dialog = SubtitleDialog(subtitles.file_name(self.media_source or {}), lang, search,
                                lambda result, done: self._apply_online(result, dialog.lang, done=done),
                                current_id=current, results=cached)
        dialog.present(self.win)

    def _shift_audio(self, delta):
        self.audio_delay = 0 if delta is None else self.audio_delay + delta
        self.engine.set_audio_delay(self.audio_delay)
        self.win.config["audio_delay_ms"] = round(self.audio_delay / 1e6)
        self.win.config.save()
        ms = round(self.audio_delay / 1e6)
        title = (_("Geluid loopt gelijk met beeld") if not ms else
                 (_("Geluid {ms} ms later") if ms > 0 else _("Geluid {ms} ms eerder")).format(ms=abs(ms)))
        self._timing_toast(title)
        self._build_track_menus()

    def _timing_toast(self, title):
        # Eén melding die meeloopt, in plaats van een rij meldingen bij herhaald drukken.
        toast = getattr(self, "_offset_toast", None)
        if toast:
            toast.set_title(title)
        else:
            toast = Adw.Toast(title=title, timeout=2)
            toast.connect("dismissed", lambda *_: setattr(self, "_offset_toast", None))
            self._offset_toast = toast
        self.win.toasts.add_toast(toast)
        self._show_controls()

    def _shift_subtitles(self, delta):
        self.sub_offset = 0 if delta is None else self.sub_offset + delta
        self.engine.set_text_offset(self.sub_offset)
        seconds = self.sub_offset / 1e9
        title = (_("Ondertiteltiming hersteld") if not self.sub_offset else
                 (_("Ondertitels {seconds} s later") if seconds > 0 else _("Ondertitels {seconds} s eerder"))
                 .format(seconds=f"{abs(seconds):.1f}".replace(".", decimal_sep())))
        self._timing_toast(title)
        self._build_track_menus()

    # ------------------------------------------------------------- bediening

    def _on_menu_active(self, button, _pspec):
        self._menu_open = button.get_active()
        if not self._menu_open:
            self._schedule_hide()

    def _on_info_active(self, button, _pspec):
        if button.get_active():
            self._fill_info()

    def _fill_info(self):
        method = (self.session or {}).get("PlayMethod")
        sections = video_sections(self.item, self.media_source, method, self.audio_index, self.sub_index)
        self.info_popover.set_child(info_view(sections))

    def _on_volume_changed(self, _button, value):
        self.engine.set_volume(value)
        self.engine.set_mute(False)

    def toggle_fullscreen(self):
        if self.win.is_fullscreen():
            self.win.unfullscreen()
        else:
            self.win.fullscreen()

    def _on_fullscreen_changed(self, *_):
        fs = self.win.is_fullscreen()
        self.fs_button.set_icon_name("view-restore-symbolic" if fs else "view-fullscreen-symbolic")

    def _on_click(self, gesture, n_press, _x, _y):
        if gesture.get_current_button() != Gdk.BUTTON_PRIMARY:
            return
        if n_press == 1:
            self._toggle_playback()
        elif n_press == 2:
            self.engine.toggle()  # eerste klik ongedaan maken
            will_fs = not self.win.is_fullscreen()
            self.toggle_fullscreen()
            self._flash_osd("view-fullscreen-symbolic" if will_fs else "view-restore-symbolic")

    def _on_key(self, _ctrl, keyval, _keycode, state):
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        k = Gdk.keyval_to_lower(keyval)
        if k in (Gdk.KEY_space, Gdk.KEY_k, Gdk.KEY_AudioPlay, Gdk.KEY_AudioPause):
            self._toggle_playback()
        elif k in (Gdk.KEY_Left, Gdk.KEY_j):
            self._seek_relative(-10)
        elif k in (Gdk.KEY_Right, Gdk.KEY_l):
            self._seek_relative(10)
        elif k == Gdk.KEY_Up:
            self.volume_button.set_value(min(1.0, self.volume_button.get_value() + 0.05))
            self._show_controls()
        elif k == Gdk.KEY_Down:
            self.volume_button.set_value(max(0.0, self.volume_button.get_value() - 0.05))
            self._show_controls()
        elif k == Gdk.KEY_m:
            muted = not self.engine.get_mute()
            self.engine.set_mute(muted)
            self._flash_osd("audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic")
            self.win.toast(_("Geluid uit") if muted else _("Geluid aan"))
        elif k == Gdk.KEY_i:
            self._show_controls()
            self.info_button.set_active(not self.info_button.get_active())
        elif k == Gdk.KEY_g:
            self._shift_subtitles(-OFFSET_STEP)
        elif k == Gdk.KEY_h:
            self._shift_subtitles(OFFSET_STEP)
        elif k == Gdk.KEY_bracketleft:
            self._shift_audio(-AUDIO_STEP)
        elif k == Gdk.KEY_bracketright:
            self._shift_audio(AUDIO_STEP)
        elif k in (Gdk.KEY_f, Gdk.KEY_F11):
            self.toggle_fullscreen()
        elif k == Gdk.KEY_Escape:
            if self.win.is_fullscreen():
                self.win.unfullscreen()
            else:
                self.win.nav.pop()
        else:
            return False
        return True

    def _on_motion(self, _ctrl, x, y):
        if self._last_xy and abs(self._last_xy[0] - x) < 2 and abs(self._last_xy[1] - y) < 2:
            return
        self._last_xy = (x, y)
        # Is de bediening verborgen, dan pas terug bij een duidelijke beweging. GTK stuurt ook
        # bewegingen zonder dat de muis beweegt (als de balken verdwijnen of de cursor wisselt),
        # en een touchpad of muis kan een paar pixels verschuiven.
        if self._controls_hidden:
            if self._hidden_at_xy is None:   # positie nog onbekend: dit is het startpunt
                self._hidden_at_xy = (x, y)
                return
            hx, hy = self._hidden_at_xy
            if abs(hx - x) < MOTION_THRESHOLD_PX and abs(hy - y) < MOTION_THRESHOLD_PX:
                return
        self._show_controls()

    def _show_controls(self, autohide=True):
        self._controls_hidden = False
        self._hidden_at_xy = None
        self.top_revealer.set_reveal_child(True)
        self.bottom_revealer.set_reveal_child(True)
        self.overlay.set_cursor(None)
        if autohide:
            self._schedule_hide()
        elif self._hide_timeout:
            GLib.source_remove(self._hide_timeout)
            self._hide_timeout = 0

    def _schedule_hide(self):
        if self._hide_timeout:
            GLib.source_remove(self._hide_timeout)
        self._hide_timeout = GLib.timeout_add(HIDE_DELAY_MS, self._hide_controls)

    def _hide_controls(self):
        self._hide_timeout = 0
        if (self._torn or not self.engine.target_playing or self._over_controls
                or self._menu_open or self.error_page.get_visible()):
            return GLib.SOURCE_REMOVE
        self.top_revealer.set_reveal_child(False)
        self.bottom_revealer.set_reveal_child(False)
        self.overlay.set_cursor_from_name("none")
        self._controls_hidden = True
        self._hidden_at_xy = self._last_xy
        return GLib.SOURCE_REMOVE


def start_ticks_for(item, from_start=False):
    if from_start:
        return 0
    ud = item.get("UserData") or {}
    pos = ud.get("PlaybackPositionTicks") or 0
    runtime = item.get("RunTimeTicks") or 0
    # Bijna afgelopen? Dan opnieuw beginnen.
    if runtime and ticks_to_seconds(runtime - pos) < 30:
        return 0
    return pos
