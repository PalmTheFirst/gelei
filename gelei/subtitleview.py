"""Ondertitels zelf tekenen als GTK-tekst over de video.

GStreamer kan externe ondertitels ook zelf in het beeld zetten, maar dat vereist opnieuw
laden van de video en loopt met OpenGL-weergave soms vast. Hier lezen we SRT/WebVTT zelf
in en tonen de juiste regel op basis van de afspeelpositie.
"""

import bisect
import re

from gi.repository import GLib, Gtk, Pango

_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
_TIMING = re.compile(_TIME + r"\s*-->\s*" + _TIME)
_OTHER_TAGS = re.compile(r"<[^>]*>|\{\\[^}]*\}")


def _seconds(h, m, s, ms):
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def _markup(text):
    """Tekst → Pango-markup; alleen <i>, <b> en <u> blijven over."""
    # Toegestane tags tijdelijk vervangen door tekens uit het privégebied van Unicode.
    text = re.sub(r"<(/?)([ibu])>", "\ue000\\1\\2\ue001", text, flags=re.IGNORECASE)
    text = _OTHER_TAGS.sub("", text)
    text = GLib.markup_escape_text(text)
    return re.sub("\ue000(/?)([ibu])\ue001", lambda m: f"<{m.group(1)}{m.group(2).lower()}>", text)


def parse(text):
    """[(start, eind, markup)] uit SRT of WebVTT, gesorteerd op starttijd."""
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", text.replace("﻿", "")):
        lines = block.strip().splitlines()
        for i, line in enumerate(lines):
            match = _TIMING.search(line)
            if match:
                g = match.groups()
                body = "\n".join(l.strip() for l in lines[i + 1:] if l.strip())
                if body:
                    cues.append((_seconds(*g[:4]), _seconds(*g[4:]), _markup(body)))
                break
    cues.sort(key=lambda c: c[0])
    return cues


class SubtitleOverlay(Gtk.Label):
    """Ondertitelregel(s) onderaan het videobeeld."""

    def __init__(self):
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.END, justify=Gtk.Justification.CENTER,
                         wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, can_target=False, visible=False,
                         use_markup=True)
        self.add_css_class("subtitle-overlay")
        self._cues = []
        self._starts = []
        self._shown = None
        self._font_px = 0

    @property
    def active(self):
        return bool(self._cues)

    def set_cues(self, cues):
        self._cues = cues
        self._starts = [c[0] for c in cues]
        self._shown = None
        self.set_visible(False)

    def clear(self):
        self.set_cues([])

    def update(self, position_s, offset_s=0.0):
        """Toon de regel die op deze positie hoort (offset > 0 = ondertitels later)."""
        if not self._cues:
            return
        t = position_s - offset_s
        index = bisect.bisect_right(self._starts, t) - 1
        # Overlappende regels: neem alle die nu actief zijn (maximaal twee).
        active = []
        for j in range(max(0, index - 3), index + 1):
            start, end, text = self._cues[j]
            if start <= t < end:
                active.append(text)
        text = "\n".join(active[-2:]) or None
        if text != self._shown:
            self._shown = text
            if text:
                self.set_markup(text)
            self.set_visible(bool(text))

    def place(self, width, height, aspect, reserved_bottom):
        """Grootte en positie afstemmen op het videobeeld binnen de widget."""
        if width <= 0 or height <= 0:
            return
        video_h = height if not aspect else min(height, width / aspect)
        video_w = video_h * aspect if aspect else width
        letterbox = (height - video_h) / 2
        font_px = max(16, round(video_h * 0.048))
        if font_px != self._font_px:
            self._font_px = font_px
            attrs = Pango.AttrList()
            attrs.insert(Pango.attr_size_new_absolute(font_px * Pango.SCALE))
            self.set_attributes(attrs)
        self.set_margin_bottom(int(max(letterbox + video_h * 0.06, reserved_bottom + 8)))
        # Breedte begrenzen met marges (max-width-chars rekent met de standaardletter).
        side = int(max(12, (width - video_w * 0.86) / 2))
        self.set_margin_start(side)
        self.set_margin_end(side)
