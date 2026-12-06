"""Voorkeuren: online informatie (Wikipedia, songteksten) en inloggen bij Wikimedia."""

from gi.repository import Adw, GLib, Gtk

from . import artwork, hue, i18n, secretstore, subtitles, suggestions, webinfo
from .i18n import _, pgettext
from .utils import run_async

TOKEN_KIND = "wikimedia-token"
OS_KEY_KIND = "opensubtitles-key"
OS_PASSWORD_KIND = "opensubtitles-password"


def load_wikimedia_login(app):
    """Bij het opstarten: token uit de sleutelbos en contact uit de config doorgeven."""
    config = app.config
    webinfo.configure(contact=config.get("wikimedia_contact", ""))
    artwork.enabled = config.get("online_artwork", True)
    suggestions.enabled = config.get("music_suggestions", True)

    def done(token):
        if token:
            webinfo.configure(token=token)

    run_async(secretstore.lookup, config, TOKEN_KIND, on_done=done, on_error=lambda e: None)

    # OpenSubtitles.com: sleutel en wachtwoord uit de sleutelbos, gebruikersnaam uit de config.
    def os_lookup():
        return secretstore.lookup(config, OS_KEY_KIND), secretstore.lookup(config, OS_PASSWORD_KIND)

    def os_done(values):
        key, password = values
        if key:
            subtitles.configure_opensubtitles(api_key=key, username=config.get("opensubtitles_user") or "",
                                              password=password or "")

    run_async(os_lookup, on_done=os_done, on_error=lambda e: None)
    run_async(hue.load, config, on_error=lambda e: None)


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, app):
        super().__init__(title=_("Voorkeuren"), search_enabled=False)
        self.app = app
        self.config = app.config

        self.add(self._general_page())
        self.add(self._playback_page())
        from .huesettings import HuePage

        self.add(HuePage(self))
        page = Adw.PreferencesPage(title=_("Online"), icon_name="web-browser-symbolic")
        self.add(page)

        # ----------------------------------------------------- informatie
        info = Adw.PreferencesGroup(
            title=_("Online informatie"),
            description=_("Gelei stuurt alleen de titel, artiest en ID's van wat je bekijkt of beluistert."))
        page.add(info)
        self.web_row = self._action_switch(
            "web-info", _("Achtergrondinformatie van Wikipedia"),
            _("Over nummers, albums, artiesten, films en series"))
        info.add(self.web_row)
        self.lyrics_row = self._action_switch(
            "online-lyrics", _("Songteksten online zoeken"),
            _("Via LRCLIB als je Jellyfin-server zelf geen songtekst heeft"))
        info.add(self.lyrics_row)
        art = Adw.SwitchRow(title=_("Ontbrekende hoezen en artiestfoto's zoeken"),
                            subtitle=_("Via Cover Art Archive, Deezer en iTunes als je server er geen heeft"),
                            active=self.config.get("online_artwork", True))

        def on_art(row, _pspec):
            self.config["online_artwork"] = artwork.enabled = row.get_active()
            self.config.save()
        art.connect("notify::active", on_art)
        info.add(art)
        suggest = Adw.SwitchRow(title=_("Muzieksuggesties"),
                                subtitle=_("Vergelijkbare artiesten via Deezer, op basis van wat je luistert"),
                                active=self.config.get("music_suggestions", True))

        def on_suggest(row, _pspec):
            self.config["music_suggestions"] = suggestions.enabled = row.get_active()
            self.config.save()
        suggest.connect("notify::active", on_suggest)
        info.add(suggest)

        # ------------------------------------------------------- account
        account = Adw.PreferencesGroup(
            title=_("Wikipedia-account"),
            description=(_("Wikimedia geeft apps zonder account maar een paar verzoeken per minuut, "
                         "waardoor informatie soms even op zich laat wachten. Met je eigen, gratis "
                         "Wikimedia-account krijgt Gelei veel meer ruimte. Het token heeft alleen "
                         "leesrechten nodig en wordt in de sleutelbos van GNOME bewaard.")))
        page.add(account)

        self.status_row = Adw.ActionRow()
        self.status_icon = Gtk.Image(icon_name="avatar-default-symbolic")
        self.status_row.add_prefix(self.status_icon)
        self.logout_button = Gtk.Button(label=_("Uitloggen"), valign=Gtk.Align.CENTER)
        self.logout_button.add_css_class("destructive-action")
        self.logout_button.connect("clicked", self._on_logout)
        self.status_row.add_suffix(self.logout_button)
        account.add(self.status_row)

        self.login_expander = Adw.ExpanderRow(title=_("Inloggen met een toegangstoken"),
                                              subtitle=_("Eenmalig, duurt ongeveer een minuut"))
        step1 = Adw.ActionRow(
            title=_("1. Maak een persoonlijk token aan"),
            subtitle=(_("Log in op Wikimedia, vul een naam in (bijv. ‘Gelei’), vink "
                      "‘Alleen voor mezelf’ (owner-only) aan en bevestig. Extra rechten zijn niet nodig.")))
        step1.set_subtitle_lines(0)
        open_button = Gtk.Button(icon_name="adw-external-link-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text=_("Openen in de browser"))
        open_button.add_css_class("flat")
        open_button.connect("clicked", lambda *_: self._open_token_page())
        step1.add_suffix(open_button)
        step1.set_activatable_widget(open_button)
        self.login_expander.add_row(step1)

        self.token_row = Adw.PasswordEntryRow(title=_("2. Plak het toegangstoken (access token)"),
                                              show_apply_button=True)
        self.token_row.connect("apply", self._on_token_apply)
        self.login_expander.add_row(self.token_row)
        account.add(self.login_expander)

        contact = Adw.PreferencesGroup(
            title=_("Contact (optioneel)"),
            description=(_("Wikimedia vraagt apps om contactgegevens mee te sturen, zodat ze je kunnen "
                         "bereiken als er iets misgaat. Dit gaat alleen naar Wikimedia en LRCLIB.")))
        page.add(contact)
        self.contact_row = Adw.EntryRow(title=_("E-mailadres of website"), show_apply_button=True,
                                        text=self.config.get("wikimedia_contact", ""))
        self.contact_row.connect("apply", self._on_contact_apply)
        contact.add(self.contact_row)

        self._update_status()

    def _general_page(self):
        page = Adw.PreferencesPage(title=_("Algemeen"), icon_name="preferences-system-symbolic")
        group = Adw.PreferencesGroup(title=_("Taal"))
        page.add(group)
        codes = [""] + [code for code, _name in i18n.LANGUAGES]
        # Taalnamen in hun eigen taal, zodat je altijd je eigen taal terugvindt.
        names = [_("Systeemstandaard")] + [name for _code, name in i18n.LANGUAGES]
        row = Adw.ComboRow(title=_("Taal van Gelei"), subtitle=_("Wordt gebruikt na herstarten"),
                           model=Gtk.StringList.new(names))
        current = self.config.get("language", "")
        row.set_selected(codes.index(current) if current in codes else 0)

        def on_language(row, _pspec):
            self.config["language"] = codes[row.get_selected()]
            self.config.save()
            self.add_toast(Adw.Toast(title=_("Herstart Gelei om de nieuwe taal te gebruiken")))
        row.connect("notify::selected", on_language)
        group.add(row)
        return page

    def _playback_page(self):
        page = Adw.PreferencesPage(title=pgettext("kop", "Afspelen"), icon_name="media-playback-start-symbolic")
        group = Adw.PreferencesGroup(
            title=_("Ondertitels"),
            description=(_("Heeft een film of aflevering geen ondertitels in je taal, dan zoekt Gelei ze "
                         "online (via je Jellyfin-server als je dat mag, en op OpenSubtitles.org en .com). "
                         "Een ondertitel die bij jouw bestand past wordt meteen gebruikt; anders kun "
                         "je kiezen. Timing bijstellen in de speler met G en H.")))
        page.add(group)
        codes = list(subtitles.LANGUAGES)
        lang = Adw.ComboRow(title=_("Taal"), model=Gtk.StringList.new([subtitles.language_name(c) for c in codes]))
        current = self.config.get("subtitle_lang", subtitles.default_language())
        lang.set_selected(codes.index(current) if current in codes else 0)

        def on_lang(row, _pspec):
            self.config["subtitle_lang"] = codes[row.get_selected()]
            self.config.save()
        lang.connect("notify::selected", on_lang)
        group.add(lang)

        auto = Adw.SwitchRow(title=_("Automatisch zoeken en toevoegen"),
                             subtitle=_("Bij films en afleveringen zonder ondertitels in deze taal"),
                             active=self.config.get("auto_subtitles", True))

        def on_auto(row, _pspec):
            self.config["auto_subtitles"] = row.get_active()
            self.config.save()
        auto.connect("notify::active", on_auto)
        group.add(auto)
        page.add(self._opensubtitles_group())
        return page

    def _opensubtitles_group(self):
        group = Adw.PreferencesGroup(
            title=_("OpenSubtitles.com (optioneel)"),
            description=(_("Voor nieuwe films staan de meeste ondertitels (ook AI-vertalingen) op "
                         "OpenSubtitles.com. Zoeken werkt zonder meer; om te downloaden is een eigen, "
                         "gratis API-sleutel nodig. Met een gratis account mag je meer per dag downloaden. "
                         "Sleutel en wachtwoord worden in de sleutelbos van GNOME bewaard.")))
        self.os_status = Adw.ActionRow()
        self.os_status_icon = Gtk.Image()
        self.os_status.add_prefix(self.os_status_icon)
        self.os_forget = Gtk.Button(label=_("Verwijderen"), valign=Gtk.Align.CENTER)
        self.os_forget.add_css_class("destructive-action")
        self.os_forget.connect("clicked", self._on_os_forget)
        self.os_status.add_suffix(self.os_forget)
        group.add(self.os_status)

        key_help = Adw.ActionRow(
            title=_("Sleutel aanmaken"),
            subtitle=(_("Maak een gratis account op opensubtitles.com, ga naar ‘API consumers’ en maak "
                      "een nieuwe consumer aan (bijv. ‘Gelei’). Kopieer de API-sleutel.")))
        key_help.set_subtitle_lines(0)
        open_button = Gtk.Button(icon_name="adw-external-link-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text=_("Openen in de browser"))
        open_button.add_css_class("flat")
        open_button.connect("clicked", lambda *_: Gtk.UriLauncher.new(subtitles.OSCOM_KEY_URL).launch(
            self._parent_window(), None, None))
        key_help.add_suffix(open_button)
        key_help.set_activatable_widget(open_button)
        group.add(key_help)

        self.os_key = Adw.PasswordEntryRow(title=_("API-sleutel"))
        self.os_user = Adw.EntryRow(title=_("Gebruikersnaam (optioneel)"),
                                    text=self.config.get("opensubtitles_user", ""))
        self.os_password = Adw.PasswordEntryRow(title=_("Wachtwoord (optioneel)"))
        for row in (self.os_key, self.os_user, self.os_password):
            group.add(row)
        save = Adw.ButtonRow(title=_("Opslaan en controleren"))
        save.add_css_class("suggested-action")
        save.connect("activated", self._on_os_save)
        self.os_save = save
        group.add(save)
        self._update_os_status()
        return group

    def _update_os_status(self, text=None):
        configured = subtitles.opensubtitles_configured()
        user = self.config.get("opensubtitles_user")
        if configured:
            self.os_status.set_title(text or (_("Ingesteld · ingelogd als {user}").format(
                    user=user) if user else _("Ingesteld (zonder account)")))
            self.os_status.set_subtitle(_("Ondertitels van OpenSubtitles.com kunnen worden gedownload"))
            self.os_status_icon.set_from_icon_name("emblem-ok-symbolic")
            self.os_status_icon.add_css_class("success")
        else:
            self.os_status.set_title(_("Niet ingesteld"))
            self.os_status.set_subtitle(_("Ondertitels van OpenSubtitles.com worden wel getoond, maar niet gedownload"))
            self.os_status_icon.set_from_icon_name("dialog-information-symbolic")
            self.os_status_icon.remove_css_class("success")
        self.os_forget.set_visible(configured)

    def _on_os_save(self, *_args):
        key = self.os_key.get_text().strip()
        user = self.os_user.get_text().strip()
        password = self.os_password.get_text()
        if not key and not subtitles.opensubtitles_configured():
            self.add_toast(Adw.Toast(title=_("Vul eerst je API-sleutel in")))
            return
        if user and not password:
            self.add_toast(Adw.Toast(title=_("Vul ook je wachtwoord in, of laat de gebruikersnaam leeg")))
            return
        self.os_save.set_sensitive(False)
        config = self.config
        previous = dict(subtitles._oscom)

        def work():
            subtitles.configure_opensubtitles(api_key=key or None, username=user, password=password)
            login = subtitles.opensubtitles_login()
            stored = True
            if key:
                stored &= secretstore.store(OS_KEY_KIND, _("Gelei: OpenSubtitles.com API-sleutel"), key)
            if password:
                stored &= secretstore.store(OS_PASSWORD_KIND, _("Gelei: OpenSubtitles.com wachtwoord"), password)
            return login, stored

        def done(result):
            login, stored = result
            self.os_save.set_sensitive(True)
            if not stored:
                if key:
                    secretstore.remember_in_config(config, OS_KEY_KIND, key)
                if password:
                    secretstore.remember_in_config(config, OS_PASSWORD_KIND, password)
            config["opensubtitles_user"] = user
            config.save()
            for row in (self.os_key, self.os_password):
                row.set_text("")
            text = None
            if login and login[1]:
                text = _("Ingelogd als {user} · {count} downloads per dag").format(user=login[0], count=login[1])
            self._update_os_status(text)
            self.add_toast(Adw.Toast(title=_("OpenSubtitles.com ingesteld")))

        def failed(e):
            self.os_save.set_sensitive(True)
            subtitles._oscom.update(previous)  # oude (werkende) gegevens terugzetten
            code = getattr(e, "code", None)
            if code in (401, 403):
                message = _("OpenSubtitles.com weigert deze sleutel of inlog.")
            elif isinstance(e, subtitles.NeedsKey):
                message = str(e)
            else:
                message = _("Kan OpenSubtitles.com niet bereiken.")
            self.add_toast(Adw.Toast(title=message))

        run_async(work, on_done=done, on_error=failed)

    def _on_os_forget(self, *_):
        subtitles.configure_opensubtitles(api_key="", username="", password="")
        self.config.pop("opensubtitles_user", None)
        for kind in (OS_KEY_KIND, OS_PASSWORD_KIND):
            secretstore.remember_in_config(self.config, kind, None)
            run_async(secretstore.clear, kind, on_error=lambda e: None)
        self.os_user.set_text("")
        self._update_os_status()

    # ---------------------------------------------------------------- hulp

    def _action_switch(self, name, title, subtitle):
        action = self.app.lookup_action(name)
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=action.get_state().get_boolean())

        def on_active(r, _pspec):
            if action.get_state().get_boolean() != r.get_active():
                action.change_state(GLib.Variant("b", r.get_active()))
        row.connect("notify::active", on_active)
        return row

    def _update_status(self, username=None):
        if webinfo.logged_in():
            name = username or self.config.get("wikimedia_user")
            self.status_row.set_title(_("Ingelogd als {name}").format(name=name) if name else _("Ingelogd"))
            self.status_row.set_subtitle(_("Gelei gebruikt je account voor Wikipedia en Wikidata"))
            self.status_icon.set_from_icon_name("emblem-ok-symbolic")
            self.status_icon.add_css_class("success")
            self.logout_button.set_visible(True)
            self.login_expander.set_visible(False)
        else:
            invalid = webinfo.token_invalid()
            self.status_row.set_title(_("Token werkt niet meer") if invalid else _("Niet ingelogd"))
            self.status_row.set_subtitle(_("Maak een nieuw token aan") if invalid
                                         else _("Informatie wordt anoniem en met beperkingen opgehaald"))
            self.status_icon.set_from_icon_name("dialog-warning-symbolic" if invalid
                                                else "avatar-default-symbolic")
            self.status_icon.remove_css_class("success")
            self.logout_button.set_visible(invalid)
            self.login_expander.set_visible(True)

    def _parent_window(self):
        root = self.get_root()
        return root if isinstance(root, Gtk.Window) else None

    def _open_token_page(self):
        Gtk.UriLauncher.new(webinfo.TOKEN_URL).launch(self._parent_window(), None, None)

    # ------------------------------------------------------------ acties

    def _on_token_apply(self, row):
        token = row.get_text().strip()
        if not token:
            return
        row.set_sensitive(False)
        config = self.config

        def work():
            name = webinfo.verify_token(token)
            in_keyring = secretstore.store(TOKEN_KIND, _("Gelei: Wikimedia-toegangstoken"), token)
            return name, in_keyring

        def done(result):
            name, in_keyring = result
            row.set_sensitive(True)
            row.set_text("")
            webinfo.configure(token=token)
            secretstore.remember_in_config(config, TOKEN_KIND, None if in_keyring else token)
            config["wikimedia_user"] = name
            config.save()
            self._update_status(name)
            self.add_toast(Adw.Toast(title=_("Ingelogd als {name}").format(name=name) if in_keyring else
                                     _("Ingelogd als {name} (token in config.json; geen sleutelbos gevonden)").format(
                                             name=name)))
            self.app.web_info_changed()

        def failed(e):
            row.set_sensitive(True)
            message = str(e) if isinstance(e, ValueError) else _("Kan Wikimedia niet bereiken.")
            self.add_toast(Adw.Toast(title=message))

        run_async(work, on_done=done, on_error=failed)

    def _on_logout(self, *_):
        config = self.config
        webinfo.configure(clear_token=True)
        config.pop("wikimedia_user", None)
        secretstore.remember_in_config(config, TOKEN_KIND, None)
        run_async(secretstore.clear, TOKEN_KIND, on_error=lambda e: None)
        self._update_status()

    def _on_contact_apply(self, row):
        value = row.get_text().strip()
        self.config["wikimedia_contact"] = value
        self.config.save()
        webinfo.configure(contact=value)
        self.add_toast(Adw.Toast(title=_("Contactgegevens opgeslagen") if value else _("Contactgegevens verwijderd")))
