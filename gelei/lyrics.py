"""Songteksten: eerst van de Jellyfin-server, anders online via LRCLIB (lrclib.net).

LRCLIB is gratis, open en heeft geen account nodig. Gesynchroniseerde teksten (LRC) gaan
voor; teksten van de server die alleen uit reclame/URL's bestaan worden genegeerd.
Resultaten worden bewaard in ~/.cache/gelei/lyrics.
"""

import hashlib
import json
import os
import re
import time
import urllib.error

from gi.repository import GLib

from . import webinfo
from .api import ServerError

LRCLIB = "https://lrclib.net/api"
CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), "gelei", "lyrics")
CACHE_TTL = 60 * 86400
MISS_TTL = 3 * 86400
CACHE_VERSION = 1

_TIMESTAMP = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_JUNK = re.compile(r"(https?://|www\.|t\.me/|\.com\b|\.net\b|lyrics? (by|from)|lrc maker)", re.IGNORECASE)


def _cache_path(key):
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json")


def _cache_get(key):
    try:
        with open(_cache_path(key), encoding="utf-8") as f:
            entry = json.load(f)
    except (OSError, ValueError):
        return False, None
    ttl = CACHE_TTL if entry.get("data") else MISS_TTL
    if entry.get("v") != CACHE_VERSION or time.time() - entry.get("t", 0) > ttl:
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


def parse_lrc(text):
    """[(seconden, tekst)] uit LRC; regels met meerdere tijden worden herhaald."""
    lines = []
    for raw in (text or "").splitlines():
        stamps = _TIMESTAMP.findall(raw)
        if not stamps:
            continue
        words = _TIMESTAMP.sub("", raw).strip()
        for minutes, seconds in stamps:
            lines.append((int(minutes) * 60 + float(seconds.replace(":", ".")), words))
    lines.sort(key=lambda line: line[0])
    return lines


def _clean(lines):
    """Reclame en lege regels aan begin/eind weghalen."""
    lines = [(t, s) for t, s in lines if not _JUNK.search(s)]
    while lines and not lines[0][1]:
        lines.pop(0)
    while lines and not lines[-1][1]:
        lines.pop()
    return lines


def _meaningful(lines):
    return sum(1 for _t, s in lines if s.strip()) >= 4


def _from_jellyfin(client, track):
    if track.get("HasLyrics") is False:
        return None
    try:
        data = client.get_lyrics(track["Id"])
    except ServerError:
        return None
    entries = (data or {}).get("Lyrics") or []
    synced = bool(entries) and all(e.get("Start") is not None for e in entries) and \
        any(e.get("Start") for e in entries)
    lines = _clean([((e.get("Start") or 0) / 10_000_000 if synced else None, (e.get("Text") or "").strip())
                    for e in entries])
    if not _meaningful(lines):
        return None
    return {"synced": synced, "lines": lines, "source": "jellyfin"}


def _lrclib_result(data):
    if not data:
        return None
    if data.get("instrumental"):
        return {"synced": False, "lines": [], "instrumental": True, "source": "lrclib"}
    if data.get("syncedLyrics"):
        lines = _clean(parse_lrc(data["syncedLyrics"]))
        if _meaningful(lines):
            return {"synced": True, "lines": lines, "source": "lrclib"}
    if data.get("plainLyrics"):
        lines = _clean([(None, line.strip()) for line in data["plainLyrics"].splitlines()])
        if _meaningful(lines):
            return {"synced": False, "lines": lines, "source": "lrclib"}
    return None


def _from_lrclib(track):
    artist = (track.get("Artists") or [None])[0] or track.get("AlbumArtist") or ""
    title = track.get("Name") or ""
    if not artist or not title:
        return None
    duration = round((track.get("RunTimeTicks") or 0) / 10_000_000)
    params = {"artist_name": artist, "track_name": title, "album_name": track.get("Album") or ""}
    if duration:
        params["duration"] = duration
    try:
        result = _lrclib_result(webinfo.get_json(f"{LRCLIB}/get", params))
        if result:
            return result
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    # Geen exacte match: zoeken en het resultaat met de dichtstbijzijnde duur nemen.
    hits = webinfo.get_json(f"{LRCLIB}/search", {"track_name": title, "artist_name": artist}) or []
    if duration:
        hits = [h for h in hits if abs((h.get("duration") or 0) - duration) <= 5]
        hits.sort(key=lambda h: (not h.get("syncedLyrics"), abs((h.get("duration") or 0) - duration)))
    for hit in hits[:5]:
        result = _lrclib_result(hit)
        if result:
            return result
    return None


def find(client, track, online=True):
    """Songtekst voor een nummer: {'synced', 'lines': [(sec|None, tekst)], 'source'} of None.

    Blokkerend; in een achtergrondthread aanroepen.
    """
    key = f"{track.get('Id')}:{'online' if online else 'local'}"
    hit, data = _cache_get(key)
    if hit:
        return data
    server = _from_jellyfin(client, track)
    result = server
    if online and not (server and server["synced"]):
        result = _from_lrclib(track) or server
        if server and result and not result["lines"]:  # 'instrumentaal' wint niet van een echte tekst
            result = server
    if result and result["lines"] and result["synced"]:
        result["lines"] = [list(line) for line in result["lines"]]
    _cache_put(key, result)
    return result
