from gi.repository import Adw, GLib, Gtk, Pango

from . import metadata, webinfo
from .hero import _chip
from .i18n import _, decimal_sep
from .player import start_ticks_for
from .utils import (describe_error, ends_at, episode_code, format_runtime, format_time, run_async,
                    ticks_to_seconds)
from .widgets import (BlurBin, Banner, Thumbnail, clear_box, item_image_url, item_titles, loading_view,
                      pulse_pop, stagger_reveal)
from .wikicard import WikiCard, web_info_enabled


def _backdrop_url(client, item):
    if item.get("BackdropImageTags"):
        return client.image_url(item["Id"], "Backdrop", item["BackdropImageTags"][0], 1920, None, 0), False
    if item.get("ParentBackdropItemId") and item.get("ParentBackdropImageTags"):
        return client.image_url(item["ParentBackdropItemId"], "Backdrop",
                                item["ParentBackdropImageTags"][0], 1920, None, 0), False
    primary = (item.get("ImageTags") or {}).get("Primary")
    if primary:
        return client.image_url(item["Id"], "Primary", primary, 600, None), True
    return None, False


def _blur_url(client, item):
    """Kleine achtergrond (of poster) voor de wazige paginatint."""
    if item.get("BackdropImageTags"):
        return client.image_url(item["Id"], "Backdrop", item["BackdropImageTags"][0], 480, None, 0)
    if item.get("ParentBackdropItemId") and item.get("ParentBackdropImageTags"):
        return client.image_url(item["ParentBackdropItemId"], "Backdrop", item["ParentBackdropImageTags"][0],
                                480, None, 0)
    primary = (item.get("ImageTags") or {}).get("Primary")
    return client.image_url(item["Id"], "Primary", primary, 300, None) if primary else None


def _film_info(client, item):
    """Wikipedia-info voor een film of serie; bij een aflevering die van de serie."""
    series = item.get("Type") in ("Series", "Season", "Episode")
    if item.get("Type") in ("Season", "Episode") and item.get("SeriesId"):
        item = client.get_item(item["SeriesId"])
    ids = item.get("ProviderIds") or {}
    return webinfo.film_info(item.get("Name"), item.get("ProductionYear"), ids.get("Imdb"), ids.get("Tmdb"),
                             series)


def _info_label(text, css=None, selectable=False):
    label = Gtk.Label(label=text, xalign=0, wrap=True, selectable=selectable,
                      wrap_mode=Pango.WrapMode.WORD_CHAR)
    for c in (css or []):
        label.add_css_class(c)
    return label


class EpisodeRow(Gtk.ListBoxRow):
    def __init__(self, page, episode):
        super().__init__()
        self.add_css_class("episode-row")
        self.page = page
        self.episode = episode
        client = page.win.client

        box = Gtk.Box(spacing=14, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        thumb = Thumbnail(192, 108, radius=9)
        thumb.set_url(item_image_url(client, episode, True, 192, 108))
        ud = episode.get("UserData") or {}
        thumb.set_progress((ud.get("PlayedPercentage") or 0) / 100)
        thumb_overlay = Gtk.Overlay(child=thumb, valign=Gtk.Align.START)
        thumb_overlay.add_css_class("episode-thumb")
        play_badge = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=18,
                               halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, can_target=False)
        play_badge.add_css_class("play-overlay")
        play_badge.add_css_class("play-overlay-sm")
        thumb_overlay.add_overlay(play_badge)
        box.append(thumb_overlay)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True,
                       valign=Gtk.Align.CENTER)
        number = episode.get("IndexNumber")
        title = f"{number}. {episode.get('Name')}" if number is not None else episode.get("Name") or ""
        title_label = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title_label.add_css_class("heading")
        text.append(title_label)

        meta = [m for m in (format_runtime(episode.get("RunTimeTicks")),
                            (episode.get("PremiereDate") or "")[:10] or None) if m]
        if meta:
            meta_label = Gtk.Label(label=" · ".join(meta), xalign=0)
            meta_label.add_css_class("dim-label")
            meta_label.add_css_class("caption")
            text.append(meta_label)

        if episode.get("Overview"):
            overview = Gtk.Label(label=episode["Overview"], xalign=0, wrap=True, lines=2,
                                 ellipsize=Pango.EllipsizeMode.END, max_width_chars=60)
            overview.add_css_class("dim-label")
            text.append(overview)
        box.append(text)

        self.played = Gtk.ToggleButton(icon_name="object-select-symbolic", valign=Gtk.Align.CENTER,
                                       active=bool(ud.get("Played")))
        self.played.add_css_class("flat")
        self.played.add_css_class("circular")
        self.played.add_css_class("played-toggle")
        self._update_played_tooltip()
        self.played.connect("toggled", self._on_played)
        box.append(self.played)
        self.set_child(box)

    def _update_played_tooltip(self):
        self.played.set_tooltip_text(_("Markeren als niet gezien") if self.played.get_active()
                                     else _("Markeren als gezien"))

    def _on_played(self, button):
        self._update_played_tooltip()
        pulse_pop(button)
        active = button.get_active()
        run_async(self.page.win.client.set_played, self.episode["Id"], active,
                  on_error=lambda e: self.page.win.toast(describe_error(e)))


class DetailPage(Adw.NavigationPage):
    def __init__(self, win, item, season_id=None):
        super().__init__(title=item.get("Name") or "")
        self.win = win
        self.item = item
        self.season_id = season_id
        self.seasons = []
        self.next_up = None
        self._loaded = False

        toolbar = Adw.ToolbarView(extend_content_to_top_edge=True)
        toolbar.add_css_class("blur-page")
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=260)
        self.stack.add_named(loading_view(), "loading")
        self.scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scrolled.set_child(self.content)
        self.stack.add_named(self.scrolled, "content")
        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic", title=_("Kan niet laden"))
        self.stack.add_named(self.error_page, "error")
        toolbar.set_content(self.stack)
        self.backdrop = BlurBin(child=toolbar)
        self.backdrop.add_css_class("page-blur")
        bp_bin = Adw.BreakpointBin(child=self.backdrop, width_request=360, height_request=300)
        self._narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 620sp"))
        bp_bin.add_breakpoint(self._narrow)
        # Poster naast de titel; in smalle vensters verborgen.
        self._poster_slot = Adw.Bin(valign=Gtk.Align.END)
        self._narrow.add_setter(self._poster_slot, "visible", False)
        self.set_child(bp_bin)
        self.refresh()

    def web_info_changed(self):
        self.refresh()

    # ----------------------------------------------------------------- laden

    def refresh(self):
        client = self.win.client
        item_id = self.item["Id"]

        def fetch():
            item = client.get_item(item_id)
            seasons, next_up = [], None
            if item.get("Type") == "Series":
                seasons = client.get_seasons(item_id)
                nu = client.get_next_up(limit=1, series_id=item_id)
                next_up = nu[0] if nu else None
            return item, seasons, next_up, metadata.is_admin_safe(client)

        run_async(fetch, on_done=self._build, on_error=self._on_error)

    def _on_error(self, e):
        if self.win.handle_auth_error(e):
            return
        if self._loaded:
            self.win.toast(describe_error(e))
        else:
            self.error_page.set_description(describe_error(e))
            self.stack.set_visible_child_name("error")

    def _build(self, data):
        item, seasons, next_up, self.admin = data
        self.item, self.seasons, self.next_up = item, seasons, next_up
        adj = self.scrolled.get_vadjustment()
        scroll = adj.get_value()
        clear_box(self.content)
        client = self.win.client
        is_series = item.get("Type") == "Series"
        self.set_title(item.get("Name") or "")

        # Banner die zacht overloopt in de wazige achtergrond van de pagina
        self.backdrop.set_url(_blur_url(client, item))
        banner = Banner(480, fade=True, side_fade=True)
        url, blur = _backdrop_url(client, item)
        banner.set_url(url, blur)
        overlay = Gtk.Overlay(child=banner)

        head_row = Gtk.Box(spacing=24, margin_start=24, margin_end=24, margin_bottom=8, valign=Gtk.Align.END)
        poster_item = item
        if item.get("Type") == "Episode" and item.get("SeriesId"):
            poster_item = {"Id": item["SeriesId"], "Type": "Series",
                           "ImageTags": {"Primary": item["SeriesPrimaryImageTag"]}
                           if item.get("SeriesPrimaryImageTag") else {}}
        poster_url = item_image_url(client, poster_item, False, 150, 225)
        old_row = self._poster_slot.get_parent()
        if old_row:
            old_row.remove(self._poster_slot)
        if poster_url and item.get("Type") in ("Movie", "Series", "Episode"):
            poster = Thumbnail(150, 225, radius=12)
            poster.set_url(poster_url)
            poster.add_css_class("poster-shadow")
            self._poster_slot.set_child(poster)
            head_row.append(self._poster_slot)

        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.END, hexpand=True)
        if item.get("Type") == "Episode":
            series = Gtk.Button(label=item.get("SeriesName") or "", halign=Gtk.Align.START)
            series.add_css_class("flat")
            series.add_css_class("series-link")
            series.connect("clicked", lambda *_: self.win.open_item(
                {"Id": item["SeriesId"], "Type": "Series", "Name": item.get("SeriesName")}))
            head.append(series)
        title = _info_label(item.get("Name") or "", ["detail-title"])
        head.append(title)
        chips, extra = self._meta_chips(item)
        if chips:
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6, row_spacing=6,
                               max_children_per_line=20, homogeneous=False)
            flow.add_css_class("chip-flow")
            for chip in chips:
                flow.append(chip)
            head.append(flow)
        if extra:
            head.append(_info_label(extra, ["dim-label", "caption"]))
        head.append(self._buttons(item))
        head_row.append(head)
        overlay.add_overlay(Adw.Clamp(maximum_size=1100, child=head_row, valign=Gtk.Align.END))
        self.content.append(overlay)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_start=24, margin_end=24,
                       margin_bottom=36, margin_top=16)
        sections = []

        if item.get("Taglines"):
            w = _info_label(item["Taglines"][0], ["tagline"])
            body.append(w)
            sections.append(w)
        if item.get("Overview"):
            w = _info_label(item["Overview"], ["body", "overview-text"], selectable=True)
            body.append(w)
            sections.append(w)

        facts = self._facts(item)
        if facts:
            body.append(facts)
            sections.append(facts)

        if web_info_enabled(self.win) and item.get("Type") in ("Movie", "Series", "Episode"):
            what = {"Movie": _("Over deze film"), "Series": _("Over de serie")}.get(
                item.get("Type"), _("Over {series}").format(series=item["SeriesName"]) if item.get("SeriesName")
                else _("Over de serie"))
            card = WikiCard(what, collapsed_lines=5)
            body.append(card)
            card.load(_film_info, client, item)

        if is_series and seasons:
            w = self._seasons_section(seasons, next_up)
            body.append(w)
            sections.append(w)

        self.content.append(Adw.Clamp(maximum_size=1100, child=body))
        self.stack.set_visible_child_name("content")
        if self._loaded:
            GLib.timeout_add(80, lambda: adj.set_value(scroll) or False)
        elif sections:
            stagger_reveal(sections)
        self._loaded = True

    # ------------------------------------------------------------- onderdelen

    def _meta_chips(self, item):
        """(chips, extra tekst) zoals 'S1:E3', jaar, duur, leeftijd, ★ 7,8 en 'Eindigt om …'."""
        chips = []
        t = item.get("Type")
        if t == "Episode":
            code = episode_code(item)
            if code:
                chips.append(_chip(code, "accent-chip"))
        elif t == "Movie":
            chips.append(_chip(_("FILM"), "accent-chip"))
        elif t == "Series":
            chips.append(_chip(_("SERIE"), "accent-chip"))
        if t == "Series":
            _name, years = item_titles(item)
            if years:
                chips.append(_chip(years))
        elif item.get("ProductionYear"):
            chips.append(_chip(str(item["ProductionYear"])))
        runtime = format_runtime(item.get("RunTimeTicks"))
        if runtime and t != "Series":
            chips.append(_chip(runtime))
        if item.get("OfficialRating"):
            chips.append(_chip(item["OfficialRating"]))
        if item.get("CommunityRating"):
            chips.append(_chip(f"★ {item['CommunityRating']:.1f}".replace(".", decimal_sep()), "rating-chip"))
        for genre in (item.get("Genres") or [])[:3]:
            chips.append(_chip(genre))
        extra = None
        if t in ("Movie", "Episode", "Video") and item.get("RunTimeTicks"):
            pos = (item.get("UserData") or {}).get("PlaybackPositionTicks") or 0
            extra = ends_at(item["RunTimeTicks"] - pos)
        return chips, extra

    def _buttons(self, item):
        box = Gtk.Box(spacing=12, margin_top=6)
        ud = item.get("UserData") or {}
        t = item.get("Type")

        if t == "Series":
            target = self.next_up
            if target:
                label = _("Afspelen {episode}").format(episode=episode_code(target)).strip()
                pos = (target.get("UserData") or {}).get("PlaybackPositionTicks") or 0
                if pos:
                    label = _("Verder kijken {episode}").format(episode=episode_code(target)).strip()
            else:
                label = _("Afspelen")
            play = self._play_button(label)
            play.connect("clicked", lambda *_: self._play_series())
            box.append(play)
        else:
            resume = start_ticks_for(item)
            if resume:
                play = self._play_button(_("Verder kijken vanaf {time}").format(
                        time=format_time(ticks_to_seconds(resume))))
                play.connect("clicked", lambda *_: self.win.play(item))
                box.append(play)
                restart = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Vanaf het begin"))
                restart.add_css_class("circular")
                restart.add_css_class("glass")
                restart.set_valign(Gtk.Align.CENTER)
                restart.connect("clicked", lambda *_: self.win.play(item, from_start=True))
                box.append(restart)
            else:
                play = self._play_button(_("Afspelen"))
                play.connect("clicked", lambda *_: self.win.play(item))
                box.append(play)

        played = Gtk.ToggleButton(icon_name="object-select-symbolic", active=bool(ud.get("Played")),
                                  valign=Gtk.Align.CENTER)
        played.add_css_class("circular")
        played.add_css_class("glass")
        played.add_css_class("played-toggle")
        played.set_tooltip_text(_("Gezien") if played.get_active() else _("Markeren als gezien"))

        def on_played(button):
            active = button.get_active()
            pulse_pop(button)
            button.set_tooltip_text(_("Gezien") if active else _("Markeren als gezien"))
            run_async(self.win.client.set_played, item["Id"], active,
                      on_done=lambda _r: self.refresh() if t == "Series" else None,
                      on_error=lambda e: self.win.toast(describe_error(e)))
        played.connect("toggled", on_played)
        box.append(played)

        fav = Gtk.ToggleButton(icon_name="starred-symbolic" if ud.get("IsFavorite") else "non-starred-symbolic",
                               active=bool(ud.get("IsFavorite")), valign=Gtk.Align.CENTER,
                               tooltip_text=_("Favoriet"))
        fav.add_css_class("circular")
        fav.add_css_class("glass")
        fav.add_css_class("fav-toggle")

        def on_fav(button):
            active = button.get_active()
            pulse_pop(button)
            button.set_icon_name("starred-symbolic" if active else "non-starred-symbolic")
            run_async(self.win.client.set_favorite, item["Id"], active,
                      on_error=lambda e: self.win.toast(describe_error(e)))
        fav.connect("toggled", on_fav)
        box.append(fav)
        if getattr(self, "admin", False):
            admin_btn = metadata.admin_menu_button(self.win, item, "detail", on_changed=self.refresh)
            admin_btn.add_css_class("glass")
            box.append(admin_btn)
        return box

    def _play_button(self, label):
        button = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic", label=label))
        button.add_css_class("pill")
        button.add_css_class("suggested-action")
        return button

    def _play_series(self):
        if self.next_up:
            self.win.play(self.next_up)
            return
        if not self.seasons:
            return
        client = self.win.client
        series_id = self.item["Id"]
        season_id = self.seasons[0]["Id"]

        def done(episodes):
            if episodes:
                self.win.play(episodes[0])
        run_async(client.get_episodes, series_id, season_id, on_done=done,
                  on_error=lambda e: self.win.toast(describe_error(e)))

    def _facts(self, item):
        rows = []
        if len(item.get("Genres") or []) > 3:
            rows.append(("Genres", ", ".join(item["Genres"])))
        people = item.get("People") or []
        directors = [p["Name"] for p in people if p.get("Type") == "Director"]
        if directors:
            rows.append((_("Regie"), ", ".join(directors)))
        writers = [p["Name"] for p in people if p.get("Type") == "Writer"]
        if writers:
            rows.append((_("Scenario"), ", ".join(writers[:4])))
        actors = [p["Name"] for p in people if p.get("Type") == "Actor"]
        if actors:
            rows.append((_("Met"), ", ".join(actors[:8])))
        if item.get("Studios"):
            rows.append((_("Studio"), ", ".join(s["Name"] for s in item["Studios"][:3])))

        streams = []
        sources = item.get("MediaSources") or []
        if sources:
            streams = sources[0].get("MediaStreams") or []
        video = [s for s in streams if s.get("Type") == "Video"]
        audio = [s for s in streams if s.get("Type") == "Audio"]
        subs = [s for s in streams if s.get("Type") == "Subtitle"]
        if video:
            rows.append(("Video", video[0].get("DisplayTitle") or video[0].get("Codec", "")))
        if audio:
            rows.append(("Audio", ", ".join(s.get("DisplayTitle") or s.get("Language") or "?" for s in audio[:3])
                         + (f" (+{len(audio) - 3})" if len(audio) > 3 else "")))
        if subs:
            langs = []
            for s in subs:
                lang = s.get("Language") or s.get("DisplayTitle") or "?"
                if lang not in langs:
                    langs.append(lang)
            rows.append((_("Ondertitels"), ", ".join(langs[:8]) + (" …" if len(langs) > 8 else "")))

        if not rows:
            return None
        grid = Gtk.Grid(column_spacing=18, row_spacing=8)
        grid.add_css_class("card")
        grid.add_css_class("facts-card")
        for i, (key, value) in enumerate(rows):
            k = Gtk.Label(label=key, xalign=0, yalign=0)
            k.add_css_class("dim-label")
            grid.attach(k, 0, i, 1, 1)
            v = Gtk.Label(label=value, xalign=0, wrap=True, hexpand=True, selectable=True)
            grid.attach(v, 1, i, 1, 1)
        return grid

    def _seasons_section(self, seasons, next_up):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        header = Gtk.Box(spacing=12)
        title = Gtk.Label(label=_("Afleveringen"), xalign=0, hexpand=True)
        title.add_css_class("title-3")
        header.append(title)

        names = [s.get("Name") or _("Seizoen {number}").format(number=s.get('IndexNumber')) for s in seasons]
        dropdown = Gtk.DropDown.new_from_strings(names)
        selected = 0
        wanted = self.season_id or (next_up or {}).get("SeasonId")
        for i, s in enumerate(seasons):
            if s["Id"] == wanted:
                selected = i
        dropdown.set_selected(selected)
        dropdown.set_visible(len(seasons) > 1)
        header.append(dropdown)
        if len(seasons) == 1:
            title.set_label(names[0])
        box.append(header)

        self.episode_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=240,
                                       vhomogeneous=False, interpolate_size=True)
        spinner_box = Gtk.Box(halign=Gtk.Align.CENTER, margin_top=28, margin_bottom=28)
        spinner_box.append(Adw.Spinner(width_request=32, height_request=32))
        self.episode_stack.add_named(spinner_box, "loading")
        self.episode_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.episode_list.add_css_class("boxed-list")
        self.episode_list.connect("row-activated", lambda _l, row: self.win.play(row.episode))
        self.episode_stack.add_named(self.episode_list, "list")
        box.append(self.episode_stack)

        def on_selected(dd, _pspec):
            season = seasons[dd.get_selected()]
            self.season_id = season["Id"]
            self._load_episodes(season["Id"])
        dropdown.connect("notify::selected", on_selected)
        self.season_id = seasons[selected]["Id"]
        self._load_episodes(self.season_id)
        return box

    def _load_episodes(self, season_id):
        client = self.win.client
        series_id = self.item["Id"]
        listbox = self.episode_list
        self.episode_stack.set_visible_child_name("loading")

        def done(episodes):
            if listbox is not self.episode_list or season_id != self.season_id:
                return
            clear_box(listbox)
            for ep in episodes:
                listbox.append(EpisodeRow(self, ep))
            if not episodes:
                listbox.append(Adw.ActionRow(title=_("Geen afleveringen")))
            self.episode_stack.set_visible_child_name("list")

        run_async(client.get_episodes, series_id, season_id, on_done=done,
                  on_error=lambda e: self.win.toast(describe_error(e)))
