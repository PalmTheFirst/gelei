from gi.repository import Adw, Gtk

from . import APP_ID
from .api import AuthError, JellyfinClient
from .i18n import _
from .utils import describe_error, run_async


class LoginPage(Adw.NavigationPage):
    def __init__(self, win):
        super().__init__(title=_("Inloggen"), tag="login")
        self.win = win

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_title=False)
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=win.login_menu(), primary=True)
        header.pack_end(menu)
        toolbar.add_top_bar(header)

        status = Adw.StatusPage(icon_name=APP_ID, title=_("Welkom bij Gelei"),
                                description=_("Log in op je Jellyfin-server om je films en series te kijken."))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)

        group = Adw.PreferencesGroup()
        self.server_row = Adw.EntryRow(title=_("Serveradres"), input_purpose=Gtk.InputPurpose.URL)
        self.server_row.set_text(win.config.get("server") or "")
        self.user_row = Adw.EntryRow(title=_("Gebruikersnaam"))
        self.user_row.set_text(win.config.get("username") or "")
        self.pass_row = Adw.PasswordEntryRow(title=_("Wachtwoord"))
        for row in (self.server_row, self.user_row, self.pass_row):
            group.add(row)
        self.server_row.connect("entry-activated", lambda *_: self.user_row.grab_focus())
        self.user_row.connect("entry-activated", lambda *_: self.pass_row.grab_focus())
        self.pass_row.connect("entry-activated", lambda *_: self._login())
        for row in (self.server_row, self.user_row, self.pass_row):
            row.set_show_apply_button(False)
        group.set_description(_("Serveradres bijvoorbeeld 192.168.1.10:8096 of https://jellyfin.example.nl"))
        box.append(group)

        self.error_label = Gtk.Label(wrap=True, visible=False, justify=Gtk.Justification.CENTER)
        self.error_label.add_css_class("error")
        box.append(self.error_label)

        content = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.spinner = Adw.Spinner(visible=False)
        content.append(self.spinner)
        content.append(Gtk.Label(label=_("Inloggen")))
        self.button = Gtk.Button(child=content, halign=Gtk.Align.CENTER)
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda *_: self._login())
        box.append(self.button)

        status.set_child(Adw.Clamp(maximum_size=420, child=box))
        toolbar.set_content(status)
        self.set_child(toolbar)
        self.connect("shown", lambda *_: self._focus_first_empty())

    def _focus_first_empty(self):
        for row in (self.server_row, self.user_row, self.pass_row):
            if not row.get_text():
                row.grab_focus()
                return
        self.pass_row.grab_focus()

    def _set_busy(self, busy):
        self.spinner.set_visible(busy)
        for w in (self.button, self.server_row, self.user_row, self.pass_row):
            w.set_sensitive(not busy)

    def _login(self):
        server = self.server_row.get_text().strip()
        username = self.user_row.get_text().strip()
        password = self.pass_row.get_text()
        if not server or not username:
            self._show_error(_("Vul een serveradres en gebruikersnaam in."))
            return
        self.error_label.set_visible(False)
        self._set_busy(True)
        device_id = self.win.config.device_id()

        def work():
            client, info = JellyfinClient.discover(server, device_id)
            client.authenticate(username, password)
            return client, info

        run_async(work, on_done=self._on_success, on_error=self._on_error)

    def _on_success(self, result):
        client, info = result
        self._set_busy(False)
        self.win.login_success(client, self.user_row.get_text().strip(), info)

    def _on_error(self, e):
        self._set_busy(False)
        if isinstance(e, AuthError):
            self._show_error(_("Gebruikersnaam of wachtwoord is onjuist."))
        else:
            self._show_error(describe_error(e))

    def _show_error(self, message):
        self.error_label.set_label(message)
        self.error_label.set_visible(True)
