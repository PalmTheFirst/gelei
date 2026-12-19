from gi.repository import Adw, Gio, GLib, Gtk

from .album import AlbumPage
from .api import AuthError, JellyfinClient
from .artist import ArtistPage
from .detail import DetailPage
from .home import HomePage
from .i18n import _
from .library import LibraryPage
from .login import LoginPage
from .music import MusicPlayer, PlayerBar
from .nowplaying import NowPlayingPanel
from .player import PlayerPage, start_ticks_for
from .search import SearchPage
from .utils import run_async
from .widgets import BlurBin, set_item_image


class GeleiWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Gelei", default_width=1280, default_height=820)
        self.config = app.config
        self.client = None
        self.set_size_request(360, 400)

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView(vexpand=True)
        self.nav.connect("popped", self._on_popped)
        self.nav.connect("notify::visible-page", lambda *_: self._update_bar())

        self.music = MusicPlayer(self)
        self.music.connect("track-changed", lambda *_: self._on_track_changed())
        self.bar_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
                                         transition_duration=280)
        self.player_bar = PlayerBar(self, self.music)
        self.bar_blur = BlurBin(child=self.player_bar)
        self.bar_blur.add_css_class("bar-blur")
        self.bar_revealer.set_child(self.bar_blur)

        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        layout.append(self.nav)
        layout.append(self.bar_revealer)

        # 'Speelt nu' rechts naast de inhoud; in smalle vensters schuift het eroverheen.
        self.panel_open = self.config.get("now_playing_open", True)
        self.now_playing = NowPlayingPanel(self, self.music)
        self.split = Adw.OverlaySplitView(sidebar_position=Gtk.PackType.END, show_sidebar=False,
                                          min_sidebar_width=320, max_sidebar_width=420,
                                          sidebar_width_fraction=0.3, enable_show_gesture=False)
        self.split.set_content(layout)
        self.split.set_sidebar(self.now_playing)
        self.split.connect("notify::show-sidebar", self._on_sidebar_shown)
        self.split.connect("notify::collapsed", lambda *_: self._on_collapsed())
        self.toasts.set_child(self.split)
        self.set_content(self.toasts)

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 960sp"))
        narrow.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(narrow)

        # Telefoonbreedte: afspeelbalk compact (hoes, titel, bediening, songtekst, stoppen).
        phone = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        phone.add_setter(self.split, "collapsed", True)
        bar = self.player_bar
        phone.add_setter(bar.left_button, "width-request", -1)
        phone.add_setter(bar.left_button, "hexpand", True)
        phone.add_setter(bar.timeline, "visible", False)
        phone.add_setter(bar.side_group, "mode", Gtk.SizeGroupMode.NONE)
        for button in bar.extra_buttons:
            phone.add_setter(button, "visible", False)
        self.add_breakpoint(phone)

        search = Gio.SimpleAction.new("search", None)
        search.connect("activate", lambda *_: self.open_search())
        self.add_action(search)
        app.set_accels_for_action("win.search", ["<Control>f"])

        now_playing = Gio.SimpleAction.new("now-playing", None)
        now_playing.connect("activate", lambda *_: self.toggle_now_playing())
        self.add_action(now_playing)
        app.set_accels_for_action("win.now-playing", ["<Control>p"])

        admin = Gio.SimpleAction.new("admin", None)
        admin.connect("activate", lambda *_: self.open_admin())
        self.add_action(admin)

        lyrics = Gio.SimpleAction.new("lyrics", None)
        lyrics.connect("activate", lambda *_: self.show_lyrics())
        self.add_action(lyrics)
        app.set_accels_for_action("win.lyrics", ["<Control>l"])

        self.connect("close-request", self._on_close)

        cfg = self.config
        if cfg.get("server") and cfg.get("token") and cfg.get("user_id"):
            self.client = JellyfinClient(cfg["server"], cfg.device_id(), cfg["token"], cfg["user_id"])
            self.nav.replace([HomePage(self)])
        else:
            self.nav.replace([LoginPage(self)])

    # ---------------------------------------------------------------- menu's

    def main_menu(self):
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append(_("Voorkeuren"), "app.preferences")
        section.append(_("Uitloggen"), "app.logout")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append(_("Sneltoetsen"), "app.shortcuts")
        section.append(_("Over Gelei"), "app.about")
        menu.append_section(None, section)
        return menu

    def login_menu(self):
        menu = Gio.Menu()
        menu.append(_("Over Gelei"), "app.about")
        return menu

    # ------------------------------------------------------------- navigatie

    def login_success(self, client, username, info):
        self.client = client
        self.config.update(server=client.server, token=client.token, user_id=client.user_id,
                           username=username, server_name=info.get("ServerName"))
        self.config.save()
        self.nav.replace([HomePage(self)])
        if info.get("ServerName"):
            self.toast(_("Verbonden met {server}").format(server=info['ServerName']))

    def logout(self):
        client = self.client
        if client:
            run_async(client.logout, on_error=lambda e: None)
        self._stop_player()
        self.music.stop()
        self.client = None
        for key in ("token", "user_id"):
            self.config.pop(key, None)
        self.config.save()
        self.nav.replace([LoginPage(self)])

    def handle_auth_error(self, e):
        if isinstance(e, AuthError):
            self.toast(_("Je sessie is verlopen. Log opnieuw in."))
            self.logout()
            return True
        return False

    def open_item(self, item):
        t = item.get("Type")
        if t == "Audio":
            self.music.play_queue([item])
        elif t == "MusicAlbum":
            self.nav.push(AlbumPage(self, item))
        elif t == "MusicArtist":
            self.nav.push(ArtistPage(self, item))
        elif t in ("Movie", "Episode", "Video", "MusicVideo", "Series"):
            self.nav.push(DetailPage(self, item))
        elif t == "Season" and item.get("SeriesId"):
            series = {"Id": item["SeriesId"], "Type": "Series", "Name": item.get("SeriesName")}
            self.nav.push(DetailPage(self, series, season_id=item["Id"]))
        else:
            self.nav.push(LibraryPage(self, item))

    def open_admin(self):
        from .admin import AdminPage

        if self.client and not isinstance(self.nav.get_visible_page(), (AdminPage, PlayerPage)):
            self.nav.push(AdminPage(self))

    def open_search(self):
        if not self.client:
            return
        visible = self.nav.get_visible_page()
        if isinstance(visible, SearchPage):
            visible.entry.grab_focus()
        elif not isinstance(visible, PlayerPage):
            self.nav.push(SearchPage(self))

    def play(self, item, from_start=False):
        if item.get("Type") in ("Series", "Audio", "MusicAlbum"):
            self.open_item(item)
            return
        self.music.pause()
        self.nav.push(PlayerPage(self, item, start_ticks_for(item, from_start)))

    def toast(self, message):
        self.toasts.add_toast(Adw.Toast(title=message, timeout=3))

    def _on_popped(self, _nav, page):
        if isinstance(page, PlayerPage):
            page.teardown()
        if isinstance(page, (PlayerPage, DetailPage, AlbumPage, ArtistPage)):
            visible = self.nav.get_visible_page()
            if hasattr(visible, "refresh"):
                visible.refresh()

    def _stop_player(self):
        page = self.nav.get_visible_page()
        if isinstance(page, PlayerPage):
            page.teardown()

    # ------------------------------------------------------------ speelt nu

    def _on_track_changed(self):
        track = self.music.current
        set_item_image(self.client, track, 120, 120, self.bar_blur.set_url,
                       still_current=lambda: self.music.current is track)
        self._update_bar()

    def show_lyrics(self):
        if not self._music_active():
            return
        self.now_playing.show_page("lyrics")
        if self.split.get_collapsed():
            self.split.set_show_sidebar(True)
        elif not self.panel_open:
            self._set_panel_open(True)

    def _music_active(self):
        visible = self.nav.get_visible_page()
        return self.music.current is not None and not isinstance(visible, (PlayerPage, LoginPage))

    def _update_bar(self):
        active = self._music_active()
        self._syncing = True
        if not active:
            self.split.set_show_sidebar(False)
            self.bar_revealer.set_reveal_child(False)
        elif self.split.get_collapsed():
            # Smal venster: balk onderaan; het paneel alleen als je het zelf opent.
            self.bar_revealer.set_reveal_child(True)
        else:
            self.split.set_show_sidebar(self.panel_open)
            self.bar_revealer.set_reveal_child(not self.panel_open)
        self._syncing = False

    def _on_sidebar_shown(self, *_):
        if getattr(self, "_syncing", False) or self.split.get_collapsed():
            return
        if self._music_active() and self.split.get_show_sidebar() != self.panel_open:
            self._set_panel_open(self.split.get_show_sidebar())

    def _on_collapsed(self):
        self._syncing = True
        self.split.set_show_sidebar(False)
        self._syncing = False
        GLib.idle_add(lambda: self._update_bar() or False)

    def _set_panel_open(self, open_):
        self.panel_open = open_
        self.config["now_playing_open"] = open_
        self.config.save()
        self._update_bar()

    def toggle_now_playing(self):
        if not self._music_active():
            return
        if self.split.get_collapsed():
            self.split.set_show_sidebar(not self.split.get_show_sidebar())
        else:
            self._set_panel_open(not self.panel_open)

    def close_now_playing_overlay(self):
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)

    def web_info_changed(self):
        self.now_playing.refresh_web_info()
        visible = self.nav.get_visible_page()
        if hasattr(visible, "web_info_changed"):
            visible.web_info_changed()

    def lyrics_setting_changed(self):
        self.now_playing.lyrics.reload()

    def cleanup(self):
        self._stop_player()
        self.music.shutdown()

    def _on_close(self, *_):
        self.cleanup()
        return False
