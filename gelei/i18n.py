"""Vertalingen (gettext).

De teksten in de code zijn Nederlands; po/<taal>.po bevat de vertalingen. Voor een taal
zonder vertaling vallen we terug op Engels, zodat bijvoorbeeld een Duitse gebruiker niet
ineens Nederlands ziet.

Gebruik:  from .i18n import _, ngettext
"""

import gettext
import locale
import os
import sys

DOMAIN = "gelei"
SOURCE_LANGUAGE = "nl"
FALLBACK_LANGUAGE = "en"

# (code, naam in die taal) – de keuze in Voorkeuren; "" = systeemtaal.
LANGUAGES = [("nl", "Nederlands"), ("en", "English")]

_translation = gettext.NullTranslations()
current_language = SOURCE_LANGUAGE

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE_PO_DIR = os.path.join(os.path.dirname(HERE), "po")


def _(message):
    return _translation.gettext(message)


def ngettext(singular, plural, n):
    return _translation.ngettext(singular, plural, n)


def pgettext(context, message):
    return _translation.pgettext(context, message)


def decimal_sep():
    """Decimaalteken: '7,5' in het Nederlands, '7.5' in het Engels."""
    return "," if current_language == SOURCE_LANGUAGE else "."


def format_number(n):
    """Geheel getal met scheidingstekens: '12.345' in het Nederlands, '12,345' in het Engels."""
    text = f"{int(n):,}"
    return text.replace(",", ".") if current_language == SOURCE_LANGUAGE else text


def join_and(items):
    """['a', 'b', 'c'] → 'a, b en c' (in de huidige taal)."""
    items = [str(i) for i in items]
    if len(items) <= 1:
        return "".join(items)
    return _("{items} en {last}").format(items=", ".join(items[:-1]), last=items[-1])


def N_(message):
    """Markeert een tekst voor vertaling zonder hem nu al te vertalen."""
    return message


def _system_languages():
    """Voorkeurstalen van het systeem, bijv. ['de_DE', 'de', 'en']."""
    langs = []
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            langs.extend(part for part in value.split(":") if part)
            if var != "LANGUAGE":
                break
    if not langs:
        try:
            lang = locale.getlocale(locale.LC_MESSAGES)[0]
        except (AttributeError, ValueError):
            lang = None
        if lang:
            langs.append(lang)
    result = []
    for lang in langs:
        lang = lang.split(".")[0].split("@")[0]
        if lang in ("C", "POSIX"):
            continue
        for candidate in (lang, lang.split("_")[0]):
            if candidate not in result:
                result.append(candidate)
    return result


class _POTranslations(gettext.GNUTranslations):
    """Leest een .po-bestand direct (handig als de app vanuit de bronmap draait)."""

    def __init__(self, path):  # noqa: D401 – bewust geen super().__init__(fp)
        gettext.NullTranslations.__init__(self)
        self._catalog = {}
        self.plural = lambda n: int(n != 1)
        self._parse(path)

    def _parse(self, path):
        entries = []
        current = {}
        key = None

        def flush():
            if "msgid" in current:
                entries.append(dict(current))
            current.clear()

        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    flush()
                    key = None
                    continue
                if line.startswith("#"):
                    if line.startswith("#, ") and "fuzzy" in line:
                        current["fuzzy"] = True
                    continue
                if line.startswith('"'):
                    if key is not None:
                        current[key] += _unquote(line)
                    continue
                name, _sep, rest = line.partition(" ")
                if name == "msgid" and "msgid" in current and key != "msgctxt":
                    flush()
                key = name
                current[key] = _unquote(rest)
        flush()

        for entry in entries:
            if entry.get("fuzzy"):
                continue
            msgid = entry["msgid"]
            if "msgctxt" in entry:
                msgid = entry["msgctxt"] + "\x04" + msgid
            if not msgid:
                continue
            if "msgid_plural" in entry:
                for i in range(10):
                    value = entry.get(f"msgstr[{i}]")
                    if value is None:
                        break
                    if value:
                        self._catalog[(msgid, i)] = value
            elif entry.get("msgstr"):
                self._catalog[msgid] = entry["msgstr"]


def _unquote(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    out = []
    i = 0
    escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": "\r"}
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            out.append(escapes.get(text[i + 1], text[i + 1]))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _load(lang, localedir):
    """Vertaling voor één taal, of None."""
    if localedir:
        try:
            return gettext.translation(DOMAIN, localedir, languages=[lang])
        except OSError:
            pass
    po = os.path.join(SOURCE_PO_DIR, lang + ".po")
    if os.path.isfile(po):
        try:
            return _POTranslations(po)
        except (OSError, ValueError) as e:
            print(f"Gelei: kon {po} niet lezen: {e}", file=sys.stderr)
    return None


def setup(language="", localedir=None):
    """Kies de taal. language: "" = systeemtaal, anders een code uit LANGUAGES."""
    global _translation, current_language
    if language:
        # Ook GTK en libadwaita (eigen teksten zoals 'Zoeken') in deze taal.
        os.environ["LANGUAGE"] = language
    wanted = [language] if language else _system_languages()
    for lang in wanted + [FALLBACK_LANGUAGE]:
        if lang == SOURCE_LANGUAGE or lang.startswith(SOURCE_LANGUAGE + "_"):
            _translation = gettext.NullTranslations()
            current_language = SOURCE_LANGUAGE
            return current_language
        translation = _load(lang, localedir)
        if translation is not None:
            _translation = translation
            current_language = lang.split("_")[0]
            return current_language
    _translation = gettext.NullTranslations()
    current_language = SOURCE_LANGUAGE
    return current_language
