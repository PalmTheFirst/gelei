"""Venster om online ondertitels te zoeken en er één te kiezen."""

from gi.repository import Adw, GLib, Gtk, Pango

from . import subtitles
from .i18n import _
from .utils import describe_error, run_async


class SubtitleDialog(Adw.Dialog):
    """search(lang) -> [Result] draait op de achtergrond; apply(result, done) past er één toe."""

    def __init__(self, file_name, lang, search, apply, current_id=None, results=None):
        super().__init__(title=_("Ondertitels zoeken"), content_width=600, content_height=620)
        self._search = search
        self._apply = apply
        self._current_id = current_id
        self._gen = 0
        self._busy = False
        self.langs = list(subtitles.LANGUAGES)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.lang_dropdown = Gtk.DropDown.new_from_strings([subtitles.language_name(code) for code in self.langs])
        self.lang_dropdown.set_tooltip_text(_("Taal"))
        self.lang_dropdown.set_selected(self.langs.index(lang) if lang in self.langs else 0)
        self.lang_dropdown.connect("notify::selected", lambda *_: self._load())
        header.pack_start(self.lang_dropdown)
        toolbar.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        spinner = Adw.Spinner(width_request=40, height_request=40, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.stack.add_named(spinner, "loading")
        self.status = Adw.StatusPage(icon_name="media-view-subtitles-symbolic")
        self.stack.add_named(self.status, "status")

        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18,
                      margin_top=6, margin_bottom=18)
        if file_name:
            mine = Gtk.Label(label=_("Jouw bestand: {file_name}").format(file_name=file_name), xalign=0, wrap=True,
                             wrap_mode=Pango.WrapMode.WORD_CHAR)
            mine.add_css_class("caption")
            mine.add_css_class("dim-label")
            box.append(mine)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.list.connect("row-activated", self._on_activated)
        box.append(self.list)
        note = Gtk.Label(xalign=0, wrap=True,
                         label=_("‘Past precies’ hoort bij exact jouw videobestand; ‘Zelfde release’ en ‘Zelfde bron’ "
                               "lopen meestal ook gelijk. Loopt een ondertitel net niet gelijk? Verschuif hem in "
                               "de speler met G (eerder) en H (later). Bronnen: OpenSubtitles.org en "
                               "OpenSubtitles.com (downloaden via .com vraagt een eigen API-sleutel in Voorkeuren)."))
        note.add_css_class("caption")
        note.add_css_class("dim-label")
        box.append(note)
        scrolled.set_child(box)
        self.stack.add_named(scrolled, "list")
        toolbar.set_content(self.stack)
        self.toasts = Adw.ToastOverlay(child=toolbar)
        self.set_child(self.toasts)

        if results is not None:
            self._show(results)
        else:
            self._load()

    @property
    def lang(self):
        return self.langs[self.lang_dropdown.get_selected()]

    def _load(self):
        self._gen += 1
        gen = self._gen
        self.stack.set_visible_child_name("loading")

        def failed(e):
            if gen == self._gen:
                self._show_status(_("Zoeken mislukt"), describe_error(e))

        run_async(self._search, self.lang, on_done=lambda r: gen == self._gen and self._show(r), on_error=failed)

    def _show_status(self, title, description):
        self.status.set_title(title)
        self.status.set_description(description)
        self.stack.set_visible_child_name("status")

    def _show(self, results):
        self.list.remove_all()
        if not results:
            self._show_status(_("Geen ondertitels gevonden in het {language}").format(
                    language=subtitles.language_name(self.lang)),
                              _("Probeer een andere taal."))
            return
        for result in results[:40]:
            self.list.append(self._row(result))
        self.stack.set_visible_child_name("list")

    def _row(self, result):
        row = Adw.ActionRow(title=result["release"] or result.get("file_name") or _("Ondertitel"),
                            subtitle=subtitles.describe(result), use_markup=False, activatable=True)
        row.set_title_lines(2)
        row.result = result
        if result.get("ai_translated"):
            ai = Gtk.Label(label=_("AI-vertaling"), valign=Gtk.Align.CENTER,
                           tooltip_text=_("Automatisch vertaald, niet door een mens"))
            ai.add_css_class("quality-tag")
            ai.add_css_class("ai-tag")
            row.add_suffix(ai)
        label = subtitles.MATCH_LABELS.get(result.get("match"))
        if label:
            badge = Gtk.Label(label=label, valign=Gtk.Align.CENTER)
            badge.add_css_class("quality-tag")
            if result.get("match") == "exact":
                badge.add_css_class("match-exact")
            row.add_suffix(badge)
        row.state = Gtk.Stack(valign=Gtk.Align.CENTER)
        row.state.add_named(Gtk.Image(icon_name="go-next-symbolic"), "idle")
        row.state.add_named(Adw.Spinner(), "busy")
        row.state.add_named(Gtk.Image(icon_name="object-select-symbolic"), "current")
        row.state.set_visible_child_name("current" if result["id"] == self._current_id else "idle")
        row.add_suffix(row.state)
        return row

    def _on_activated(self, _list, row):
        if self._busy:
            return
        self._busy = True
        row.state.set_visible_child_name("busy")

        def done(error=None):
            self._busy = False
            if error:
                row.state.set_visible_child_name("idle")
                if isinstance(error, (subtitles.NeedsKey, subtitles.QuotaReached)):
                    toast = Adw.Toast(title=str(error), timeout=6)
                    if isinstance(error, subtitles.NeedsKey):
                        toast.set_button_label(_("Voorkeuren"))
                        toast.set_action_name("app.preferences")
                else:
                    toast = Adw.Toast(title=_("Downloaden mislukt: {error}").format(error=describe_error(error)))
                self.toasts.add_toast(toast)
                return
            GLib.idle_add(lambda: self.close() and False)

        self._apply(row.result, done)
