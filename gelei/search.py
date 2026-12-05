from gi.repository import Adw, Gtk

from .i18n import _
from .utils import describe_error, run_async
from .widgets import card_button, clear_box


def _section(title):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    label = Gtk.Label(label=title, xalign=0, margin_start=6)
    label.add_css_class("section-title")
    box.append(label)
    flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=False,
                       max_children_per_line=30, column_spacing=0, row_spacing=6,
                       valign=Gtk.Align.START)
    box.append(flow)
    return box, flow


class SearchPage(Adw.NavigationPage):
    def __init__(self, win):
        super().__init__(title=_("Zoeken"), tag="search")
        self.win = win
        self._gen = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.entry = Gtk.SearchEntry(placeholder_text=_("Films, series, muziek…"), hexpand=True)
        self.entry.connect("search-changed", self._on_changed)
        self.entry.connect("stop-search", lambda *_: win.nav.pop())
        header.set_title_widget(Adw.Clamp(maximum_size=480, child=self.entry, hexpand=True))
        toolbar.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.status = Adw.StatusPage(icon_name="system-search-symbolic", title=_("Zoeken"),
                                     description=_("Zoek in al je bibliotheken."))
        self.stack.add_named(self.status, "status")
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=12,
                               margin_bottom=24, margin_start=12, margin_end=12)
        scrolled.set_child(self.results)
        self.stack.add_named(scrolled, "results")
        toolbar.set_content(self.stack)
        self.set_child(toolbar)
        self.connect("shown", lambda *_: self.entry.grab_focus())

    def _on_changed(self, entry):
        term = entry.get_text().strip()
        self._gen += 1
        gen = self._gen
        if len(term) < 2:
            self.status.set_title(_("Zoeken"))
            self.status.set_description(_("Zoek in al je bibliotheken."))
            self.stack.set_visible_child_name("status")
            return
        run_async(self.win.client.search, term,
                  on_done=lambda items: gen == self._gen and self._show(items),
                  on_error=lambda e: self.win.toast(describe_error(e)))

    def _show(self, items):
        clear_box(self.results)
        if not items:
            self.status.set_title(_("Geen resultaten"))
            self.status.set_description(_("Probeer een andere zoekterm."))
            self.stack.set_visible_child_name("status")
            return
        client = self.win.client
        groups = [(_("Films"), "Movie", "poster"), (_("Series"), "Series", "poster"),
                  (_("Afleveringen"), "Episode", "landscape"), (_("Artiesten"), "MusicArtist", "square"),
                  (_("Albums"), "MusicAlbum", "square"), (_("Nummers"), "Audio", "square")]
        for title, type_, landscape in groups:
            matches = [i for i in items if i.get("Type") == type_]
            if not matches:
                continue
            box, flow = _section(title)
            for item in matches:
                flow.append(card_button(client, item, landscape, self.win.open_item))
            self.results.append(box)
        self.stack.set_visible_child_name("results")
