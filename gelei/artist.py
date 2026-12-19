"""Artiestpagina: foto, bio van Wikipedia, populaire nummers en albums."""

from concurrent.futures import ThreadPoolExecutor

from gi.repository import Adw, Gtk

from . import artwork, metadata, webinfo
from .i18n import _, ngettext
from .nowplaying import QueueRow
from .utils import describe_error, run_async
from .widgets import BlurBin, Thumbnail, card_button, clear_box, loading_view, pulse_pop, stagger_reveal
from .wikicard import WikiCard, web_info_enabled

POPULAR = 5


class ArtistPage(Adw.NavigationPage):
    def __init__(self, win, artist):
        super().__init__(title=artist.get("Name") or _("Artiest"))
        self.win = win
        self.artist = artist
        self.popular = []
        self.tracks_total = 0

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("blur-page")
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260)
        self.stack.add_named(loading_view(), "loading")
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=26, margin_top=12,
                               margin_bottom=36, margin_start=24, margin_end=24)
        scrolled.set_child(Adw.Clamp(maximum_size=1000, child=self.content))
        self.stack.add_named(scrolled, "content")
        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic", title=_("Kan niet laden"))
        self.stack.add_named(self.error_page, "error")
        toolbar.set_content(self.stack)
        self.backdrop = BlurBin(child=toolbar, height=460)
        self.set_child(self.backdrop)
        self.refresh()

    def refresh(self):
        client = self.win.client
        artist_id = self.artist["Id"]

        def fetch():
            with ThreadPoolExecutor(max_workers=3) as ex:
                artist = ex.submit(client.get_item, artist_id)
                albums = ex.submit(client.get_items, None, 0, 200, "ProductionYear,PremiereDate,SortName",
                                   "Descending", "MusicAlbum", True, None, artist_id)
                popular = ex.submit(client.get_tracks, None, artist_id, "PlayCount,SortName", "Descending",
                                    POPULAR)
                return artist.result(), albums.result(), popular.result(), metadata.is_admin_safe(client)

        def failed(e):
            if not self.win.handle_auth_error(e):
                self.error_page.set_description(describe_error(e))
                self.stack.set_visible_child_name("error")

        run_async(fetch, on_done=self._build, on_error=failed)

    def _build(self, data):
        artist, albums_result, popular_result, admin = data
        self.artist = artist
        albums = albums_result.get("Items", [])
        self.popular = popular_result.get("Items", [])
        self.tracks_total = popular_result.get("TotalRecordCount", 0)
        client = self.win.client
        clear_box(self.content)

        # Achtergrond: de artiestfoto (backdrop) of anders de portretfoto, wazig.
        tags = artist.get("ImageTags") or {}
        if artist.get("BackdropImageTags"):
            self.backdrop.set_url(client.image_url(artist["Id"], "Backdrop", artist["BackdropImageTags"][0],
                                                   400, 225, index=0))
        elif tags.get("Primary"):
            self.backdrop.set_url(client.image_url(artist["Id"], "Primary", tags["Primary"], 300, 300))
        else:
            artwork.fill(client, artist, self.backdrop.set_url)

        header = Gtk.Box(spacing=28, margin_top=8)
        avatar = Thumbnail(190, 190, radius=95)
        avatar.add_css_class("artist-avatar")
        if tags.get("Primary"):
            avatar.set_url(client.image_url(artist["Id"], "Primary", tags["Primary"], 380, 380))
        else:
            artwork.fill(client, artist, avatar.set_url)
        header.append(avatar)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        kind = Gtk.Label(label=_("ARTIEST"), xalign=0)
        kind.add_css_class("caption-heading")
        kind.add_css_class("dim-label")
        info.append(kind)
        name = Gtk.Label(label=artist.get("Name") or "", xalign=0, wrap=True)
        name.add_css_class("music-hero-title")
        info.append(name)
        meta = [ngettext("{n} album", "{n} albums", len(albums)).format(n=len(albums)) if albums else None,
                ngettext("{n} nummer", "{n} nummers", self.tracks_total).format(n=self.tracks_total)
                if self.tracks_total else None,
                ", ".join((artist.get("Genres") or [])[:3]) or None]
        meta_label = Gtk.Label(label="  ·  ".join(m for m in meta if m), xalign=0, wrap=True)
        meta_label.add_css_class("dim-label")
        info.append(meta_label)

        buttons = Gtk.Box(spacing=12, margin_top=12)
        play = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic", label=_("Afspelen")))
        play.add_css_class("pill")
        play.add_css_class("suggested-action")
        play.connect("clicked", lambda *_: self._play_all(False))
        shuffle = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playlist-shuffle-symbolic",
                                                     label=_("Shuffle")))
        shuffle.add_css_class("pill")
        shuffle.add_css_class("glass")
        shuffle.connect("clicked", lambda *_: self._play_all(True))
        for b in (play, shuffle):
            b.set_sensitive(bool(self.tracks_total))
            buttons.append(b)
        ud = artist.get("UserData") or {}
        fav = Gtk.ToggleButton(icon_name="starred-symbolic" if ud.get("IsFavorite") else "non-starred-symbolic",
                               active=bool(ud.get("IsFavorite")), valign=Gtk.Align.CENTER, tooltip_text=_("Favoriet"))
        fav.add_css_class("circular")
        fav.add_css_class("glass")
        fav.add_css_class("fav-toggle")

        def on_fav(button):
            active = button.get_active()
            pulse_pop(button)
            button.set_icon_name("starred-symbolic" if active else "non-starred-symbolic")
            run_async(client.set_favorite, artist["Id"], active,
                      on_error=lambda e: self.win.toast(describe_error(e)))
        fav.connect("toggled", on_fav)
        buttons.append(fav)
        if admin:
            admin_btn = metadata.admin_menu_button(self.win, artist, "artist", on_changed=self.refresh)
            admin_btn.add_css_class("glass")
            buttons.append(admin_btn)
        info.append(buttons)
        header.append(info)
        self.content.append(header)

        sections = []
        if self.popular:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            label = Gtk.Label(label=_("Populair"), xalign=0)
            label.add_css_class("section-title")
            box.append(label)
            listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            listbox.add_css_class("boxed-list")
            for i, track in enumerate(self.popular):
                listbox.append(QueueRow(client, i, track, subtitle=track.get("Album")))
            listbox.connect("row-activated", lambda _l, row: self.win.music.play_queue(self.popular, row.index))
            box.append(listbox)
            self.content.append(box)
            sections.append(box)

        if albums:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            label = Gtk.Label(label=_("Albums"), xalign=0)
            label.add_css_class("section-title")
            box.append(label)
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                               min_children_per_line=2, max_children_per_line=8, column_spacing=4,
                               row_spacing=4)
            flow.add_css_class("album-flow")
            for album in albums:
                flow.append(card_button(client, album, "square", self.win.open_item))
            box.append(flow)
            self.content.append(box)
            sections.append(box)

        if web_info_enabled(self.win):
            card = WikiCard(_("Over {name}").format(name=artist.get('Name')), collapsed_lines=6)
            self.content.append(card)
            card.load(webinfo.artist_info, artist.get("Name"),
                      (artist.get("ProviderIds") or {}).get("MusicBrainzArtist"))

        self.stack.set_visible_child_name("content")
        if sections:
            stagger_reveal(sections)

    def _play_all(self, shuffle):
        client = self.win.client
        run_async(client.get_tracks, None, self.artist["Id"], "ProductionYear,Album,ParentIndexNumber,IndexNumber",
                  "Ascending", 1000,
                  on_done=lambda r: self.win.music.play_queue(r.get("Items", []), shuffle=shuffle),
                  on_error=lambda e: self.win.toast(describe_error(e)))
