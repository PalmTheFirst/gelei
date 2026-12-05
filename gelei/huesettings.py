"""Voorkeuren-pagina voor Philips Hue: bridge koppelen en lampen laten meekleuren met video."""

from gi.repository import Adw, GLib, Gtk

from . import hue, secretstore
from .huecontrols import INTENSITY_KEYS, click_slider_row, intensity_names
from .i18n import _
from .utils import describe_error, run_async

PAIR_SECONDS = 30


class HuePage(Adw.PreferencesPage):
    def __init__(self, dialog):
        super().__init__(title=_("Hue"), icon_name="display-brightness-symbolic")
        self.dialog = dialog
        self.config = dialog.config
        self._areas = []
        self._found_rows = []
        self._pairing = None

        # ------------------------------------------------------ koppelen
        self.bridge_group = Adw.PreferencesGroup(
            title=_("Philips Hue"),
            description=_("Laat je Hue-lampen live meekleuren met films, series en muziek. Daarvoor is de "
                          "vierkante Hue Bridge (v2) of de Bridge Pro nodig, en een entertainmentruimte "
                          "die je in de Hue-app aanmaakt (Instellingen → Entertainmentruimtes). Alles "
                          "blijft op je eigen netwerk."))
        self.add(self.bridge_group)
        self.status_row = Adw.ActionRow(title=_("Niet gekoppeld"))
        self.status_row.add_prefix(Gtk.Image(icon_name="display-brightness-symbolic"))
        self.search_spinner = Adw.Spinner(visible=False)
        self.status_row.add_suffix(self.search_spinner)
        self.bridge_group.add(self.status_row)

        self.search_row = Adw.ButtonRow(title=_("Bridge zoeken"), start_icon_name="system-search-symbolic")
        self.search_row.connect("activated", lambda *_: self._search())
        self.bridge_group.add(self.search_row)
        self.address_row = Adw.EntryRow(title=_("Of vul het adres van de bridge in (bijv. 192.168.1.20)"),
                                        show_apply_button=True)
        self.address_row.connect("apply", lambda row: self._try_address(row.get_text().strip()))
        self.bridge_group.add(self.address_row)

        self.found_group = Adw.PreferencesGroup(title=_("Gevonden bridges"), visible=False)
        self.add(self.found_group)

        # ------------------------------------------------------ films en series
        s = hue.settings(self.config)
        self.video_group = Adw.PreferencesGroup(title=_("Films en series"))
        self.add(self.video_group)
        self.enabled_row = Adw.SwitchRow(title=_("Meekleuren met het beeld"),
                                         subtitle=_("Daarna krijgen de lampen hun vorige stand terug"),
                                         active=bool(s.get("enabled")))
        self.enabled_row.connect("notify::active", self._on_enabled)
        self.video_group.add(self.enabled_row)
        self.video_audio_row = Adw.SwitchRow(title=_("Ook reageren op geluid"),
                                             subtitle=_("Feller bij harde geluiden, flitsen op de bas"),
                                             active=bool(s.get("video_audio")))
        self.video_audio_row.connect("notify::active", lambda row, _p: (self._set("video_audio", row.get_active()),
                                                                         self._update_sliders()))
        self.video_group.add(self.video_audio_row)
        self.video_audio_row.set_sensitive(bool(s.get("enabled")))
        self.video_amount_row = self._slider_row(
            _("Sterkte van het geluidseffect"), _("Hoeveel de helderheid meebeweegt met het geluid"), "video")
        self.video_group.add(self.video_amount_row)

        # ------------------------------------------------------ muziek
        self.music_group = Adw.PreferencesGroup(title=_("Muziek"))
        self.add(self.music_group)
        self.music_row = Adw.SwitchRow(title=_("Meekleuren met muziek"),
                                       subtitle=_("Kleuren van de albumhoes, bewegend op het volume en het ritme; "
                                                  "een minuut na pauzeren krijgen de lampen hun stand terug"),
                                       active=bool(s.get("music")))
        self.music_row.connect("notify::active", lambda row, _p: (self._set("music", row.get_active()),
                                                                  self._update_sliders()))
        self.music_group.add(self.music_row)
        self.music_amount_row = self._slider_row(
            _("Sterkte van het geluidseffect"), _("Hoeveel de helderheid meebeweegt met de muziek"), "music")
        self.music_group.add(self.music_amount_row)

        # ------------------------------------------------------ lampen
        self.sync_group = Adw.PreferencesGroup(title=_("Lampen"))
        self.add(self.sync_group)

        self.area_row = Adw.ComboRow(title=_("Entertainmentruimte"), model=Gtk.StringList.new([]))
        self.area_row.connect("notify::selected", self._on_area)
        self.sync_group.add(self.area_row)

        self.intensity_row = Adw.ComboRow(title=_("Intensiteit"),
                                          subtitle=_("Hoe snel en fel de lampen het beeld volgen"),
                                          model=Gtk.StringList.new(intensity_names()))
        current = s.get("intensity", "moderate")
        self.intensity_row.set_selected(INTENSITY_KEYS.index(current) if current in INTENSITY_KEYS else 1)
        self.intensity_row.connect("notify::selected", self._on_intensity)
        self.sync_group.add(self.intensity_row)


        self.brightness_row = click_slider_row(self.config, "brightness", _("Maximale helderheid"), None,
                                               10, 100, 5, lambda: hue.settings(self.config).get("brightness", 100))
        self.sync_group.add(self.brightness_row)

        self.test_row = Adw.ButtonRow(title=_("Lampen testen"), start_icon_name="media-playback-start-symbolic")
        self.test_row.connect("activated", lambda *_: self._test())
        self.sync_group.add(self.test_row)

        self.forget_group = Adw.PreferencesGroup()
        self.add(self.forget_group)
        forget = Adw.ButtonRow(title=_("Ontkoppelen"))
        forget.add_css_class("destructive-action")
        forget.connect("activated", lambda *_: self._forget())
        self.forget_group.add(forget)

        self._update()
        self._update_sliders()
        if hue.is_paired(self.config):
            self._load_areas()

    # ------------------------------------------------------------- toestand

    def _toast(self, text):
        self.dialog.add_toast(Adw.Toast(title=text))

    def _update(self):
        paired = hue.is_paired(self.config)
        s = hue.settings(self.config)
        if paired:
            self.status_row.set_title(_("Gekoppeld met {name}").format(name=s.get("name") or "Hue Bridge"))
            self.status_row.set_subtitle(s.get("ip") or "")
        else:
            self.status_row.set_title(_("Niet gekoppeld"))
            self.status_row.set_subtitle(_("Zoek je bridge of vul het adres in"))
        for widget in (self.search_row, self.address_row):
            widget.set_visible(not paired)
        if paired:
            self.found_group.set_visible(False)
        for group in (self.video_group, self.music_group, self.sync_group):
            group.set_visible(paired)
        self.forget_group.set_visible(paired)

    # ------------------------------------------------------------- zoeken

    def _search(self):
        self.search_row.set_sensitive(False)
        self.search_row.set_title(_("Zoeken…"))
        self.search_spinner.set_visible(True)
        self.status_row.set_subtitle(_("Zoeken op je netwerk (duurt een paar seconden)…"))

        def finish():
            self.search_spinner.set_visible(False)
            self._update()

        def done(bridges):
            finish()
            self.search_row.set_sensitive(True)
            self.search_row.set_title(_("Opnieuw zoeken"))
            self._show_found(bridges)

        def failed(e):
            finish()
            self.search_row.set_sensitive(True)
            self.search_row.set_title(_("Bridge zoeken"))
            self._toast(describe_error(e))

        run_async(hue.discover, on_done=done, on_error=failed)

    def _show_found(self, bridges):
        for row in self._found_rows:
            self.found_group.remove(row)
        self._found_rows = []
        self.found_group.set_visible(True)
        if not bridges:
            row = Adw.ActionRow(title=_("Geen bridge gevonden"),
                                subtitle=_("Staat hij aan en op hetzelfde netwerk? Je kunt ook het adres "
                                           "invullen (te vinden in de Hue-app bij Instellingen → Bridges)."))
            self.found_group.add(row)
            self._found_rows.append(row)
            return
        for bridge in bridges:
            row = Adw.ActionRow(title=bridge["name"], subtitle=f"{bridge['ip']} · {bridge.get('model') or ''}")
            button = Gtk.Button(label=_("Koppelen"), valign=Gtk.Align.CENTER)
            button.add_css_class("suggested-action")
            button.connect("clicked", lambda _b, br=bridge: self._pair(br))
            row.add_suffix(button)
            if bridge.get("model") == "BSB001":
                row.set_subtitle(_("{ip} · eerste generatie (rond): geen entertainment").format(ip=bridge["ip"]))
                button.set_sensitive(False)
            self.found_group.add(row)
            self._found_rows.append(row)

    def _try_address(self, ip):
        if not ip:
            return
        run_async(hue.bridge_info, ip, on_done=lambda bridge: self._show_found([bridge]),
                  on_error=lambda e: self._toast(_("Geen Hue Bridge gevonden op {ip}").format(ip=ip)))

    # ------------------------------------------------------------- koppelen

    def _pair(self, bridge):
        dialog = Adw.AlertDialog(
            heading=_("Druk op de knop van je Hue Bridge"),
            body=_("De grote ronde knop bovenop {name}. Gelei wacht {seconds} seconden.").format(
                name=bridge["name"], seconds=PAIR_SECONDS))
        dialog.add_response("cancel", _("Annuleren"))
        spinner = Adw.Spinner(height_request=32, margin_top=12)
        dialog.set_extra_child(spinner)
        state = {"bridge": bridge, "deadline": GLib.get_monotonic_time() + PAIR_SECONDS * 1_000_000,
                 "dialog": dialog, "busy": False, "done": False}
        self._pairing = state
        dialog.connect("response", lambda *_: state.update(done=True))
        dialog.present(self.dialog)
        GLib.timeout_add(1500, self._pair_tick, state)
        self._pair_tick(state)

    def _pair_tick(self, state):
        if state["done"]:
            return GLib.SOURCE_REMOVE
        if GLib.get_monotonic_time() > state["deadline"]:
            state["done"] = True
            state["dialog"].close()
            self._toast(_("Geen knop ingedrukt; probeer het opnieuw"))
            return GLib.SOURCE_REMOVE
        if state["busy"]:
            return GLib.SOURCE_CONTINUE
        state["busy"] = True

        def done(result):
            state["busy"] = False
            if state["done"]:
                return
            state["done"] = True
            state["dialog"].close()
            self._paired(state["bridge"], *result)

        def failed(e):
            state["busy"] = False
            if isinstance(e, hue.LinkButtonNotPressed) or state["done"]:
                return
            state["done"] = True
            state["dialog"].close()
            self._toast(_("Koppelen mislukt: {error}").format(error=e))

        run_async(hue.pair, state["bridge"]["ip"], on_done=done, on_error=failed)
        return GLib.SOURCE_CONTINUE

    def _paired(self, bridge, app_key, client_key, fingerprint):
        s = hue.settings(self.config)
        s.update(ip=bridge["ip"], id=bridge.get("id"), name=bridge["name"], fingerprint=fingerprint)
        self.config.save()
        hue._keys.update(app=app_key, client=client_key)
        config = self.config

        def store():
            ok = secretstore.store(hue.APP_KEY_KIND, _("Gelei: Hue Bridge-sleutel"), app_key)
            ok &= secretstore.store(hue.CLIENT_KEY_KIND, _("Gelei: Hue entertainment-sleutel"), client_key)
            return ok

        def stored(ok):
            if not ok:
                secretstore.remember_in_config(config, hue.APP_KEY_KIND, app_key)
                secretstore.remember_in_config(config, hue.CLIENT_KEY_KIND, client_key)

        run_async(store, on_done=stored)
        self._toast(_("Gekoppeld met {name}").format(name=bridge["name"]))
        self._update()
        hue.notify()
        self._load_areas()

    def _forget(self):
        s = hue.settings(self.config)
        for key in ("ip", "id", "name", "fingerprint", "area", "enabled", "video_audio", "music"):
            s.pop(key, None)
        self.config.save()
        hue._keys.update(app=None, client=None)
        config = self.config

        def clear():
            for kind in (hue.APP_KEY_KIND, hue.CLIENT_KEY_KIND):
                secretstore.clear(kind)

        def cleared(_r):
            for kind in (hue.APP_KEY_KIND, hue.CLIENT_KEY_KIND):
                secretstore.remember_in_config(config, kind, None)

        run_async(clear, on_done=cleared)
        for row in (self.enabled_row, self.video_audio_row, self.music_row):
            row.set_active(False)
        self._update()
        hue.notify()
        self._toast(_("Ontkoppeld. Gelei staat nog wel in de lijst van apps in de Hue-app; daar kun je "
                      "hem verwijderen."))

    # ------------------------------------------------------------- instellingen

    def _load_areas(self):
        self.area_row.set_subtitle(_("Ophalen…"))
        bridge = hue.Bridge(self.config)

        def done(areas):
            self._areas = areas
            names = [f"{a['name']} ({len(a['channels'])})" for a in areas]
            self._loading_areas = True
            self.area_row.set_model(Gtk.StringList.new(names))
            current = hue.settings(self.config).get("area")
            ids = [a["id"] for a in areas]
            if current in ids:
                self.area_row.set_selected(ids.index(current))
            elif areas:
                self.area_row.set_selected(0)
                hue.settings(self.config)["area"] = ids[0]
                self.config.save()
                hue.notify()
            self._loading_areas = False
            self.area_row.set_subtitle(
                _("Het getal is het aantal lampen") if areas else
                _("Geen entertainmentruimte gevonden. Maak er een in de Hue-app en open Voorkeuren opnieuw."))
            for row in (self.enabled_row, self.music_row):
                row.set_sensitive(bool(areas))
            self.video_audio_row.set_sensitive(bool(areas) and self.enabled_row.get_active())
            self.test_row.set_sensitive(bool(areas))

        def failed(e):
            self.area_row.set_subtitle(_("Kon de bridge niet bereiken: {error}").format(error=e))

        run_async(bridge.areas, on_done=done, on_error=failed)

    def _on_area(self, row, _pspec):
        if getattr(self, "_loading_areas", False) or not self._areas:
            return
        index = row.get_selected()
        if 0 <= index < len(self._areas):
            hue.settings(self.config)["area"] = self._areas[index]["id"]
            self.config.save()
            hue.notify()

    def _slider_row(self, title, subtitle, kind):
        return click_slider_row(self.config, f"{kind}_audio_amount", title, subtitle, 0, 100, 5,
                                lambda: hue.audio_percent(hue.settings(self.config), kind))

    def _set(self, key, value):
        hue.settings(self.config)[key] = value
        self.config.save()
        hue.notify()

    def _update_sliders(self):
        if not hasattr(self, "music_amount_row"):
            return
        self.video_amount_row.set_sensitive(self.enabled_row.get_active() and self.video_audio_row.get_active())
        self.music_amount_row.set_sensitive(self.music_row.get_active())

    def _on_enabled(self, row, _pspec):
        self._set("enabled", row.get_active())
        self.video_audio_row.set_sensitive(row.get_active())
        self._update_sliders()

    def _on_intensity(self, row, _pspec):
        hue.settings(self.config)["intensity"] = INTENSITY_KEYS[row.get_selected()]
        self.config.save()

    def _test(self):
        if not hue.settings(self.config).get("area"):
            return
        self.test_row.set_sensitive(False)
        self.test_row.set_title(_("Rood, groen, blauw, wit…"))

        def done(sync):
            self.test_row.set_sensitive(True)
            self.test_row.set_title(_("Lampen testen"))
            if sync.error:
                self._toast(_("Hue: {error}").format(error=sync.error))

        def failed(e):
            self.test_row.set_sensitive(True)
            self.test_row.set_title(_("Lampen testen"))
            self._toast(_("Hue: {error}").format(error=e))

        run_async(hue.test_colors, self.config, on_done=done, on_error=failed)
