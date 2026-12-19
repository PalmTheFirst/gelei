from gi.repository import Adw, Gio, GLib, Gtk

from .i18n import _
from .utils import describe_error, run_async
from .widgets import ItemObject, PosterCard, loading_view

PAGE_SIZE = 150
PREVIEW_TYPES = ("Movie", "Series", "BoxSet")   # bibliotheken met een overzicht van de selectie
COMPACT_WIDTH = 720

VIDEO_SORTS = {
    "name": (_("Naam"), "SortName", "Ascending"),
    "added": (_("Recent toegevoegd"), "DateCreated,SortName", "Descending"),
    "year": (_("Jaar"), "ProductionYear,PremiereDate,SortName", "Descending"),
    "rating": (_("Beoordeling"), "CommunityRating,SortName", "Descending"),
    "random": (_("Willekeurig"), "Random", "Ascending"),
}

MUSIC_SORTS = {
    "artist": (_("Artiest"), "AlbumArtist,ProductionYear,SortName", "Ascending"),
    "name": (_("Albumnaam"), "SortName", "Ascending"),
    "added": (_("Recent toegevoegd"), "DateCreated,SortName", "Descending"),
    "year": (_("Jaar"), "ProductionYear,SortName", "Descending"),
    "random": (_("Willekeurig"), "Random", "Ascending"),
}


def library_kind(parent):
    """(itemtypes, recursief, kaartvorm, sorteeropties, artiest-id) voor een bibliotheek of map."""
    if parent.get("Type") == "MusicArtist":
        return "MusicAlbum", True, "square", MUSIC_SORTS, parent["Id"]
    collection = parent.get("CollectionType")
    if collection == "movies":
        return "Movie", True, "poster", VIDEO_SORTS, None
    if collection == "tvshows":
        return "Series", True, "poster", VIDEO_SORTS, None
    if collection == "boxsets":
        return "BoxSet", True, "poster", VIDEO_SORTS, None
    if collection == "music":
        return "MusicAlbum", True, "square", MUSIC_SORTS, None
    return None, False, "poster", VIDEO_SORTS, None


class LibraryView(Gtk.Box):
    """Raster met items van een bibliotheek; laadt verder bij het scrollen."""

    sort_suffix = ""

    def _kind(self, parent) -> tuple:
        return library_kind(parent)

    def __init__(self, win, parent):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.parent = parent
        (self.include_types, self.recursive, self.shape, self.sorts,
         self.artist_id) = self._kind(parent)
        self._sort_key = parent["Id"] + self.sort_suffix
        saved = win.config.get("sort", {}).get(self._sort_key)
        self.sort = saved if saved in self.sorts else next(iter(self.sorts))
        self.total = None
        self.loading = False
        self._gen = 0

        self.sort_menu = Gio.Menu()
        for key, (label, _by, _order) in self.sorts.items():
            self.sort_menu.append(label, f"library.sort::{key}")
        self.actions = Gio.SimpleActionGroup()
        sort_action = Gio.SimpleAction.new_stateful("sort", GLib.VariantType.new("s"),
                                                    GLib.Variant("s", self.sort))
        sort_action.connect("change-state", self._on_sort)
        self.actions.add_action(sort_action)

        self.model = Gio.ListStore(item_type=ItemObject)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_setup)
        factory.connect("bind", self._on_bind)
        # Films, series en collecties: één klik toont een overzicht bovenaan, dubbelklik (of Enter)
        # opent het item. Elders (muziek, mappen) opent één klik direct.
        self.preview = None
        self.preview_revealer = None
        self.backdrop_url = None
        self._on_backdrop = None
        self._compact = False
        self._root_handlers = []
        if self.include_types in PREVIEW_TYPES:
            from .hero import SelectionPreview

            self.preview = SelectionPreview(win)
            self.preview_revealer = Gtk.Revealer(
                child=self.preview,
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                transition_duration=300,
                reveal_child=False,
            )
            self.selection = Gtk.SingleSelection(model=self.model, autoselect=True)
            self.selection.connect("notify::selected-item", self._on_selected)
        else:
            self.selection = Gtk.NoSelection(model=self.model)
        self.grid = Gtk.GridView(model=self.selection, factory=factory, max_columns=14, min_columns=1,
                                 single_click_activate=self.preview is None)
        self.grid.add_css_class("library-grid")
        self.grid.connect("activate", self._on_activate)

        self.scrolled = Gtk.ScrolledWindow(child=self.grid, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           vexpand=True)
        self.scrolled.connect("edge-reached", self._on_edge)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260,
                               vexpand=True)
        self.stack.add_named(loading_view(), "loading")
        self.stack.add_named(self.scrolled, "content")
        self.status = Adw.StatusPage(icon_name="folder-symbolic", title=_("Deze bibliotheek is leeg"))
        self.stack.add_named(self.status, "empty")
        if self.preview_revealer is not None:
            self.append(self.preview_revealer)
            self.connect("map", lambda *_: self._watch_root())
            self.connect("unmap", lambda *_: self._unwatch_root())
        self.append(self.stack)
        self.reload()

    def set_backdrop_callback(self, callback):
        self._on_backdrop = callback

    # ------------------------------------------------------------- overzicht

    def _on_selected(self, selection, _pspec):
        obj = selection.get_selected_item()
        if obj is not None and self.preview is not None:
            item = obj.data
            self.preview.show_item(item)
            client = self.win.client
            tags = item.get("BackdropImageTags") or []
            if tags:
                url = client.image_url(item["Id"], "Backdrop", tags[0], 480, None, 0)
            else:
                tag = (item.get("ImageTags") or {}).get("Primary")
                url = client.image_url(item["Id"], "Primary", tag, 300, None) if tag else None
            if url != self.backdrop_url:
                self.backdrop_url = url
                if self._on_backdrop:
                    self._on_backdrop()

    def _watch_root(self):
        root = self.get_root()
        if root is None or self._root_handlers:
            return
        for prop in ("notify::default-width", "notify::fullscreened", "notify::maximized"):
            self._root_handlers.append((root, root.connect(prop, lambda *_: GLib.idle_add(self._update_compact))))
        self._update_compact()

    def _unwatch_root(self):
        for obj, handler in self._root_handlers:
            obj.disconnect(handler)
        self._root_handlers = []

    def _update_compact(self):
        """Smal venster (telefoon): geen overzicht, één klik opent direct."""
        root = self.get_root()
        width = root.get_width() if root is not None else 0
        self._compact = 0 < width < COMPACT_WIDTH
        self.grid.set_single_click_activate(self._compact)
        self._update_preview_visible()
        return GLib.SOURCE_REMOVE

    def _update_preview_visible(self):
        if self.preview_revealer is not None:
            self.preview_revealer.set_reveal_child(not self._compact and self.model.get_n_items() > 0)

    def _on_setup(self, _factory, list_item):
        card = PosterCard(self.win.client, self.shape)
        card.set_halign(Gtk.Align.CENTER)
        list_item.set_child(card)

    def _on_bind(self, _factory, list_item):
        list_item.get_child().set_item(list_item.get_item().data)

    def _on_activate(self, _grid, position):
        self.win.open_item(self.model.get_item(position).data)

    def _on_sort(self, action, value):
        action.set_state(value)
        self.sort = value.get_string()
        self.win.config.setdefault("sort", {})[self._sort_key] = self.sort
        self.win.config.save()
        self.reload()

    def _on_edge(self, _scrolled, pos):
        if pos == Gtk.PositionType.BOTTOM:
            self.load_more()

    def _fetch(self, start, limit):
        _label, sort_by, order = self.sorts[self.sort]
        parent_id = None if self.artist_id else self.parent["Id"]
        return self.win.client.get_items(parent_id, start, limit, sort_by, order, self.include_types,
                                         self.recursive, artist_id=self.artist_id)

    def reload(self):
        self._gen += 1
        self.model.remove_all()
        self._update_preview_visible()
        self.total = None
        self.loading = False
        self.stack.set_visible_child_name("loading")
        self.load_more()

    def refresh(self):
        """Na het kijken: kaarten verversen zonder de scrollpositie te verliezen."""
        n = self.model.get_n_items()
        if not n or self.sorts[self.sort][1] == "Random":
            return
        gen = self._gen

        def done(result):
            items = result.get("Items", [])
            if gen == self._gen and len(items) == self.model.get_n_items():
                self.model.splice(0, len(items), [ItemObject(i) for i in items])

        run_async(self._fetch, 0, n, on_done=done, on_error=lambda e: None)

    def load_more(self):
        if self.loading:
            return
        start = self.model.get_n_items()
        if self.total is not None and start >= self.total:
            return
        self.loading = True
        gen = self._gen

        def done(result):
            if gen != self._gen:
                return
            self.loading = False
            self.total = result.get("TotalRecordCount", 0)
            items = result.get("Items", [])
            self.model.splice(self.model.get_n_items(), 0, [ItemObject(i) for i in items])
            self.stack.set_visible_child_name("content" if self.model.get_n_items() else "empty")
            self._update_preview_visible()

        def failed(e):
            if gen != self._gen:
                return
            self.loading = False
            if self.win.handle_auth_error(e):
                return
            if not self.model.get_n_items():
                self.status.set_icon_name("network-error-symbolic")
                self.status.set_title(_("Kan niet laden"))
                self.status.set_description(describe_error(e))
                self.stack.set_visible_child_name("empty")
            else:
                self.win.toast(describe_error(e))

        run_async(self._fetch, start, PAGE_SIZE, on_done=done, on_error=failed)


def sort_button():
    button = Gtk.MenuButton(icon_name="view-sort-descending-symbolic", tooltip_text=_("Sorteren"))
    return button


class LibraryPage(Adw.NavigationPage):
    """Losse pagina voor een map, collectie of artiest."""

    def __init__(self, win, parent):
        super().__init__(title=parent.get("Name") or _("Bibliotheek"))
        self.view = LibraryView(win, parent)
        self.insert_action_group("library", self.view.actions)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        button = sort_button()
        button.set_menu_model(self.view.sort_menu)
        header.pack_end(button)
        toolbar.add_top_bar(header)
        toolbar.set_content(self.view)
        self.set_child(toolbar)

    def refresh(self):
        self.view.refresh()
