"""Uitgelichte films en series bovenaan Start: grote, wisselende banners."""

from gi.repository import Adw, GLib, Gtk, Pango

from .i18n import _, decimal_sep
from .player import start_ticks_for
from .widgets import Banner

INTERVAL = 9  # seconden per banner
BANNER_HEIGHT = 470          # minimale hoogte; groeit mee met de breedte:
BANNER_RATIO = 0.40          # hoogte = breedte × 0,40 (bij 1280 px breed ≈ 510 px)
BANNER_MAX = 900
BANNER_WINDOW_FRACTION = 0.72  # nooit hoger dan 72 % van het venster (de rijen eronder blijven zichtbaar)
# Overzicht bovenaan Films/Series: lager, zodat er ruimte blijft voor de posters.
PREVIEW_MIN, PREVIEW_RATIO, PREVIEW_MAX, PREVIEW_WINDOW_FRACTION = 300, 0.28, 560, 0.45


def backdrop_url(client, item, width=1920):
    tags = item.get("BackdropImageTags") or []
    if tags:
        return client.image_url(item["Id"], "Backdrop", tags[0], width, None, 0)
    return None


def hero_candidates(items, limit=6):
    """Films en series met een achtergrondafbeelding, zonder dubbelen."""
    seen, result = set(), []
    for item in items:
        if item.get("Type") in ("Movie", "Series") and item.get("BackdropImageTags") and item["Id"] not in seen:
            seen.add(item["Id"])
            result.append(item)
    return result[:limit]


class HeroCarousel(Adw.BreakpointBin):
    def __init__(self, win, items, on_page=None):
        super().__init__(width_request=300, height_request=BANNER_HEIGHT)
        self.add_css_class("hero")
        # Smalle vensters: minder marge, geen pijlen, kleinere titel.
        self.narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 620sp"))
        self.add_breakpoint(self.narrow)
        self.overlay = Gtk.Overlay()
        self.set_child(self.overlay)
        self.win = win
        self.items = items
        self._on_page = on_page
        self._timer = 0
        self._hovered = False

        self.carousel = Adw.Carousel(allow_scroll_wheel=False, allow_long_swipes=False, reveal_duration=0)
        for item in items:
            self.carousel.append(self._page(item))
        self.overlay.set_child(self.carousel)

        dots = Adw.CarouselIndicatorLines(carousel=self.carousel, halign=Gtk.Align.END,
                                          valign=Gtk.Align.END, margin_end=28, margin_bottom=40)
        dots.set_visible(len(items) > 1)
        self.overlay.add_overlay(dots)
        self.narrow.add_setter(dots, "margin-end", 16)
        self.narrow.add_setter(dots, "margin-bottom", 12)

        for direction, icon, halign in ((-1, "go-previous-symbolic", Gtk.Align.START),
                                        (1, "go-next-symbolic", Gtk.Align.END)):
            button = Gtk.Button(icon_name=icon, halign=halign, valign=Gtk.Align.CENTER,
                                margin_start=12, margin_end=12, visible=len(items) > 1)
            button.add_css_class("circular")
            button.add_css_class("osd")
            button.add_css_class("hero-arrow")
            button.add_css_class("hero-arrow-prev" if direction < 0 else "hero-arrow-next")
            button.connect("clicked", lambda _b, d=direction: self._step(d))
            self.overlay.add_overlay(button)
            if len(items) > 1:
                self.narrow.add_setter(button, "visible", False)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_: self._set_hovered(True))
        motion.connect("leave", lambda *_: self._set_hovered(False))
        self.add_controller(motion)

        self.carousel.connect("page-changed", lambda _c, index: self._changed(index))
        self.connect("map", lambda *_: self._start())
        self.connect("unmap", lambda *_: self._stop())
        GLib.idle_add(lambda: self._changed(0) or False)

    def _page(self, item):
        client = self.win.client
        overlay = Gtk.Overlay(hexpand=True)
        banner = Banner(BANNER_HEIGHT, fade=True, side_fade=True, ratio=BANNER_RATIO,
                        max_height=BANNER_MAX, window_fraction=BANNER_WINDOW_FRACTION,
                        on_resize=self._set_height)
        banner.set_url(backdrop_url(client, item))
        overlay.set_child(banner)

        info, title, overview = item_info(self.win, item)
        info.set_margin_start(68)
        info.set_margin_end(68)
        info.set_margin_bottom(36)
        for prop, value in (("margin-start", 18), ("margin-end", 18), ("margin-bottom", 28)):
            self.narrow.add_setter(info, prop, value)
        self.narrow.connect("apply", lambda *_: title.add_css_class("hero-title-small"))
        self.narrow.connect("unapply", lambda *_: title.remove_css_class("hero-title-small"))
        if overview is not None:
            self.narrow.add_setter(overview, "lines", 2)
        overlay.add_overlay(info)
        return overlay

    def _set_height(self, height):
        """De carrousel geeft geen hoogte-voor-breedte door; de banner meldt zijn gewenste hoogte."""
        height = max(BANNER_HEIGHT, int(height))
        if self.get_size_request()[1] != height:
            self.set_size_request(300, height)

    # ------------------------------------------------------------- wisselen

    def _changed(self, index):
        if self._on_page and 0 <= index < len(self.items):
            self._on_page(self.items[index])
        self._restart_timer()

    def _step(self, direction):
        n = self.carousel.get_n_pages()
        if n < 2:
            return
        index = (round(self.carousel.get_position()) + direction) % n
        self.carousel.scroll_to(self.carousel.get_nth_page(index), True)

    def _set_hovered(self, hovered):
        self._hovered = hovered
        if hovered:
            self.add_css_class("hero-hovered")
        else:
            self.remove_css_class("hero-hovered")

    def _start(self):
        self._restart_timer()

    def _stop(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _restart_timer(self):
        self._stop()
        if len(self.items) > 1 and self.get_mapped():
            self._timer = GLib.timeout_add_seconds(INTERVAL, self._advance)

    def _advance(self):
        self._timer = 0
        if not self._hovered:
            self._step(1)
        else:
            self._restart_timer()
        return GLib.SOURCE_REMOVE


class SelectionPreview(Gtk.Overlay):
    """Overzicht van de geselecteerde film/serie bovenaan een bibliotheekpagina (in de stijl van
    de banner op Start). De afbeelding vloeit over en de tekst wisselt met een korte overgang."""

    def __init__(self, win):
        super().__init__(hexpand=True)
        self.add_css_class("hero")
        self.win = win
        self.item_id = None
        self.banner = Banner(PREVIEW_MIN, fade=True, side_fade=True, ratio=PREVIEW_RATIO, max_height=PREVIEW_MAX,
                             window_fraction=PREVIEW_WINDOW_FRACTION)
        self.set_child(self.banner)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260,
                               halign=Gtk.Align.START, valign=Gtk.Align.END, margin_start=40, margin_end=40,
                               margin_bottom=24, vhomogeneous=False, hhomogeneous=False, interpolate_size=True)
        self.add_overlay(self.stack)

    def show_item(self, item):
        if not item or item.get("Id") == self.item_id:
            return
        self.item_id = item.get("Id")
        client = self.win.client
        url = backdrop_url(client, item)
        if url:
            self.banner.set_url(url)
        else:
            # Geen achtergrond: wazige poster, zodat er toch kleur en sfeer is.
            tag = (item.get("ImageTags") or {}).get("Primary")
            self.banner.set_url(client.image_url(item["Id"], "Primary", tag, 400, None) if tag else None, blur=True)
        info, _title, _overview = item_info(self.win, item, title_class="preview-title", overview_lines=3)
        old = self.stack.get_visible_child()
        self.stack.add_child(info)
        self.stack.set_visible_child(info)
        if old is not None:
            GLib.timeout_add(400, lambda: (old.get_parent() is self.stack and self.stack.remove(old))
                             or GLib.SOURCE_REMOVE)


def item_info(win, item, title_class="hero-title", overview_lines=3):
    """Chips, titel, beschrijving en knoppen (Afspelen / Meer info) voor een film of serie.
    Geeft (box, titel-label, beschrijving-label of None)."""
    info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.START,
                   valign=Gtk.Align.END)
    kinds = {"Series": _("SERIE"), "BoxSet": _("COLLECTIE")}
    chips = Gtk.Box(spacing=6)
    chips.append(_chip(kinds.get(item.get("Type"), _("FILM")), "accent-chip"))
    if item.get("ProductionYear"):
        chips.append(_chip(str(item["ProductionYear"])))
    if item.get("OfficialRating"):
        chips.append(_chip(item["OfficialRating"]))
    if item.get("CommunityRating"):
        chips.append(_chip(f"★ {item['CommunityRating']:.1f}".replace(".", decimal_sep()), "rating-chip"))
    info.append(chips)

    title = Gtk.Label(label=item.get("Name") or "", xalign=0, wrap=True, max_width_chars=28, lines=2,
                      ellipsize=Pango.EllipsizeMode.END)
    title.add_css_class(title_class)
    info.append(title)
    overview = None
    if item.get("Overview"):
        overview = Gtk.Label(label=item["Overview"], xalign=0, wrap=True, lines=overview_lines,
                             max_width_chars=64, ellipsize=Pango.EllipsizeMode.END)
        overview.add_css_class("hero-overview")
        info.append(overview)

    buttons = Adw.WrapBox(child_spacing=10, line_spacing=8, margin_top=8)
    if item.get("Type") in ("Movie", "Series", "Episode", "Video"):
        resume = start_ticks_for(item)
        play = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic",
                                                  label=_("Verder kijken") if resume else _("Afspelen")))
        play.add_css_class("pill")
        play.add_css_class("suggested-action")
        play.connect("clicked", lambda *_: win.play(item))
        buttons.append(play)
    more_content = Adw.ButtonContent(icon_name="help-about-symbolic", label=_("Meer info"), can_shrink=True)
    more = Gtk.Button(child=more_content)
    more.add_css_class("pill")
    more.add_css_class("glass")
    more.connect("clicked", lambda *_: win.open_item(item))
    buttons.append(more)
    info.append(buttons)
    return info, title, overview


def _chip(text, css=None):
    label = Gtk.Label(label=text)
    label.add_css_class("meta-chip")
    if css:
        label.add_css_class(css)
    return label
