"""Ontbrekende albumhoezen en artiestfoto's online opzoeken.

Albums: eerst de Cover Art Archive (via het MusicBrainz-ID uit Jellyfin), dan Deezer en
iTunes. Artiesten: Deezer, waarbij een kandidaat alleen telt als minstens één van zijn albums
ook in je eigen bibliotheek staat (zo krijg je de juiste 'Palace' en niet een naamgenoot).
Alleen namen/ID's worden verstuurd; resultaten worden 30 dagen bewaard (zie webinfo).
"""

import re
import urllib.error
import urllib.parse
import urllib.request

from . import webinfo
from .utils import run_async

enabled = True
_memory = {}   # snelle cache binnen deze sessie: sleutel -> url of None
_pending = {}  # sleutel -> wachtende callbacks


def _norm(text):
    text = re.sub(r"\s*[\(\[].*?[\)\]]", "", text or "")
    text = text.lower().replace("&", "and")
    return re.sub(r"[^\w]", "", text)


def _head_ok(url):
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": webinfo.user_agent()})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            return response.status < 400
    except (urllib.error.URLError, OSError):
        return False


# --------------------------------------------------------------------- albums


def _cover_art_archive(release_group, release):
    for kind, mbid in (("release-group", release_group), ("release", release)):
        if mbid:
            url = f"https://coverartarchive.org/{kind}/{mbid}/front-500"
            if _head_ok(url):
                return url
    return None


def _deezer_album(name, artist):
    data = webinfo.get_json("https://api.deezer.com/search/album", {"q": f"{name} {artist}", "limit": 10})
    for hit in data.get("data") or []:
        if _norm(hit.get("title")) == _norm(name) and \
                (not artist or _norm((hit.get("artist") or {}).get("name")) == _norm(artist)):
            return hit.get("cover_xl") or hit.get("cover_big")
    return None


def _itunes_album(name, artist):
    data = webinfo.get_json("https://itunes.apple.com/search",
                            {"term": f"{artist} {name}", "entity": "album", "limit": 10})
    for hit in data.get("results") or []:
        if _norm(hit.get("collectionName")) == _norm(name) and \
                (not artist or _norm(hit.get("artistName")) == _norm(artist)):
            art = hit.get("artworkUrl100")
            return art.replace("100x100bb", "600x600bb") if art else None
    return None


def album_url(client, album_id, name=None, artist=None):
    """Blokkerend. URL van een hoes voor dit album, of None."""
    def fetch():
        album = client.get_item(album_id) if album_id else {}
        title = album.get("Name") or name
        by = album.get("AlbumArtist") or artist or ""
        ids = album.get("ProviderIds") or {}
        url = _cover_art_archive(ids.get("MusicBrainzReleaseGroup"), ids.get("MusicBrainzAlbum"))
        for finder in (_deezer_album, _itunes_album):
            if url or not title:
                break
            try:
                url = finder(title, by)
            except (urllib.error.URLError, OSError, ValueError):
                continue
        return url

    return webinfo._cached(f"art:album:{album_id or _norm(artist) + '/' + _norm(name)}", fetch)


# ------------------------------------------------------------------- artiesten


def deezer_artist(client, artist_id, name):
    """Blokkerend. De Deezer-artiest {id, name, picture} die bij deze artiest hoort, of None."""
    def fetch():
        if not name:
            return None
        data = webinfo.get_json("https://api.deezer.com/search/artist", {"q": name, "limit": 10})
        candidates = [h for h in data.get("data") or [] if _norm(h.get("name")) == _norm(name)]
        if not candidates:
            return None
        ours = set()
        if artist_id:
            albums = client.get_items(None, 0, 200, "SortName", "Ascending", "MusicAlbum", True,
                                      None, artist_id).get("Items", [])
            ours = {_norm(a.get("Name")) for a in albums if a.get("Name")}
        chosen = None
        for hit in sorted(candidates, key=lambda h: h.get("nb_fan") or 0, reverse=True)[:4]:
            if not ours:
                break
            theirs = webinfo.get_json(f"https://api.deezer.com/artist/{hit['id']}/albums", {"limit": 100})
            if ours & {_norm(a.get("title")) for a in theirs.get("data") or []}:
                chosen = hit
                break
        # Zonder albums om te vergelijken: alleen bij één eenduidige kandidaat.
        if chosen is None and not ours and len(candidates) == 1:
            chosen = candidates[0]
        if chosen is None:
            return None
        return {"id": chosen["id"], "name": chosen.get("name"),
                "picture": chosen.get("picture_xl") or chosen.get("picture_big")}

    return webinfo._cached(f"deezer:artist:{artist_id or _norm(name)}", fetch)


def artist_url(client, artist_id, name):
    """Blokkerend. URL van een foto van deze artiest, of None."""
    found = deezer_artist(client, artist_id, name)
    return found.get("picture") if found else None


# -------------------------------------------------------------------- publiek


def lookup(client, item):
    """Blokkerend: online afbeelding voor een album, nummer of artiest zonder eigen afbeelding."""
    t = item.get("Type")
    if t == "MusicAlbum":
        return album_url(client, item.get("Id"), item.get("Name"), item.get("AlbumArtist"))
    if t == "Audio":
        if not item.get("AlbumId") and not item.get("Album"):
            return None
        return album_url(client, item.get("AlbumId"), item.get("Album"), item.get("AlbumArtist"))
    if t == "MusicArtist":
        return artist_url(client, item.get("Id"), item.get("Name"))
    return None


def _key(item):
    if item.get("Type") == "Audio":
        return "album:" + str(item.get("AlbumId") or item.get("Album"))
    return f"{item.get('Type')}:{item.get('Id')}"


def fill(client, item, callback):
    """Roep callback(url) aan (op de GTK-thread) zodra er een online afbeelding is gevonden."""
    if not enabled or item.get("Type") not in ("MusicAlbum", "Audio", "MusicArtist"):
        return
    key = _key(item)
    if key in _memory:
        if _memory[key]:
            callback(_memory[key])
        return
    if key in _pending:
        _pending[key].append(callback)
        return
    _pending[key] = [callback]

    def done(url):
        _memory[key] = url
        for cb in _pending.pop(key, []):
            if url:
                cb(url)

    run_async(lookup, client, item, on_done=done, on_error=lambda e: _pending.pop(key, None))
