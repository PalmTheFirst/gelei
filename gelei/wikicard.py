"""Kaart met achtergrondinformatie van Wikipedia (zie webinfo.py)."""

from gi.repository import Adw, GLib, Gtk, Pango

from . import i18n, webinfo
from .i18n import _
from .utils import run_async


def web_info_enabled(win):
    return win.config.get("web_info", True)


def _markup_paragraphs(paragraphs):
    parts = []
    for p in paragraphs:
        if p.startswith("§"):
            parts.append(f"<b>{GLib.markup_escape_text(p[1:])}</b>")
        else:
            parts.append(GLib.markup_escape_text(p))
    return "\n\n".join(parts)


class WikiCard(Gtk.Box):
    """Titel, ingekorte samenvatting, 'Meer lezen' met de achtergrondsecties en een bronlink.

    load(func, *args) haalt de informatie op de achtergrond op; zonder resultaat verbergt
    de kaart zich (of toont empty_text als die is opgegeven).
    """

    def __init__(self, title, collapsed_lines=5, empty_text=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, visible=False)
        self.add_css_class("card")
        self.add_css_class("wiki-card")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self._lines = collapsed_lines
        self._empty_text = empty_text
        self._gen = 0
        self._retry_id = 0
        self._expanded = False
        self._summary = []

        self.header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self.header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=16, margin_end=16,
                       margin_top=14, margin_bottom=8)
        self.title = Gtk.Label(label=title, xalign=0, wrap=True)
        self.title.add_css_class("heading")
        body.append(self.title)

        self.spinner = Gtk.Box(spacing=8)
        spin = Adw.Spinner(width_request=16, height_request=16)
        self.spinner.append(spin)
        loading = Gtk.Label(label=_("Informatie ophalen…"), xalign=0)
        loading.add_css_class("dim-label")
        self.spinner.append(loading)
        body.append(self.spinner)

        self.summary = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 ellipsize=Pango.EllipsizeMode.END, lines=collapsed_lines,
                                 selectable=False)
        self.summary.add_css_class("wiki-text")
        body.append(self.summary)

        self.sections = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.sections_revealer = Gtk.Revealer(
            child=self.sections,
            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
            transition_duration=300,
            reveal_child=False,
        )
        body.append(self.sections_revealer)

        footer = Gtk.Box(spacing=6, margin_bottom=4)
        more_box = Gtk.Box(spacing=6)
        self._more_label = Gtk.Label(label=_("Meer lezen"))
        self._more_chevron = Gtk.Image(icon_name="pan-down-symbolic")
        self._more_chevron.add_css_class("wiki-chevron")
        more_box.append(self._more_label)
        more_box.append(self._more_chevron)
        self.more = Gtk.Button(child=more_box, halign=Gtk.Align.START, visible=False)
        self.more.add_css_class("flat")
        self.more.add_css_class("wiki-more")
        self.more.connect("clicked", lambda *_: self._toggle())
        footer.append(self.more)
        self.login = Gtk.Button(label=_("Inloggen bij Wikipedia"), halign=Gtk.Align.START, visible=False,
                                action_name="app.preferences",
                                tooltip_text=_("Met een eigen Wikimedia-account gelden ruimere limieten"))
        self.login.add_css_class("flat")
        self.login.add_css_class("wiki-more")
        footer.append(self.login)
        footer.append(Gtk.Box(hexpand=True))
        self.source = Gtk.LinkButton(label="Wikipedia", visible=False)
        self.source.add_css_class("wiki-source")
        footer.append(self.source)
        self.footer = footer
        body.append(footer)
        self.append(body)

    # --------------------------------------------------------------- laden

    def clear(self):
        self._gen += 1
        self._cancel_retry()
        self.set_visible(False)

    def load(self, func, *args):
        self._gen += 1
        gen = self._gen
        self._cancel_retry()
        self._expanded = False
        self.set_visible(True)
        self.spinner.set_visible(True)
        self.summary.set_visible(False)
        self.sections_revealer.set_reveal_child(False)
        self.more.set_visible(False)
        self.source.set_visible(False)
        self.login.set_visible(False)

        def failed(e):
            if gen != self._gen:
                return
            if isinstance(e, webinfo.RateLimited):
                self._show_message(_("Wikipedia vraagt even geduld; opnieuw proberen over {retry_after} s…").format(
                        retry_after=e.retry_after))
                self.login.set_visible(not webinfo.logged_in())
                self._retry_id = GLib.timeout_add_seconds(e.retry_after + 1, self._retry, gen, func, args)
            elif self._empty_text:
                self._show_message(_("Kon geen informatie ophalen (geen verbinding?)."))
            else:
                self.set_visible(False)

        run_async(func, *args, on_done=lambda info: gen == self._gen and self._show(info), on_error=failed)

    def _retry(self, gen, func, args):
        self._retry_id = 0
        if gen == self._gen and self.get_mapped():
            self.load(func, *args)
        return GLib.SOURCE_REMOVE

    def _cancel_retry(self):
        if self._retry_id:
            GLib.source_remove(self._retry_id)
            self._retry_id = 0

    def _show_message(self, text):
        self.spinner.set_visible(False)
        self.summary.set_lines(-1)
        self.summary.set_ellipsize(Pango.EllipsizeMode.NONE)
        self.summary.set_markup(f"<i>{GLib.markup_escape_text(text)}</i>")
        self.summary.set_visible(True)

    def _show(self, info):
        self.spinner.set_visible(False)
        if not info:
            if self._empty_text:
                self._show_message(self._empty_text)
            else:
                self.set_visible(False)
            return
        self._summary = info["summary"]
        self.summary.set_visible(True)

        child = self.sections.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.sections.remove(child)
            child = nxt
        for section in info.get("sections") or []:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            heading = Gtk.Label(label=section["title"], xalign=0, wrap=True)
            heading.add_css_class("wiki-section-title")
            box.append(heading)
            text = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
            text.set_markup(_markup_paragraphs(section["paragraphs"]))
            text.add_css_class("wiki-text")
            box.append(text)
            self.sections.append(box)

        language = info.get("language")
        self.source.set_label(f"Wikipedia ({language})" if language and info.get("lang") != i18n.current_language
                              else "Wikipedia")
        self.source.set_uri(info.get("url") or "https://wikipedia.org")
        self.source.set_tooltip_text(info.get("title"))
        self.source.set_visible(True)
        self._expanded = False
        self._apply_expanded()
        # 'Meer lezen' alleen als er iets in te klappen valt.
        has_more = bool(info.get("sections")) or len(self._summary) > 1
        self.more.set_visible(has_more)
        if not has_more:
            # Eén alinea: alleen 'Meer lezen' als die echt is afgekapt.
            GLib.idle_add(self._update_more_button, self._gen)

    def _update_more_button(self, gen):
        if gen == self._gen:
            layout = self.summary.get_layout()
            self.more.set_visible(bool(layout and layout.is_ellipsized()) or self._expanded)
        return GLib.SOURCE_REMOVE

    def _toggle(self):
        self._expanded = not self._expanded
        self._apply_expanded()

    def _apply_expanded(self):
        expanded = self._expanded
        # Pango beperkt regels per alinea; ingeklapt dus alleen de eerste alinea tonen.
        self.summary.set_markup(_markup_paragraphs(self._summary if expanded else self._summary[:1]))
        self.summary.set_lines(-1 if expanded else self._lines)
        self.summary.set_ellipsize(Pango.EllipsizeMode.NONE if expanded else Pango.EllipsizeMode.END)
        self.summary.set_selectable(expanded)
        has_sections = self.sections.get_first_child() is not None
        self.sections_revealer.set_reveal_child(expanded and has_sections)
        self._more_label.set_label(_("Minder") if expanded else _("Meer lezen"))
        if expanded:
            self._more_chevron.add_css_class("expanded")
        else:
            self._more_chevron.remove_css_class("expanded")
