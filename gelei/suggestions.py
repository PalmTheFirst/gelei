"""Suggesties voor nieuwe muziek op basis van wat je luistert.

Voor je meest beluisterde artiesten (uit Jellyfin) worden vergelijkbare artiesten gezocht bij
twee bronnen: Deezer (ook kleine artiesten, met foto's) en ListenBrainz (open data van
MetaBrainz, gezocht op het MusicBrainz-ID uit Jellyfin, dus nooit een naamgenoot). Artiesten
die beide bronnen noemen tellen zwaarder. Alles wordt gewogen naar hoe vaak je de
bron-artiest luistert.
Artiesten die al in je bibliotheek staan vallen weg. Gelei speelt niets af: het is bedoeld
om te ontdekken wat je misschien wilt kopen.
"""

import re
import urllib.parse

from . import artwork, webinfo

enabled = True
LISTENBRAINZ = "https://labs.api.listenbrainz.org/similar-artists/json"
LB_ALGORITHM = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
LB_PER_SEED = 8  # zoveel ListenBrainz-tips per favoriet (elk kost een Deezer-zoekopdracht voor de foto)
SEEDS = 8          # zoveel van je meest beluisterde artiesten als basis
RESULTS = 18


def _norm(text):
    return artwork._norm(text)


def _listening_profile(client, library_id):
    """[(naam, artiest-id, gewicht)] van je meest beluisterde artiesten."""
    tracks = client.get_tracks(library_id, None, "PlayCount,DatePlayed", "Descending", 400, "IsPlayed")
    weights, ids = {}, {}
    for t in tracks.get("Items", []):
        plays = (t.get("UserData") or {}).get("PlayCount") or 1
        for artist in t.get("AlbumArtists") or t.get("ArtistItems") or []:
            name = artist.get("Name")
            if name:
                weights[name] = weights.get(name, 0) + plays
                ids.setdefault(name, artist.get("Id"))
    ranked = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)[:SEEDS]
    return [(name, ids.get(name), weight) for name, weight in ranked]


def _library_artists(client, library_id):
    return client.get_album_artists(library_id, 0, 5000).get("Items", [])


def _listenbrainz_similar(mbid):
    """[(naam, mbid)] van vergelijkbare artiesten volgens ListenBrainz; [] bij een fout."""
    if not mbid:
        return []
    try:
        data = webinfo.get_json(LISTENBRAINZ, {"artist_mbids": mbid, "algorithm": LB_ALGORITHM})
    except Exception:  # noqa: BLE001 - ListenBrainz is een extra bron
        return []
    if not isinstance(data, list):
        return []
    return [(row.get("name"), row.get("artist_mbid")) for row in data if row.get("name")]


def _deezer_by_name(name):
    """Deezer-gegevens (foto, link) voor een artiest uit ListenBrainz: exacte naam, meeste fans."""
    data = webinfo.get_json("https://api.deezer.com/search/artist", {"q": name, "limit": 10})
    hits = [h for h in data.get("data") or [] if _norm(h.get("name")) == _norm(name)]
    return max(hits, key=lambda h: h.get("nb_fan") or 0) if hits else None


def find(client, library_id):
    """Blokkerend. [{'id','name','picture','fans','because': [namen], 'link'}], beste eerst."""
    seeds = _listening_profile(client, library_id)
    if not seeds:
        return []
    key = "suggest2:" + "|".join(_norm(n) for n, _i, _w in seeds)

    def fetch():
        library = _library_artists(client, library_id)
        owned = {_norm(a.get("Name")) for a in library}
        mbids = {a.get("Name"): (a.get("ProviderIds") or {}).get("MusicBrainzArtist") for a in library}
        scores, info = {}, {}
        top = max(w for _n, _i, w in seeds)

        def add(hit, name, weight, rank, source):
            key = _norm(hit.get("name"))
            entry = info.setdefault(key, {
                "id": hit["id"], "name": hit.get("name"),
                "picture": hit.get("picture_xl") or hit.get("picture_big"),
                "fans": hit.get("nb_fan") or 0, "because": [], "sources": [],
                "link": hit.get("link") or f"https://www.deezer.com/artist/{hit['id']}"})
            if name not in entry["because"]:
                entry["because"].append(name)
            if source not in entry["sources"]:
                entry["sources"].append(source)
            # Hoger in de lijst en vaker beluisterde bron-artiest = zwaarder.
            scores[key] = scores.get(key, 0) + (weight / top) * (1 - rank / 30)

        for name, artist_id, weight in seeds:
            deezer_names = set()
            match = artwork.deezer_artist(client, artist_id, name)
            if match:
                related = webinfo.get_json(f"https://api.deezer.com/artist/{match['id']}/related", {"limit": 25})
                for rank, hit in enumerate(related.get("data") or []):
                    if _norm(hit.get("name")) not in owned:
                        add(hit, name, weight, rank, "Deezer")
                        deezer_names.add(_norm(hit.get("name")))
            lb = [(n, m) for n, m in _listenbrainz_similar(mbids.get(name)) if _norm(n) not in owned]
            for rank, (lb_name, _mbid) in enumerate(lb[:LB_PER_SEED * 2]):
                key = _norm(lb_name)
                if key in info:  # al bekend (via Deezer of een andere favoriet): alleen bijtellen
                    add({"id": info[key]["id"], "name": info[key]["name"]}, name, weight, rank, "ListenBrainz")
                    continue
                if rank >= LB_PER_SEED:
                    continue
                hit = _deezer_by_name(lb_name)
                if hit:
                    add(hit, name, weight, rank, "ListenBrainz")

        # Door beide bronnen genoemd = betrouwbaarder.
        for key, entry in info.items():
            if len(entry["sources"]) > 1:
                scores[key] += 0.3
        for entry in info.values():
            entry["score"] = scores[_norm(entry["name"])]

        # Eerst artiesten die bij meerdere van je favorieten passen, daarna om de beurt per
        # favoriet (in volgorde van hoe vaak je ze luistert), zodat één artiest niet alles vult.
        ordered = sorted(info.values(), key=lambda e: e["score"], reverse=True)
        result = [e for e in ordered if len(e["because"]) > 1 or len(e["sources"]) > 1][:RESULTS // 3]
        chosen = {e["id"] for e in result}
        per_seed = {name: [e for e in ordered if e["because"][0] == name] for name, _i, _w in seeds}
        while len(result) < RESULTS and any(per_seed.values()):
            for name, _i, _w in seeds:
                queue = per_seed.get(name) or []
                while queue and queue[0]["id"] in chosen:
                    queue.pop(0)
                if queue and len(result) < RESULTS:
                    entry = queue.pop(0)
                    result.append(entry)
                    chosen.add(entry["id"])
        return result

    # Bewaard zolang je top-artiesten gelijk blijven (de sleutel bevat ze).
    return webinfo._cached(key, fetch)


def albums(artist_id):
    """Blokkerend. Albums/EP's van een Deezer-artiest, nieuwste eerst."""
    data = webinfo.get_json(f"https://api.deezer.com/artist/{artist_id}/albums", {"limit": 50})
    seen, result = set(), []
    order = {"album": 0, "ep": 1, "compile": 2, "single": 3}
    items = sorted(data.get("data") or [], key=lambda a: a.get("release_date") or "", reverse=True)
    items.sort(key=lambda a: order.get(a.get("record_type"), 2))  # stabiel: binnen een soort nieuwste eerst
    for album in items:
        title = re.sub(r"\s*[\(\[](deluxe|remaster|expanded|bonus)[^\)\]]*[\)\]]", "", album.get("title") or "",
                       flags=re.I)
        if _norm(title) in seen:
            continue
        seen.add(_norm(title))
        result.append({"title": album.get("title"), "year": (album.get("release_date") or "")[:4],
                       "type": album.get("record_type"), "cover": album.get("cover_big") or album.get("cover_medium"),
                       "link": album.get("link")})
    return result


def bandcamp_url(name):
    return "https://bandcamp.com/search?" + urllib.parse.urlencode({"q": name, "item_type": "b"})
