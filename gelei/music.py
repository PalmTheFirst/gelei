import random

from gi.repository import Adw, GLib, GObject, Gtk, Pango

from . import hue
from .engine import VideoEngine
from .i18n import _
from .mediainfo import audio_quality_short, audio_quality_tag, info_view, music_sections, streams_of, transcode_info
from .profile import device_profile
from .utils import describe_error, format_time, run_async
from .widgets import Thumbnail, item_image_url, set_item_image


class MusicPlayer(GObject.Object):
    """Wachtrij en afspeelsessie voor muziek."""

    __gtype_name__ = "GeleiMusicPlayer"
    __gsignals__ = {
        "track-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "info-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "modes-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "volume-changed": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        "playing-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._hue = None
        self._hue_timer = 0
        hue.add_listener(self._hue_settings_changed)
        self.engine = None
        self.queue = []
        self.index = -1
        self.source = None
        self.method = None
        self.session = None
        self.ended = False
        self._gen = 0
        self._force_transcode = False
        self._last_pos_ns = 0
        self._duration_ns = 0
        self._started = False
        self._inhibit_cookie = 0
        self._progress_id = 0
        self.shuffle = False
        self.repeat = win.config.get("music_repeat", "none")  # none, all, one
        self._original = None  # volgorde van vóór het shufflen

    @property
    def has_next(self):
        return bool(self.queue) and (self.index + 1 < len(self.queue) or self.repeat == "all")

    @property
    def upcoming(self):
        """(index, nummer) van wat hierna komt."""
        return list(enumerate(self.queue))[self.index + 1:]

    @property
    def current(self):
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    @property
    def playing(self):
        return bool(self.engine and self.engine.target_playing and not self.ended)

    def _ensure_engine(self):
        if self.engine:
            return
        # spectrum: voor Hue (meet alleen als Hue-muziek aanstaat)
        self.engine = VideoEngine(video=False, spectrum=True)
        self.engine.set_volume(self.win.config.get("music_volume", 1.0))
        self.engine.connect("started", self._on_started)
        self.engine.connect("eos", self._on_eos)
        self.engine.connect("error", self._on_error)
        self.engine.connect("playing-changed", self._on_playing_changed)
        self._progress_id = GLib.timeout_add_seconds(10, self._report_progress)

    # ------------------------------------------------------------- bediening

    def play_queue(self, tracks, index=0, shuffle=False):
        """Speel een lijst nummers. Met shuffle (of als shuffle aan staat) komt het gekozen
        nummer eerst en de rest in willekeurige volgorde."""
        tracks = [t for t in tracks if t.get("Type") == "Audio"]
        if not tracks:
            return
        index = max(0, min(index, len(tracks) - 1))
        if shuffle and not self.shuffle:
            self.shuffle = True
            self.emit("modes-changed")
        if self.shuffle:
            self._original = list(tracks)
            first = [] if shuffle else [tracks[index]]
            rest = list(tracks) if shuffle else tracks[:index] + tracks[index + 1:]
            random.shuffle(rest)
            tracks, index = first + rest, 0
        else:
            self._original = None
        self.queue = list(tracks)
        self.emit("queue-changed")
        self._play_index(index)

    def play_at(self, index):
        """Speel een nummer uit de huidige wachtrij."""
        self._play_index(index)

    def set_shuffle(self, enabled):
        if enabled == self.shuffle:
            return
        self.shuffle = enabled
        current = self.current
        if enabled:
            self._original = list(self.queue)
            rest = self.queue[:self.index] + self.queue[self.index + 1:] if current else list(self.queue)
            random.shuffle(rest)
            self.queue = ([current] if current else []) + rest
            self.index = 0 if current else -1
        elif self._original is not None:
            self.queue = self._original
            self.index = next((i for i, t in enumerate(self.queue) if t is current), -1)
            self._original = None
        self.emit("queue-changed")
        self.emit("modes-changed")

    def cycle_repeat(self):
        self.repeat = {"none": "all", "all": "one", "one": "none"}[self.repeat]
        self.win.config["music_repeat"] = self.repeat
        self.emit("modes-changed")

    def toggle(self):
        if not self.current:
            return
        if self.ended:
            self._play_index(self.index)
        elif self.engine:
            self.engine.toggle()

    def pause(self):
        if self.engine and self.engine.target_playing:
            self.engine.pause()

    def next(self):
        if self.index + 1 < len(self.queue):
            self._play_index(self.index + 1)
        elif self.repeat == "all" and self.queue:
            self._play_index(0)

    def previous(self):
        if self.position() > 3 * 1e9 or self.index == 0:
            self.seek(0)
        else:
            self._play_index(self.index - 1)

    def seek(self, ns):
        if self.engine and not self.ended:
            self._last_pos_ns = int(ns)
            self.engine.seek(ns)

    def position(self):
        if self.engine:
            pos = self.engine.position()
            if pos is not None and not self.ended:
                self._last_pos_ns = pos
        return self._last_pos_ns

    def duration(self):
        dur = self.engine.duration() if self.engine else None
        return dur or self._duration_ns

    def set_volume(self, value):
        self._ensure_engine()
        if abs(self.engine.get_volume() - value) < 1e-4:
            return
        self.engine.set_volume(value)
        self.win.config["music_volume"] = round(value, 3)
        self.emit("volume-changed", value)

    def get_volume(self):
        return self.engine.get_volume() if self.engine else self.win.config.get("music_volume", 1.0)

    def stop(self):
        self._hue_stop()
        self._gen += 1  # lopende playback_info-antwoorden negeren
        self._end_session()
        if self.engine:
            self.engine.stop()
        self.queue, self.index, self.source, self.method = [], -1, None, None
        self._original = None
        self._uninhibit()
        self.emit("queue-changed")
        self.emit("track-changed")
        self.emit("playing-changed", False)

    def shutdown(self):
        self._hue_stop()
        self._end_session()
        if self.engine:
            self.engine.shutdown()
            self.engine = None
        if self._progress_id:
            GLib.source_remove(self._progress_id)
            self._progress_id = 0
        self._uninhibit()
        self.win.config.save()

    # ----------------------------------------------------------------- intern

    def _play_index(self, index, force_transcode=False):
        if not 0 <= index < len(self.queue):
            return
        self._ensure_engine()
        self._end_session()
        self.engine.stop()
        self.index = index
        self.source, self.method = None, None
        self.ended = False
        self._started = False
        self._force_transcode = force_transcode
        self._last_pos_ns = 0
        track = self.current
        self._duration_ns = int((track.get("RunTimeTicks") or 0) * 100)
        self._gen += 1
        gen = self._gen
        self.emit("track-changed")
        self._hue_palette()
        run_async(self.win.client.playback_info, track["Id"], device_profile(), None, None, None,
                  not force_transcode,
                  on_done=lambda info: self._on_info(gen, info),
                  on_error=lambda e: gen == self._gen and self.win.toast(describe_error(e)))

    def _on_info(self, gen, info):
        if gen != self._gen or not self.current:
            return
        sources = info.get("MediaSources") or []
        if not sources:
            self.win.toast(_("Dit nummer kan niet worden afgespeeld."))
            return
        src = sources[0]
        client = self.win.client
        track = self.current
        if src.get("SupportsDirectPlay") and not self._force_transcode:
            url, method = client.direct_stream_url(track["Id"], src, "Audio"), "DirectPlay"
        elif src.get("TranscodingUrl"):
            url = client.absolute(src["TranscodingUrl"])
            method = "DirectStream" if src.get("SupportsDirectStream") else "Transcode"
        else:
            self.win.toast(_("De server kan dit nummer niet streamen."))
            return
        self.source, self.method = src, method
        self.session = {
            "ItemId": track["Id"],
            "MediaSourceId": src.get("Id"),
            "PlaySessionId": info.get("PlaySessionId"),
            "PlayMethod": method,
            "CanSeek": True,
        }
        if src.get("RunTimeTicks"):
            self._duration_ns = int(src["RunTimeTicks"] * 100)
        self.engine.load(url, None, 0, None, -1)
        self.emit("info-changed")

    def _payload(self):
        payload = dict(self.session or {})
        payload["PositionTicks"] = int(self._last_pos_ns // 100)
        payload["IsPaused"] = not (self.engine and self.engine.target_playing)
        payload["VolumeLevel"] = int(self.get_volume() * 100)
        return payload

    def _report_progress(self):
        if self.session and self._started and self.engine and self.engine.target_playing:
            self.position()
            run_async(self.win.client.report_progress, self._payload(), on_error=lambda e: None)
        return GLib.SOURCE_CONTINUE

    def _end_session(self):
        if not self.session:
            return
        payload = self._payload()
        session, self.session = self.session, None
        client = self.win.client
        if not client:
            return

        def work():
            client.report_stopped(payload)
            if session["PlayMethod"] != "DirectPlay":
                client.stop_encoding(session["PlaySessionId"])

        run_async(work, on_error=lambda e: None)

    def _on_started(self, _engine):
        if self.session and not self._started:
            self._started = True
            run_async(self.win.client.report_start, self._payload(), on_error=lambda e: None)

    def _on_eos(self, _engine):
        # Alleen als 'helemaal beluisterd' melden als het einde echt in de buurt was;
        # een weggevallen stream geeft soms ook EOS.
        pos = self.position()
        if not self._duration_ns or self._duration_ns - pos < max(10e9, self._duration_ns * 0.1):
            self._last_pos_ns = self._duration_ns
        self._end_session()
        if self.repeat == "one":
            self._play_index(self.index)
        elif self.index + 1 < len(self.queue):
            self._play_index(self.index + 1)
        elif self.repeat == "all" and self.queue:
            self._play_index(0)
        else:
            self.ended = True
            self._uninhibit()
            self.emit("playing-changed", False)

    def _on_error(self, _engine, message):
        if self.method == "DirectPlay" and not self._force_transcode:
            self._play_index(self.index, force_transcode=True)
            return
        self._end_session()
        self.win.toast(_("Afspelen mislukt: {message}").format(message=message))
        self.ended = True
        self.emit("playing-changed", False)

    def _on_playing_changed(self, _engine, playing):
        if playing:
            self._inhibit()
        else:
            self._uninhibit()
        self._hue_update(playing)
        self.emit("playing-changed", playing)
        if self.session and self._started:
            run_async(self.win.client.report_progress, self._payload(), on_error=lambda e: None)

    def _inhibit(self):
        if not self._inhibit_cookie:
            self._inhibit_cookie = self.win.get_application().inhibit(
                self.win, Gtk.ApplicationInhibitFlags.SUSPEND, _("Muziek wordt afgespeeld"))

    def _uninhibit(self):
        if self._inhibit_cookie:
            self.win.get_application().uninhibit(self._inhibit_cookie)
            self._inhibit_cookie = 0

    # ------------------------------------------------------------- Philips Hue

    HUE_PAUSE_STOP_S = 60   # na zo lang pauzeren krijgen de lampen hun gewone stand terug

    def _hue_update(self, playing):
        hue_session = getattr(self, "_hue", None)
        if playing:
            self._hue_cancel_timer()
            if not hue.is_active_music(self.win.config) or not self.engine:
                return
            if hue_session is None or hue_session.stopped:
                hue_session = hue.HueSync(self.win.config, mode="music",
                                          on_error=lambda m: GLib.idle_add(self._hue_error, m))
                hue_session.clock = self.engine.running_time
                self.engine.set_audio_analysis(hue_session.feed_audio)
                self._hue = hue_session
                self._hue_palette()
                hue_session.start()
        elif hue_session is not None and not getattr(self, "_hue_timer", 0):
            self._hue_timer = GLib.timeout_add_seconds(self.HUE_PAUSE_STOP_S, self._hue_pause_timeout)

    def _hue_settings_changed(self):
        """Hue aan/uit gezet (knop in het paneel of Voorkeuren): direct toepassen."""
        if not hue.is_active_music(self.win.config):
            self._hue_stop()
        elif self.engine and self.engine.target_playing and not self.ended:
            self._hue_update(True)

    def _hue_pause_timeout(self):
        self._hue_timer = 0
        self._hue_stop()
        return GLib.SOURCE_REMOVE

    def _hue_cancel_timer(self):
        if getattr(self, "_hue_timer", 0):
            GLib.source_remove(self._hue_timer)
            self._hue_timer = 0

    def _hue_stop(self):
        self._hue_cancel_timer()
        hue_session = getattr(self, "_hue", None)
        if hue_session is not None:
            hue_session.stop()
            self._hue = None
            if self.engine:
                self.engine.set_audio_analysis(None)

    def _hue_error(self, message):
        self.win.toast(_("Hue: {error}").format(error=message))
        return GLib.SOURCE_REMOVE

    def _hue_palette(self):
        """Kleuren van de albumhoes van het huidige nummer naar de Hue-sessie."""
        hue_session = getattr(self, "_hue", None)
        track = self.current
        if hue_session is None or not track or not self.win.client:
            return
        url = item_image_url(self.win.client, track, False, 64, 64)
        if not url:
            hue_session.set_palette([])
            return
        run_async(_palette_from_url, url, on_done=lambda result: hue_session.set_palette(*result),
                  on_error=lambda e: None)


def _palette_from_url(url):
    """Hoes downloaden: (albumkleuren, hoes als klein RGB-beeld). Alleen GTK, geen GdkPixbuf."""
    from gi.repository import Gdk

    from .images import _download

    texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(_download(url)))
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = downloader.download_bytes()
    raw, width, height = data.get_data(), texture.get_width(), texture.get_height()
    return (hue.palette_from_rgba(raw, width, height, stride),
            hue.cover_to_rgb(raw, width, height, stride))


def quality_text(source, method):
    """Korte kwaliteitsregel voor de afspeelbalk, met transcodeerdoel indien van toepassing."""
    stream = (streams_of(source, "Audio") or [None])[0]
    text = audio_quality_short(stream)
    if method and method != "DirectPlay":
        target, _reasons = transcode_info(source)
        if target:
            text += f"  →  {target}"
    return text


class PlayerBar(Gtk.Box):
    """Afspeelbalk onderaan het venster."""

    def __init__(self, win, player):
        super().__init__(spacing=12)
        self.win = win
        self.player = player
        self._seek_lock = 0
        self.add_css_class("music-bar")

        # Links: hoes + titel
        left = Gtk.Box(spacing=10)
        self.cover = Thumbnail(52, 52, radius=6)
        left.append(self.cover)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, spacing=1)
        self.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.title.add_css_class("heading")
        self.artist = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.artist.add_css_class("dim-label")
        self.artist.add_css_class("caption")
        quality_row = Gtk.Box(spacing=6)
        self.tag = Gtk.Label(visible=False, valign=Gtk.Align.CENTER)
        self.tag.add_css_class("quality-tag")
        self.quality = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1, hexpand=True)
        self.quality.add_css_class("caption")
        self.quality.add_css_class("quality-label")
        quality_row.append(self.tag)
        quality_row.append(self.quality)
        for w in (self.title, self.artist, quality_row):
            text.append(w)
        left.append(text)
        # hexpand expliciet uit: anders erft de knop het van het kwaliteitslabel en duwt hij de
        # bediening uit het midden (op telefoonbreedte zet het venster hem weer aan).
        self.left_button = Gtk.Button(child=left, width_request=300, hexpand=False)
        self.left_button.add_css_class("flat")
        self.left_button.set_tooltip_text(_("Naar album"))
        self.left_button.connect("clicked", self._open_album)
        self.append(self.left_button)

        # Midden: knoppen + tijdlijn
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        prev = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text=_("Vorige"))
        prev.connect("clicked", lambda *_: player.previous())
        self.play = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text=_("Afspelen/pauzeren"))
        self.play.add_css_class("circular")
        self.play.add_css_class("suggested-action")
        self.play.connect("clicked", lambda *_: player.toggle())
        self.next_button = Gtk.Button(icon_name="media-skip-forward-symbolic", tooltip_text=_("Volgende"))
        self.next_button.connect("clicked", lambda *_: player.next())
        for b in (prev, self.play, self.next_button):
            if b is not self.play:
                b.add_css_class("flat")
                b.add_css_class("circular")
            buttons.append(b)
        center.append(buttons)

        timeline = Gtk.Box(spacing=6)
        self.pos_label = Gtk.Label(label="0:00", width_chars=5, xalign=1)
        self.pos_label.add_css_class("numeric")
        self.pos_label.add_css_class("caption")
        self.scale = Gtk.Scale(hexpand=True, draw_value=False)
        self.scale.set_range(0, 1)
        self.scale.connect("change-value", self._on_scale)
        self.dur_label = Gtk.Label(label="0:00", width_chars=5, xalign=0)
        self.dur_label.add_css_class("numeric")
        self.dur_label.add_css_class("caption")
        for w in (self.pos_label, self.scale, self.dur_label):
            timeline.append(w)
        center.append(timeline)
        self.append(center)

        # Rechts: info, volume, sluiten
        right = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER, halign=Gtk.Align.END)
        self.info_popover = Gtk.Popover()
        self.info_button = Gtk.MenuButton(icon_name="help-about-symbolic", popover=self.info_popover,
                                          tooltip_text=_("Metadata en kwaliteit"))
        self.info_button.add_css_class("flat")
        self.info_button.connect("notify::active", self._on_info_active)
        right.append(self.info_button)
        self.volume = Gtk.ScaleButton(
            icons=["audio-volume-muted-symbolic", "audio-volume-high-symbolic",
                   "audio-volume-low-symbolic", "audio-volume-medium-symbolic"],
            adjustment=Gtk.Adjustment(lower=0, upper=1, step_increment=0.05, page_increment=0.1,
                                      value=player.get_volume()),
            tooltip_text=_("Volume"))
        self.volume.add_css_class("flat")
        self.volume.connect("value-changed", lambda _b, v: player.set_volume(v))
        player.connect("volume-changed", lambda _p, v: abs(self.volume.get_value() - v) > 1e-4
                       and self.volume.set_value(v))
        right.append(self.volume)
        self.extra_buttons = [self.info_button, self.volume]
        lyrics = Gtk.Button(icon_name="media-view-subtitles-symbolic", tooltip_text=_("Songtekst (Ctrl+L)"),
                            action_name="win.lyrics")
        lyrics.add_css_class("flat")
        right.append(lyrics)
        panel = Gtk.Button(icon_name="sidebar-show-right-symbolic", tooltip_text=_("Speelt nu-paneel tonen"),
                           action_name="win.now-playing")
        panel.add_css_class("flat")
        right.append(panel)
        self.extra_buttons.append(panel)
        self.timeline = timeline
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text=_("Stoppen"))
        close.add_css_class("flat")
        close.add_css_class("circular")
        close.connect("clicked", lambda *_: player.stop())
        right.append(close)
        # Links en rechts even breed, zodat de bediening echt in het midden van het venster staat.
        # (Op telefoonbreedte zet het venster dit uit; zie window.py.)
        right_side = Adw.Bin(child=right)
        self.side_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.side_group.add_widget(self.left_button)
        self.side_group.add_widget(right_side)
        self.append(right_side)

        player.connect("track-changed", lambda *_: self._update_track())
        player.connect("info-changed", lambda *_: self._update_quality())
        player.connect("playing-changed", self._on_playing_changed)
        player.connect("modes-changed", lambda *_: self.next_button.set_sensitive(player.has_next))
        player.connect("queue-changed", lambda *_: self.next_button.set_sensitive(player.has_next))
        GLib.timeout_add(500, self._tick)

    def _update_track(self):
        track = self.player.current
        if not track:
            return
        self.title.set_label(track.get("Name") or "")
        self.artist.set_label(", ".join(track.get("Artists") or []) or track.get("AlbumArtist") or "")
        set_item_image(self.win.client, track, 52, 52, self.cover.set_url,
                       still_current=lambda: self.player.current is track)
        self.quality.set_label("")
        self.tag.set_visible(False)
        self.scale.set_value(0)
        self.pos_label.set_label("0:00")
        self.dur_label.set_label(format_time(self.player.duration() / 1e9))
        self.next_button.set_sensitive(self.player.has_next)
        self.info_button.set_active(False)

    def _update_quality(self):
        src, method = self.player.source, self.player.method
        self.quality.set_label(quality_text(src, method))
        self.quality.set_tooltip_text(self.quality.get_label())
        tag = audio_quality_tag((streams_of(src, "Audio") or [None])[0])
        self.tag.set_label(tag or "")
        self.tag.set_visible(bool(tag))
        if tag == _("Hi-Res"):
            self.tag.add_css_class("hi-res-tag")
        else:
            self.tag.remove_css_class("hi-res-tag")
        if self.info_button.get_active():
            self._fill_info()

    def _on_info_active(self, button, _pspec):
        if button.get_active():
            self._fill_info()

    def _fill_info(self):
        sections = music_sections(self.player.current, self.player.source, self.player.method)
        self.info_popover.set_child(info_view(sections))

    def _on_playing_changed(self, _player, playing):
        self.play.set_icon_name("media-playback-pause-symbolic" if playing else "media-playback-start-symbolic")

    def _on_scale(self, _scale, _scroll, value):
        self._seek_lock = GLib.get_monotonic_time() + 800_000
        self.pos_label.set_label(format_time(value))
        self.player.seek(value * 1e9)
        return False

    def _tick(self):
        if self.player.current and self.get_mapped() and GLib.get_monotonic_time() > self._seek_lock:
            dur = self.player.duration()
            pos = self.player.position()
            self.scale.set_range(0, max(1, dur / 1e9))
            self.scale.set_value(pos / 1e9)
            self.pos_label.set_label(format_time(pos / 1e9))
            self.dur_label.set_label(format_time(dur / 1e9))
        return GLib.SOURCE_CONTINUE

    def _open_album(self, *_):
        track = self.player.current
        if track and track.get("AlbumId"):
            self.win.open_item({"Id": track["AlbumId"], "Type": "MusicAlbum", "Name": track.get("Album")})

