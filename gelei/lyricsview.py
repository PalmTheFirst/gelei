"""Songtekstweergave die meeloopt met het nummer (zoals bij Spotify)."""

import bisect

from gi.repository import Adw, GLib, Gtk, Pango

from . import lyrics
from .i18n import _
from .utils import run_async


def online_lyrics_enabled(win):
    return win.config.get("online_lyrics", True)


class LyricsView(Gtk.Box):
    """Grote, meelopende songtekst. Klik op een regel om ernaar te springen."""

    def __init__(self, win, player):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.add_css_class("lyrics-view")
        self.win = win
        self.player = player
        self._gen = 0
        self._track_id = None
        self._loaded_for = None
        self._starts = []
        self._rows = []
        self._active = -1
        self._tick_id = 0
        self._user_scroll_until = 0
        self._wanted = False

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260,
                               vexpand=True)
        spinner = Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER,
                              valign=Gtk.Align.CENTER)
        self.stack.add_named(spinner, "loading")

        self.message = Adw.StatusPage(icon_name="media-view-subtitles-symbolic")
        self.message.add_css_class("compact")
        self.prefs_button = Gtk.Button(label=_("Voorkeuren"), halign=Gtk.Align.CENTER,
                                       action_name="app.preferences", visible=False)
        self.prefs_button.add_css_class("pill")
        self.message.set_child(self.prefs_button)
        self.stack.add_named(self.message, "message")

        self.scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_start=12,
                             margin_end=12, margin_top=18, margin_bottom=160)
        self.scrolled.set_child(self.lines)
        self.stack.add_named(self.scrolled, "content")
        self.append(self.stack)

        self.source = Gtk.Label(xalign=0, margin_start=24, margin_end=24, margin_top=6, margin_bottom=10,
                                visible=False, wrap=True)
        self.source.add_css_class("caption")
        self.source.add_css_class("dim-label")
        self.append(self.source)

        # Zelf scrollen pauzeert het meelopen even.
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_user_scroll)
        self.scrolled.add_controller(scroll)
        drag = Gtk.GestureDrag()
        drag.connect("drag-update", self._on_user_scroll)
        self.scrolled.add_controller(drag)

        target = Adw.CallbackAnimationTarget.new(self._scroll_to_value)
        self._scroll_anim = Adw.TimedAnimation(widget=self.scrolled, value_from=0, value_to=0, duration=450,
                                               target=target, easing=Adw.Easing.EASE_OUT_CUBIC)

        self.connect("map", lambda *_: self._start_ticking())
        self.connect("unmap", lambda *_: self._stop_ticking())
        player.connect("track-changed", lambda *_: self._on_track_changed())

    # ---------------------------------------------------------------- laden

    def set_wanted(self, wanted):
        """Alleen ophalen als de songtekst ook echt getoond wordt."""
        self._wanted = wanted
        if wanted:
            self._ensure_loaded()

    def reload(self):
        self._loaded_for = None
        if self._wanted:
            self._ensure_loaded()

    def _on_track_changed(self):
        track = self.player.current
        self._track_id = track.get("Id") if track else None
        if self._wanted:
            self._ensure_loaded()

    def _ensure_loaded(self):
        track = self.player.current
        if not track or self._loaded_for == track.get("Id"):
            return
        self._loaded_for = track.get("Id")
        self._gen += 1
        gen = self._gen
        self._clear_lines()
        self.source.set_visible(False)
        self.stack.set_visible_child_name("loading")
        online = online_lyrics_enabled(self.win)

        def done(result):
            if gen == self._gen:
                self._show(result, online)

        def failed(e):
            if gen != self._gen:
                return
            self._loaded_for = None  # later opnieuw proberen
            if isinstance(e, lyrics.webinfo.RateLimited):
                self._show_message(_("Even geduld"), _("LRCLIB vraagt om even te wachten."))
            else:
                self._show_message(_("Kon de songtekst niet ophalen"), _("Controleer je internetverbinding."))

        run_async(lyrics.find, self.win.client, track, online, on_done=done, on_error=failed)

    def _show_message(self, title, description, prefs=False):
        self.message.set_title(title)
        self.message.set_description(description)
        self.prefs_button.set_visible(prefs)
        self.stack.set_visible_child_name("message")

    def _show(self, result, online):
        if not result:
            if online:
                self._show_message(_("Geen songtekst gevonden"),
                                   _("Niet op je server en niet bij LRCLIB."))
            else:
                self._show_message(_("Geen songtekst op je server"),
                                   _("Zet ‘Songteksten online zoeken’ aan om LRCLIB te doorzoeken."), prefs=True)
            return
        if not result["lines"]:
            self._show_message(_("Instrumentaal"), _("Dit nummer heeft geen tekst."))
            return
        synced = result["synced"]
        self._starts = [line[0] for line in result["lines"]] if synced else []
        self._rows = []
        for start, text in result["lines"]:
            label = Gtk.Label(label=text or "♪", xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            if synced:
                row = Gtk.Button(child=label)
                row.add_css_class("flat")
                row.connect("clicked", lambda _b, s=start: self.player.seek(max(0.0, s) * 1e9))
            else:
                row = label
                label.set_selectable(True)
                label.set_margin_start(8)
                label.set_margin_end(8)
            row.add_css_class("lyric-line")
            if not synced:
                row.add_css_class("lyric-plain")
            if not text:
                row.add_css_class("lyric-gap")
            self.lines.append(row)
            self._rows.append(row)
        self._active = -1
        source = _("je Jellyfin-server") if result["source"] == "jellyfin" else "LRCLIB"
        note = "" if synced else _(" · niet gesynchroniseerd")
        self.source.set_label(_("Songtekst via {source}{note}").format(source=source, note=note))
        self.source.set_visible(True)
        self.stack.set_visible_child_name("content")
        self.scrolled.get_vadjustment().set_value(0)
        self._tick()

    def _clear_lines(self):
        child = self.lines.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.lines.remove(child)
            child = nxt
        self._rows, self._starts, self._active = [], [], -1

    # ----------------------------------------------------------- meelopen

    def _start_ticking(self):
        if not self._tick_id:
            self._tick_id = GLib.timeout_add(150, self._tick)

    def _stop_ticking(self):
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0

    def _tick(self):
        if not self._starts or not self.player.current:
            return GLib.SOURCE_CONTINUE
        # Iets vooruit kijken: de regel licht op als hij begint te klinken.
        pos = self.player.position() / 1e9 + 0.25
        index = bisect.bisect_right(self._starts, pos) - 1
        if index != self._active:
            self._set_active(index)
        return GLib.SOURCE_CONTINUE

    def _set_active(self, index):
        self._active = index
        for i, row in enumerate(self._rows):
            for css, on in (("lyric-active", i == index), ("lyric-past", i < index)):
                if on:
                    row.add_css_class(css)
                else:
                    row.remove_css_class(css)
        if index >= 0 and GLib.get_monotonic_time() > self._user_scroll_until:
            GLib.idle_add(self._scroll_to_row, index)

    def _scroll_to_row(self, index):
        if index != self._active or index >= len(self._rows):
            return GLib.SOURCE_REMOVE
        row = self._rows[index]
        viewport = self.scrolled.get_child()
        ok, point = row.compute_point(viewport, _point(0, 0))
        if not ok:
            return GLib.SOURCE_REMOVE
        adj = self.scrolled.get_vadjustment()
        y = point.y + adj.get_value()
        target = y + row.get_height() / 2 - adj.get_page_size() * 0.38
        target = max(adj.get_lower(), min(target, adj.get_upper() - adj.get_page_size()))
        self._scroll_anim.set_value_from(adj.get_value())
        self._scroll_anim.set_value_to(target)
        self._scroll_anim.play()
        return GLib.SOURCE_REMOVE

    def _scroll_to_value(self, value):
        self.scrolled.get_vadjustment().set_value(value)

    def _on_user_scroll(self, *_):
        if self._scroll_anim.get_state() == Adw.AnimationState.PLAYING:
            self._scroll_anim.pause()
        self._user_scroll_until = GLib.get_monotonic_time() + 3_500_000
        return False


def _point(x, y):
    from gi.repository import Graphene

    return Graphene.Point().init(x, y)
