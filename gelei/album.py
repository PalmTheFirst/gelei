from gi.repository import Adw, Gio, Gtk, Pango

from . import metadata, webinfo
from .i18n import _, ngettext
from .mediainfo import audio_quality_short, audio_quality_tag, streams_of
from .utils import describe_error, format_runtime, format_time, run_async, ticks_to_seconds
from .widgets import (BlurBin, EqualizerBars, Shelf, Thumbnail, card_button, clear_box, loading_view,
                      pulse_pop, set_item_image)
from .wikicard import WikiCard, web_info_enabled


def _track_stream(track):
    sources = track.get("MediaSources") or []
    return (streams_of(sources[0], "Audio") or [None])[0] if sources else None


class TrackRow(Gtk.ListBoxRow):
    def __init__(self, track, album_artist, index):
        super().__init__()
        self.add_css_class("track-row")
        self.track = track
        self.index = index
        box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)

        self.number_stack = Gtk.Stack(width_request=28, transition_type=Gtk.StackTransitionType.CROSSFADE,
                                      transition_duration=180)
        number = Gtk.Label(label=str(track.get("IndexNumber") or ""), xalign=1)
        number.add_css_class("dim-label")
        number.add_css_class("numeric")
        self.number_stack.add_named(number, "number")
        self.equalizer = EqualizerBars(16, 14)
        self.number_stack.add_named(self.equalizer, "playing")
        box.append(self.number_stack)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(label=track.get("Name") or "", xalign=0, ellipsize=Pango.EllipsizeMode.END)
        text.append(self.title)
        artists = ", ".join(track.get("Artists") or [])
        if artists and artists != album_artist:
            a = Gtk.Label(label=artists, xalign=0, ellipsize=Pango.EllipsizeMode.END)
            a.add_css_class("dim-label")
            a.add_css_class("caption")
            text.append(a)
        box.append(text)

        stream = _track_stream(track)
        tag = audio_quality_tag(stream)
        if tag == _("Hi-Res"):
            badge = Gtk.Label(label=tag, valign=Gtk.Align.CENTER, tooltip_text=audio_quality_short(stream))
            badge.add_css_class("quality-tag")
            badge.add_css_class("hi-res-tag")
            box.append(badge)

        duration = Gtk.Label(label=format_time(ticks_to_seconds(track.get("RunTimeTicks"))))
        duration.add_css_class("dim-label")
        duration.add_css_class("numeric")
        box.append(duration)
        self.set_child(box)

    def set_playing(self, current, active=True):
        self.number_stack.set_visible_child_name("playing" if current else "number")
        self.equalizer.set_playing(current and active)
        if current:
            self.title.add_css_class("accent")
            self.add_css_class("track-playing")
        else:
            self.title.remove_css_class("accent")
            self.remove_css_class("track-playing")


class AlbumPage(Adw.NavigationPage):
    def __init__(self, win, album):
        super().__init__(title=album.get("Name") or "Album")
        self.win = win
        self.album = album
        self.tracks = []
        self.rows = []

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("blur-page")
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260)
        self.stack.add_named(loading_view(), "loading")
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scrolled = scrolled
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=12,
                               margin_bottom=36, margin_start=24, margin_end=24)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        outer.append(Adw.Clamp(maximum_size=900, child=self.content))
        self.more_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_bottom=30)
        outer.append(self.more_box)
        scrolled.set_child(outer)
        self.stack.add_named(scrolled, "content")
        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic", title=_("Kan niet laden"))
        self.stack.add_named(self.error_page, "error")
        toolbar.set_content(self.stack)
        self.backdrop = BlurBin(child=toolbar, height=480)
        self.set_child(self.backdrop)

        self._handlers = [
            win.music.connect("track-changed", lambda *_: self._mark_playing()),
            win.music.connect("playing-changed", lambda *_: self._mark_playing()),
        ]
        self.connect("hidden", self._on_hidden)
        self.refresh()

    def _on_hidden(self, *_):
        # Alleen loskoppelen als de pagina echt van de stapel is.
        if self not in list(self.win.nav.get_navigation_stack()) and self._handlers:
            for h in self._handlers:
                self.win.music.disconnect(h)
            self._handlers = []

    def refresh(self):
        client = self.win.client
        album_id = self.album["Id"]

        def fetch():
            try:
                admin = client.is_admin()
            except Exception:
                admin = False
            return client.get_item(album_id), client.get_album_tracks(album_id), admin

        def failed(e):
            if not self.win.handle_auth_error(e):
                self.error_page.set_description(describe_error(e))
                self.stack.set_visible_child_name("error")

        run_async(fetch, on_done=self._build, on_error=failed)

    def _build(self, data):
        album, tracks, self.admin = data
        self.album, self.tracks = album, tracks
        clear_box(self.content)
        client = self.win.client
        album_artist = album.get("AlbumArtist") or ", ".join(album.get("Artists") or [])

        header = Gtk.Box(spacing=28, margin_top=8)
        cover = Thumbnail(240, 240, radius=12)
        set_item_image(client, album, 240, 240, self.backdrop.set_url, cover.set_url)
        cover.add_css_class("album-cover")
        header.append(cover)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        kind = Gtk.Label(label=_("ALBUM"), xalign=0)
        kind.add_css_class("caption-heading")
        kind.add_css_class("dim-label")
        info.append(kind)
        title = Gtk.Label(label=album.get("Name") or "", xalign=0, wrap=True)
        title.add_css_class("music-hero-title")
        info.append(title)

        artists = album.get("AlbumArtists") or []
        if artists:
            artist = Gtk.Button(label=album_artist, halign=Gtk.Align.START)
            artist.add_css_class("flat")
            artist.add_css_class("series-link")
            first = artists[0]
            artist.connect("clicked", lambda *_: self.win.open_item(
                {"Id": first["Id"], "Type": "MusicArtist", "Name": first.get("Name")}))
            info.append(artist)
        elif album_artist:
            info.append(Gtk.Label(label=album_artist, xalign=0))

        total = sum(t.get("RunTimeTicks") or 0 for t in tracks)
        meta = [str(album.get("ProductionYear") or "") or None,
                ngettext("{n} nummer", "{n} nummers", len(tracks)).format(n=len(tracks)),
                format_runtime(total),
                ", ".join(album.get("Genres") or []) or None]
        meta_label = Gtk.Label(label="  ·  ".join(m for m in meta if m), xalign=0, wrap=True)
        meta_label.add_css_class("dim-label")
        info.append(meta_label)

        qualities = []
        for t in tracks:
            q = audio_quality_short(_track_stream(t))
            if q and q not in qualities:
                qualities.append(q)
        if qualities:
            q_box = Gtk.Box(spacing=8)
            tag = audio_quality_tag(_track_stream(tracks[0]))
            if tag:
                t_label = Gtk.Label(label=tag)
                t_label.add_css_class("quality-tag")
                if tag == _("Hi-Res"):
                    t_label.add_css_class("hi-res-tag")
                q_box.append(t_label)
            q_label = Gtk.Label(label=" / ".join(qualities[:3]), xalign=0, wrap=True)
            q_label.add_css_class("quality-label")
            q_box.append(q_label)
            info.append(q_box)

        buttons = Gtk.Box(spacing=12, margin_top=12)
        play = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic", label=_("Afspelen")))
        play.add_css_class("pill")
        play.add_css_class("suggested-action")
        play.connect("clicked", lambda *_: self.win.music.play_queue(self.tracks, 0))
        shuffle = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playlist-shuffle-symbolic",
                                                     label=_("Shuffle")))
        shuffle.add_css_class("pill")
        shuffle.add_css_class("glass")
        shuffle.connect("clicked", lambda *_: self.win.music.play_queue(self.tracks, shuffle=True))
        buttons.append(play)
        buttons.append(shuffle)

        ud = album.get("UserData") or {}
        fav = Gtk.ToggleButton(icon_name="starred-symbolic" if ud.get("IsFavorite") else "non-starred-symbolic",
                               active=bool(ud.get("IsFavorite")), valign=Gtk.Align.CENTER,
                               tooltip_text=_("Favoriet"))
        fav.add_css_class("circular")
        fav.add_css_class("glass")
        fav.add_css_class("fav-toggle")

        def on_fav(button):
            active = button.get_active()
            pulse_pop(button)
            button.set_icon_name("starred-symbolic" if active else "non-starred-symbolic")
            run_async(client.set_favorite, album["Id"], active,
                      on_error=lambda e: self.win.toast(describe_error(e)))
        fav.connect("toggled", on_fav)
        buttons.append(fav)
        edit_btn = self._edit_menu(album, tracks)
        edit_btn.add_css_class("glass")
        buttons.append(edit_btn)
        play.set_sensitive(bool(tracks))
        shuffle.set_sensitive(bool(tracks))
        info.append(buttons)
        header.append(info)
        self.content.append(header)

        # Nummers (per schijf als er meerdere zijn)
        discs = sorted({t.get("ParentIndexNumber") or 1 for t in tracks})
        self.rows = []
        listbox = None
        current_disc = None
        for i, track in enumerate(tracks):
            disc = track.get("ParentIndexNumber") or 1
            if listbox is None or (len(discs) > 1 and disc != current_disc):
                current_disc = disc
                if len(discs) > 1:
                    label = Gtk.Label(label=_("Schijf {disc}").format(disc=disc), xalign=0)
                    label.add_css_class("heading")
                    self.content.append(label)
                listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                listbox.add_css_class("boxed-list")
                listbox.connect("row-activated", lambda _l, row: self.win.music.play_queue(self.tracks, row.index))
                self._add_edit_gestures(listbox)
                self.content.append(listbox)
            row = TrackRow(track, album_artist, i)
            self.rows.append(row)
            listbox.append(row)

        if web_info_enabled(self.win):
            ids = album.get("ProviderIds") or {}
            card = WikiCard(_("Over dit album"), collapsed_lines=6)
            card.set_margin_top(8)
            self.content.append(card)
            card.load(webinfo.album_info, album.get("Name"), album_artist,
                      ids.get("MusicBrainzReleaseGroup"), ids.get("MusicBrainzAlbum"))

        clear_box(self.more_box)
        if artists:
            self._load_more_by(artists[0])

        self._mark_playing()
        self.stack.set_visible_child_name("content")

    # ------------------------------------------------------------ bewerken

    def _edit_menu(self, album, tracks):
        actions = Gio.SimpleActionGroup()
        menu = Gio.Menu()
        edit = Gio.SimpleAction.new("edit", None)
        edit.connect("activate", lambda *_: self._edit_album())
        actions.add_action(edit)
        menu.append(_("Album bewerken…"), "album.edit")
        self._numbered = metadata.numbered_titles(tracks)
        if self._numbered:
            fix = Gio.SimpleAction.new("fix-numbers", None)
            fix.connect("activate", lambda *_: self._fix_numbers())
            actions.add_action(fix)
            menu.append(_("Tracknummers uit titels halen…"), "album.fix-numbers")
        if getattr(self, "admin", False):
            metadata.add_admin_actions(self.win, album, menu, actions, "album", on_changed=self.refresh)
        button = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, valign=Gtk.Align.CENTER,
                                tooltip_text=_("Meer (bewerken)"))
        # Op de knop zelf: dan vindt het menu de acties altijd (op de pagina bleven ze grijs).
        button.insert_action_group("album", actions)
        button.add_css_class("circular")
        return button

    def _allowed(self):
        if not getattr(self, "admin", False):
            metadata.explain_not_allowed(self.win)
            return False
        return True

    def _edit_album(self):
        if self._allowed():
            metadata.AlbumEditDialog(self.win, self.album, on_saved=self.refresh).present(self.win)

    def _fix_numbers(self):
        if self._allowed():
            metadata.confirm_fix_numbers(self.win, self._numbered, on_saved=self.refresh)

    def _edit_track(self, track):
        if self._allowed():
            metadata.TrackEditDialog(self.win, track, on_saved=self.refresh).present(self.win)

    def _add_edit_gestures(self, listbox):
        """Rechtsklik of lang indrukken op een nummer: bewerken."""
        def at(y):
            row = listbox.get_row_at_y(int(y))
            return row.track if row else None

        click = Gtk.GestureClick(button=3)
        click.connect("pressed", lambda _g, _n, _x, y: at(y) and self._edit_track(at(y)))
        listbox.add_controller(click)
        press = Gtk.GestureLongPress(touch_only=True)
        press.connect("pressed", lambda _g, _x, y: at(y) and self._edit_track(at(y)))
        listbox.add_controller(press)

    def _load_more_by(self, artist):
        client = self.win.client
        album_id = self.album["Id"]

        def done(result):
            others = [a for a in result.get("Items", []) if a.get("Id") != album_id]
            if not others or self.album["Id"] != album_id:
                return
            shelf = Shelf(_("Meer van {name}").format(name=artist.get('Name')), self.scrolled.get_vadjustment())
            for other in others:
                shelf.add(card_button(client, other, "square", self.win.open_item))
            self.more_box.append(shelf)

        run_async(client.get_items, None, 0, 30, "ProductionYear,SortName", "Descending", "MusicAlbum", True,
                  None, artist["Id"], on_done=done, on_error=lambda e: None)

    def _mark_playing(self):
        current = self.win.music.current
        current_id = current.get("Id") if current else None
        active = self.win.music.playing
        for row in self.rows:
            row.set_playing(row.track.get("Id") == current_id, active)
