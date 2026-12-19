import math

from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango

from . import artwork
from .i18n import _
from .images import load_blurred, load_texture
from .utils import episode_code

POSTER = (150, 225)
LANDSCAPE = (256, 144)
SQUARE = (170, 170)
SIZES = {"poster": POSTER, "landscape": LANDSCAPE, "square": SQUARE, "circle": SQUARE}
MUSIC_TYPES = ("MusicAlbum", "Audio", "MusicArtist", "Playlist")


def shape_for(item, default="poster"):
    """Kies automatisch vierkant voor muziek."""
    if item.get("Type") in MUSIC_TYPES:
        return "square"
    return default


def _shape(shape):
    if shape == "square" or shape == "circle":
        return shape
    if shape is True:
        return "landscape"
    if shape is False or shape is None:
        return "poster"
    return shape


def _cover_rect(tw, th, w, h):
    scale = max(w / tw, h / th)
    dw, dh = tw * scale, th * scale
    return Graphene.Rect().init((w - dw) / 2, (h - dh) / 2, dw, dh)


def _rgba(r, g, b, a):
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = r, g, b, a
    return color


def _stop(offset, color):
    stop = Gsk.ColorStop()
    stop.offset = offset
    stop.color = color
    return stop


def _border_color():
    dark = Adw.StyleManager.get_default().get_dark()
    return _rgba(1, 1, 1, 0.11) if dark else _rgba(0, 0, 0, 0.08)


def _animations_enabled():
    settings = Gtk.Settings.get_default()
    if settings is None:
        return True
    return bool(settings.get_property("gtk-enable-animations"))


_active_anims = set()


def stagger_reveal(widgets, step_ms=45, duration_ms=260):
    """Laat een reeks secties subtiel en vloeiend achter elkaar opkomen."""
    if not widgets or not _animations_enabled():
        return
    for i, widget in enumerate(widgets):
        widget.set_opacity(0.0)
        target = Adw.PropertyAnimationTarget.new(widget, "opacity")
        anim = Adw.TimedAnimation(widget=widget, value_from=0.0, value_to=1.0,
                                  duration=duration_ms, target=target,
                                  easing=Adw.Easing.EASE_OUT_CUBIC)
        _active_anims.add(anim)

        def on_done(a, w=widget):
            _active_anims.discard(a)
            w.set_opacity(1.0)

        anim.connect("done", on_done)

        def start(a=anim, w=widget):
            if w.get_parent() is not None and w.get_mapped():
                a.play()
            else:
                _active_anims.discard(a)
                w.set_opacity(1.0)
            return GLib.SOURCE_REMOVE

        delay = i * step_ms
        if delay == 0:
            GLib.idle_add(start)
        else:
            GLib.timeout_add(delay, start)


def pulse_pop(widget):
    """Korte tactiele veer-animatie op een knop (bijv. favoriet of gezien)."""
    widget.remove_css_class("pop-pulse")

    def trigger():
        widget.add_css_class("pop-pulse")
        GLib.timeout_add(340, lambda: widget.remove_css_class("pop-pulse") or GLib.SOURCE_REMOVE)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(trigger)


class Thumbnail(Gtk.Widget):
    """Afbeelding met vaste afmetingen, bijgesneden ('cover'), afgeronde hoeken,
    vloeiend infaden en een slanke voortgangsbalk."""

    __gtype_name__ = "GeleiThumbnail"

    def __init__(self, width, height, radius=10):
        super().__init__()
        self._width, self._height, self._radius = width, height, radius
        self._texture = None
        self._url = None
        self._progress = 0.0
        self._opacity = 1.0
        self.add_css_class("thumbnail")
        target = Adw.CallbackAnimationTarget.new(self._on_animate)
        self._anim = Adw.TimedAnimation(widget=self, value_from=0.0, value_to=1.0,
                                        duration=240, target=target,
                                        easing=Adw.Easing.EASE_OUT_CUBIC)

    def _on_animate(self, value):
        self._opacity = value
        self.queue_draw()

    def set_url(self, url):
        if url == self._url:
            return
        self._url = url
        self._texture = None
        self._anim.reset()
        self._opacity = 1.0
        self.queue_draw()
        if url:
            sync = [True]

            def on_loaded(texture, url=url):
                if self._url == url:
                    self._texture = texture
                    if sync[0]:
                        self._opacity = 1.0
                        self.queue_draw()
                    else:
                        self._opacity = 0.0
                        self._anim.reset()
                        self._anim.play()

            load_texture(url, on_loaded)
            sync[0] = False

    def set_progress(self, fraction):
        self._progress = max(0.0, min(1.0, fraction or 0.0))
        self.queue_draw()

    def do_measure(self, orientation, for_size):
        size = self._width if orientation == Gtk.Orientation.HORIZONTAL else self._height
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        rect = Graphene.Rect().init(0, 0, w, h)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, self._radius)
        snapshot.push_rounded_clip(rounded)

        placeholder = self.get_color()
        placeholder.alpha = 0.08
        snapshot.append_color(placeholder, rect)

        if self._texture:
            fade = self._opacity < 0.999
            if fade:
                snapshot.push_opacity(self._opacity)
            dest = _cover_rect(self._texture.get_width(), self._texture.get_height(), w, h)
            snapshot.append_scaled_texture(self._texture, Gsk.ScalingFilter.TRILINEAR, dest)
            if fade:
                snapshot.pop()

        if self._progress > 0:
            # Zachte donkere waas onderaan zodat de voortgangspil altijd helder afsteekt.
            scrim_h = min(34, h * 0.28)
            snapshot.append_linear_gradient(
                Graphene.Rect().init(0, h - scrim_h, w, scrim_h),
                Graphene.Point().init(0, h - scrim_h),
                Graphene.Point().init(0, h),
                [_stop(0, _rgba(0, 0, 0, 0)), _stop(1, _rgba(0, 0, 0, 0.72))])
            pad = 8 if w >= 120 else 4
            bar_h = 4
            bar_y = h - bar_h - (7 if h >= 90 else 4)
            bar_w = max(8, w - pad * 2)
            track_rect = Graphene.Rect().init(pad, bar_y, bar_w, bar_h)
            track_rr = Gsk.RoundedRect()
            track_rr.init_from_rect(track_rect, bar_h / 2)
            snapshot.push_rounded_clip(track_rr)
            snapshot.append_color(_rgba(1, 1, 1, 0.28), track_rect)
            accent = Adw.StyleManager.get_default().get_accent_color_rgba()
            fill_w = max(bar_h, bar_w * self._progress)
            fill_rect = Graphene.Rect().init(pad, bar_y, fill_w, bar_h)
            fill_rr = Gsk.RoundedRect()
            fill_rr.init_from_rect(fill_rect, bar_h / 2)
            snapshot.push_rounded_clip(fill_rr)
            snapshot.append_color(accent, fill_rect)
            snapshot.pop()
            snapshot.pop()

        # Subtiele binnenrand zodat donkere hoezen niet wegvallen in de achtergrond.
        border = _border_color()
        snapshot.append_border(rounded, [1.0, 1.0, 1.0, 1.0], [border, border, border, border])
        snapshot.pop()


class EqualizerBars(Gtk.Widget):
    """Subtiele geanimeerde 3-balks equalizer voor het nummer dat nu speelt."""

    __gtype_name__ = "GeleiEqualizerBars"

    def __init__(self, width=16, height=16):
        super().__init__(halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
        self._w = width
        self._h = height
        self._playing = False
        self._phase = 0.0
        self._tick_id = 0
        self._last_us = 0
        self.add_css_class("equalizer-bars")
        self.connect("map", lambda *_: self._sync_tick())
        self.connect("unmap", lambda *_: self._stop_tick())

    def set_playing(self, playing):
        playing = bool(playing)
        if playing == self._playing:
            return
        self._playing = playing
        self._sync_tick()
        self.queue_draw()

    def _sync_tick(self):
        if self._playing and self.get_mapped() and _animations_enabled():
            if not self._tick_id:
                self._last_us = 0
                self._tick_id = self.add_tick_callback(self._on_tick)
        else:
            self._stop_tick()

    def _stop_tick(self):
        if self._tick_id:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = 0

    def _on_tick(self, _widget, clock):
        now = clock.get_frame_time()
        if self._last_us:
            dt = min(0.05, (now - self._last_us) / 1_000_000)
            self._phase += dt
        self._last_us = now
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_measure(self, orientation, for_size):
        size = self._w if orientation == Gtk.Orientation.HORIZONTAL else self._h
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        accent = Adw.StyleManager.get_default().get_accent_color_rgba()
        bar_w = max(2.5, (w - 4) / 3)
        gap = (w - bar_w * 3) / 2
        if self._playing and _animations_enabled():
            t = self._phase
            heights = (
                0.30 + 0.65 * (0.5 + 0.5 * math.sin(t * 7.2)),
                0.35 + 0.62 * (0.5 + 0.5 * math.sin(t * 9.4 + 1.9)),
                0.28 + 0.66 * (0.5 + 0.5 * math.sin(t * 6.1 + 3.7)),
            )
        elif self._playing:
            heights = (0.55, 0.92, 0.68)
        else:
            heights = (0.28, 0.42, 0.28)
        for i, frac in enumerate(heights):
            bh = max(bar_w, h * frac)
            x = i * (bar_w + gap)
            y = h - bh
            rr = Gsk.RoundedRect()
            rr.init_from_rect(Graphene.Rect().init(x, y, bar_w, bh), bar_w / 2)
            snapshot.push_rounded_clip(rr)
            snapshot.append_color(accent, Graphene.Rect().init(x, y, bar_w, bh))
            snapshot.pop()


def scroll_passthrough(scale):
    """Het scrollwiel verandert de schuifbalk niet, maar scrolt de pagina eromheen.

    Voor schuifbalken in een scrollbaar paneel: anders verschuif je volume of positie per ongeluk
    als je naar beneden scrolt en de muis er net overheen gaat. Klikken en slepen werken gewoon.
    """
    controller = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
    # Vangfase: wij krijgen het scrollen vóór de schuifbalk zelf, en houden het daar tegen.
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def on_scroll(ctrl, _dx, dy):
        scrolled = scale.get_ancestor(Gtk.ScrolledWindow)
        if scrolled is not None and dy:
            adj = scrolled.get_vadjustment()
            if ctrl.get_unit() == Gdk.ScrollUnit.SURFACE:
                delta = dy                                              # touchpad: pixels
            else:
                delta = dy * max(40.0, adj.get_page_size() ** (2 / 3))  # muiswiel: zoals GTK zelf
            upper = adj.get_upper() - adj.get_page_size()
            adj.set_value(max(adj.get_lower(), min(upper, adj.get_value() + delta)))
        return True

    controller.connect("scroll", on_scroll)
    scale.add_controller(controller)
    return controller


class Banner(Gtk.Widget):
    """Brede achtergrondafbeelding bovenaan een pagina.

    fade: loopt onderaan (en links) zacht over in wat erachter ligt, via een alfamasker;
    zo vloeit de foto over in de wazige achtergrond van de pagina.
    """

    __gtype_name__ = "GeleiBanner"

    def __init__(self, height, fade=False, side_fade=False, ratio=None, max_height=None, window_fraction=None,
                 on_resize=None):
        """height: (minimale) hoogte. Met ratio groeit de hoogte mee met de breedte (hoogte = breedte ×
        ratio), tot max_height en tot window_fraction van de vensterhoogte; zo blijft er bij volledig
        scherm niet maar een smalle strook van de afbeelding over."""
        super().__init__(hexpand=True)
        self._height = height
        self._ratio = ratio
        self._max_height = max_height
        self._window_fraction = window_fraction
        self._root_handlers = []
        # on_resize(gewenste_hoogte): voor ouders die geen hoogte-voor-breedte doorgeven (Adw.Carousel).
        self._on_resize = on_resize
        self._last_width = 0
        self._texture = None
        self._previous = None      # vorige afbeelding, tot de nieuwe is ingeladen (overvloeien)
        self._blur = False
        self._url = None
        self._fade = fade
        self._side_fade = side_fade
        self._opacity = 1.0
        self.add_css_class("banner")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        target = Adw.CallbackAnimationTarget.new(self._on_animate)
        self._animation = Adw.TimedAnimation(widget=self, value_from=0, value_to=1, duration=480,
                                             target=target, easing=Adw.Easing.EASE_OUT_CUBIC)

    def _on_animate(self, value):
        self._opacity = value
        if value >= 1:
            self._previous = None
        self.queue_draw()

    def do_realize(self):
        Gtk.Widget.do_realize(self)
        root = self.get_root()
        if self._window_fraction and root is not None:
            # Vensterhoogte verandert (ook volledig scherm/maximaliseren): hoogte opnieuw bepalen.
            for prop in ("notify::default-height", "notify::fullscreened", "notify::maximized"):
                self._root_handlers.append((root, root.connect(prop, self._on_root_resized)))

    def do_unrealize(self):
        for obj, handler in self._root_handlers:
            obj.disconnect(handler)
        self._root_handlers = []
        Gtk.Widget.do_unrealize(self)

    def _on_root_resized(self, *_args):
        # Na een toestandswissel heeft het venster pas een frame later zijn nieuwe maat.
        def again():
            self.queue_resize()
            self._report_size(force=True)
            return GLib.SOURCE_REMOVE
        again()
        GLib.timeout_add(120, again)

    def _report_size(self, force=False):
        width = self.get_width()
        if self._on_resize is not None and width > 0 and (force or width != self._last_width):
            self._last_width = width
            self._on_resize(self.height_for_width(width))

    def height_for_width(self, width):
        if not self._ratio or width <= 0:
            return self._height
        height = max(self._height, width * self._ratio)
        if self._max_height:
            height = min(height, self._max_height)
        if self._window_fraction:
            root = self.get_root()
            window_height = root.get_height() if root is not None else 0
            if window_height > 0:
                height = min(height, max(self._height, window_height * self._window_fraction))
        return int(height)

    def set_url(self, url, blur=False):
        if url == self._url and blur == self._blur:
            return
        # De oude afbeelding blijft staan tot de nieuwe binnen is (geen flits naar leeg).
        if self._texture is not None:
            self._previous = self._texture
        self._url, self._blur, self._texture = url, blur, None
        self.queue_draw()
        if url:
            def on_loaded(texture, url=url):
                if self._url == url:
                    self._texture = texture
                    self._opacity = 0.0
                    self._animation.reset()
                    self._animation.play()
            load_texture(url, on_loaded)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH if self._ratio else Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 0, 0, -1, -1
        height = self.height_for_width(for_size) if for_size > 0 else self._height
        return self._height, height, -1, -1

    def _draw_texture(self, snapshot, texture, w, h, zoom=1.0):
        if self._blur:
            snapshot.push_blur(40)
        dest = _cover_rect(texture.get_width(), texture.get_height(), w, h)
        if self._blur:
            dest = dest.inset_r(-60, -60)
        if zoom != 1.0:
            snapshot.save()
            snapshot.translate(Graphene.Point().init(w / 2, h / 2))
            snapshot.scale(zoom, zoom)
            snapshot.translate(Graphene.Point().init(-w / 2, -h / 2))
            snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.TRILINEAR, dest)
            snapshot.restore()
        else:
            snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.TRILINEAR, dest)
        if self._blur:
            snapshot.pop()

    def _draw_image(self, snapshot, w, h):
        # Overvloeien: de vorige afbeelding volledig, de nieuwe er met oplopende dekking en subtiele
        # krimp-in-rust ('settle') overheen voor een filmisch gevoel.
        if self._previous is not None:
            self._draw_texture(snapshot, self._previous, w, h)
        if self._texture is not None:
            crossfade = self._previous is not None and self._opacity < 1
            zoom = 1.0 + 0.032 * (1.0 - self._opacity) if self._opacity < 0.999 else 1.0
            if crossfade:
                snapshot.push_opacity(self._opacity)
            self._draw_texture(snapshot, self._texture, w, h, zoom=zoom)
            if crossfade:
                snapshot.pop()

    def _draw_scrim(self, snapshot, w, h):
        if not self._side_fade:
            return
        # Vloeiende multi-stop waas links en subtiele bodemwaas zodat tekst altijd scherp leesbaar is.
        bg = self.get_color()
        snapshot.append_linear_gradient(
            Graphene.Rect().init(0, 0, w * 0.74, h), Graphene.Point().init(0, 0),
            Graphene.Point().init(w * 0.74, 0),
            [_stop(0, _rgba(bg.red, bg.green, bg.blue, 0.80)),
             _stop(0.32, _rgba(bg.red, bg.green, bg.blue, 0.56)),
             _stop(0.66, _rgba(bg.red, bg.green, bg.blue, 0.18)),
             _stop(1, _rgba(bg.red, bg.green, bg.blue, 0))])

    def do_snapshot(self, snapshot):
        if self._on_resize is not None and self.get_width() != self._last_width:
            GLib.idle_add(lambda: self._report_size() or GLib.SOURCE_REMOVE)
        if not self._texture and not self._previous:
            return
        w, h = self.get_width(), self.get_height()
        rect = Graphene.Rect().init(0, 0, w, h)
        snapshot.push_clip(rect)
        fade_in = self._previous is None and self._opacity < 1   # eerste afbeelding: alles infaden
        if fade_in:
            snapshot.push_opacity(self._opacity)
        if self._fade:
            snapshot.push_mask(Gsk.MaskMode.ALPHA)
            # Zacht verlopend alfamasker onderaan zodat de foto naadloos in de achtergrond vloeit.
            snapshot.append_linear_gradient(
                rect, Graphene.Point().init(0, 0), Graphene.Point().init(0, h),
                [_stop(0, _rgba(1, 1, 1, 1)),
                 _stop(0.42, _rgba(1, 1, 1, 1)),
                 _stop(0.68, _rgba(1, 1, 1, 0.72)),
                 _stop(0.86, _rgba(1, 1, 1, 0.25)),
                 _stop(1, _rgba(1, 1, 1, 0))])
            snapshot.pop()
            self._draw_image(snapshot, w, h)
            self._draw_scrim(snapshot, w, h)
            snapshot.pop()
        else:
            self._draw_image(snapshot, w, h)
            self._draw_scrim(snapshot, w, h)
        if fade_in:
            snapshot.pop()
        snapshot.pop()


class CoverArt(Gtk.Widget):
    """Vierkante hoes die meeschaalt met de beschikbare breedte (tot max_size), met vloeiend
    overvloeien tussen nummers en een subtiele veer-animatie bij pauzeren/afspelen."""

    __gtype_name__ = "GeleiCoverArt"

    def __init__(self, max_size=360, radius=14):
        super().__init__(halign=Gtk.Align.CENTER)
        self._max, self._radius = max_size, radius
        self._texture = None
        self._previous = None
        self._url = None
        self._fade = 1.0
        self._scale = 1.0
        self._playing = True

        fade_target = Adw.CallbackAnimationTarget.new(self._on_fade)
        self._fade_anim = Adw.TimedAnimation(widget=self, value_from=0.0, value_to=1.0,
                                             duration=340, target=fade_target,
                                             easing=Adw.Easing.EASE_OUT_CUBIC)
        scale_target = Adw.CallbackAnimationTarget.new(self._on_scale)
        params = Adw.SpringParams.new(0.76, 1.0, 260.0)
        self._scale_anim = Adw.SpringAnimation(widget=self, value_from=1.0, value_to=1.0,
                                               spring_params=params, target=scale_target)

    def _on_fade(self, value):
        self._fade = value
        if value >= 1.0:
            self._previous = None
        self.queue_draw()

    def _on_scale(self, value):
        self._scale = value
        self.queue_draw()

    def set_playing(self, playing):
        """Laat de hoes subtiel opkomen tijdens afspelen en iets tot rust komen bij pauze."""
        playing = bool(playing)
        if playing == self._playing:
            return
        self._playing = playing
        target = 1.0 if playing else 0.92
        self._scale_anim.set_value_from(self._scale)
        self._scale_anim.set_value_to(target)
        self._scale_anim.play()

    def set_url(self, url):
        if url == self._url:
            return
        if self._texture is not None:
            self._previous = self._texture
        self._url = url
        if not url:
            self._texture = None
            self._previous = None
            self._fade = 1.0
            self.queue_draw()
            return

        def on_loaded(texture, url=url):
            if self._url == url:
                self._texture = texture
                self._fade = 0.0
                self._fade_anim.reset()
                self._fade_anim.play()

        load_texture(url, on_loaded)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 120, self._max, -1, -1
        if for_size < 0:
            return 120, self._max, -1, -1
        size = min(for_size, self._max)
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        side = min(w, h)
        scaled = side * self._scale
        x = (w - scaled) / 2
        y = (h - scaled) / 2
        rect = Graphene.Rect().init(x, y, scaled, scaled)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, self._radius * self._scale)

        # Schaduw ademt mee met de afspeelstatus (dieper bij afspelen, rustiger bij pauze).
        lift = max(0.0, min(1.0, (self._scale - 0.90) / 0.12))
        shadow = _rgba(0, 0, 0, 0.24 + 0.18 * lift)
        snapshot.append_outset_shadow(rounded, shadow, 0, 4 + 5 * lift, 0, 12 + 12 * lift)

        snapshot.push_rounded_clip(rounded)
        placeholder = self.get_color()
        placeholder.alpha = 0.1
        snapshot.append_color(placeholder, rect)

        if self._previous is not None:
            dest = _cover_rect(self._previous.get_width(), self._previous.get_height(), scaled, scaled)
            dest = dest.offset_r(x, y)
            snapshot.append_scaled_texture(self._previous, Gsk.ScalingFilter.TRILINEAR, dest)

        if self._texture is not None:
            fade = self._fade < 0.999
            if fade:
                snapshot.push_opacity(self._fade)
            dest = _cover_rect(self._texture.get_width(), self._texture.get_height(), scaled, scaled)
            dest = dest.offset_r(x, y)
            snapshot.append_scaled_texture(self._texture, Gsk.ScalingFilter.TRILINEAR, dest)
            if fade:
                snapshot.pop()

        border = _border_color()
        snapshot.append_border(rounded, [1.0, 1.0, 1.0, 1.0], [border, border, border, border])
        snapshot.pop()


class BlurBin(Adw.Bin):
    """Wazige, gedempte versie van een hoes als achtergrond (zoals bij Spotify).

    height: alleen de bovenste zoveel pixels, die onderaan overlopen in de achtergrondkleur;
    None: de hele widget. De achtergrondkleur komt uit CSS (.blur-bin { color: … }).
    """

    __gtype_name__ = "GeleiBlurBin"

    def __init__(self, child=None, height=None, sidebar=False):
        super().__init__(child=child)
        self._height = height
        self._url = None
        self._texture = self._previous = None
        self._fade = 1.0
        self.add_css_class("blur-bin")
        if sidebar:
            self.add_css_class("sidebar-blur")
        target = Adw.CallbackAnimationTarget.new(self._on_animate)
        self._animation = Adw.TimedAnimation(widget=self, value_from=0, value_to=1, duration=560,
                                             target=target, easing=Adw.Easing.EASE_IN_OUT_SINE)

    def _on_animate(self, value):
        self._fade = value
        self.queue_draw()

    def set_url(self, url):
        if url == self._url:
            return
        self._url = url
        if not url:
            self._previous, self._texture = self._texture, None
            self._animation.reset()
            self._animation.play()
            return

        def on_loaded(result, url=url):
            if self._url != url:
                return
            self._previous = self._texture
            self._texture = result[0]
            self._animation.reset()
            self._animation.play()
        load_blurred(url, on_loaded)

    def _draw_texture(self, snapshot, texture, alpha, w, h):
        if not texture or alpha <= 0:
            return
        snapshot.push_opacity(alpha)
        dest = _cover_rect(texture.get_width(), texture.get_height(), w, h)
        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.LINEAR, dest)
        snapshot.pop()

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        bg = self.get_color()
        snapshot.append_color(bg, Graphene.Rect().init(0, 0, w, h))
        region = h if self._height is None else min(h, self._height)
        dark = Adw.StyleManager.get_default().get_dark()
        strength = 0.64 if dark else 0.42
        if self._height is None:
            strength = 0.52 if dark else 0.34
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, region))
        self._draw_texture(snapshot, self._previous, strength * (1 - self._fade), w, region)
        self._draw_texture(snapshot, self._texture, strength * self._fade, w, region)
        snapshot.pop()
        if self._height is not None:
            start = region * 0.22
            snapshot.append_linear_gradient(
                Graphene.Rect().init(0, start, w, region - start + 1),
                Graphene.Point().init(0, start), Graphene.Point().init(0, region),
                [_stop(0, _rgba(bg.red, bg.green, bg.blue, 0)),
                 _stop(0.65, _rgba(bg.red, bg.green, bg.blue, 0.72)),
                 _stop(1, bg)])
        child = self.get_child()
        if child:
            self.snapshot_child(child, snapshot)


def item_image_url(client, item, landscape, width, height):
    """Kies de beste afbeelding voor een item."""
    w, h = width * 2, height * 2
    t = item.get("Type")
    tags = item.get("ImageTags") or {}
    iid = item.get("Id")

    if t == "Audio":
        if tags.get("Primary"):
            return client.image_url(iid, "Primary", tags["Primary"], w, h)
        if item.get("AlbumId") and item.get("AlbumPrimaryImageTag"):
            return client.image_url(item["AlbumId"], "Primary", item["AlbumPrimaryImageTag"], w, h)
        return None

    if landscape:
        if t in ("Episode", "CollectionFolder", "UserView") and tags.get("Primary"):
            return client.image_url(iid, "Primary", tags["Primary"], w, h)
        if tags.get("Thumb"):
            return client.image_url(iid, "Thumb", tags["Thumb"], w, h)
        if item.get("BackdropImageTags"):
            return client.image_url(iid, "Backdrop", item["BackdropImageTags"][0], w, h, index=0)
        if item.get("ParentThumbItemId") and item.get("ParentThumbImageTag"):
            return client.image_url(item["ParentThumbItemId"], "Thumb", item["ParentThumbImageTag"], w, h)
        if item.get("ParentBackdropItemId") and item.get("ParentBackdropImageTags"):
            return client.image_url(item["ParentBackdropItemId"], "Backdrop",
                                    item["ParentBackdropImageTags"][0], w, h, index=0)
        if tags.get("Primary"):
            return client.image_url(iid, "Primary", tags["Primary"], w, h)
        return None

    if t == "Episode" and item.get("SeriesId") and item.get("SeriesPrimaryImageTag"):
        return client.image_url(item["SeriesId"], "Primary", item["SeriesPrimaryImageTag"], w, h)
    if tags.get("Primary"):
        return client.image_url(iid, "Primary", tags["Primary"], w, h)
    if t == "Season" and item.get("SeriesId") and item.get("SeriesPrimaryImageTag"):
        return client.image_url(item["SeriesId"], "Primary", item["SeriesPrimaryImageTag"], w, h)
    return None


def set_item_image(client, item, width, height, *setters, still_current=None):
    """Zet de afbeelding van een (muziek)item op één of meer widgets (set_url-functies);
    zonder afbeelding op de server wordt er online een gezocht. still_current() voorkomt
    dat een laat binnenkomende afbeelding een inmiddels ander item overschrijft."""
    url = item_image_url(client, item, False, width, height) if item else None
    for setter in setters:
        setter(url)
    if item and url is None:
        def found(online):
            if still_current is None or still_current():
                for setter in setters:
                    setter(online)
        artwork.fill(client, item, found)


def item_titles(item, landscape=False):
    t = item.get("Type")
    name = item.get("Name") or ""
    if t == "Episode":
        code = episode_code(item)
        sub = f"{code} · {name}" if code else name
        return item.get("SeriesName") or name, sub
    if t == "Series":
        start = item.get("ProductionYear")
        if start:
            end = (item.get("EndDate") or "")[:4]
            if item.get("Status") == "Ended" and end and end != str(start):
                return name, f"{start}–{end}"
            if item.get("Status") == "Continuing":
                return name, f"{start}–"
            return name, str(start)
        return name, ""
    if t in ("Movie", "Video", "BoxSet"):
        return name, str(item.get("ProductionYear") or "")
    if t == "MusicAlbum":
        return name, item.get("AlbumArtist") or ", ".join(item.get("Artists") or [])
    if t == "Audio":
        return name, ", ".join(item.get("Artists") or []) or item.get("AlbumArtist") or ""
    if t == "MusicArtist":
        return name, _("Artiest")
    return name, ""


class PosterCard(Gtk.Box):
    def __init__(self, client, shape="poster", playable=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.add_css_class("poster-card")
        self.client = client
        shape = _shape(shape)
        self.landscape = shape == "landscape"
        self.circle = shape == "circle"
        self.size = SIZES[shape]
        self.thumb = Thumbnail(*self.size, radius=self.size[0] / 2 if self.circle else 11)
        self.badge = Gtk.Image(icon_name="object-select-symbolic", halign=Gtk.Align.END,
                               valign=Gtk.Align.START, visible=False, can_target=False)
        self.badge.add_css_class("badge")
        self.count = Gtk.Label(halign=Gtk.Align.END, valign=Gtk.Align.START, visible=False, can_target=False)
        self.count.add_css_class("badge")
        self.count.add_css_class("count-badge")
        self.placeholder = Gtk.Image(pixel_size=48, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                     visible=False, can_target=False)
        self.placeholder.add_css_class("dim-label")
        overlay = Gtk.Overlay(child=self.thumb)
        overlay.add_css_class("card-thumb")
        if self.circle:
            overlay.add_css_class("card-thumb-circle")
        overlay.add_overlay(self.placeholder)
        if playable:
            play_badge = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=20,
                                   halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, can_target=False)
            play_badge.add_css_class("play-overlay")
            overlay.add_overlay(play_badge)
        overlay.add_overlay(self.badge)
        overlay.add_overlay(self.count)
        self.append(overlay)

        xalign = 0.5 if self.circle else 0
        self.title = Gtk.Label(xalign=xalign, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.title.add_css_class("card-title")
        self.subtitle = Gtk.Label(xalign=xalign, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        self.subtitle.add_css_class("dim-label")
        self.subtitle.add_css_class("caption")
        self.append(self.title)
        self.append(self.subtitle)

    def set_item(self, item):
        self.item = item
        url = item_image_url(self.client, item, self.landscape, *self.size)
        self.thumb.set_url(url)
        self.placeholder.set_visible(url is None)
        if url is None:
            # Geen afbeelding op de server: online zoeken (albums, nummers, artiesten).
            def found(online, it=item):
                if self.item is it:
                    self.thumb.set_url(online)
                    self.placeholder.set_visible(False)
            artwork.fill(self.client, item, found)
        music = item.get("Type") in MUSIC_TYPES
        icon = "audio-x-generic-symbolic" if music else "video-x-generic-symbolic"
        if item.get("Type") == "MusicArtist":
            icon = "avatar-default-symbolic"
        self.placeholder.set_from_icon_name(icon)
        title, subtitle = item_titles(item, self.landscape)
        self.title.set_label(title)
        self.subtitle.set_label(subtitle)
        self.subtitle.set_visible(bool(subtitle))
        self.set_tooltip_text(item.get("Name"))
        ud = item.get("UserData") or {}
        self.thumb.set_progress((ud.get("PlayedPercentage") or 0) / 100)
        unplayed = ud.get("UnplayedItemCount") or 0
        is_container = item.get("Type") in ("Series", "Season", "BoxSet")
        self.count.set_visible(is_container and unplayed > 0)
        self.count.set_label(str(unplayed))
        self.badge.set_visible(bool(ud.get("Played")) and item.get("Type") not in ("CollectionFolder", "UserView"))


def card_button(client, item, shape, callback, playable=False):
    card = PosterCard(client, _shape(shape), playable=playable)
    card.set_item(item)
    button = Gtk.Button(child=card)
    button.add_css_class("flat")
    button.add_css_class("card-button")
    button.connect("clicked", lambda *_: callback(item))
    return button


class Shelf(Gtk.Box):
    """Titel met navigatiepijltjes en een horizontaal scrollende rij kaarten."""

    def __init__(self, title, outer_adjustment=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("shelf")

        head = Gtk.Box(spacing=6, margin_start=18, margin_end=18)
        label = Gtk.Label(label=title, xalign=0, hexpand=True, valign=Gtk.Align.CENTER)
        label.add_css_class("section-title")
        head.append(label)

        self._nav_box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER, visible=False)
        self._prev_btn = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Terug scrollen"))
        self._next_btn = Gtk.Button(icon_name="go-next-symbolic", tooltip_text=_("Verder scrollen"))
        for b, direction in ((self._prev_btn, -1), (self._next_btn, 1)):
            b.add_css_class("flat")
            b.add_css_class("circular")
            b.add_css_class("shelf-nav")
            b.connect("clicked", lambda _btn, d=direction: self._scroll_step(d))
            self._nav_box.append(b)
        head.append(self._nav_box)
        self.append(head)

        # Extra verticale marge zodat kaarten bij het zweven (-4 px + schaduw) niet afgekapt worden.
        self.row = Gtk.Box(spacing=6, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        self.scroller = Gtk.ScrolledWindow(child=self.row, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                           hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.append(self.scroller)

        self._hadj = self.scroller.get_hadjustment()
        self._hadj.connect("changed", lambda *_: self._update_nav())
        self._hadj.connect("value-changed", lambda *_: self._update_nav())
        target = Adw.CallbackAnimationTarget.new(self._hadj.set_value)
        self._scroll_anim = Adw.TimedAnimation(widget=self.scroller, value_from=0, value_to=0,
                                               duration=380, target=target,
                                               easing=Adw.Easing.EASE_OUT_CUBIC)

        self._outer = outer_adjustment
        if outer_adjustment is not None:
            ctrl = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
            ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            ctrl.connect("scroll", self._on_scroll)
            self.scroller.add_controller(ctrl)

    def _update_nav(self):
        adj = self._hadj
        max_val = max(0.0, adj.get_upper() - adj.get_page_size())
        overflow = max_val > 8
        self._nav_box.set_visible(overflow)
        if overflow:
            val = adj.get_value()
            self._prev_btn.set_sensitive(val > 2)
            self._next_btn.set_sensitive(val < max_val - 2)

    def _scroll_step(self, direction):
        adj = self._hadj
        page = adj.get_page_size()
        if page <= 0:
            return
        max_val = max(0.0, adj.get_upper() - page)
        step = max(240.0, page * 0.76)
        current = adj.get_value()
        dest = max(0.0, min(max_val, current + direction * step))
        self._scroll_anim.set_value_from(current)
        self._scroll_anim.set_value_to(dest)
        self._scroll_anim.play()

    def _on_scroll(self, ctrl, dx, dy):
        # Met een muiswiel scrollt de pagina verticaal, niet de rij horizontaal.
        if ctrl.get_unit() == Gdk.ScrollUnit.WHEEL and dy:
            self._outer.set_value(self._outer.get_value() + dy * 80)
            return True
        return False

    def add(self, widget):
        self.row.append(widget)


class ItemObject(GObject.Object):
    __gtype_name__ = "GeleiItem"

    def __init__(self, data):
        super().__init__()
        self.data = data


def clear_box(box):
    child = box.get_first_child()
    while child:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


def loading_view():
    spinner = Adw.Spinner(width_request=48, height_request=48,
                          halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    return spinner
