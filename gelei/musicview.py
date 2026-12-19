"""Eigen omgeving voor een muziekbibliotheek: Overzicht, Albums en Artiesten."""

from concurrent.futures import ThreadPoolExecutor

from gi.repository import Adw, GLib, Gtk

from . import suggestions
from .i18n import _, ngettext
from .library import LibraryView, sort_button
from .nowplaying import track_tile
from .utils import describe_error, run_async
from .widgets import Shelf, card_button, clear_box, item_image_url, loading_view, stagger_reveal

ARTIST_SORTS = {
    "name": (_("Naam"), "SortName", "Ascending"),
    "added": (_("Recent toegevoegd"), "DateCreated,SortName", "Descending"),
    "random": (_("Willekeurig"), "Random", "Ascending"),
}


class ArtistsView(LibraryView):
    """Raster met ronde artiestkaarten."""

    sort_suffix = ":artists"

    def _kind(self, parent) -> tuple:
        return "MusicArtist", True, "circle", ARTIST_SORTS, None

    def _fetch(self, start, limit):
        _label, sort_by, order = self.sorts[self.sort]
        return self.win.client.get_album_artists(self.parent["Id"], start, limit, sort_by, order)


class TrackGrid(Gtk.FlowBox):
    """Compacte nummers in kolommen (zoals 'Veel beluisterd' bij Spotify)."""

    def __init__(self, win, tracks):
        super().__init__(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=1,
                         max_children_per_line=3, column_spacing=6, row_spacing=2, margin_start=12,
                         margin_end=12, activate_on_single_click=True)
        self.add_css_class("track-grid")
        self.tracks = tracks
        for track in tracks:
            self.append(track_tile(win.client, track))
        self.connect("child-activated", lambda _f, child: win.music.play_queue(self.tracks, child.get_index()))


class MusicOverview(Gtk.Box):
    def __init__(self, win, view):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.view = view
        self._loaded = False

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260,
                               vexpand=True)
        self.stack.add_named(loading_view(), "loading")
        # De wazige hoes tekent de hoofdpagina achter de kopbalk (zie HomePage._update_backdrop).
        self.backdrop_url = None
        self.on_backdrop = None
        self.backdrop = Adw.Bin()
        self.scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.backdrop.set_child(self.scrolled)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28, margin_bottom=30)
        self.scrolled.set_child(self.content)
        self.stack.add_named(self.backdrop, "content")
        self.error_page = Adw.StatusPage(icon_name="network-error-symbolic", title=_("Kan niet laden"))
        self.stack.add_named(self.error_page, "error")
        self.append(self.stack)
        self.refresh()

    def refresh(self):
        client = self.win.client
        parent = self.view["Id"]

        def fetch():
            with ThreadPoolExecutor(max_workers=5) as ex:
                recent = ex.submit(client.get_tracks, parent, None, "DatePlayed", "Descending", 60, "IsPlayed")
                frequent = ex.submit(client.get_tracks, parent, None, "PlayCount,SortName", "Descending", 12,
                                     "IsPlayed")
                latest = ex.submit(client.get_latest, parent, 20)
                artists = ex.submit(client.get_album_artists, parent, 0, 18, "Random")
                favorites = ex.submit(client.get_items, parent, 0, 20, "SortName", "Ascending", "MusicAlbum",
                                      True, None, None, filters="IsFavorite")
                counts = ex.submit(client.get_items, parent, 0, 1, "SortName", "Ascending", "MusicAlbum", True)
                return {
                    "recent": recent.result().get("Items", []),
                    "frequent": frequent.result().get("Items", []),
                    "latest": latest.result(),
                    "artists": artists.result().get("Items", []),
                    "artist_count": artists.result().get("TotalRecordCount", 0),
                    "favorites": favorites.result().get("Items", []),
                    "album_count": counts.result().get("TotalRecordCount", 0),
                }

        def failed(e):
            if self.win.handle_auth_error(e):
                return
            if self._loaded:
                self.win.toast(describe_error(e))
            else:
                self.error_page.set_description(describe_error(e))
                self.stack.set_visible_child_name("error")

        run_async(fetch, on_done=self._populate, on_error=failed)

    def _populate(self, data):
        win, client = self.win, self.win.client
        adj = self.scrolled.get_vadjustment()
        scroll = adj.get_value()
        clear_box(self.content)

        # Unieke albums uit recent gespeelde nummers.
        recent_albums, seen = [], set()
        for t in data["recent"]:
            if t.get("AlbumId") and t["AlbumId"] not in seen:
                seen.add(t["AlbumId"])
                recent_albums.append({"Id": t["AlbumId"], "Type": "MusicAlbum", "Name": t.get("Album"),
                                      "AlbumArtist": t.get("AlbumArtist"),
                                      "ImageTags": {"Primary": t["AlbumPrimaryImageTag"]}
                                      if t.get("AlbumPrimaryImageTag") else {}})
        hero_item = data["recent"][0] if data["recent"] else (data["latest"][0] if data["latest"] else None)
        self.backdrop_url = item_image_url(client, hero_item, False, 300, 300) if hero_item else None
        if self.on_backdrop:
            self.on_backdrop()

        # Kop
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=24, margin_end=24,
                       margin_top=28)
        kind = Gtk.Label(label=_("MUZIEK"), xalign=0)
        kind.add_css_class("caption-heading")
        kind.add_css_class("dim-label")
        hero.append(kind)
        title = Gtk.Label(label=self.view.get("Name") or _("Muziek"), xalign=0)
        title.add_css_class("music-hero-title")
        hero.append(title)
        stats = [ngettext("{n} album", "{n} albums", data["album_count"]).format(n=data["album_count"])
                 if data["album_count"] else None,
                 ngettext("{n} artiest", "{n} artiesten", data["artist_count"]).format(n=data["artist_count"])
                 if data["artist_count"] else None]
        meta = Gtk.Label(label="  ·  ".join(s for s in stats if s), xalign=0)
        meta.add_css_class("dim-label")
        hero.append(meta)
        buttons = Adw.WrapBox(child_spacing=12, line_spacing=8, margin_top=14)
        shuffle = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playlist-shuffle-symbolic",
                                                     label=_("Alles shufflen")))
        shuffle.add_css_class("pill")
        shuffle.add_css_class("suggested-action")
        shuffle.connect("clicked", self._shuffle_all)
        buttons.append(shuffle)
        if data["recent"]:
            last = data["recent"][0]
            resume = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic",
                                                        label=_("Laatst gespeeld")))
            resume.set_tooltip_text(f"{last.get('Name')} — {last.get('AlbumArtist') or ''}")
            resume.add_css_class("pill")
            resume.add_css_class("glass")
            resume.connect("clicked", lambda *_: self._play_album_from(last))
            buttons.append(resume)
        hero.append(buttons)
        self.content.append(hero)

        sections = []
        if recent_albums:
            shelf = Shelf(_("Recent gespeeld"), adj)
            for album in recent_albums[:16]:
                shelf.add(card_button(client, album, "square", win.open_item))
            self.content.append(shelf)
            sections.append(shelf)

        if data["frequent"]:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            label = Gtk.Label(label=_("Veel beluisterd"), xalign=0, margin_start=18)
            label.add_css_class("section-title")
            box.append(label)
            box.append(TrackGrid(win, data["frequent"]))
            self.content.append(box)
            sections.append(box)

        if data["latest"]:
            shelf = Shelf(_("Nieuw toegevoegd"), adj)
            for album in data["latest"]:
                shelf.add(card_button(client, album, "square", win.open_item))
            self.content.append(shelf)
            sections.append(shelf)

        if data["artists"]:
            shelf = Shelf(_("Artiesten"), adj)
            for artist in data["artists"]:
                shelf.add(card_button(client, artist, "circle", win.open_item))
            self.content.append(shelf)
            sections.append(shelf)

        if suggestions.enabled:
            from .suggestionview import SuggestionShelf

            self.content.append(SuggestionShelf(win, self.view["Id"], adj))

        if data["favorites"]:
            shelf = Shelf(_("Favoriete albums"), adj)
            for album in data["favorites"]:
                shelf.add(card_button(client, album, "square", win.open_item))
            self.content.append(shelf)
            sections.append(shelf)

        self.stack.set_visible_child_name("content")
        if self._loaded:
            GLib.timeout_add(80, lambda: adj.set_value(scroll) or False)
        elif sections:
            stagger_reveal(sections)
        self._loaded = True

    def _shuffle_all(self, *_):
        client = self.win.client
        run_async(client.get_tracks, self.view["Id"], None, "Random", "Ascending", 300,
                  on_done=lambda r: self.win.music.play_queue(r.get("Items", []), shuffle=True),
                  on_error=lambda e: self.win.toast(describe_error(e)))

    def _play_album_from(self, track):
        album_id = track.get("AlbumId")
        if not album_id:
            self.win.music.play_queue([track])
            return

        def done(tracks):
            index = next((i for i, t in enumerate(tracks) if t.get("Id") == track.get("Id")), 0)
            self.win.music.play_queue(tracks, index)

        run_async(self.win.client.get_album_tracks, album_id, on_done=done,
                  on_error=lambda e: self.win.toast(describe_error(e)))


class MusicView(Gtk.Box):
    """Tabblad voor een muziekbibliotheek, met eigen subtabbladen en sorteerknop."""

    own_sort = True

    def __init__(self, win, view):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.view = view
        self.add_css_class("music-view")

        self.stack = Adw.ViewStack(vexpand=True, enable_transitions=True, transition_duration=220)
        self.overview = MusicOverview(win, view)
        self.albums = LibraryView(win, view)
        self.artists = ArtistsView(win, view)
        self.stack.add_titled_with_icon(self.overview, "overview", _("Overzicht"), "user-home-symbolic")
        self.stack.add_titled_with_icon(self.albums, "albums", _("Albums"), "media-optical-symbolic")
        self.stack.add_titled_with_icon(self.artists, "artists", _("Artiesten"), "system-users-symbolic")

        bar = Gtk.CenterBox(margin_top=6, margin_bottom=6, margin_start=12, margin_end=12)
        switcher = Adw.InlineViewSwitcher(stack=self.stack, display_mode=Adw.InlineViewSwitcherDisplayMode.BOTH)
        switcher.add_css_class("round")
        bar.set_center_widget(switcher)
        self.sort = sort_button()
        self.sort.add_css_class("flat")
        bar.set_end_widget(self.sort)
        self.append(bar)
        self.append(self.stack)

        self.stack.connect("notify::visible-child", self._on_page)
        saved = win.config.get("music_page", {}).get(view["Id"])
        if saved:
            self.stack.set_visible_child_name(saved)
        self._on_page()

    def set_backdrop_callback(self, callback):
        self.overview.on_backdrop = callback

    @property
    def backdrop_url(self):
        return self.overview.backdrop_url

    def _on_page(self, *_):
        page = self.stack.get_visible_child()
        sortable = isinstance(page, LibraryView)
        self.sort.set_visible(sortable)
        if sortable:
            self.insert_action_group("library", page.actions)
            self.sort.set_menu_model(page.sort_menu)
        name = self.stack.get_visible_child_name()
        pages = self.win.config.setdefault("music_page", {})
        if name and pages.get(self.view["Id"]) != name:
            pages[self.view["Id"]] = name
            self.win.config.save()

    def refresh(self):
        page = self.stack.get_visible_child()
        if hasattr(page, "refresh"):
            page.refresh()
