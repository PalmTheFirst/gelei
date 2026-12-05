"""Hue-knop voor in de spelers: aan/uit en bijstellen tijdens het kijken of luisteren."""

from gi.repository import Adw, GLib, Gtk

from . import hue
from .i18n import _

INTENSITY_KEYS = ["subtle", "moderate", "high", "intense"]
_save_ids = {}


def intensity_names():
    return [_("Subtiel"), _("Gemiddeld"), _("Hoog"), _("Intens")]


def save_soon(config):
    """Config opslaan als er even niets meer verandert (schuifbalken geven veel waarden)."""
    key = id(config)
    if _save_ids.get(key):
        GLib.source_remove(_save_ids[key])

    def save():
        _save_ids[key] = 0
        config.save()
        return GLib.SOURCE_REMOVE

    _save_ids[key] = GLib.timeout_add(600, save)


def slider_row(config, key, title, subtitle, lower, upper, step, getter, width=180):
    """Adw-rij met schuifbalk voor een Hue-instelling; de waarde werkt direct door."""
    row = Adw.ActionRow(title=title, subtitle=subtitle or "")
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lower, upper, step)
    scale.set_value(getter())
    scale.set_size_request(width, -1)
    scale.set_valign(Gtk.Align.CENTER)
    scale.set_draw_value(True)
    scale.set_value_pos(Gtk.PositionType.RIGHT)
    scale.set_format_value_func(lambda _s, value: f"{value:.0f}%")
    for mark in (lower, (lower + upper) / 2, upper):
        scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [title])

    def changed(widget):
        hue.settings(config)[key] = int(round(widget.get_value()))
        save_soon(config)

    scale.connect("value-changed", changed)
    row.add_suffix(scale)
    row.scale = scale
    row.refresh = lambda: scale.set_value(getter())
    return row


def click_slider_row(config, key, title, subtitle, lower, upper, step, getter):
    """Rij die alleen de waarde toont; pas na aanklikken verschijnt de schuifbalk (in een popover).

    Zo verandert scrollen door een pagina nooit per ongeluk een instelling.
    """
    row = Adw.ActionRow(title=title, subtitle=subtitle or "", activatable=True)
    value_label = Gtk.Label(valign=Gtk.Align.CENTER)
    value_label.add_css_class("dim-label")
    value_label.add_css_class("numeric")
    row.add_suffix(value_label)
    row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER))

    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lower, upper, step)
    scale.set_size_request(280, -1)
    scale.set_draw_value(True)
    scale.set_value_pos(Gtk.PositionType.RIGHT)
    scale.set_format_value_func(lambda _s, value: f"{value:.0f}%")
    for mark in (lower, (lower + upper) / 2, upper):
        scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6,
                  margin_start=6, margin_end=6)
    heading = Gtk.Label(label=title, xalign=0)
    heading.add_css_class("heading")
    box.append(heading)
    box.append(scale)
    popover = Gtk.Popover(child=box)
    popover.set_parent(value_label)

    def show_value(value):
        value_label.set_label(f"{value:.0f}%")

    def changed(widget):
        value = int(round(widget.get_value()))
        hue.settings(config)[key] = value
        show_value(value)
        save_soon(config)

    def refresh():
        scale.set_value(getter())
        show_value(getter())

    def open_(*_args):
        refresh()
        popover.popup()
        scale.grab_focus()

    scale.connect("value-changed", changed)
    row.connect("activated", open_)
    row.refresh = refresh
    row.popover = popover
    refresh()
    return row


class HueButton(Gtk.MenuButton):
    """kind "video" (film/serie) of "music". Alleen zichtbaar als een bridge gekoppeld is."""

    def __init__(self, config, kind):
        super().__init__(icon_name="display-brightness-symbolic", tooltip_text=_("Philips Hue"))
        self.add_css_class("flat")
        self.config = config
        self.kind = kind
        self._enabled_key = "enabled" if kind == "video" else "music"
        self._updating = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=360)
        title = Gtk.Label(label=_("Philips Hue"), xalign=0, margin_start=6, margin_top=2)
        title.add_css_class("heading")
        box.append(title)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        box.append(rows)

        self.on_row = Adw.SwitchRow(title=_("Lampen meekleuren"),
                                    subtitle=_("Met het beeld") if kind == "video" else _("Met de muziek"))
        self.on_row.connect("notify::active", self._on_toggle, self._enabled_key)
        rows.append(self.on_row)
        self.audio_row = None
        if kind == "video":
            self.audio_row = Adw.SwitchRow(title=_("Reageren op geluid"))
            self.audio_row.connect("notify::active", self._on_toggle, "video_audio")
            rows.append(self.audio_row)
        s = lambda: hue.settings(config)  # noqa: E731
        self.amount_row = slider_row(config, f"{kind}_audio_amount", _("Geluidseffect"), None, 0, 100, 5,
                                     lambda: hue.audio_percent(s(), kind), width=150)
        rows.append(self.amount_row)
        self.brightness_row = slider_row(config, "brightness", _("Helderheid"), None, 10, 100, 5,
                                         lambda: s().get("brightness", 100), width=150)
        rows.append(self.brightness_row)
        self.intensity_row = Adw.ComboRow(title=_("Intensiteit"), model=Gtk.StringList.new(intensity_names()))
        self.intensity_row.connect("notify::selected", self._on_intensity)
        rows.append(self.intensity_row)

        popover = Gtk.Popover(child=box)
        self.set_popover(popover)
        self.connect("notify::active", lambda *_: self.get_active() and self._load())
        self._listener = hue.add_listener(self._on_changed)
        self._load()

    def close(self):
        """Niet meer luisteren naar wijzigingen (aanroepen als de speler sluit)."""
        hue.remove_listener(self._listener)

    def _load(self):
        """Huidige instellingen tonen (ze kunnen in Voorkeuren of de andere speler veranderd zijn)."""
        s = hue.settings(self.config)
        self._updating = True
        self.set_visible(hue.is_configured(self.config))
        self.on_row.set_active(bool(s.get(self._enabled_key)))
        if self.audio_row is not None:
            self.audio_row.set_active(bool(s.get("video_audio")))
        self.amount_row.refresh()
        self.brightness_row.refresh()
        current = s.get("intensity", "moderate")
        self.intensity_row.set_selected(INTENSITY_KEYS.index(current) if current in INTENSITY_KEYS else 1)
        self._updating = False
        self._update_state()

    def _update_state(self):
        on = self.on_row.get_active()
        if self.audio_row is not None:
            self.audio_row.set_sensitive(on)
        self.amount_row.set_sensitive(on and (self.kind == "music" or self.audio_row.get_active()))
        for row in (self.brightness_row, self.intensity_row):
            row.set_sensitive(on)
        # Lampje 'aan' tonen zonder extra tekst.
        if on:
            self.remove_css_class("dim-label")
        else:
            self.add_css_class("dim-label")
        self.set_tooltip_text(_("Philips Hue: aan") if on else _("Philips Hue: uit"))

    def _on_toggle(self, row, _pspec, key):
        if self._updating:
            return
        hue.settings(self.config)[key] = row.get_active()
        self.config.save()
        self._update_state()
        hue.notify()

    def _on_intensity(self, row, _pspec):
        if self._updating:
            return
        hue.settings(self.config)["intensity"] = INTENSITY_KEYS[row.get_selected()]
        save_soon(self.config)

    def _on_changed(self):
        if not self._updating and not self.get_active():
            self._load()
