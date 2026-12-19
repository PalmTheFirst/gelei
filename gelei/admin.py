"""Beheerpaneel (alleen voor beheerders): server, sessies, bibliotheken, taken, gebruikers, activiteit."""

import re
from datetime import datetime, UTC

from gi.repository import Adw, GLib, Gtk

from . import artwork
from .i18n import _, ngettext
from .utils import describe_error, format_time, run_async, ticks_to_seconds

# Rechten die je per gebruiker kunt aan- en uitzetten: (veld in Policy, titel, uitleg)
POLICY_SWITCHES = [
    ("IsAdministrator", _("Beheerder"), _("Volledige toegang, ook tot dit paneel")),
    ("EnableSubtitleManagement", _("Ondertitels beheren"), _("Online ondertitels via de server zoeken en opslaan")),
    ("EnableContentDownloading", _("Downloaden"), _("Bestanden downloaden")),
    ("EnableContentDeletion", _("Verwijderen"), _("Items van de server verwijderen")),
    ("EnableRemoteAccess", _("Toegang van buitenaf"), _("Verbinden van buiten het thuisnetwerk")),
    ("IsDisabled", _("Account uitgeschakeld"), _("Kan niet meer inloggen")),
]


def _ago(iso):
    """'5 min geleden' uit een datum van Jellyfin (UTC, bijv. 2026-11-10T19:11:10.0734134Z)."""
    match = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", iso or "")
    if not match:
        return ""
    when = datetime(*map(int, match.groups()), tzinfo=UTC)
    seconds = (datetime.now(UTC) - when).total_seconds()
    if seconds < 60:
        return _("zojuist")
    if seconds < 3600:
        return _("{n} min geleden").format(n=int(seconds // 60))
    if seconds < 86400:
        hours = int(seconds // 3600)
        return ngettext("{n} uur geleden", "{n} uur geleden", hours).format(n=hours)
    days = int(seconds // 86400)
    return _("gisteren") if days == 1 else ngettext("{n} dag geleden", "{n} dagen geleden", days).format(n=days)


def _group(title, description=None):
    group = Adw.PreferencesGroup(title=title)
    if description:
        group.set_description(description)
    return group


def _page():
    page = Adw.PreferencesPage()
    return page


class AdminPage(Adw.NavigationPage):
    def __init__(self, win):
        super().__init__(title=_("Beheer"), tag="admin")
        self.win = win
        self.client = win.client
        self._timer = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack(enable_transitions=True, transition_duration=220)
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Vernieuwen"))
        refresh.connect("clicked", lambda *_: self.refresh())
        header.pack_end(refresh)
        toolbar.add_top_bar(header)
        bar = Adw.ViewSwitcherBar(stack=self.stack)
        toolbar.add_bottom_bar(bar)
        self.toasts = Adw.ToastOverlay(child=self.stack)
        toolbar.set_content(self.toasts)

        self.overview = _page()
        self.libraries = _page()
        self.users_page = _page()
        self.activity_page = _page()
        for page, name, title, icon in (
                (self.overview, "overview", _("Overzicht"), "computer-symbolic"),
                (self.libraries, "libraries", _("Bibliotheken"), "folder-symbolic"),
                (self.users_page, "users", _("Gebruikers"), "system-users-symbolic"),
                (self.activity_page, "activity", _("Activiteit"), "document-open-recent-symbolic")):
            self.stack.add_titled_with_icon(page, name, title, icon)
        self._groups = {}

        bp_bin = Adw.BreakpointBin(child=toolbar, width_request=360, height_request=300)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        narrow.add_setter(bar, "reveal", True)
        narrow.add_setter(switcher, "visible", False)
        bp_bin.add_breakpoint(narrow)
        self.set_child(bp_bin)

        self.connect("shown", lambda *_: self._start_timer())
        self.connect("hidden", lambda *_: self._stop_timer())
        self.refresh()

    # ------------------------------------------------------------------ hulp

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text))

    def _replace_groups(self, page, key, groups):
        for old in self._groups.get(key, []):
            page.remove(old)
        for group in groups:
            page.add(group)
        self._groups[key] = groups

    def _call(self, func, *args, done_text=None, then=None):
        def done(_r):
            if done_text:
                self.toast(done_text)
            if then:
                then()

        run_async(func, *args, on_done=done, on_error=lambda e: self.toast(_("Mislukt: {error}").format(
                error=describe_error(e))))

    def _start_timer(self):
        if not self._timer:
            self._timer = GLib.timeout_add_seconds(5, self._tick)

    def _stop_timer(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _tick(self):
        # Sessies en taken veranderen snel; de rest alleen bij vernieuwen.
        self._load_sessions()
        if self.stack.get_visible_child_name() == "libraries":
            self._load_tasks()
        return GLib.SOURCE_CONTINUE

    # ----------------------------------------------------------------- laden

    def refresh(self):
        client = self.client
        run_async(client.system_info, on_done=self._show_info, on_error=self._failed)
        self._load_sessions()
        run_async(client.virtual_folders, on_done=self._show_libraries, on_error=self._failed)
        self._load_tasks()
        run_async(client.users, on_done=self._show_users, on_error=self._failed)
        run_async(client.activity, on_done=self._show_activity, on_error=self._failed)

    def _failed(self, e):
        self.toast(describe_error(e) if getattr(e, "status", None) != 403 else _("Alleen voor beheerders"))

    def _load_sessions(self):
        run_async(self.client.sessions, on_done=self._show_sessions, on_error=lambda e: None)

    def _load_tasks(self):
        run_async(self.client.scheduled_tasks, on_done=self._show_tasks, on_error=lambda e: None)

    # -------------------------------------------------------------- overzicht

    def _show_info(self, info):
        group = _group(info.get("ServerName") or _("Server"))
        rows = [(_("Versie"), info.get("Version")),
                (_("Besturingssysteem"), info.get("OperatingSystemDisplayName") or info.get("OperatingSystem")),
                (_("Adres"), self.client.server)]
        for title, value in rows:
            if value:
                row = Adw.ActionRow(title=title, subtitle=str(value), subtitle_selectable=True)
                row.add_css_class("property")
                group.add(row)
        if info.get("HasPendingRestart"):
            group.add(Adw.ActionRow(title=_("Herstart nodig"), subtitle=_("De server wacht op een herstart")))
        if info.get("HasUpdateAvailable"):
            group.add(Adw.ActionRow(title=_("Update beschikbaar")))
        self._replace_groups(self.overview, "info", [group])
        self._reorder_overview()

    def _show_sessions(self, sessions):
        playing = [s for s in sessions if s.get("NowPlayingItem")]
        idle = [s for s in sessions if not s.get("NowPlayingItem")]
        group = _group(_("Nu aan het kijken of luisteren") if playing else _("Niemand speelt nu iets af"),
                       ngettext("{n} ander apparaat recent actief", "{n} andere apparaten recent actief",
                                len(idle)).format(n=len(idle)) if idle else None)
        for s in playing:
            group.add(self._session_row(s))
        recent = _group(_("Recent actief")) if idle else None
        for s in idle[:12]:
            row = Adw.ActionRow(title=s.get("UserName") or _("Onbekend"),
                                subtitle=f"{s.get('Client')} · {s.get('DeviceName')} · {_ago(s.get('LastActivityDate'))}",
                                use_markup=False)
            recent.add(row)
        self._replace_groups(self.overview, "sessions", [g for g in (group, recent) if g])
        self._reorder_overview()

    def _session_row(self, s):
        item = s["NowPlayingItem"]
        state = s.get("PlayState") or {}
        name = item.get("Name") or ""
        if item.get("SeriesName"):
            name = f"{item['SeriesName']} – {name}"
        elif item.get("Artists"):
            name = f"{', '.join(item['Artists'])} – {name}"
        pos = format_time(ticks_to_seconds(state.get("PositionTicks")))
        total = format_time(ticks_to_seconds(item.get("RunTimeTicks")))
        method = state.get("PlayMethod") or ""
        trans = s.get("TranscodingInfo") or {}
        if method == "Transcode" and trans:
            reasons = ", ".join(r for r in (trans.get("TranscodeReasons") or []))
            method = _("Transcoderen ({codec})").format(
                    codec=trans.get('VideoCodec') or trans.get('AudioCodec') or '?') + \
                     (f" – {reasons}" if reasons else "")
        elif method == "DirectPlay":
            method = _("Direct afspelen")
        elif method == "DirectStream":
            method = _("Direct streamen")
        sub = _("{user_name} · {client} op {device_name}\n{state}{pos} / {total} · {method}").format(
            user_name=s.get("UserName"), client=s.get("Client"), device_name=s.get("DeviceName"),
            state="⏸ " if state.get("IsPaused") else "▶ ", pos=pos, total=total, method=method)
        row = Adw.ActionRow(title=name, subtitle=sub, use_markup=False)
        row.set_subtitle_lines(3)
        icon = "audio-x-generic-symbolic" if item.get("Type") == "Audio" else "video-x-generic-symbolic"
        row.add_prefix(Gtk.Image(icon_name=icon))
        return row

    def _reorder_overview(self):
        # Volgorde: serverinfo, dan sessies.
        for key in ("info", "sessions"):
            for group in self._groups.get(key, []):
                self.overview.remove(group)
                self.overview.add(group)

    # ----------------------------------------------------------- bibliotheken

    def _show_libraries(self, folders):
        group = _group(_("Bibliotheken"), _("Scannen zoekt nieuwe en gewijzigde bestanden. ‘Volledig vernieuwen’ "
                                       "haalt ook alle metadata en afbeeldingen opnieuw op (duurt lang)."))
        scan_all = Gtk.Button(label=_("Alles scannen"), valign=Gtk.Align.CENTER)
        scan_all.add_css_class("suggested-action")
        scan_all.connect("clicked", lambda *_args: self._call(self.client.refresh_library,
                                                          done_text=_("Scannen van alle bibliotheken gestart"),
                                                          then=self._load_tasks))
        group.set_header_suffix(scan_all)
        for folder in folders:
            row = Adw.ActionRow(title=folder.get("Name") or "",
                                subtitle=", ".join(folder.get("Locations") or []), use_markup=False)
            row.set_subtitle_lines(2)
            progress = folder.get("RefreshProgress")
            if folder.get("RefreshStatus") == "Active" and progress is not None:
                row.set_subtitle(_("Bezig met scannen… {progress:.0f}%").format(progress=progress))
            item_id = folder.get("ItemId")
            menu = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER)
            menu.add_css_class("flat")
            pop = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            for label, full in ((_("Scannen"), False), (_("Volledig vernieuwen"), True)):
                b = Gtk.Button(label=label)
                b.add_css_class("flat")
                b.connect("clicked", lambda _b, f=full, n=folder.get("Name"), p=pop, iid=item_id: (
                    p.popdown(),
                    self._call(self.client.refresh_item, iid, f, done_text=_("{n}: vernieuwen gestart").format(n=n),
                               then=self._load_tasks)))
                box.append(b)
            if folder.get("CollectionType") == "music":
                b = Gtk.Button(label=_("Ontbrekende hoezen en foto's opslaan"))
                b.add_css_class("flat")
                b.connect("clicked", lambda _b, fid=item_id, p=pop: (p.popdown(), self._save_missing_art(fid)))
                box.append(b)
            pop.set_child(box)
            menu.set_popover(pop)
            row.add_suffix(menu)
            group.add(row)
        self._replace_groups(self.libraries, "folders", [group])
        self._order_libraries()

    def _show_tasks(self, tasks):
        group = _group(_("Geplande taken"))
        order = {"Running": 0, "Cancelling": 1, "Idle": 2}
        for task in sorted(tasks, key=lambda t: (order.get(t.get("State"), 3), t.get("Category") or "",
                                                 t.get("Name") or "")):
            running = task.get("State") == "Running"
            last = task.get("LastExecutionResult") or {}
            if running:
                sub = _("Bezig… {percent:.0f}%").format(percent=task.get('CurrentProgressPercentage') or 0)
            elif last:
                status = {"Completed": _("voltooid"), "Failed": _("mislukt"), "Cancelled": _("geannuleerd"),
                          "Aborted": _("afgebroken")}.get(last.get("Status") or "", last.get("Status") or "")
                sub = _("{category} · laatst {status} {ago}").format(
                        category=task.get('Category'), status=status, ago=_ago(last.get('EndTimeUtc')))
            else:
                sub = task.get("Category") or ""
            row = Adw.ActionRow(title=task.get("Name") or "", subtitle=sub, use_markup=False)
            button = Gtk.Button(icon_name="media-playback-stop-symbolic" if running else "media-playback-start-symbolic",
                                tooltip_text=_("Stoppen") if running else _("Nu uitvoeren"), valign=Gtk.Align.CENTER)
            button.add_css_class("flat")
            func = self.client.stop_task if running else self.client.start_task
            button.connect("clicked", lambda _b, f=func, tid=task.get("Id"), n=task.get("Name"), r=running:
                           self._call(f, tid, done_text=(_("{task}: gestopt") if r else _("{task}: gestart")).format(
                                   task=n), then=self._load_tasks))
            row.add_suffix(button)
            group.add(row)
        self._replace_groups(self.libraries, "tasks", [group])
        self._order_libraries()

    def _order_libraries(self):
        for key in ("folders", "tasks"):
            for group in self._groups.get(key, []):
                self.libraries.remove(group)
                self.libraries.add(group)

    def _save_missing_art(self, library_id):
        client = self.client
        self.toast(_("Ontbrekende hoezen en foto's zoeken…"))

        def work():
            albums = client.get_items(library_id, 0, 2000, "SortName", "Ascending", "MusicAlbum", True)
            artists = client.get_album_artists(library_id, 0, 2000)
            missing = [i for i in albums.get("Items", []) + artists.get("Items", [])
                       if not (i.get("ImageTags") or {}).get("Primary")]
            saved = 0
            for item in missing:
                url = artwork.lookup(client, item)
                if url:
                    client.download_remote_image(item["Id"], url)
                    saved += 1
            return saved, len(missing)

        def done(result):
            saved, missing = result
            if not missing:
                self.toast(_("Alles heeft al een afbeelding"))
            else:
                self.toast(ngettext("{saved} van {missing} afbeelding opgeslagen op de server",
                                    "{saved} van {missing} afbeeldingen opgeslagen op de server",
                                    missing).format(saved=saved, missing=missing))

        run_async(work, on_done=done, on_error=lambda e: self.toast(_("Mislukt: {error}").format(
                error=describe_error(e))))

    # ------------------------------------------------------------- gebruikers

    def _show_users(self, users):
        group = _group(_("Gebruikers"), _("Wijzigingen worden direct op de server opgeslagen."))
        for user in sorted(users, key=lambda u: (not (u.get("Policy") or {}).get("IsAdministrator"),
                                                  (u.get("Name") or "").lower())):
            group.add(self._user_row(user))
        self._replace_groups(self.users_page, "users", [group])

    def _user_row(self, user):
        policy = dict(user.get("Policy") or {})
        me = user.get("Id") == self.client.user_id
        labels = []
        if policy.get("IsAdministrator"):
            labels.append("beheerder")
        if policy.get("IsDisabled"):
            labels.append("uitgeschakeld")
        if me:
            labels.append("jij")
        last = _ago(user.get("LastActivityDate"))
        subtitle = " · ".join(labels + ([_("actief {last}").format(last=last)] if last else []))
        row = Adw.ExpanderRow(title=user.get("Name") or "", subtitle=subtitle)
        row.set_title_selectable(False)
        avatar = Adw.Avatar(size=32, text=user.get("Name") or "", show_initials=True)
        row.add_prefix(avatar)
        state = {"policy": policy}
        for key, title, description in POLICY_SWITCHES:
            switch = Adw.SwitchRow(title=title, subtitle=description, active=bool(policy.get(key)))
            if me and key in ("IsAdministrator", "IsDisabled"):
                switch.set_sensitive(False)  # jezelf niet buitensluiten
                switch.set_subtitle(_("Niet voor je eigen account"))
            switch.connect("notify::active", self._on_policy_switch, user, key, state)
            row.add_row(switch)
        return row

    def _on_policy_switch(self, switch, _pspec, user, key, state):
        if bool(state["policy"].get(key)) == switch.get_active():
            return
        policy = dict(state["policy"])
        policy[key] = switch.get_active()

        def done(_r):
            state["policy"] = policy
            self.toast(_("{name}: opgeslagen").format(name=user.get('Name')))

        def failed(e):
            switch.set_active(bool(state["policy"].get(key)))  # terugzetten
            self.toast(_("Opslaan mislukt: {error}").format(error=describe_error(e)))

        run_async(self.client.set_user_policy, user["Id"], policy, on_done=done, on_error=failed)

    # ------------------------------------------------------------- activiteit

    def _show_activity(self, entries):
        group = _group(_("Recente activiteit"))
        for entry in entries:
            row = Adw.ActionRow(title=entry.get("Name") or "",
                                subtitle=" · ".join(x for x in (entry.get("ShortOverview"), _ago(entry.get("Date"))) if x),
                                use_markup=False)
            row.set_title_lines(2)
            severity = entry.get("Severity")
            icon = {"Error": "dialog-error-symbolic", "Warning": "dialog-warning-symbolic"}.get(
                severity, "dialog-information-symbolic")
            image = Gtk.Image(icon_name=icon)
            if severity == "Error":
                image.add_css_class("error")
            elif severity == "Warning":
                image.add_css_class("warning")
            else:
                image.add_css_class("dim-label")
            row.add_prefix(image)
            group.add(row)
        if not entries:
            group.add(Adw.ActionRow(title=_("Geen activiteit")))
        self._replace_groups(self.activity_page, "activity", [group])
