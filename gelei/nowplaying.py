"""'Speelt nu'-paneel aan de rechterkant: grote hoes, bediening, wachtrij en achtergrondinfo."""

from gi.repository import Adw, GLib, Gtk, Pango

from . import webinfo
from .huecontrols import HueButton
from .i18n import _
from .lyricsview import LyricsView
from .mediainfo import audio_quality_tag, info_view, music_sections, streams_of
from .music import quality_text
from .utils import describe_error, format_time, run_async, ticks_to_seconds
from .widgets import Banner, BlurBin, CoverArt, Thumbnail, pulse_pop, scroll_passthrough, set_item_image
from .wikicard import WikiCard, web_info_enabled

QUEUE_PREVIEW = 5


def track_artists(track):
    return ", ".join(track.get("Artists") or []) or track.get("AlbumArtist") or ""


def track_tile(client, track, subtitle=None):
    """Hoesje, titel, artiest (of subtitle) en duur van een nummer op één regel."""
    box = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6, margin_start=8, margin_end=10)
    thumb = Thumbnail(40, 40, radius=5)
    set_item_image(client, track, 40, 40, thumb.set_url)
    box.append(thumb)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
    title = Gtk.Label(label=track.get("Name") or "", xalign=0, ellipsize=Pango.EllipsizeMode.END,
                      max_width_chars=1)
    artist = Gtk.Label(label=subtitle if subtitle is not None else track_artists(track), xalign=0,
                       ellipsize=Pango.EllipsizeMode.END,
                       max_width_chars=1)
    artist.add_css_class("dim-label")
    artist.add_css_class("caption")
    text.append(title)
    text.append(artist)
    box.append(text)
    duration = Gtk.Label(label=format_time(ticks_to_seconds(track.get("RunTimeTicks"))))
    duration.add_css_class("dim-label")
    duration.add_css_class("numeric")
    duration.add_css_class("caption")
    box.append(duration)
    return box


class QueueRow(Gtk.ListBoxRow):
    def __init__(self, client, index, track, subtitle=None):
        super().__init__(child=track_tile(client, track, subtitle))
        self.index = index


class NowPlayingPanel(Gtk.Box):
    def __init__(self, win, player):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.player = player
        self._seek_lock = 0
        self._track_id = None
        self._show_all_queue = False
        self._items = {}  # Jellyfin-items (album/artiest) per id

        self.backdrop = BlurBin(sidebar=True)
        self.backdrop.set_vexpand(True)
        self.append(self.backdrop)

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("blur-page")
        header = Adw.HeaderBar()
        self.pages = Adw.ViewStack(vexpand=True, enable_transitions=True, transition_duration=240)
        switcher = Adw.InlineViewSwitcher(stack=self.pages, display_mode=Adw.InlineViewSwitcherDisplayMode.LABELS)
        switcher.add_css_class("round")
        switcher.add_css_class("flat")
        header.set_title_widget(switcher)
        hide = Gtk.Button(icon_name="sidebar-show-right-symbolic", tooltip_text=_("Paneel verbergen"),
                          action_name="win.now-playing")
        header.pack_start(hide)
        self.info_popover = Gtk.Popover()
        info = Gtk.MenuButton(icon_name="help-about-symbolic", popover=self.info_popover,
                              tooltip_text=_("Metadata en kwaliteit"))
        info.connect("notify::active", lambda b, _p: b.get_active() and self._fill_info())
        self.info_button = info
        header.pack_end(info)
        toolbar.add_top_bar(header)

        self.scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=20,
                          margin_end=20, margin_top=6, margin_bottom=24)
        self.scrolled.set_child(content)
        self.pages.add_titled_with_icon(self.scrolled, "playing", _("Speelt nu"), "media-playback-start-symbolic")
        self.lyrics = LyricsView(win, player)
        self.pages.add_titled_with_icon(self._lyrics_page(), "lyrics", _("Songtekst"), "media-view-subtitles-symbolic")
        self.pages.connect("notify::visible-child-name", lambda *_: self._on_page_changed())
        toolbar.set_content(self.pages)
        self.backdrop.set_child(toolbar)

        # Hoes
        self.cover = CoverArt(max_size=340)
        cover_button = Gtk.Button(child=self.cover, tooltip_text=_("Naar album"), halign=Gtk.Align.CENTER)
        cover_button.add_css_class("flat")
        cover_button.add_css_class("cover-button")
        cover_button.connect("clicked", lambda *_: self._open_album())
        content.append(cover_button)

        # Titel, artiest, favoriet
        title_row = Gtk.Box(spacing=8, margin_top=4)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, spacing=2)
        self.title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=2,
                               ellipsize=Pango.EllipsizeMode.END)
        self.title.add_css_class("title-2")
        text.append(self.title)
        self.artist_button = Gtk.Button(halign=Gtk.Align.START, tooltip_text=_("Naar artiest"))
        self.artist_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.artist_button.set_child(self.artist_label)
        self.artist_button.add_css_class("flat")
        self.artist_button.add_css_class("inline-link")
        self.artist_button.connect("clicked", lambda *_: self._open_artist())
        text.append(self.artist_button)
        self.album_button = Gtk.Button(halign=Gtk.Align.START, tooltip_text=_("Naar album"))
        self.album_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.album_label.add_css_class("dim-label")
        self.album_button.set_child(self.album_label)
        self.album_button.add_css_class("flat")
        self.album_button.add_css_class("inline-link")
        self.album_button.connect("clicked", lambda *_: self._open_album())
        text.append(self.album_button)
        title_row.append(text)
        self.fav = Gtk.ToggleButton(icon_name="non-starred-symbolic", valign=Gtk.Align.START,
                                    tooltip_text=_("Favoriet"))
        self.fav.add_css_class("flat")
        self.fav.add_css_class("circular")
        self.fav.add_css_class("fav-toggle")
        self._fav_handler = self.fav.connect("toggled", self._on_fav)
        title_row.append(self.fav)
        content.append(title_row)

        # Kwaliteit
        quality = Gtk.Box(spacing=6)
        self.tag = Gtk.Label(visible=False, valign=Gtk.Align.CENTER)
        self.tag.add_css_class("quality-tag")
        self.quality = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
        self.quality.add_css_class("caption")
        self.quality.add_css_class("quality-label")
        quality.append(self.tag)
        quality.append(self.quality)
        content.append(quality)

        # Tijdlijn
        timeline = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scale = Gtk.Scale(draw_value=False, hexpand=True)
        self.scale.set_range(0, 1)
        self.scale.add_css_class("np-scale")
        self.scale.connect("change-value", self._on_scale)
        scroll_passthrough(self.scale)   # scrollen door het paneel mag niet door het nummer spoelen
        timeline.append(self.scale)
        times = Gtk.Box()
        self.pos_label = Gtk.Label(label="0:00", xalign=0, hexpand=True, margin_start=10)
        self.dur_label = Gtk.Label(label="0:00", xalign=1, margin_end=10)
        for label in (self.pos_label, self.dur_label):
            label.add_css_class("numeric")
            label.add_css_class("caption")
            label.add_css_class("dim-label")
            times.append(label)
        timeline.append(times)
        content.append(timeline)

        # Bediening
        controls = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.shuffle = Gtk.ToggleButton(icon_name="media-playlist-shuffle-symbolic", tooltip_text=_("Shuffle"),
                                        valign=Gtk.Align.CENTER)
        self._shuffle_handler = self.shuffle.connect("toggled", lambda b: player.set_shuffle(b.get_active()))
        prev = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text=_("Vorige"),
                          valign=Gtk.Align.CENTER)
        prev.connect("clicked", lambda *_: player.previous())
        self.play = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text=_("Afspelen/pauzeren"))
        self.play.add_css_class("circular")
        self.play.add_css_class("suggested-action")
        self.play.add_css_class("np-play")
        self.play.connect("clicked", lambda *_: player.toggle())
        self.next_button = Gtk.Button(icon_name="media-skip-forward-symbolic", tooltip_text=_("Volgende"),
                                      valign=Gtk.Align.CENTER)
        self.next_button.connect("clicked", lambda *_: player.next())
        self.repeat = Gtk.Button(icon_name="media-playlist-repeat-symbolic", tooltip_text=_("Herhalen: uit"),
                                 valign=Gtk.Align.CENTER)
        self.repeat.connect("clicked", lambda *_: player.cycle_repeat())
        for b in (self.shuffle, prev, self.play, self.next_button, self.repeat):
            if b is not self.play:
                b.add_css_class("flat")
                b.add_css_class("circular")
            controls.append(b)
        content.append(controls)

        volume = Gtk.Box(spacing=6, margin_start=8, margin_end=8)
        self.volume_icon = Gtk.Image(icon_name="audio-volume-high-symbolic")
        self.volume_icon.add_css_class("dim-label")
        volume.append(self.volume_icon)
        self.volume = Gtk.Scale(hexpand=True, draw_value=False,
                                adjustment=Gtk.Adjustment(lower=0, upper=1, step_increment=0.05,
                                                          page_increment=0.1, value=player.get_volume()))
        self._volume_handler = self.volume.connect("value-changed", self._on_volume)
        scroll_passthrough(self.volume)
        volume.append(self.volume)
        # Philips Hue aan/uit en bijstellen (alleen zichtbaar met een gekoppelde bridge).
        self.hue_button = HueButton(win.config, "music")
        self.hue_button.add_css_class("circular")
        volume.append(self.hue_button)
        content.append(volume)

        # Wachtrij
        self.queue_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10)
        queue_head = Gtk.Box()
        queue_title = Gtk.Label(label=_("Volgende in de wachtrij"), xalign=0, hexpand=True)
        queue_title.add_css_class("heading")
        queue_head.append(queue_title)
        self.queue_toggle = Gtk.Button(label=_("Alles tonen"))
        self.queue_toggle.add_css_class("flat")
        self.queue_toggle.add_css_class("caption")
        self.queue_toggle.connect("clicked", self._toggle_queue)
        queue_head.append(self.queue_toggle)
        self.queue_box.append(queue_head)
        self.queue_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.queue_list.add_css_class("boxed-list")
        self.queue_list.add_css_class("np-list")
        self.queue_list.connect("row-activated", lambda _l, row: player.play_at(row.index))
        self.queue_box.append(self.queue_list)
        content.append(self.queue_box)

        # Achtergrondinformatie
        self.track_card = WikiCard(_("Over dit nummer"))
        self.album_card = WikiCard(_("Over het album"))
        self.artist_card = WikiCard(_("Over de artiest"))
        self.artist_banner = Banner(150)
        self.artist_banner_revealer = Gtk.Revealer(
            child=self.artist_banner,
            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
            transition_duration=300,
            reveal_child=False,
        )
        self.artist_card.header.append(self.artist_banner_revealer)
        artist_open = Gtk.Button(label=_("Naar artiest"), halign=Gtk.Align.START)
        artist_open.add_css_class("flat")
        artist_open.connect("clicked", lambda *_: self._open_artist())
        self.artist_card.footer.insert_child_after(artist_open, self.artist_card.more)
        for card in (self.track_card, self.album_card, self.artist_card):
            card.set_margin_top(4)
            content.append(card)
        self.web_note = Gtk.Label(label=_("Achtergrondinformatie van Wikipedia staat uit (hoofdmenu)."),
                                  wrap=True, xalign=0, visible=False)
        self.web_note.add_css_class("dim-label")
        self.web_note.add_css_class("caption")
        content.append(self.web_note)

        player.connect("track-changed", lambda *_: self._update_track())
        player.connect("info-changed", lambda *_: self._update_quality())
        player.connect("playing-changed", self._on_playing_changed)
        player.connect("queue-changed", lambda *_: self._update_queue())
        player.connect("modes-changed", lambda *_: self._update_modes())
        player.connect("volume-changed", self._on_volume_changed)
        self._update_modes()
        self.cover.set_playing(player.playing)
        GLib.timeout_add(500, self._tick)

    def _lyrics_page(self):
        """Songtekst met onderaan een compacte balk: hoes, titel en bediening."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(self.lyrics)
        bar = Gtk.Box(spacing=10, margin_start=14, margin_end=14, margin_top=6, margin_bottom=14)
        bar.add_css_class("lyrics-mini")
        self.mini_cover = Thumbnail(44, 44, radius=6)
        bar.append(self.mini_cover)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        self.mini_title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.mini_title.add_css_class("heading")
        self.mini_artist = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.mini_artist.add_css_class("caption")
        self.mini_artist.add_css_class("dim-label")
        text.append(self.mini_title)
        text.append(self.mini_artist)
        bar.append(text)
        prev = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text=_("Vorige"), valign=Gtk.Align.CENTER)
        prev.connect("clicked", lambda *_: self.player.previous())
        self.mini_play = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text=_("Afspelen/pauzeren"),
                                    valign=Gtk.Align.CENTER)
        self.mini_play.add_css_class("suggested-action")
        self.mini_play.connect("clicked", lambda *_: self.player.toggle())
        nxt = Gtk.Button(icon_name="media-skip-forward-symbolic", tooltip_text=_("Volgende"), valign=Gtk.Align.CENTER)
        nxt.connect("clicked", lambda *_: self.player.next())
        for b in (prev, self.mini_play, nxt):
            b.add_css_class("circular")
            if b is not self.mini_play:
                b.add_css_class("flat")
            bar.append(b)
        page.append(bar)
        return page

    def show_page(self, name):
        self.pages.set_visible_child_name(name)

    def _on_page_changed(self):
        name = self.pages.get_visible_child_name()
        self.lyrics.set_wanted(name == "lyrics")

    # --------------------------------------------------------------- updates

    def _update_track(self):
        track = self.player.current
        if not track:
            self._track_id = None
            return
        client = self.win.client
        changed = track.get("Id") != self._track_id
        self._track_id = track.get("Id")
        self.title.set_label(track.get("Name") or "")
        self.artist_label.set_label(track_artists(track))
        self.artist_button.set_sensitive(bool(track.get("ArtistItems") or track.get("AlbumArtists")))
        album = track.get("Album") or ""
        year = track.get("ProductionYear")
        self.album_label.set_label(f"{album} · {year}" if album and year else album)
        self.album_button.set_visible(bool(album))
        set_item_image(client, track, 340, 340, self.cover.set_url, self.backdrop.set_url, self.mini_cover.set_url,
                       still_current=lambda: self.player.current is track)
        self.mini_title.set_label(track.get("Name") or "")
        self.mini_artist.set_label(track_artists(track))
        self.fav.handler_block(self._fav_handler)
        fav = bool((track.get("UserData") or {}).get("IsFavorite"))
        self.fav.set_active(fav)
        self.fav.set_icon_name("starred-symbolic" if fav else "non-starred-symbolic")
        self.fav.handler_unblock(self._fav_handler)
        self.quality.set_label("")
        self.tag.set_visible(False)
        self.scale.set_value(0)
        self.pos_label.set_label("0:00")
        self.dur_label.set_label(format_time(self.player.duration() / 1e9))
        self.info_button.set_active(False)
        self._update_queue()
        if changed:
            self.scrolled.get_vadjustment().set_value(0)
            self._load_web_info(track)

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

    def _update_modes(self):
        p = self.player
        self.shuffle.handler_block(self._shuffle_handler)
        self.shuffle.set_active(p.shuffle)
        self.shuffle.handler_unblock(self._shuffle_handler)
        icons = {"none": "media-playlist-repeat-symbolic", "all": "media-playlist-repeat-symbolic",
                 "one": "media-playlist-repeat-song-symbolic"}
        labels = {"none": _("Herhalen: uit"), "all": _("Herhalen: alles"), "one": _("Herhalen: dit nummer")}
        self.repeat.set_icon_name(icons[p.repeat])
        self.repeat.set_tooltip_text(labels[p.repeat])
        if p.repeat == "none":
            self.repeat.remove_css_class("mode-on")
        else:
            self.repeat.add_css_class("mode-on")
        self.next_button.set_sensitive(p.has_next)
        self._update_queue()

    def _update_queue(self):
        upcoming = self.player.upcoming
        if self.player.repeat == "all" and self.player.queue:
            upcoming += list(enumerate(self.player.queue))[:self.player.index]
        self.queue_list.remove_all()
        shown = upcoming if self._show_all_queue else upcoming[:QUEUE_PREVIEW]
        for index, track in shown[:300]:
            self.queue_list.append(QueueRow(self.win.client, index, track))
        self.queue_box.set_visible(bool(upcoming))
        self.queue_toggle.set_visible(len(upcoming) > QUEUE_PREVIEW)
        self.queue_toggle.set_label(_("Minder tonen") if self._show_all_queue else _("Alles tonen ({n})").format(
                n=len(upcoming)))
        self.next_button.set_sensitive(self.player.has_next)

    def _toggle_queue(self, *_):
        self._show_all_queue = not self._show_all_queue
        self._update_queue()

    def _on_playing_changed(self, _player, playing):
        icon = "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic"
        self.play.set_icon_name(icon)
        self.mini_play.set_icon_name(icon)
        self.cover.set_playing(playing)

    def _fill_info(self):
        sections = music_sections(self.player.current, self.player.source, self.player.method)
        self.info_popover.set_child(info_view(sections))

    def _on_fav(self, button):
        track = self.player.current
        if not track:
            return
        active = button.get_active()
        pulse_pop(button)
        button.set_icon_name("starred-symbolic" if active else "non-starred-symbolic")
        track.setdefault("UserData", {})["IsFavorite"] = active
        run_async(self.win.client.set_favorite, track["Id"], active,
                  on_error=lambda e: self.win.toast(describe_error(e)))

    def _on_volume(self, scale):
        self.player.set_volume(scale.get_value())

    def _on_volume_changed(self, _player, value):
        self.volume.handler_block(self._volume_handler)
        self.volume.set_value(value)
        self.volume.handler_unblock(self._volume_handler)
        icon = ("audio-volume-muted-symbolic" if value <= 0 else "audio-volume-low-symbolic" if value < 0.34
                else "audio-volume-medium-symbolic" if value < 0.67 else "audio-volume-high-symbolic")
        self.volume_icon.set_from_icon_name(icon)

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

    # ------------------------------------------------------ achtergrondinfo

    def refresh_web_info(self):
        track = self.player.current
        if track:
            self._load_web_info(track)

    def _load_web_info(self, track):
        enabled = web_info_enabled(self.win)
        self.web_note.set_visible(not enabled)
        artist_name, artist_id = webinfo.for_track(track)
        self.artist_banner_revealer.set_reveal_child(False)
        if not enabled:
            for card in (self.track_card, self.album_card, self.artist_card):
                card.clear()
            return
        client = self.win.client
        self.track_card.title.set_label(_("Over “{name}”").format(name=track.get('Name')))
        self.track_card.load(webinfo.track_info, track.get("Name"), artist_name)

        album_id = track.get("AlbumId")
        if album_id:
            self.album_card.title.set_label(_("Over {album}").format(album=track["Album"]) if track.get("Album")
                                            else _("Over het album"))
            self.album_card.load(self._album_info, client, album_id, track.get("Album"),
                                 track.get("AlbumArtist") or artist_name)
        else:
            self.album_card.clear()

        if artist_id:
            self.artist_card.title.set_label(_("Over {artist}").format(artist=artist_name))
            self.artist_card.load(self._artist_info, client, artist_id, artist_name)
            run_async(self._jellyfin_item, client, artist_id, on_done=self._show_artist_banner,
                      on_error=lambda e: None)
        elif artist_name:
            self.artist_card.title.set_label(_("Over {artist}").format(artist=artist_name))
            self.artist_card.load(webinfo.artist_info, artist_name)
        else:
            self.artist_card.clear()

    def _jellyfin_item(self, client, item_id):
        if item_id not in self._items:
            self._items[item_id] = client.get_item(item_id)
        return self._items[item_id]

    def _album_info(self, client, album_id, name, artist):
        album = self._jellyfin_item(client, album_id)
        ids = album.get("ProviderIds") or {}
        return webinfo.album_info(album.get("Name") or name, album.get("AlbumArtist") or artist,
                                  ids.get("MusicBrainzReleaseGroup"), ids.get("MusicBrainzAlbum"))

    def _artist_info(self, client, artist_id, name):
        artist = self._jellyfin_item(client, artist_id)
        return webinfo.artist_info(artist.get("Name") or name, (artist.get("ProviderIds") or {}).get("MusicBrainzArtist"))

    def _show_artist_banner(self, artist):
        track = self.player.current
        if not track or webinfo.for_track(track)[1] != artist.get("Id"):
            return
        client = self.win.client
        url = None
        if artist.get("BackdropImageTags"):
            url = client.image_url(artist["Id"], "Backdrop", artist["BackdropImageTags"][0], 760, 300, index=0)
        elif (artist.get("ImageTags") or {}).get("Primary"):
            url = client.image_url(artist["Id"], "Primary", artist["ImageTags"]["Primary"], 760, 760)
        if url:
            self.artist_banner.set_url(url)
            self.artist_banner_revealer.set_reveal_child(True)

    # ------------------------------------------------------------ navigatie

    def _open_album(self):
        track = self.player.current
        if track and track.get("AlbumId"):
            self.win.open_item({"Id": track["AlbumId"], "Type": "MusicAlbum", "Name": track.get("Album")})
            self.win.close_now_playing_overlay()

    def _open_artist(self):
        track = self.player.current
        if not track:
            return
        name, artist_id = webinfo.for_track(track)
        if artist_id:
            self.win.open_item({"Id": artist_id, "Type": "MusicArtist", "Name": name})
            self.win.close_now_playing_overlay()
