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


class Thumbnail(Gtk.Widget):
    """Afbeelding met vaste afmetingen, bijgesneden ('cover'), afgeronde hoeken en voortgangsbalk."""

    __gtype_name__ = "GeleiThumbnail"

    def __init__(self, width, height, radius=10):
        super().__init__()
        self._width, self._height, self._radius = width, height, radius
        self._texture = None
        self._url = None
        self._progress = 0.0

    def set_url(self, url):
        if url == self._url:
            return
        self._url = url
        self._texture = None
        self.queue_draw()
        if url:
            def on_loaded(texture, url=url):
                if self._url == url:
                    self._texture = texture
                    self.queue_draw()
            load_texture(url, on_loaded)

    def set_progress(self, fraction):
        self._progress = max(0.0, min(1.0, fraction or 0.0))
        self.queue_draw()

    def do_measure(self, orientation, for_size):
        size = self._width if orientation == Gtk.Orientation.HORIZONTAL else self._height
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        rect = Graphene.Rect().init(0, 0, w, h)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, self._radius)
        snapshot.push_rounded_clip(rounded)

        placeholder = self.get_color()
        placeholder.alpha = 0.08
        snapshot.append_color(placeholder, rect)

        if self._texture:
            dest = _cover_rect(self._texture.get_width(), self._texture.get_height(), w, h)
            snapshot.append_scaled_texture(self._texture, Gsk.ScalingFilter.TRILINEAR, dest)

        if self._progress > 0:
            bar_h = 5
            track = Gdk.RGBA()
            track.parse("rgba(0,0,0,0.55)")
            snapshot.append_color(track, Graphene.Rect().init(0, h - bar_h, w, bar_h))
            accent = Adw.StyleManager.get_default().get_accent_color_rgba()
            snapshot.append_color(accent, Graphene.Rect().init(0, h - bar_h, w * self._progress, bar_h))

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
        self._animation = Adw.TimedAnimation(widget=self, value_from=0, value_to=1, duration=400,
                                             target=target)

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

    def _draw_texture(self, snapshot, texture, w, h):
        if self._blur:
            snapshot.push_blur(40)
        dest = _cover_rect(texture.get_width(), texture.get_height(), w, h)
        if self._blur:
            dest = dest.inset_r(-60, -60)
        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.TRILINEAR, dest)
        if self._blur:
            snapshot.pop()

    def _draw_image(self, snapshot, w, h):
        # Overvloeien: de vorige afbeelding volledig, de nieuwe er met oplopende dekking overheen.
        if self._previous is not None:
            self._draw_texture(snapshot, self._previous, w, h)
        if self._texture is not None:
            crossfade = self._previous is not None and self._opacity < 1
            if crossfade:
                snapshot.push_opacity(self._opacity)
            self._draw_texture(snapshot, self._texture, w, h)
            if crossfade:
                snapshot.pop()

    def _draw_scrim(self, snapshot, w, h):
        if not self._side_fade:
            return
        # Links een waas in de achtergrondkleur, zodat de titel leesbaar blijft.
        bg = self.get_color()
        snapshot.append_linear_gradient(
            Graphene.Rect().init(0, 0, w * 0.7, h), Graphene.Point().init(0, 0),
            Graphene.Point().init(w * 0.7, 0),
            [_stop(0, _rgba(bg.red, bg.green, bg.blue, 0.72)), _stop(0.55, _rgba(bg.red, bg.green, bg.blue, 0.3)),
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
            # Masker: onderaan vervagen naar transparant, zodat de foto in de achtergrond overloopt.
            snapshot.append_linear_gradient(
                rect, Graphene.Point().init(0, 0), Graphene.Point().init(0, h),
                [_stop(0, _rgba(1, 1, 1, 1)), _stop(0.45, _rgba(1, 1, 1, 1)),
                 _stop(0.8, _rgba(1, 1, 1, 0.45)), _stop(1, _rgba(1, 1, 1, 0))])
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
    """Vierkante hoes die meeschaalt met de beschikbare breedte (tot max_size), met schaduw."""

    __gtype_name__ = "GeleiCoverArt"

    def __init__(self, max_size=360, radius=12):
        super().__init__(halign=Gtk.Align.CENTER)
        self._max, self._radius = max_size, radius
        self._texture = None
        self._url = None

    def set_url(self, url):
        if url == self._url:
            return
        self._url = url
        if not url:
            self._texture = None
            self.queue_draw()
            return

        def on_loaded(texture, url=url):
            if self._url == url:
                self._texture = texture
                self.queue_draw()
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
        side = min(w, h)
        x = (w - side) / 2
        rect = Graphene.Rect().init(x, 0, side, side)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, self._radius)
        shadow = Gdk.RGBA()
        shadow.parse("rgba(0,0,0,0.35)")
        snapshot.append_outset_shadow(rounded, shadow, 0, 6, 0, 18)
        snapshot.push_rounded_clip(rounded)
        placeholder = self.get_color()
        placeholder.alpha = 0.1
        snapshot.append_color(placeholder, rect)
        if self._texture:
            dest = _cover_rect(self._texture.get_width(), self._texture.get_height(), side, side)
            dest = dest.offset_r(x, 0)
            snapshot.append_scaled_texture(self._texture, Gsk.ScalingFilter.TRILINEAR, dest)
        snapshot.pop()


def _rgba(r, g, b, a):
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = r, g, b, a
    return color


def _stop(offset, color):
    stop = Gsk.ColorStop()
    stop.offset = offset
    stop.color = color
    return stop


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
        self._animation = Adw.TimedAnimation(widget=self, value_from=0, value_to=1, duration=450,
                                             target=target)

    def _on_animate(self, value):
        self._fade = value
        self.queue_draw()

    def set_url(self, url):
        if url == self._url:
            return
        self._url = url
        if not url:
            self._previous, self._texture = self._texture, None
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
        strength = 0.62 if dark else 0.42
        if self._height is None:
            strength = 0.5 if dark else 0.34
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, region))
        self._draw_texture(snapshot, self._previous, strength * (1 - self._fade), w, region)
        self._draw_texture(snapshot, self._texture, strength * self._fade, w, region)
        snapshot.pop()
        if self._height is not None:
            start = region * 0.25
            snapshot.append_linear_gradient(
                Graphene.Rect().init(0, start, w, region - start + 1),
                Graphene.Point().init(0, start), Graphene.Point().init(0, region),
                [_stop(0, _rgba(bg.red, bg.green, bg.blue, 0)), _stop(1, bg)])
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
    def __init__(self, client, shape="poster"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.client = client
        shape = _shape(shape)
        self.landscape = shape == "landscape"
        self.circle = shape == "circle"
        self.size = SIZES[shape]
        self.thumb = Thumbnail(*self.size, radius=self.size[0] / 2 if self.circle else 10)
        self.badge = Gtk.Image(icon_name="object-select-symbolic", halign=Gtk.Align.END,
                               valign=Gtk.Align.START, visible=False)
        self.badge.add_css_class("badge")
        self.count = Gtk.Label(halign=Gtk.Align.END, valign=Gtk.Align.START, visible=False)
        self.count.add_css_class("badge")
        self.count.add_css_class("count-badge")
        self.placeholder = Gtk.Image(pixel_size=48, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                     visible=False, can_target=False)
        self.placeholder.add_css_class("dim-label")
        overlay = Gtk.Overlay(child=self.thumb)
        overlay.add_overlay(self.placeholder)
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


def card_button(client, item, shape, callback):
    card = PosterCard(client, _shape(shape))
    card.set_item(item)
    button = Gtk.Button(child=card)
    button.add_css_class("flat")
    button.add_css_class("card-button")
    button.connect("clicked", lambda *_: callback(item))
    return button


class Shelf(Gtk.Box):
    """Titel met een horizontaal scrollende rij kaarten."""

    def __init__(self, title, outer_adjustment=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        label = Gtk.Label(label=title, xalign=0, margin_start=18)
        label.add_css_class("section-title")
        self.append(label)
        self.row = Gtk.Box(spacing=4, margin_start=12, margin_end=12)
        scroller = Gtk.ScrolledWindow(child=self.row, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                      hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.append(scroller)
        self._outer = outer_adjustment
        if outer_adjustment is not None:
            ctrl = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
            ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            ctrl.connect("scroll", self._on_scroll)
            scroller.add_controller(ctrl)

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
