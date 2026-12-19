from concurrent.futures import ThreadPoolExecutor

from gi.repository import Adw, Gio, GLib, Gtk

from .hero import HeroCarousel, backdrop_url, hero_candidates
from .i18n import _
from .library import LibraryView, sort_button
from .musicview import MusicView
from .utils import describe_error, run_async
from .widgets import BlurBin, Shelf, card_button, clear_box, loading_view, shape_for, stagger_reveal

# Bibliotheektypes die een eigen tabblad krijgen (afspeellijsten, boeken, foto's e.d. niet).
TAB_COLLECTIONS = {"movies", "tvshows", "music", "boxsets", "homevideos", "mixed", None}

TAB_ICONS = {
    "movies": "folder-videos-symbolic",
    "tvshows": "video-display-symbolic",
    "music": "folder-music-symbolic",
    "boxsets": "view-grid-symbolic",
}


class HomePage(Adw.NavigationPage):
    """Hoofdpagina met tabbladen: Start + één tab per bibliotheek."""

    def __init__(self, win):
        super().__init__(title="Gelei", tag="home")
        self.win = win
        self._loaded = False
        self.library_views = {}
        self._hero_item = None
        self._hero = None

        self.view_stack = Adw.ViewStack(enable_transitions=True, transition_duration=220)
        self.view_stack.connect("notify::visible-child", self._on_tab_changed)

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("blur-page")
        header = Adw.HeaderBar()
        self.switcher = Adw.ViewSwitcher(stack=self.view_stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self.switcher)
        search = Gtk.Button(icon_name="system-search-symbolic", tooltip_text=_("Zoeken (Ctrl+F)"),
                            action_name="win.search")
        header.pack_start(search)
        self.menu_model = win.main_menu()
        self._admin_added = False
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=self.menu_model, primary=True,
                              tooltip_text=_("Hoofdmenu"))
        header.pack_end(menu)
        self.sort_button = sort_button()
        self.sort_button.set_visible(False)
        header.pack_end(self.sort_button)
        toolbar.add_top_bar(header)

        switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        toolbar.add_bottom_bar(switcher_bar)

        # Start-tab
        self.home_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260)
        self.home_stack.add_named(loading_view(), "loading")
        self.scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=30, margin_bottom=30)
        self.scrolled.set_child(self.content)
        self.home_stack.add_named(self.scrolled, "content")
        self.error_page = Adw.StatusPage(icon_name="network-error-symbolic", title=_("Kan niet laden"))
        retry = Gtk.Button(label=_("Opnieuw proberen"), halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.connect("clicked", lambda *_: self.refresh())
        self.error_page.set_child(retry)
        self.home_stack.add_named(self.error_page, "error")
        self.empty_page = Adw.StatusPage(icon_name="user-home-symbolic", title=_("Nog niets te zien"),
                                         description=_("Begin met kijken of luisteren via de tabbladen."))
        self.home_stack.add_named(self.empty_page, "empty")
        self.view_stack.add_titled_with_icon(self.home_stack, "home", _("Start"), "user-home-symbolic")

        toolbar.set_content(self.view_stack)

        # Wazige achtergrond van de uitgelichte titel achter Start (en de kopbalk).
        self.backdrop = BlurBin(child=toolbar, height=720)
        breakpoint_bin = Adw.BreakpointBin(child=self.backdrop, width_request=360, height_request=300)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        narrow.add_setter(switcher_bar, "reveal", True)
        narrow.add_setter(self.switcher, "visible", False)
        breakpoint_bin.add_breakpoint(narrow)
        self.set_child(breakpoint_bin)
        self.refresh()

    # ------------------------------------------------------------------ tabs

    def _build_tabs(self, views):
        # Muziek achteraan, na alle video-bibliotheken.
        views = sorted(views, key=lambda v: v.get("CollectionType") == "music")
        for view in views:
            if view["Id"] in self.library_views:
                continue
            if view.get("CollectionType") == "music":
                library = MusicView(self.win, view)
            else:
                library = LibraryView(self.win, view)
            if hasattr(library, "set_backdrop_callback"):
                library.set_backdrop_callback(self._update_backdrop)
            self.library_views[view["Id"]] = library
            icon = TAB_ICONS.get(view.get("CollectionType"), "folder-symbolic")
            self.view_stack.add_titled_with_icon(library, view["Id"], view.get("Name") or "", icon)
        saved = self.win.config.get("tab")
        if saved and self.view_stack.get_child_by_name(saved):
            self.view_stack.set_visible_child_name(saved)

    def _on_tab_changed(self, stack, _pspec):
        name = stack.get_visible_child_name()
        self._update_backdrop()
        library = self.library_views.get(name)
        own_sort = getattr(library, "own_sort", False)
        self.sort_button.set_visible(library is not None and not own_sort)
        if library and not own_sort:
            self.insert_action_group("library", library.actions)
            self.sort_button.set_menu_model(library.sort_menu)
        if name and self.win.config.get("tab") != name:
            self.win.config["tab"] = name
            self.win.config.save()

    def _set_hero_item(self, item):
        self._hero_item = item
        self._update_backdrop()

    def _update_backdrop(self):
        if not hasattr(self, "backdrop"):
            return
        name = self.view_stack.get_visible_child_name()
        if name == "home":
            item = self._hero_item
            url = backdrop_url(self.win.client, item, 480) if item else None
        else:
            url = getattr(self.library_views.get(name), "backdrop_url", None)
        self.backdrop.set_url(url)

    # ----------------------------------------------------------------- laden

    def refresh(self):
        if not self._loaded:
            self.home_stack.set_visible_child_name("loading")
        visible = self.library_views.get(self.view_stack.get_visible_child_name())
        if visible:
            visible.refresh()
        client = self.win.client

        def fetch():
            views = [v for v in client.get_views() if v.get("CollectionType") in TAB_COLLECTIONS]
            with ThreadPoolExecutor(max_workers=4) as ex:
                resume_f = ex.submit(client.get_resume)
                next_f = ex.submit(client.get_next_up)
                # Muziek heeft een eigen overzicht in het muziektabblad.
                latest_f = [(v, ex.submit(client.get_latest, v["Id"])) for v in views
                            if v.get("CollectionType") not in ("boxsets", "music")]
                latest = []
                for v, f in latest_f:
                    try:
                        latest.append((v, f.result()))
                    except Exception:
                        pass
                try:
                    admin = client.is_admin()
                except Exception:
                    admin = False
                return views, resume_f.result(), next_f.result(), latest, admin

        run_async(fetch, on_done=self._populate, on_error=self._on_error)

    def _on_error(self, e):
        if self.win.handle_auth_error(e):
            return
        if self._loaded:
            self.win.toast(describe_error(e))
            return
        self.error_page.set_description(describe_error(e))
        self.home_stack.set_visible_child_name("error")

    def _populate(self, data):
        views, resume, next_up, latest, admin = data
        if admin and not self._admin_added:
            # Beheerders krijgen het beheerpaneel bovenaan in het hoofdmenu.
            section = Gio.Menu()
            section.append(_("Beheer"), "win.admin")
            self.menu_model.prepend_section(None, section)
            self._admin_added = True
        self._build_tabs(views)
        adj = self.scrolled.get_vadjustment()
        scroll = adj.get_value()
        clear_box(self.content)
        win = self.win
        client = win.client

        # Uitgelicht: nieuwe films en series om en om.
        pools = [items for view, items in latest if view.get("CollectionType") in ("movies", "tvshows", "mixed", None)]
        mixed = [pool[i] for i in range(max((len(p) for p in pools), default=0)) for pool in pools if i < len(pool)]
        featured = hero_candidates(mixed)
        hero = None
        if featured:
            # Dezelfde titels: de bestaande carrousel houden (geen flits na terugkeren).
            same = self._hero and [i["Id"] for i in self._hero.items] == [i["Id"] for i in featured]
            hero = self._hero if same and self._hero else HeroCarousel(win, featured, on_page=self._set_hero_item)
            self.content.append(hero)
        else:
            self._set_hero_item(None)
        self._hero = hero

        shelves = []
        if resume:
            shelf = Shelf(_("Verder kijken"), adj)
            for item in resume:
                shelf.add(card_button(client, item, "landscape", win.play, playable=True))
            self.content.append(shelf)
            shelves.append(shelf)

        resume_ids = {i["Id"] for i in resume}
        next_up = [i for i in next_up if i["Id"] not in resume_ids]
        if next_up:
            shelf = Shelf(_("Volgende afleveringen"), adj)
            for item in next_up:
                shelf.add(card_button(client, item, "landscape", win.play, playable=True))
            self.content.append(shelf)
            shelves.append(shelf)

        for view, items in latest:
            if items:
                shelf = Shelf(_("Nieuw in {name}").format(name=view.get('Name')), adj)
                for item in items:
                    shelf.add(card_button(client, item, shape_for(item), win.open_item))
                self.content.append(shelf)
                shelves.append(shelf)

        self.home_stack.set_visible_child_name("content" if self.content.get_first_child() else "empty")
        self.content.set_margin_top(0 if hero else 12)
        if self._loaded:
            GLib.timeout_add(80, lambda: adj.set_value(scroll) or False)
        elif shelves:
            stagger_reveal(shelves)
        self._loaded = True
