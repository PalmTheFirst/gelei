"""Weergave van muzieksuggesties: een rij artiestkaarten en een venster met albums en links."""

from gi.repository import Adw, GLib, Gtk, Pango

from . import suggestions
from .i18n import _, format_number, join_and
from .utils import describe_error, run_async
from .widgets import BlurBin, Shelf, Thumbnail


def _open(widget, url):
    Gtk.UriLauncher.new(url).launch(widget.get_root(), None, None)


def _because(entry):
    names = entry["because"]
    if len(names) == 1:
        return _("Omdat je {artist} luistert").format(artist=names[0])
    return _("Lijkt op {artists}").format(artists=join_and(names))


def suggestion_card(win, entry):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    thumb = Thumbnail(170, 170, radius=85)
    thumb.set_url(entry.get("picture"))
    box.append(thumb)
    name = Gtk.Label(label=entry["name"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
    name.add_css_class("card-title")
    box.append(name)
    why = Gtk.Label(label=_because(entry), ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
    why.add_css_class("dim-label")
    why.add_css_class("caption")
    box.append(why)
    button = Gtk.Button(child=box, tooltip_text=_because(entry))
    button.add_css_class("flat")
    button.add_css_class("card-button")
    button.connect("clicked", lambda *_: SuggestionDialog(win, entry).present(win))
    return button


class SuggestionShelf(Gtk.Box):
    """'Ontdekken'-rij; laadt zichzelf op de achtergrond en schuift vloeiend open bij resultaat."""

    def __init__(self, win, library_id, outer_adjustment):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self.win = win
        self._revealer = Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
            transition_duration=320,
            reveal_child=False,
        )
        self.append(self._revealer)
        run_async(suggestions.find, win.client, library_id, on_done=self._show, on_error=lambda e: None)
        self._adj = outer_adjustment

    def _show(self, entries):
        if not entries:
            return
        shelf = Shelf(_("Ontdekken: lijkt op wat je luistert"), self._adj)
        for entry in entries:
            shelf.add(suggestion_card(self.win, entry))
        note = Gtk.Label(label=_("Suggesties via Deezer en ListenBrainz, op basis van je meest beluisterde artiesten. "
                               "Klik voor albums en waar je ze kunt kopen."),
                         xalign=0, wrap=True, margin_start=18, margin_end=18)
        note.add_css_class("caption")
        note.add_css_class("dim-label")
        shelf.insert_child_after(note, shelf.get_first_child())
        self._revealer.set_child(shelf)
        self.set_visible(True)
        GLib.idle_add(lambda: self._revealer.set_reveal_child(True) or GLib.SOURCE_REMOVE)


class SuggestionDialog(Adw.Dialog):
    def __init__(self, win, entry):
        super().__init__(title=entry["name"], content_width=640, content_height=640)
        self.entry = entry
        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("blur-page")
        toolbar.add_top_bar(Adw.HeaderBar())
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=24, margin_end=24,
                          margin_bottom=24, margin_top=6)
        scrolled.set_child(content)
        toolbar.set_content(scrolled)
        backdrop = BlurBin(child=toolbar, height=280)
        if entry.get("picture"):
            backdrop.set_url(entry.get("picture"))
        self.set_child(backdrop)

        head = Gtk.Box(spacing=20)
        photo = Thumbnail(140, 140, radius=70)
        photo.set_valign(Gtk.Align.CENTER)  # anders rekt de foto mee in hoogte (ovaal)
        photo.add_css_class("artist-avatar")
        photo.set_url(entry.get("picture"))
        head.append(photo)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        name = Gtk.Label(label=entry["name"], xalign=0, wrap=True)
        name.add_css_class("title-1")
        info.append(name)
        why = Gtk.Label(label=_because(entry), xalign=0, wrap=True)
        why.add_css_class("dim-label")
        info.append(why)
        sources = entry.get("sources") or ["Deezer"]
        src = Gtk.Label(label=_("Aanbevolen door {sources}").format(sources=join_and(sources)), xalign=0)
        src.add_css_class("caption")
        src.add_css_class("dim-label")
        info.append(src)
        if entry.get("fans"):
            fans = Gtk.Label(label=_("{fans} fans op Deezer").format(fans=format_number(entry['fans'])), xalign=0)
            fans.add_css_class("caption")
            fans.add_css_class("dim-label")
            info.append(fans)
        buttons = Adw.WrapBox(child_spacing=10, line_spacing=8, margin_top=8)
        buy = Gtk.Button(child=Adw.ButtonContent(icon_name="adw-external-link-symbolic", label=_("Zoeken op Bandcamp")),
                         tooltip_text=_("Muziek kopen (vaak met de artiest als directe ontvanger)"))
        buy.add_css_class("pill")
        buy.add_css_class("suggested-action")
        buy.connect("clicked", lambda *_: _open(self, suggestions.bandcamp_url(entry["name"])))
        listen = Gtk.Button(child=Adw.ButtonContent(icon_name="audio-x-generic-symbolic",
                                                    label=_("Luisteren op Deezer")))
        listen.add_css_class("pill")
        listen.connect("clicked", lambda *_: _open(self, entry["link"]))
        buttons.append(buy)
        buttons.append(listen)
        info.append(buttons)
        head.append(info)
        content.append(head)

        title = Gtk.Label(label=_("Albums"), xalign=0)
        title.add_css_class("title-4")
        content.append(title)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=240)
        self.stack.add_named(Adw.Spinner(height_request=48), "loading")
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=4,
                                min_children_per_line=2, column_spacing=6, row_spacing=6)
        self.stack.add_named(self.flow, "albums")
        self.message = Gtk.Label(wrap=True)
        self.message.add_css_class("dim-label")
        self.stack.add_named(self.message, "message")
        content.append(self.stack)

        run_async(suggestions.albums, entry["id"], on_done=self._show_albums, on_error=self._failed)

    def _failed(self, e):
        self.message.set_label(_("Kon albums niet laden: {error}").format(error=describe_error(e)))
        self.stack.set_visible_child_name("message")

    def _show_albums(self, albums):
        if not albums:
            self.message.set_label(_("Geen albums gevonden."))
            self.stack.set_visible_child_name("message")
            return
        types = {"album": _("Album"), "ep": "EP", "single": _("Single"), "compile": _("Verzamelalbum")}
        for album in albums[:24]:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            cover = Thumbnail(130, 130, radius=8)
            cover.set_url(album.get("cover"))
            box.append(cover)
            t = Gtk.Label(label=album["title"] or "", xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
            t.add_css_class("card-title")
            box.append(t)
            meta = " · ".join(x for x in (types.get(album.get("type"), ""), album.get("year")) if x)
            m = Gtk.Label(label=meta, xalign=0)
            m.add_css_class("caption")
            m.add_css_class("dim-label")
            box.append(m)
            button = Gtk.Button(child=box, tooltip_text=_("Openen op Deezer"))
            button.add_css_class("flat")
            button.add_css_class("card-button")
            if album.get("link"):
                button.connect("clicked", lambda _b, url=album["link"]: _open(self, url))
            self.flow.append(button)
        self.stack.set_visible_child_name("albums")
