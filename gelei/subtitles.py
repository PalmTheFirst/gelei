"""Ondertitels online zoeken voor films en afleveringen.

Bronnen:
1. Je Jellyfin-server (als je account ondertitels mag beheren en er een ondertitel-plugin
   is geïnstalleerd). Gedownloade ondertitels worden dan op de server bewaard.
2. OpenSubtitles.org, rechtstreeks en zonder account.
3. OpenSubtitles.com: groter en nieuwer (ook AI-vertalingen van nieuwe films). Zoeken kan
   zonder sleutel; downloaden vraagt een eigen, gratis API-sleutel van de gebruiker
   (Voorkeuren), eventueel met account voor meer downloads per dag.

Om de ondertitel goed te laten aansluiten wordt de OpenSubtitles-hash van het bestand
berekend (twee keer 64 kB via Range-verzoeken aan de server). Een hash-match hoort precies
bij jouw bestand; daarna tellen dezelfde release (groep, bron, resolutie) en populariteit.
Gedownloade bestanden komen in ~/.cache/gelei/subtitles.
"""

import gzip
import hashlib
import json
import math
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib

from . import webinfo
from .api import AuthError, ServerError
from .i18n import _, decimal_sep, format_number

OPENSUBTITLES = "https://rest.opensubtitles.org/search"
# OpenSubtitles.org vraagt clients om een geregistreerde X-User-Agent; tot Gelei er een heeft
# gebruiken we de algemene testwaarde die ze daarvoor zelf aanbieden.
OS_USER_AGENT = os.environ.get("GELEI_OPENSUBTITLES_UA") or "TemporaryUserAgent"
CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), "gelei", "subtitles")

OSCOM = "https://api.opensubtitles.com/api/v1"
OSCOM_KEY_URL = "https://www.opensubtitles.com/consumers"
_oscom = {"api_key": None, "username": None, "password": None, "token": None, "base": OSCOM}


class NeedsKey(Exception):
    """Voor OpenSubtitles.com-downloads is een API-sleutel nodig."""

    def __init__(self):
        super().__init__(_("Eerst een gratis API-sleutel instellen"))


class QuotaReached(Exception):
    pass


class DownloadUnavailable(Exception):
    """OpenSubtitles.org geeft het bestand niet (meer) vrij."""

    def __init__(self):
        super().__init__(_("OpenSubtitles.org geeft deze ondertitel niet meer vrij. Met een gratis "
                           "API-sleutel van OpenSubtitles.com (Voorkeuren → Afspelen) lukt downloaden wel."))


def configure_opensubtitles(api_key=None, username=None, password=None):
    """Gegevens van de gebruiker voor OpenSubtitles.com (None = ongewijzigd, '' = wissen)."""
    for key, value in (("api_key", api_key), ("username", username), ("password", password)):
        if value is not None:
            _oscom[key] = value.strip() or None
    _oscom["token"] = None
    _oscom["base"] = OSCOM


def opensubtitles_configured():
    return bool(_oscom["api_key"])

# taalcode in Gelei -> (ISO 639-2 zoals OpenSubtitles/Jellyfin, naam, varianten in Jellyfin-streams)
LANGUAGES = {
    "nl": ("dut", _("Nederlands"), ("dut", "nld", "nl", "dutch", "nederlands", "vlaams", "flemish")),
    "en": ("eng", _("Engels"), ("eng", "en", "english", "engels")),
    "de": ("ger", _("Duits"), ("ger", "deu", "de", "german", "deutsch", "duits")),
    "fr": ("fre", _("Frans"), ("fre", "fra", "fr", "french", "français", "frans")),
    "es": ("spa", _("Spaans"), ("spa", "es", "spanish", "español", "spaans")),
}
TEXT_FORMATS = ("srt", "subrip", "ass", "ssa", "vtt", "webvtt")

# Reclame die sommige sites in ondertitels zetten.
_AD = re.compile(r"(osdb\.link|opensubtitles|www\.|https?://|\.com\b|\.org\b|become vip|advertise your|"
                 r"api\.opensubtitles|subtitles? (downloaded|by)|support us)", re.IGNORECASE)
_TOKEN = re.compile(r"[a-z0-9]+")
_SOURCES = {
    "web": ("web", "webdl", "webrip", "amzn", "nf", "dsnp", "hmax", "atvp", "itunes"),
    "bluray": ("bluray", "bdrip", "brrip", "bdremux", "remux", "bd"),
    "hdtv": ("hdtv", "pdtv"),
    "dvd": ("dvdrip", "dvd", "dvdscr"),
}


class Result(dict):
    """Eén gevonden ondertitel (een dict met vaste velden plus 'score')."""


def default_language():
    """Standaardtaal voor ondertitels: de taal van de app (als we die kennen), anders Nederlands."""
    from .i18n import current_language

    return current_language if current_language in LANGUAGES else "nl"


def language_name(lang):
    return LANGUAGES.get(lang, (lang, lang, ()))[1]


def stream_language_matches(stream, lang):
    names = LANGUAGES.get(lang, ("", "", ()))[2]
    text = " ".join(str(stream.get(k) or "") for k in ("Language", "DisplayTitle", "Title")).lower()
    words = set(_TOKEN.findall(text))
    return any(n in words for n in names)


def find_stream(streams, lang, kind="Subtitle"):
    """Eerste (tekst)ondertitel- of audiospoor in de gevraagde taal.

    Geforceerde ondertitels tellen niet mee: die tonen alleen anderstalige stukjes."""
    for s in streams:
        if (s.get("Type") == kind and stream_language_matches(s, lang)
                and (kind != "Subtitle" or ((s.get("IsTextSubtitleStream", True) or s.get("IsExternal"))
                                            and not s.get("IsForced")))):
            return s
    return None


def find_image_stream(streams, lang):
    """Ingebedde ondertitel als beeld (PGS, DVD) in de gevraagde taal, niet geforceerd."""
    return next((s for s in streams if s.get("Type") == "Subtitle" and not s.get("IsTextSubtitleStream", True)
                 and not s.get("IsForced") and stream_language_matches(s, lang)), None)


def full_alternative(streams, forced):
    """Volledige ondertitel in dezelfde taal als een geforceerd spoor (of None)."""
    language = (forced.get("Language") or "").lower()
    if not language:
        return None
    return next((s for s in streams if s.get("Type") == "Subtitle" and not s.get("IsForced")
                 and (s.get("Language") or "").lower() == language), None)


# ------------------------------------------------------------- bestand en hash


def file_name(media_source):
    path = media_source.get("Path") or ""
    base = os.path.basename(path.replace("\\", "/")) or media_source.get("Name") or ""
    return os.path.splitext(base)[0]


def movie_hash(client, item_id, media_source):
    """OpenSubtitles-hash (hex, grootte) of None als de server geen Range-verzoeken toestaat."""
    size = media_source.get("Size") or 0
    if size < 131072:
        return None
    url = client.direct_stream_url(item_id, media_source)
    chunks = []
    for start in (0, size - 65536):
        request = urllib.request.Request(url, headers={"Range": f"bytes={start}-{start + 65535}"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if response.status != 206:
                    return None
                data = response.read(65536)
        except (urllib.error.URLError, OSError):
            return None
        if len(data) != 65536:
            return None
        chunks.append(data)
    value = size
    for chunk in chunks:
        for (word,) in struct.iter_unpack("<Q", chunk):
            value = (value + word) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}", size


# ------------------------------------------------------------------ beoordelen


def _tokens(name):
    return set(_TOKEN.findall((name or "").lower().replace("web-dl", "webdl")))


def _source(tokens):
    for source, words in _SOURCES.items():
        if tokens & set(words):
            return source
    return None


def _group(name):
    match = re.search(r"-([A-Za-z0-9]+)(?:\.[a-z0-9]{2,4})?$", (name or "").strip())
    return match.group(1).lower() if match else None


def _resolution(tokens):
    for res in ("2160p", "1080p", "720p", "576p", "480p"):
        if res in tokens:
            return res
    return None


def score(result, wanted_name, episode=None):
    """Hoe goed past deze ondertitel bij het bestand? Zet ook result['match']."""
    points = 0.0
    match = None
    if result.get("hash_match"):
        points += 100
        match = "exact"
    release = result.get("release") or ""
    have, want = _tokens(release), _tokens(wanted_name)
    if want:
        group = _group(wanted_name)
        if group and group == _group(release):
            points += 25
            match = match or "release"
        source = _source(want)
        if source and source == _source(have):
            points += 15
            match = match or "source"
        res = _resolution(want)
        if res and res == _resolution(have):
            points += 5
        points += 10 * len(have & want) / max(1, len(want))
    if episode:
        code = re.search(r"s(\d{1,2})[ ._-]?e(\d{1,3})", release.lower())
        if code and (int(code.group(1)), int(code.group(2))) != episode:
            points -= 80  # andere aflevering
    points += min(12, 3 * math.log10((result.get("downloads") or 0) + 1))
    points += (result.get("rating") or 0) / 2
    if result.get("trusted"):
        points += 4
    if result.get("hearing_impaired"):
        points -= 3
    if result.get("provider_kind") == "server":
        points += 2
    if result.get("ai_translated"):
        points -= 12  # een menselijke vertaling heeft de voorkeur
    if result.get("needs_key"):
        points -= 6
    result["score"] = points
    result["match"] = match
    return points


def is_confident(result):
    """Goed genoeg om zonder te vragen te gebruiken."""
    if result.get("needs_key"):
        return False
    if result.get("ai_translated"):
        # Een AI-vertaling alleen automatisch als hij van precies deze release is.
        return result.get("match") in ("exact", "release")
    return result.get("match") in ("exact", "release", "source") and result.get("score", 0) >= 20


# --------------------------------------------------------------- OpenSubtitles


def _os_get(path_parts):
    # OpenSubtitles verwacht de parameters alfabetisch gesorteerd.
    path = "/".join(f"{k}-{urllib.parse.quote(str(v).lower() if k == 'query' else str(v), safe='')}"
                    for k, v in sorted(path_parts.items()))
    request = urllib.request.Request(f"{OPENSUBTITLES}/{path}",
                                     headers={"User-Agent": webinfo.user_agent(), "X-User-Agent": OS_USER_AGENT,
                                              "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read() or b"[]")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise webinfo.RateLimited(int(e.headers.get("Retry-After") or 10)) from None
        raise
    return data if isinstance(data, list) else []


def _imdb_number(value):
    digits = re.sub(r"\D", "", value or "")
    return str(int(digits)) if digits else None


def _search_opensubtitles(lang3, info, hashed):
    queries = []
    if hashed:
        queries.append({"moviebytesize": hashed[1], "moviehash": hashed[0]})
    if info.get("imdb"):
        q = {"imdbid": info["imdb"]}
        if info.get("episode"):
            q.update(season=info["episode"][0], episode=info["episode"][1])
        queries.append(q)
    elif info.get("title"):
        q = {"query": info["title"]}
        if info.get("episode"):
            q.update(season=info["episode"][0], episode=info["episode"][1])
        queries.append(q)

    results, seen = [], set()
    for q in queries:
        q["sublanguageid"] = lang3
        for row in _os_get(q):
            sub_id = row.get("IDSubtitleFile")
            fmt = (row.get("SubFormat") or "").lower()
            if not sub_id or sub_id in seen or fmt not in TEXT_FORMATS:
                continue
            if str(row.get("SubSumCD") or "1") != "1":
                continue
            # Hash-zoekresultaten kunnen fout gekoppeld zijn: film/aflevering moet kloppen.
            if info.get("episode"):
                parent = _imdb_number(row.get("SeriesIMDBParent"))
                try:
                    numbers = (int(row.get("SeriesSeason")), int(row.get("SeriesEpisode")))
                except (TypeError, ValueError):
                    numbers = None
                if (info.get("imdb") and parent and parent != info["imdb"]) or \
                        (numbers and numbers != info["episode"]):
                    continue
            elif info.get("imdb") and _imdb_number(row.get("IDMovieImdb")) not in (None, info["imdb"]):
                continue
            seen.add(sub_id)
            results.append(Result(
                id=f"os:{sub_id}",
                provider="OpenSubtitles",
                provider_kind="opensubtitles",
                release=(row.get("MovieReleaseName") or os.path.splitext(row.get("SubFileName") or "")[0]).strip(),
                file_name=row.get("SubFileName"),
                format=fmt,
                downloads=int(row.get("SubDownloadsCnt") or 0),
                rating=float(row.get("SubRating") or 0),
                hash_match=row.get("MatchedBy") == "moviehash",
                hearing_impaired=row.get("SubHearingImpaired") == "1",
                trusted=row.get("SubFromTrusted") == "1",
                comment=(row.get("SubAuthorComment") or "").strip(),
                download_url=row.get("SubDownloadLink"),
                encoding=row.get("SubEncoding"),
                legacy_id=str(row.get("IDSubtitle") or ""),
            ))
    return results


# ----------------------------------------------------------- OpenSubtitles.com


def _oscom_user_agent():
    from . import VERSION

    return f"Gelei v{VERSION}"  # verplicht formaat: "AppNaam vVersie"


def _oscom_request(path, params=None, body=None, auth=False):
    url = _oscom["base"] + path
    if params:
        # Aanbevolen door OpenSubtitles: parameters gesorteerd en in kleine letters.
        url += "?" + urllib.parse.urlencode(sorted((k, str(v).lower()) for k, v in params.items()))
    headers = {"User-Agent": _oscom_user_agent(), "Accept": "application/json"}
    if _oscom["api_key"]:
        headers["Api-Key"] = _oscom["api_key"]
    if auth and _oscom["token"]:
        headers["Authorization"] = f"Bearer {_oscom['token']}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise webinfo.RateLimited(int(e.headers.get("Retry-After") or 10)) from None
        raise


def opensubtitles_login():
    """Inloggen als er een gebruikersnaam is; geeft (gebruikersnaam, downloads per dag) of None."""
    if not _oscom["api_key"]:
        raise NeedsKey()
    if not _oscom["username"] or not _oscom["password"]:
        # Alleen een sleutel: controleren met een verzoek dat zonder geldige sleutel wordt geweigerd.
        _oscom_request("/subtitles", {"languages": "nl", "moviehash": "0000000000000000"})
        return None
    data = _oscom_request("/login", body={"username": _oscom["username"], "password": _oscom["password"]})
    _oscom["token"] = data.get("token")
    base = data.get("base_url")
    if base:
        _oscom["base"] = f"https://{base}/api/v1" if not base.startswith("http") else base + "/api/v1"
    user = data.get("user") or {}
    return _oscom["username"], user.get("allowed_downloads")


def _search_opensubtitles_com(lang, info, hashed, known_legacy):
    params = {"languages": lang}
    if info.get("episode") and info.get("imdb"):
        params.update(parent_imdb_id=info["imdb"], season_number=info["episode"][0],
                      episode_number=info["episode"][1])
    elif info.get("imdb"):
        params["imdb_id"] = info["imdb"]
    elif info.get("title"):
        params["query"] = info["title"]
        if info.get("episode"):
            params.update(season_number=info["episode"][0], episode_number=info["episode"][1])
    else:
        return []
    if hashed and _oscom["api_key"]:
        params["moviehash"] = hashed[0]  # zonder sleutel weigert OpenSubtitles.com dit
    data = _oscom_request("/subtitles", params)
    results = []
    for row in data.get("data") or []:
        a = row.get("attributes") or {}
        files = a.get("files") or []
        if not files or (a.get("nb_cd") or 1) > 1 or a.get("foreign_parts_only"):
            continue
        legacy = str(a.get("legacy_subtitle_id") or "")
        if legacy and legacy in known_legacy:
            continue  # staat al in de lijst via OpenSubtitles.org (zonder sleutel te downloaden)
        feature = a.get("feature_details") or {}
        if info.get("episode"):
            numbers = (feature.get("season_number"), feature.get("episode_number"))
            if None not in numbers and tuple(numbers) != tuple(info["episode"]):
                continue
        elif info.get("imdb") and feature.get("imdb_id") and str(feature["imdb_id"]) != info["imdb"]:
            continue
        results.append(Result(
            id=f"oscom:{files[0].get('file_id')}",
            file_id=files[0].get("file_id"),
            provider="OpenSubtitles.com",
            provider_kind="opensubtitles_com",
            release=(a.get("release") or files[0].get("file_name") or "").strip(),
            file_name=files[0].get("file_name"),
            format="srt",
            downloads=int(a.get("new_download_count") or a.get("download_count") or 0),
            rating=float(a.get("ratings") or 0),
            hash_match=bool(a.get("moviehash_match")),
            hearing_impaired=bool(a.get("hearing_impaired")),
            trusted=bool(a.get("from_trusted")),
            ai_translated=bool(a.get("ai_translated") or a.get("machine_translated")),
            comment=(a.get("comments") or "").strip(),
            needs_key=not _oscom["api_key"],
        ))
    return results


def _download_opensubtitles_com(result):
    if not _oscom["api_key"]:
        raise NeedsKey()
    if _oscom["username"] and not _oscom["token"]:
        opensubtitles_login()
    try:
        data = _oscom_request("/download", body={"file_id": result["file_id"], "sub_format": "srt"},
                              auth=True)
    except urllib.error.HTTPError as e:
        if e.code == 401 and _oscom["username"]:
            opensubtitles_login()  # token verlopen
            data = _oscom_request("/download", body={"file_id": result["file_id"], "sub_format": "srt"},
                                  auth=True)
        elif e.code in (403, 406):
            if _oscom["username"]:
                message = _("Je dagelijkse downloads bij OpenSubtitles.com zijn op.")
            else:
                message = _("Je dagelijkse downloads bij OpenSubtitles.com zijn op; log in voor meer.")
            raise QuotaReached(message) from None
        else:
            raise
    if not data.get("link"):
        raise QuotaReached(data.get("message") or _("OpenSubtitles.com gaf geen downloadlink."))
    request = urllib.request.Request(data["link"], headers={"User-Agent": _oscom_user_agent()})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


# ------------------------------------------------------------- Jellyfin-server


def _search_server(client, item_id, lang3):
    rows = client.search_remote_subtitles(item_id, lang3)
    results = []
    for row in rows or []:
        fmt = (row.get("Format") or "srt").lower()
        if fmt not in TEXT_FORMATS:
            continue
        results.append(Result(
            id=f"server:{row.get('Id')}",
            server_id=row.get("Id"),
            provider=f"Server · {row.get('ProviderName') or 'online'}",
            provider_kind="server",
            release=row.get("Name") or "",
            format=fmt,
            downloads=int(row.get("DownloadCount") or 0),
            rating=float(row.get("CommunityRating") or 0),
            hash_match=bool(row.get("IsHashMatch")),
            hearing_impaired=bool(row.get("HearingImpaired")),
            trusted=False,
            comment=(row.get("Comment") or "").strip(),
        ))
    return results


# --------------------------------------------------------------------- publiek


def item_info(client, item):
    """Titel, IMDb-nummer en (seizoen, aflevering) voor het zoeken."""
    info = {"title": item.get("Name"), "imdb": _imdb_number((item.get("ProviderIds") or {}).get("Imdb")),
            "episode": None}
    if item.get("Type") == "Episode":
        if item.get("ParentIndexNumber") is not None and item.get("IndexNumber") is not None:
            info["episode"] = (item["ParentIndexNumber"], item["IndexNumber"])
        series = client.get_item(item["SeriesId"]) if item.get("SeriesId") else {}
        info["title"] = series.get("Name") or item.get("SeriesName")
        info["imdb"] = _imdb_number((series.get("ProviderIds") or {}).get("Imdb"))
    return info


def search(client, item, media_source, lang="nl", use_server=True):
    """Gesorteerde lijst Results (beste eerst). Blokkerend; in een achtergrondthread aanroepen."""
    lang3 = LANGUAGES.get(lang, (lang,))[0]
    full = item if item.get("ProviderIds") is not None else client.get_item(item["Id"])
    info = item_info(client, full)
    wanted = file_name(media_source or {})
    results = []
    errors = []
    if use_server:
        try:
            results += _search_server(client, item["Id"], lang3)
        except (ServerError, AuthError):
            pass  # geen rechten of geen plugin
        except (urllib.error.URLError, OSError) as e:
            errors.append(e)
    hashed = movie_hash(client, item["Id"], media_source) if media_source else None
    try:
        results += _search_opensubtitles(lang3, info, hashed)
    except (urllib.error.URLError, OSError, ValueError) as e:
        errors.append(e)
    known = {r.get("legacy_id") for r in results if r.get("legacy_id")}
    try:
        results += _search_opensubtitles_com(lang, info, hashed, known)
    except (urllib.error.URLError, OSError, ValueError) as e:
        errors.append(e)
    if not results and errors:
        raise errors[0]
    for r in results:
        score(r, wanted, info["episode"])
    results.sort(key=lambda r: r["score"], reverse=True)
    return results


def clean_srt(text):
    """Reclameblokken uit een SRT halen en opnieuw nummeren."""
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("﻿", "").strip())
    kept = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) < 2:
            continue
        timing = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing is None:
            continue
        body = "\n".join(lines[timing + 1:]).strip()
        if not body or _AD.search(body):
            continue
        kept.append(f"{lines[timing].strip()}\n{body}")
    return "\n\n".join(f"{i}\n{b}" for i, b in enumerate(kept, 1)) + "\n"


def _decode(raw, encoding=None):
    for enc in (encoding, "utf-8-sig", "cp1252", "latin-1"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def download(result, item_id):
    """Download een OpenSubtitles-resultaat naar de cache; geeft het lokale pad."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    ext = "srt" if result["format"] in ("srt", "subrip") else result["format"].replace("webvtt", "vtt")
    name = hashlib.sha1(f"{item_id}:{result['id']}".encode()).hexdigest()[:20]
    path = os.path.join(CACHE_DIR, f"{name}.{ext}")
    if os.path.exists(path):
        return path
    if result["provider_kind"] == "opensubtitles_com":
        raw = _download_opensubtitles_com(result)
    else:
        request = urllib.request.Request(result["download_url"],
                                         headers={"User-Agent": webinfo.user_agent(), "X-User-Agent": OS_USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                raise DownloadUnavailable() from None
            raise
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    text = _decode(raw, result.get("encoding"))
    if ext == "srt":
        text = clean_srt(text)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def describe(result):
    """Korte regel voor in lijsten: bron · downloads · kenmerken."""
    parts = [result["provider"]]
    if result.get("downloads"):
        parts.append(_("{downloads}× gedownload").format(downloads=format_number(result['downloads'])))
    if result.get("rating"):
        parts.append(f"★ {result['rating']:.1f}".replace(".", decimal_sep()))
    if result.get("hearing_impaired"):
        parts.append(_("voor doven en slechthorenden"))
    if result.get("needs_key"):
        parts.append(_("API-sleutel nodig"))
    return " · ".join(parts)


MATCH_LABELS = {"exact": _("Past precies"), "release": _("Zelfde release"), "source": _("Zelfde bron")}
