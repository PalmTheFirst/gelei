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


_ASS_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{1,3})")
_ASS_OVERRIDE = re.compile(r"\{[^}]*\}")


def _ass_markup(text):
    """ASS-tekst → Pango-markup: cursief/vet/onderstreept blijven, de rest van de opmaak niet."""
    def tag(match):
        out = []
        for name, value in re.findall(r"\\([ibu])(\d?)", match.group(0)):
            out.append(f"<{name}>" if value == "1" else f"</{name}>" if value == "0" else "")
        return "".join(out)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = _ASS_OVERRIDE.sub(tag, text)
    return _balance(_markup(text))


def _balance(markup):
    """Ontbrekende sluittags aanvullen en losse sluittags weglaten (Pango weigert anders alles)."""
    out, stack = [], []
    for part in re.split(r"(</?[ibu]>)", markup):
        match = re.fullmatch(r"<(/?)([ibu])>", part)
        if not match:
            out.append(part)
        elif not match.group(1):
            if match.group(2) not in stack:
                stack.append(match.group(2))
                out.append(part)
        elif match.group(2) in stack:
            while stack:   # netjes genest sluiten
                name = stack.pop()
                out.append(f"</{name}>")
                if name == match.group(2):
                    break
    out.extend(f"</{name}>" for name in reversed(stack))
    return "".join(out)


def _parse_ass(text):
    """[(start, eind, markup)] uit ASS/SSA: alleen de tekst van de Dialogue-regels."""
    fields = ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]
    in_events = False
    cues = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            in_events = line.lower() == "[events]"
            continue
        if not in_events:
            continue
        key, _sep, value = line.partition(":")
        if key == "Format":
            fields = [f.strip() for f in value.split(",")]
        elif key == "Dialogue":
            parts = value.strip().split(",", len(fields) - 1)
            if len(parts) < len(fields):
                continue
            row = dict(zip(fields, parts))
            body = row.get("Text", "")
            if re.search(r"\\p[1-9]", body):
                continue  # vectortekening, geen tekst
            start, end = _ASS_TIME.match(row.get("Start", "").strip()), _ASS_TIME.match(row.get("End", "").strip())
            markup = _ass_markup(body).strip()
            if start and end and markup:
                # ASS gebruikt honderdsten: "0:01:02.50" = 62,5 s.
                cues.append((_seconds(*start.groups()), _seconds(*end.groups()), markup))
    return cues


def parse(text):
    """[(start, eind, markup)] uit SRT, WebVTT of ASS/SSA, gesorteerd op starttijd."""
    if re.search(r"^\s*\[(?:Script Info|Events)\]", text.replace("\ufeff", ""), re.MULTILINE | re.IGNORECASE):
        cues = _parse_ass(text)
        cues.sort(key=lambda c: c[0])
        return cues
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

    def add_cues(self, cues):
        """Regels toevoegen terwijl ze binnenkomen (dubbele worden overgeslagen)."""
        known = set(self._cues)
        for cue in cues:
            if cue not in known:
                known.add(cue)
                index = bisect.bisect_right(self._starts, cue[0])
                self._cues.insert(index, cue)
                self._starts.insert(index, cue[0])
        self._shown = None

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


def text_cue_markup(text, pango=False):
    """Eén ondertitelregel uit een videobestand → veilige Pango-markup."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _balance(text if pango else _markup(text)).strip()


def ass_event_markup(event):
    """ASS-regel zoals een demuxer die levert (ReadOrder,Layer,Style,…,Text) → markup.

    Lege tekst voor vectortekeningen.
    """
    body = event.split(",", 8)[-1] if event.count(",") >= 8 else event
    if re.search(r"\\p[1-9]", body):
        return ""
    return _ass_markup(body).strip()
