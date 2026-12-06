import os

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, VERSION
from .config import Config
from .i18n import _
from .utils import shutdown_pools

HERE = os.path.dirname(os.path.abspath(__file__))

SHORTCUTS = [
    (_("Algemeen"), [("<Control>f", _("Zoeken")), ("<Control>p", _("Speelt nu-paneel")), ("<Control>l", _("Songtekst")),
                  ("<Control>comma", _("Voorkeuren")), ("<Control>q", _("Afsluiten")), ("<Alt>Left", _("Terug"))]),
    (_("Speler"), [("space", _("Afspelen/pauzeren")), ("Left", _("10 seconden terug")),
                ("Right", _("10 seconden vooruit")), ("Up", _("Volume omhoog")), ("Down", _("Volume omlaag")),
                ("m", _("Geluid aan/uit")), ("i", _("Metadata en kwaliteit")), ("f", _("Volledig scherm")),
                ("g", _("Ondertitels eerder")), ("h", _("Ondertitels later")),
                ("bracketleft", _("Geluid eerder")), ("bracketright", _("Geluid later")),
                ("Escape", _("Volledig scherm verlaten / terug"))]),
]


class GeleiApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.config = Config()

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ID)

        display = Gdk.Display.get_default()
        assert display is not None  # the application has opened its display by now
        css = Gtk.CssProvider()
        css.load_from_path(os.path.join(HERE, "style.css"))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        # Pictogram vinden als de app vanuit de bronmap draait.
        icons = os.path.join(os.path.dirname(HERE), "data", "icons")
        if os.path.isdir(icons):
            Gtk.IconTheme.get_for_display(display).add_search_path(icons)

        for name, callback, accels in (
            ("quit", lambda *_: self._quit(), ["<Control>q"]),
            ("about", self._on_about, []),
            ("logout", self._on_logout, []),
            ("shortcuts", self._on_shortcuts, ["<Control>question"]),
            ("preferences", self._on_preferences, ["<Control>comma"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

        web_info = Gio.SimpleAction.new_stateful("web-info", None,
                                                 GLib.Variant("b", self.config.get("web_info", True)))
        web_info.connect("change-state", self._on_web_info)
        self.add_action(web_info)
        lyrics = Gio.SimpleAction.new_stateful("online-lyrics", None,
                                               GLib.Variant("b", self.config.get("online_lyrics", True)))
        lyrics.connect("change-state", self._on_online_lyrics)
        self.add_action(lyrics)

        from .preferences import load_wikimedia_login
        load_wikimedia_login(self)

    def do_activate(self):
        from .window import GeleiWindow

        win = self.props.active_window or GeleiWindow(self)
        win.present()

    def _quit(self):
        # Vensters netjes sluiten zodat afspelen gestopt en gerapporteerd wordt.
        for win in self.get_windows():
            win.close()
        self.quit()

    def do_shutdown(self):
        for win in self.get_windows():
            if hasattr(win, "cleanup"):
                win.cleanup()
        shutdown_pools()
        Adw.Application.do_shutdown(self)

    def _on_about(self, *_args):
        about = Adw.AboutDialog(
            application_name="Gelei",
            application_icon=APP_ID,
            version=VERSION,
            comments=_("Kijk films en series van je Jellyfin-server, in GNOME-stijl."),
            license_type=Gtk.License.GPL_3_0,
        )
        about.present(self.props.active_window)

    def _on_web_info(self, action, value):
        action.set_state(value)
        self.config["web_info"] = value.get_boolean()
        self.config.save()
        self.web_info_changed()

    def _on_online_lyrics(self, action, value):
        action.set_state(value)
        self.config["online_lyrics"] = value.get_boolean()
        self.config.save()
        for win in self.get_windows():
            if hasattr(win, "lyrics_setting_changed"):
                win.lyrics_setting_changed()

    def web_info_changed(self):
        for win in self.get_windows():
            if hasattr(win, "web_info_changed"):
                win.web_info_changed()

    def _on_preferences(self, *_):
        from .preferences import PreferencesDialog

        PreferencesDialog(self).present(self.props.active_window)

    def _on_logout(self, *_):
        win = self.props.active_window
        if win:
            win.logout()

    def _on_shortcuts(self, *_):
        dialog = Adw.ShortcutsDialog()
        for title, items in SHORTCUTS:
            section = Adw.ShortcutsSection(title=title)
            for accel, label in items:
                section.add(Adw.ShortcutsItem(title=label, accelerator=accel))
            dialog.add(section)
        dialog.present(self.props.active_window)
