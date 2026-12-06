"""Achtergrondinformatie over artiesten, albums, nummers, films en series van Wikipedia.

Albums en artiesten worden via hun MusicBrainz-ID (uit Jellyfin) op Wikidata opgezocht,
zodat het juiste artikel gevonden wordt. Voor nummers (en items zonder ID) wordt op
Wikipedia gezocht en alleen een resultaat geaccepteerd waarvan titel en beschrijving kloppen.
De Nederlandse Wikipedia gaat voor als die genoeg te vertellen heeft, anders de Engelse.
Films en series worden via hun IMDb- of TMDb-ID gevonden.
Resultaten worden 30 dagen bewaard in ~/.cache/gelei/webinfo.

Wikimedia geeft anonieme clients maar weinig ruimte. Elke gebruiker kan daarom zelf
contactgegevens en/of een persoonlijk Wikimedia-toegangstoken instellen (Voorkeuren); er
staan geen gegevens van de ontwikkelaar in de code.
"""

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib

from . import VERSION, i18n
from .i18n import _

# Projectpagina voor de User-Agent; vul in zodra de broncode online staat.
PROJECT_URL = ""
# Pagina waar je een persoonlijk toegangstoken (OAuth 2.0, alleen voor jezelf) aanmaakt.
TOKEN_URL = "https://meta.wikimedia.org/wiki/Special:OAuthConsumerRegistration/propose/oauth2"

_settings = {"contact": os.environ.get("GELEI_CONTACT") or "", "token": None, "token_invalid": False}


def configure(contact=None, token=None, clear_token=False):
    """Contactgegevens en/of toegangstoken van de gebruiker instellen."""
    if contact is not None:
        _settings["contact"] = os.environ.get("GELEI_CONTACT") or contact.strip()
    if token is not None or clear_token:
        _settings["token"] = (token or "").strip() or None
        _settings["token_invalid"] = False
        _blocked_until.clear()  # met een (nieuw) account mag het meteen opnieuw


def user_agent():
    contact = "; ".join(c for c in (PROJECT_URL, _settings["contact"]) if c)
    return f"Gelei/{VERSION} (nl.gelei.Gelei{'; ' + contact if contact else ''}) GNOME-app voor Jellyfin"


def logged_in():
    return bool(_settings["token"]) and not _settings["token_invalid"]


def token_invalid():
    return bool(_settings["token"]) and _settings["token_invalid"]


def _is_wikimedia(host):
    return host.endswith((".wikipedia.org", ".wikidata.org", ".wikimedia.org")) or host == "wikidata.org"


MIN_INTERVAL = 0.6  # seconden tussen verzoeken naar dezelfde host
CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), "gelei", "webinfo")
CACHE_TTL = 30 * 86400
MISS_TTL = 7 * 86400
CACHE_VERSION = 1

LANG_NAMES = {"nl": _("Nederlands"), "en": _("Engels")}

# Secties die vertellen hóe en waaróm iets gemaakt is.
_SECTION_WORDS = {
    "album": ("background", "achtergrond", "recording", "opname", "writing", "conception", "concept",
              "development", "production", "productie", "inspiration", "inspiratie", "composition",
              "music and lyrics", "themes", "thema", "ontstaan", "geschiedenis"),
    "track": ("background", "achtergrond", "writing", "composition", "lyrics", "tekst", "meaning",
              "betekenis", "inspiration", "inspiratie", "recording", "opname", "ontstaan", "music and lyrics"),
    "artist": (),
    "film": ("production", "productie", "development", "ontwikkeling", "pre-production", "casting",
             "filming", "opnames", "opname", "achtergrond", "background", "writing", "conception",
             "ontstaan", "inspiration", "inspiratie", "themes", "thema", "visual effects", "speciale effecten",
             "music", "muziek", "historical accuracy", "historische"),
    "series": ("production", "productie", "development", "ontwikkeling", "premise", "opzet", "concept",
               "casting", "filming", "opnames", "achtergrond", "background", "writing", "conception",
               "ontstaan", "inspiration", "inspiratie", "themes", "thema", "music", "muziek"),
}
_SKIP_WORDS = ("reception", "receptie", "track listing", "tracklist", "personnel", "bezetting", "charts",
               "hitnoteringen", "references", "bronnen", "external links", "externe links", "see also",
               "zie ook", "notes", "certifications", "release history", "accolades", "discography",
               "discografie", "awards",
               # films/series: geen spoilers of lijsten
               "plot", "verhaal", "synopsis", "cast", "rolverdeling", "rollen", "box office", "home media",
               "episodes", "afleveringen", "series overview", "broadcast", "uitzending", "ratings", "kijkcijfers")

_ARTIST_WORDS = ("band", "singer", "musician", "rapper", "group", "duo", "trio", "songwriter", "artist",
                 "composer", "dj", "producer", "zanger", "zangeres", "muzikant", "groep", "componist",
                 "rockband", "popgroep", "orchestra", "ensemble")
_ALBUM_WORDS = ("album", "ep", "compilation", "soundtrack", "verzamelalbum", "livealbum", "mixtape")
_TRACK_WORDS = ("song", "single", "nummer", "lied", "track", "instrumental")
_FILM_WORDS = ("film", "movie", "speelfilm", "documentary", "documentaire", "animated")
_SERIES_WORDS = ("series", "serie", "televisieserie", "sitcom", "miniseries", "show", "drama", "anime",
                 "programme", "program")


# ------------------------------------------------------------------ HTTP / cache


class RateLimited(Exception):
    """Wikimedia vraagt om te wachten; retry_after in seconden."""

    def __init__(self, retry_after):
        super().__init__(_("Te veel verzoeken, opnieuw over {retry_after} s").format(retry_after=retry_after))
        self.retry_after = retry_after


_locks_guard = threading.Lock()
_host_locks = {}
_last_request = {}
_blocked_until = {}


def _host_lock(host):
    """Eén verzoek tegelijk per site; verschillende sites wachten niet op elkaar."""
    with _locks_guard:
        return _host_locks.setdefault(host, threading.Lock())


def get_json(url, params=None, auth=True):
    """GET met JSON-antwoord, één verzoek tegelijk per host en met respect voor 429/Retry-After.

    Het Wikimedia-token gaat alleen mee naar Wikimedia-sites. Wordt het geweigerd, dan
    wordt het verzoek anoniem herhaald en het token als ongeldig gemarkeerd.
    """
    host = urllib.parse.urlparse(url).netloc
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"User-Agent": user_agent(), "Accept": "application/json"}
    use_token = auth and _is_wikimedia(host) and logged_in()
    if use_token:
        headers["Authorization"] = f"Bearer {_settings['token']}"
    request = urllib.request.Request(full, headers=headers)
    with _host_lock(host):  # één verzoek tegelijk per site, met wat ruimte ertussen
        now = time.monotonic()
        if _blocked_until.get(host, 0) > now:
            raise RateLimited(int(_blocked_until[host] - now) + 1)
        wait = _last_request.get(host, 0) + MIN_INTERVAL - now
        if wait > 0:
            time.sleep(wait)
        _last_request[host] = time.monotonic()
        data = None
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    retry = int(e.headers.get("Retry-After") or 30)
                except ValueError:
                    retry = 30
                _blocked_until[host] = time.monotonic() + retry
                raise RateLimited(retry) from None
            if use_token and e.code in (401, 403):
                _settings["token_invalid"] = True
                retry_anonymous = True
            else:
                raise
        else:
            retry_anonymous = use_token and _oauth_error(data)
            if retry_anonymous:
                _settings["token_invalid"] = True
    if retry_anonymous:
        return get_json(url, params, auth=False)
    return data


def _oauth_error(data):
    code = (data.get("error") or {}).get("code", "") if isinstance(data, dict) else ""
    return code.startswith("mwoauth")


def _get_json(url, **params):
    params.setdefault("format", "json")
    return get_json(url, params)


def verify_token(token):
    """Gebruikersnaam bij een toegangstoken; ValueError als het niet werkt."""
    request = urllib.request.Request(
        "https://meta.wikimedia.org/w/api.php?action=query&meta=userinfo&format=json",
        headers={"User-Agent": user_agent(), "Accept": "application/json",
                 "Authorization": f"Bearer {token.strip()}"})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ValueError(_("Wikimedia accepteert dit token niet.")) from None
        raise
    if _oauth_error(data):
        raise ValueError(_("Wikimedia accepteert dit token niet."))
    info = data.get("query", {}).get("userinfo", {})
    if not info.get("id") or "anon" in info:
        raise ValueError(_("Wikimedia accepteert dit token niet."))
    return info.get("name")


def _cache_path(key):
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json")


def _cache_get(key):
    try:
        with open(_cache_path(key), encoding="utf-8") as f:
            entry = json.load(f)
    except (OSError, ValueError):
        return False, None
    if entry.get("v") != CACHE_VERSION:
        return False, None
    ttl = CACHE_TTL if entry.get("data") else MISS_TTL
    if time.time() - entry.get("t", 0) > ttl:
        return False, None
    return True, entry.get("data")


def _cache_put(key, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(key) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": CACHE_VERSION, "t": time.time(), "data": data}, f)
        os.replace(tmp, _cache_path(key))
    except OSError:
        pass


def _cached(key, fetch):
    hit, data = _cache_get(key)
    if hit:
        return data
    data = fetch()  # netwerkfouten niet cachen: volgende keer opnieuw proberen
    _cache_put(key, data)
    return data


# ----------------------------------------------------------------- opzoeken


def _norm(text):
    text = re.sub(r"\s*[\(\[].*?[\)\]]", "", text or "")       # (Remastered 2011), [Live] …
    text = re.sub(r"\s+-\s+.*$", "", text)                       # "Titel - Remastered"
    text = re.sub(r"[^\w\s]", "", text.lower().replace("&", "and"))
    return re.sub(r"\s+", " ", text).strip()


def _sitelinks_for_mbid(prop, mbid):
    """{'nl': titel, 'en': titel} via een ID-eigenschap (MusicBrainz, IMDb, TMDb) op Wikidata."""
    result = _get_json("https://www.wikidata.org/w/api.php", action="query", list="search",
                       srsearch=f"haswbstatement:{prop}={mbid}", srlimit=1)
    hits = result.get("query", {}).get("search", [])
    if not hits:
        return {}
    qid = hits[0]["title"]
    entity = _get_json("https://www.wikidata.org/w/api.php", action="wbgetentities", ids=qid,
                       props="sitelinks", sitefilter="nlwiki|enwiki")
    links = entity.get("entities", {}).get(qid, {}).get("sitelinks", {})
    return {site[:2]: link["title"] for site, link in links.items()}


def _search(lang, query, title, artist, kind_words):
    """Zoek een artikel en accepteer het alleen als titel én beschrijving kloppen."""
    result = _get_json(f"https://{lang}.wikipedia.org/w/api.php", action="query", generator="search",
                       gsrsearch=query, gsrlimit=6, prop="description|extracts", exintro=1,
                       explaintext=1, exsentences=2, exlimit="max", formatversion=2)
    pages = sorted(result.get("query", {}).get("pages", []), key=lambda p: p.get("index", 99))
    want_title, want_artist = _norm(title), _norm(artist)
    for page in pages:
        if _norm(page.get("title")) != want_title:
            continue
        about = _norm((page.get("description") or "") + " " + (page.get("extract") or ""))
        if not any(re.search(rf"\b{w}\b", about) for w in kind_words):
            continue
        if want_artist and want_artist not in about:
            continue
        return page["title"]
    return None


def _article(lang, title):
    """(titel, url, platte tekst, {taal: titel}) of None."""
    result = _get_json(f"https://{lang}.wikipedia.org/w/api.php", action="query",
                       prop="extracts|info|langlinks", inprop="url", explaintext=1, lllimit="max",
                       titles=title, redirects=1, formatversion=2)
    pages = result.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return None
    page = pages[0]
    links = {link["lang"]: link["title"] for link in page.get("langlinks", []) if link.get("lang") in LANG_NAMES}
    return page.get("title"), page.get("fullurl"), page.get("extract") or "", links


def _paragraphs(text):
    return [p.strip() for p in re.split(r"\n+", text) if len(p.strip()) > 1]


def _split_sections(extract):
    """(intro, [(niveau, kop, tekst)]) uit platte Wikipedia-tekst met == koppen ==."""
    parts = re.split(r"^(={2,})\s*(.+?)\s*={2,}\s*$", extract, flags=re.MULTILINE)
    intro = parts[0]
    sections = []
    for i in range(1, len(parts) - 2, 3):
        sections.append((len(parts[i]), parts[i + 1], parts[i + 2]))
    return intro, sections


def _wanted_sections(sections, kind):
    words = _SECTION_WORDS[kind]
    if not words:
        return []
    wanted, current = [], None
    for level, heading, text in sections:
        h = heading.lower()
        if level == 2:
            current = None
            if any(w in h for w in words) and not any(re.search(rf"\b{w}\b", h) for w in _SKIP_WORDS):
                current = {"title": heading, "paragraphs": []}
                wanted.append(current)
        if current is not None:
            if level > 2 and text.strip():
                current["paragraphs"].append(f"§{heading}")  # subkop
            current["paragraphs"].extend(_paragraphs(text))
    for section in wanted:
        # Subkoppen zonder tekst eronder weghalen.
        paras = section["paragraphs"]
        section["paragraphs"] = [p for i, p in enumerate(paras)
                                 if not (p.startswith("§") and (i + 1 == len(paras) or paras[i + 1].startswith("§")))]
    return [s for s in wanted if any(not p.startswith("§") for p in s["paragraphs"])][:4]


def _build(lang, title, kind):
    """(info, langlinks) voor één artikel."""
    article = _article(lang, title)
    if not article:
        return None, {}
    real_title, url, extract, links = article
    intro, sections = _split_sections(extract)
    lead = _paragraphs(intro)
    if not lead:
        return None, links
    info = {
        "lang": lang,
        "language": LANG_NAMES.get(lang, lang),
        "title": real_title,
        "url": url,
        "summary": lead[:4],
        "sections": _wanted_sections(sections, kind),
    }
    return info, links


def _good_enough(info, kind):
    if not info:
        return False
    rich = len(" ".join(info["summary"])) >= 350
    return rich if kind == "artist" else bool(info["sections"] or rich)


def _prefers_dutch():
    return i18n.current_language == "nl"


def _wiki_key(key):
    """Cachesleutel per interfacetaal (de artikelkeuze hangt ervan af)."""
    return key if _prefers_dutch() else f"{key}@{i18n.current_language}"


def _choose(links, kind):
    """Nederlands als dat artikel genoeg inhoud heeft, anders Engels.

    Met een niet-Nederlandse interface: Engels, en Nederlands alleen als er niets anders is.
    """
    nl = en = None
    if not _prefers_dutch():
        if links.get("en"):
            en, _more = _build("en", links["en"], kind)
        if not en and links.get("nl"):
            nl, _more = _build("nl", links["nl"], kind)
        return en or nl
    if links.get("nl"):
        nl, more = _build("nl", links["nl"], kind)
        links = {**more, **links}
        if _good_enough(nl, kind):
            return nl
    if links.get("en"):
        en, _more = _build("en", links["en"], kind)
    if en and nl and kind != "artist" and not en["sections"] and len(" ".join(nl["summary"])) >= 200:
        return nl
    return en or nl


def _choose_from_en(title, kind):
    """Gevonden via de Engelse zoekfunctie: Nederlands alleen als dat beter is."""
    en, links = _build("en", title, kind)
    if not _prefers_dutch():
        return en
    if links.get("nl") and not (en and en["sections"]):
        nl, _more = _build("nl", links["nl"], kind)
        if _good_enough(nl, kind) or not en:
            return nl
    return en


# --------------------------------------------------------------------- publiek


def artist_info(name, mbid=None):
    def fetch():
        links = _sitelinks_for_mbid("P434", mbid) if mbid else {}
        if not links and name:
            found = _search("en", f'"{name}" musician OR band OR singer', name, "", _ARTIST_WORDS)
            return _choose_from_en(found, "artist") if found else None
        return _choose(links, "artist") if links else None

    return _cached(_wiki_key(f"artist:{mbid or _norm(name)}"), fetch)


def album_info(name, artist, release_group=None, release=None):
    def fetch():
        links = {}
        if release_group:
            links = _sitelinks_for_mbid("P436", release_group)
        if not links and release:
            links = _sitelinks_for_mbid("P5813", release)
        if not links and name:
            found = _search("en", f'"{_norm(name)}" {artist} album', name, artist, _ALBUM_WORDS)
            return _choose_from_en(found, "album") if found else None
        return _choose(links, "album") if links else None

    return _cached(_wiki_key(f"album:{release_group or release or _norm(artist) + '/' + _norm(name)}"), fetch)


def track_info(title, artist):
    def fetch():
        if not title or not artist:
            return None
        found = _search("en", f'"{_norm(title)}" {artist} song', title, artist, _TRACK_WORDS)
        if not found:
            return None
        return _choose_from_en(found, "track")

    return _cached(_wiki_key(f"track:{_norm(artist)}/{_norm(title)}"), fetch)


def film_info(name, year=None, imdb=None, tmdb=None, series=False):
    """Film of serie, via IMDb- of TMDb-ID op Wikidata; anders zoeken op titel en jaar."""
    kind = "series" if series else "film"

    def fetch():
        links = _sitelinks_for_mbid("P345", imdb) if imdb else {}
        if not links and tmdb:
            links = _sitelinks_for_mbid("P4983" if series else "P4947", tmdb)
        if links:
            return _choose(links, kind)
        if not name:
            return None
        words = _SERIES_WORDS if series else _FILM_WORDS
        what = "television series" if series else "film"
        found = _search("en", f'"{_norm(name)}" {year or ""} {what}', name, str(year or ""), words)
        return _choose_from_en(found, kind) if found else None

    return _cached(_wiki_key(f"{kind}:{imdb or tmdb or _norm(name) + '/' + str(year or '')}"), fetch)


def for_track(track):
    """Kort: (artiest, eerste artiest-ID uit Jellyfin) voor een nummer."""
    artists = track.get("ArtistItems") or track.get("AlbumArtists") or []
    name = (artists[0].get("Name") if artists else None) or track.get("AlbumArtist") or \
        ", ".join(track.get("Artists") or [])
    return name, (artists[0].get("Id") if artists else None)
