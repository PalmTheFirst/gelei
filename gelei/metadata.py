"""Metadata van nummers en albums aanpassen (op de Jellyfin-server).

Jellyfin staat dit alleen beheerders toe. Gewijzigde titels/genres worden 'vergrendeld',
zodat een bibliotheekscan ze niet terugzet naar de tags in het bestand.
"""

import re

from gi.repository import Adw, Gio, GLib, Gtk

from . import artwork
from .i18n import _, ngettext
from .utils import describe_error, run_async

_NUMBERED = re.compile(r"^\s*(\d{1,3})\s*(?:[-–—._)]\s*|\s+)(\S.*)$")


def numbered_titles(tracks):
    """[(track, nummer, nieuwe titel)] als de meeste titels met een tracknummer beginnen, anders []."""
    found = []
    for track in tracks:
        match = _NUMBERED.match(track.get("Name") or "")
        if match:
            found.append((track, int(match.group(1)), match.group(2).strip()))
    numbers = [n for _t, n, _title in found]
    if len(tracks) < 2 or len(found) < 0.75 * len(tracks) or len(set(numbers)) != len(numbers):
        return []
    return found


def _names(text):
    return [n.strip() for n in re.split(r"[;,]", text or "") if n.strip()]


def _pairs(names, existing):
    by_name = {(p.get("Name") or "").lower(): p for p in existing or []}
    result = []
    for name in names:
        pair = {"Name": name}
        old = by_name.get(name.lower())
        if old and old.get("Id"):
            pair["Id"] = old["Id"]
        result.append(pair)
    return result


def _lock(item, *fields):
    locked = list(item.get("LockedFields") or [])
    for field in fields:
        if field not in locked:
            locked.append(field)
    item["LockedFields"] = locked


def save_track(client, track_id, title, artists, number, disc):
    """Blokkerend."""
    item = client.get_item(track_id)
    if title != item.get("Name"):
        item["Name"] = title
        _lock(item, "Name")
    item["IndexNumber"] = number or None
    item["ParentIndexNumber"] = disc or None
    names = _names(artists)
    if names and names != [a.get("Name") for a in item.get("ArtistItems") or []]:
        item["ArtistItems"] = _pairs(names, item.get("ArtistItems"))
        item["Artists"] = names
    client.update_item(item)


def save_album(client, album_id, title, album_artist, year, genres):
    """Blokkerend."""
    item = client.get_item(album_id)
    if title != item.get("Name"):
        item["Name"] = title
        _lock(item, "Name")
    item["ProductionYear"] = year or None
    names = _names(genres)
    if names != (item.get("Genres") or []):
        item["Genres"] = names
        _lock(item, "Genres")
    artists = _names(album_artist)
    if artists and artists != [a.get("Name") for a in item.get("AlbumArtists") or []]:
        item["AlbumArtists"] = _pairs(artists, item.get("AlbumArtists"))
        item["AlbumArtist"] = ", ".join(artists)
    client.update_item(item)


def fix_numbered_titles(client, found):
    """Blokkerend: tracknummer uit de titel halen voor elk (track, nummer, titel)."""
    for track, number, title in found:
        item = client.get_item(track["Id"])
        item["Name"] = title
        item["IndexNumber"] = number
        _lock(item, "Name")
        client.update_item(item)


# ------------------------------------------------------------- beheerdershulp


def add_admin_actions(win, item, menu, actions, prefix, on_changed=None):
    """'Metadata vernieuwen' en (bij muziek zonder afbeelding) 'afbeelding opslaan' toevoegen."""
    section = Gio.Menu()
    refresh = Gio.SimpleAction.new("refresh-meta", None)
    refresh.connect("activate", lambda *_: refresh_metadata(win, item, on_changed))
    actions.add_action(refresh)
    section.append(_("Metadata vernieuwen"), f"{prefix}.refresh-meta")
    if item.get("Type") in ("MusicAlbum", "MusicArtist") and not (item.get("ImageTags") or {}).get("Primary"):
        save = Gio.SimpleAction.new("save-art", None)
        save.connect("activate", lambda *_: save_found_image(win, item, on_changed))
        actions.add_action(save)
        label = (_("Gevonden hoes op de server opslaan") if item.get("Type") == "MusicAlbum"
                 else _("Gevonden foto op de server opslaan"))
        section.append(label, f"{prefix}.save-art")
    menu.append_section(_("Beheer"), section)


def admin_menu_button(win, item, prefix, on_changed=None):
    """⋮-knop met alleen de beheerdersacties (voor artiest-, film- en seriepagina's)."""
    menu = Gio.Menu()
    actions = Gio.SimpleActionGroup()
    add_admin_actions(win, item, menu, actions, prefix, on_changed)
    button = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, valign=Gtk.Align.CENTER,
                            tooltip_text=_("Beheer"))
    button.add_css_class("circular")
    button.insert_action_group(prefix, actions)
    return button


def is_admin_safe(client):
    """Blokkerend; False bij een fout."""
    try:
        return client.is_admin()
    except Exception:
        return False


def refresh_metadata(win, item, on_changed=None):
    def done(_r):
        win.toast(_("Metadata wordt vernieuwd; dit kan even duren"))
        if on_changed is not None:
            callback = on_changed
            GLib.timeout_add_seconds(6, lambda: callback() or False)

    run_async(win.client.refresh_item, item["Id"], True, on_done=done,
              on_error=lambda e: win.toast(_error_message(e)))


def save_found_image(win, item, on_changed=None):
    client = win.client

    def work():
        url = artwork.lookup(client, item)
        if url:
            client.download_remote_image(item["Id"], url)
        return url

    def done(url):
        if not url:
            win.toast(_("Geen afbeelding gevonden"))
            return
        win.toast(_("Afbeelding opgeslagen op de server"))
        if on_changed:
            on_changed()

    run_async(work, on_done=done, on_error=lambda e: win.toast(_error_message(e)))


# ------------------------------------------------------------------- dialogen


def explain_not_allowed(parent):
    dialog = Adw.AlertDialog(
        heading=_("Alleen een beheerder kan dit aanpassen"),
        body=(_("Jellyfin laat alleen beheerders metadata aanpassen. Log in Gelei in met een "
              "beheerdersaccount, of geef dit account beheerdersrechten in het Jellyfin-dashboard.")))
    dialog.add_response("ok", "OK")
    dialog.present(parent)


def _error_message(e):
    code = getattr(e, "status", None)
    if code in (401, 403):
        return _("Geen toestemming om metadata aan te passen.")
    return _("Opslaan mislukt: {error}").format(error=describe_error(e))


class _EditDialog(Adw.Dialog):
    def __init__(self, win, title, on_saved):
        super().__init__(title=title, content_width=480)
        self.win = win
        self._on_saved = on_saved
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label=_("Annuleren"))
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.save_button = Gtk.Button(label=_("Opslaan"))
        self.save_button.add_css_class("suggested-action")
        self.save_button.connect("clicked", lambda *_: self._save())
        header.pack_end(self.save_button)
        toolbar.add_top_bar(header)
        self.group = Adw.PreferencesGroup(margin_start=18, margin_end=18, margin_top=12, margin_bottom=18)
        self.toasts = Adw.ToastOverlay(child=self.group)
        toolbar.set_content(self.toasts)
        self.set_child(toolbar)

    def _spin(self, title, value, upper):
        row = Adw.SpinRow.new_with_range(0, upper, 1)
        row.set_title(title)
        row.set_value(value or 0)
        return row

    def _run(self, func, *args):
        self.save_button.set_sensitive(False)

        def done(_result):
            self.close()
            self.win.toast(_("Opgeslagen"))
            if self._on_saved:
                self._on_saved()

        def failed(e):
            self.save_button.set_sensitive(True)
            self.toasts.add_toast(Adw.Toast(title=_error_message(e)))

        run_async(func, *args, on_done=done, on_error=failed)


class TrackEditDialog(_EditDialog):
    def __init__(self, win, track, on_saved=None):
        super().__init__(win, _("Nummer bewerken"), on_saved)
        self.track = track
        self.title_row = Adw.EntryRow(title=_("Titel"), text=track.get("Name") or "")
        artists = [a.get("Name") for a in track.get("ArtistItems") or []] or track.get("Artists") or []
        self.artist_row = Adw.EntryRow(title=_("Artiest(en), gescheiden door komma's"), text=", ".join(artists))
        self.number_row = self._spin(_("Tracknummer"), track.get("IndexNumber"), 999)
        self.disc_row = self._spin(_("Schijf"), track.get("ParentIndexNumber"), 99)
        for row in (self.title_row, self.artist_row, self.number_row, self.disc_row):
            self.group.add(row)
        self.title_row.connect("entry-activated", lambda *_: self._save())

    def _save(self):
        title = self.title_row.get_text().strip()
        if not title:
            self.toasts.add_toast(Adw.Toast(title=_("Vul een titel in")))
            return
        self._run(save_track, self.win.client, self.track["Id"], title, self.artist_row.get_text(),
                  int(self.number_row.get_value()), int(self.disc_row.get_value()))


class AlbumEditDialog(_EditDialog):
    def __init__(self, win, album, on_saved=None):
        super().__init__(win, _("Album bewerken"), on_saved)
        self.album = album
        self.title_row = Adw.EntryRow(title=_("Titel"), text=album.get("Name") or "")
        artists = [a.get("Name") for a in album.get("AlbumArtists") or []] or [album.get("AlbumArtist") or ""]
        self.artist_row = Adw.EntryRow(title=_("Albumartiest"), text=", ".join(a for a in artists if a))
        self.year_row = self._spin(_("Jaar"), album.get("ProductionYear"), 2100)
        self.genre_row = Adw.EntryRow(title=_("Genres, gescheiden door komma's"),
                                      text=", ".join(album.get("Genres") or []))
        for row in (self.title_row, self.artist_row, self.year_row, self.genre_row):
            self.group.add(row)

    def _save(self):
        title = self.title_row.get_text().strip()
        if not title:
            self.toasts.add_toast(Adw.Toast(title=_("Vul een titel in")))
            return
        self._run(save_album, self.win.client, self.album["Id"], title, self.artist_row.get_text(),
                  int(self.year_row.get_value()), self.genre_row.get_text())


def confirm_fix_numbers(win, found, on_saved=None):
    """Voorbeeld tonen en na bevestiging de tracknummers uit de titels halen."""
    lines = [f"{track.get('Name')}  →  {number}. {title}" for track, number, title in found[:8]]
    if len(found) > 8:
        lines.append(_("… en nog {n}").format(n=len(found) - 8))
    dialog = Adw.AlertDialog(heading=_("Tracknummers uit titels halen?"),
                             body=_("Gelei zet het nummer in het tracknummerveld en haalt het uit de titel:") + "\n\n"
                                  + "\n".join(lines))
    dialog.add_response("cancel", _("Annuleren"))
    dialog.add_response("fix", ngettext("{n} nummer aanpassen", "{n} nummers aanpassen", len(found)).format(
            n=len(found)))
    dialog.set_response_appearance("fix", Adw.ResponseAppearance.SUGGESTED)

    def on_response(_d, response):
        if response != "fix":
            return

        def done(_r):
            win.toast(ngettext("{n} nummer aangepast", "{n} nummers aangepast", len(found)).format(n=len(found)))
            if on_saved:
                on_saved()

        run_async(fix_numbered_titles, win.client, found, on_done=done,
                  on_error=lambda e: win.toast(_error_message(e)))

    dialog.connect("response", on_response)
    dialog.present(win)
