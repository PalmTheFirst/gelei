"""Kleine Jellyfin-client (vereist Jellyfin 10.9 of nieuwer)."""

import json as jsonlib
import socket
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse

from . import APP_NAME, VERSION
from .i18n import _

LIST_FIELDS = "PrimaryImageAspectRatio,ProductionYear,Overview,ParentId,EndDate,Status,Genres"


class AuthError(Exception):
    pass


class ServerNotFound(Exception):
    pass


class ServerError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


class JellyfinClient:
    def __init__(self, server, device_id, token=None, user_id=None):
        self.server = server.rstrip("/")
        self.device_id = device_id
        self.device_name = socket.gethostname() or "GNOME"
        self.token = token
        self.user_id = user_id

    # ------------------------------------------------------------------ basis

    @classmethod
    def discover(cls, address, device_id):
        """Zoek uit op welke URL de server bereikbaar is."""
        address = address.strip().rstrip("/")
        if not address:
            raise ServerNotFound(_("Vul een serveradres in."))
        if "://" in address:
            candidates = [address]
        else:
            host = address.split("/")[0]
            candidates = [f"https://{address}", f"http://{address}"]
            if ":" not in host:
                rest = address[len(host):]
                candidates.insert(1, f"http://{host}:8096{rest}")
        for url in candidates:
            client = cls(url, device_id)
            try:
                info = client.public_info(timeout=5)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(info, dict) and info.get("Id"):
                return client, info
        raise ServerNotFound(_("Geen Jellyfin-server gevonden op “{address}”.").format(address=address))

    def _auth_header(self):
        value = (
            f'MediaBrowser Client="{APP_NAME}", Device="{self.device_name}", '
            f'DeviceId="{self.device_id}", Version="{VERSION}"'
        )
        if self.token:
            value += f', Token="{self.token}"'
        return value

    def _request(self, method, path, params=None, json=None, timeout=15):
        url = self.server + path
        if params:
            url += "?" + urlencode(params)
        headers = {"Authorization": self._auth_header(), "Accept": "application/json"}
        data = None
        if json is not None:
            data = jsonlib.dumps(json).encode()
            headers["Content-Type"] = "application/json"
        elif method in ("POST", "DELETE"):
            data = b""
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError() from None
            raise ServerError(e.code) from None
        if body and "json" in content_type:
            return jsonlib.loads(body)
        return None

    def _get(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        return self._request("GET", path, params=params)

    # ----------------------------------------------------------- authenticatie

    def public_info(self, timeout=10):
        return self._request("GET", "/System/Info/Public", timeout=timeout)

    def authenticate(self, username, password):
        data = self._request(
            "POST", "/Users/AuthenticateByName", json={"Username": username, "Pw": password}
        )
        self.token = data["AccessToken"]
        self.user_id = data["User"]["Id"]
        return data

    def logout(self):
        self._request("POST", "/Sessions/Logout")

    # ------------------------------------------------------------- bibliotheek

    def get_views(self):
        return self._get("/UserViews", userId=self.user_id).get("Items", [])

    def get_resume(self, limit=24):
        return self._get(
            "/UserItems/Resume",
            userId=self.user_id,
            limit=limit,
            mediaTypes="Video",
            fields=LIST_FIELDS,
            enableImageTypes="Primary,Backdrop,Thumb",
        ).get("Items", [])

    def get_next_up(self, limit=24, series_id=None):
        return self._get(
            "/Shows/NextUp",
            userId=self.user_id,
            limit=limit,
            seriesId=series_id,
            fields=LIST_FIELDS,
            enableResumable="false",
            enableImageTypes="Primary,Backdrop,Thumb",
        ).get("Items", [])

    def get_latest(self, parent_id, limit=24):
        return self._get(
            "/Items/Latest",
            userId=self.user_id,
            parentId=parent_id,
            limit=limit,
            fields=LIST_FIELDS,
        )

    def get_items(self, parent_id=None, start=0, limit=100, sort_by="SortName",
                  sort_order="Ascending", include_types=None, recursive=False,
                  search=None, artist_id=None, fields=LIST_FIELDS, filters=None):
        return self._get(
            "/Items",
            userId=self.user_id,
            parentId=parent_id,
            startIndex=start,
            limit=limit,
            sortBy=sort_by,
            sortOrder=sort_order,
            includeItemTypes=include_types,
            recursive="true" if recursive else "false",
            searchTerm=search,
            albumArtistIds=artist_id,
            filters=filters,
            fields=fields,
            enableTotalRecordCount="true",
        )

    def get_album_artists(self, parent_id=None, start=0, limit=100, sort_by="SortName",
                          sort_order="Ascending"):
        return self._get(
            "/Artists/AlbumArtists",
            userId=self.user_id,
            parentId=parent_id,
            startIndex=start,
            limit=limit,
            sortBy=sort_by,
            sortOrder=sort_order,
            fields="PrimaryImageAspectRatio,Genres,ProviderIds",
            enableTotalRecordCount="true",
        )

    def get_tracks(self, parent_id=None, artist_id=None, sort_by="SortName", sort_order="Ascending",
                   limit=100, filters=None, start=0):
        """Nummers, bijv. recent gespeeld (DatePlayed + IsPlayed) of populair (PlayCount)."""
        return self._get(
            "/Items",
            userId=self.user_id,
            parentId=parent_id,
            artistIds=artist_id,
            includeItemTypes="Audio",
            recursive="true",
            sortBy=sort_by,
            sortOrder=sort_order,
            filters=filters,
            startIndex=start,
            limit=limit,
            fields=LIST_FIELDS,
            enableTotalRecordCount="true",
        )

    def get_album_tracks(self, album_id):
        return self.get_items(album_id, 0, 1000, "ParentIndexNumber,IndexNumber,SortName", "Ascending",
                              "Audio", True, fields=LIST_FIELDS + ",MediaSources").get("Items", [])

    def search(self, term, limit=80):
        return self.get_items(
            search=term,
            include_types="Movie,Series,Episode,MusicAlbum,Audio,MusicArtist",
            recursive=True,
            limit=limit,
            sort_by="SortName",
        ).get("Items", [])

    def get_item(self, item_id):
        return self._get(f"/Items/{item_id}", userId=self.user_id)

    def get_lyrics(self, item_id):
        """Songtekst die de server kent (Jellyfin 10.9+): {'Lyrics': [{'Text', 'Start'}]}."""
        return self._get(f"/Audio/{item_id}/Lyrics")

    def is_admin(self):
        """Beheerder? (Metadata aanpassen mag in Jellyfin alleen een beheerder.) Wordt onthouden."""
        if getattr(self, "_is_admin", None) is None:
            policy = (self._get(f"/Users/{self.user_id}") or {}).get("Policy") or {}
            self._is_admin = bool(policy.get("IsAdministrator"))
        return self._is_admin

    def update_item(self, item):
        """Metadata opslaan; item is de volledige DTO uit get_item met de gewijzigde velden."""
        self._request("POST", f"/Items/{item['Id']}", json=item)

    # ---------------------------------------------------------------- beheer

    def system_info(self):
        return self._get("/System/Info") or {}

    def sessions(self):
        return self._get("/Sessions", activeWithinSeconds=960) or []

    def virtual_folders(self):
        return self._get("/Library/VirtualFolders") or []

    def refresh_library(self):
        """Alle bibliotheken scannen op nieuwe/gewijzigde bestanden."""
        self._request("POST", "/Library/Refresh")

    def refresh_item(self, item_id, full=False, recursive=True):
        """Item (of bibliotheek) vernieuwen; full = metadata en afbeeldingen opnieuw ophalen."""
        mode = "FullRefresh" if full else "Default"
        self._request("POST", f"/Items/{item_id}/Refresh", params={
            "Recursive": "true" if recursive else "false", "MetadataRefreshMode": mode,
            "ImageRefreshMode": mode, "ReplaceAllMetadata": "false", "ReplaceAllImages": "false"})

    def scheduled_tasks(self):
        return self._get("/ScheduledTasks", isHidden="false") or []

    def start_task(self, task_id):
        self._request("POST", f"/ScheduledTasks/Running/{task_id}")

    def stop_task(self, task_id):
        self._request("DELETE", f"/ScheduledTasks/Running/{task_id}")

    def users(self):
        return self._get("/Users") or []

    def set_user_policy(self, user_id, policy):
        self._request("POST", f"/Users/{user_id}/Policy", json=policy)

    def activity(self, limit=60):
        return (self._get("/System/ActivityLog/Entries", startIndex=0, limit=limit) or {}).get("Items", [])

    def download_remote_image(self, item_id, url, image_type="Primary"):
        """Laat de server een afbeelding van internet downloaden en bij het item opslaan."""
        self._request("POST", f"/Items/{item_id}/RemoteImages/Download",
                      params={"type": image_type, "imageUrl": url}, timeout=60)

    def can_manage_subtitles(self):
        """Mag deze gebruiker ondertitels via de server zoeken en downloaden?"""
        policy = (self._get(f"/Users/{self.user_id}") or {}).get("Policy") or {}
        return bool(policy.get("EnableSubtitleManagement") or policy.get("IsAdministrator"))

    def search_remote_subtitles(self, item_id, language):
        """Online ondertitels via de server (vereist een plugin, bijv. OpenSubtitles)."""
        return self._get(f"/Items/{item_id}/RemoteSearch/Subtitles/{language}", isPerfectMatch="false") or []

    def download_remote_subtitle(self, item_id, subtitle_id):
        """Laat de server een ondertitel downloaden en bij het item bewaren."""
        from urllib.parse import quote

        self._request("POST", f"/Items/{item_id}/RemoteSearch/Subtitles/{quote(subtitle_id, safe='')}", timeout=60)

    def get_seasons(self, series_id):
        return self._get(
            f"/Shows/{series_id}/Seasons", userId=self.user_id, fields=LIST_FIELDS
        ).get("Items", [])

    def get_episodes(self, series_id, season_id=None):
        return self._get(
            f"/Shows/{series_id}/Episodes",
            userId=self.user_id,
            seasonId=season_id,
            fields=LIST_FIELDS,
        ).get("Items", [])

    def get_next_episode(self, episode):
        series_id = episode.get("SeriesId")
        if not series_id:
            return None
        items = self._get(
            f"/Shows/{series_id}/Episodes",
            userId=self.user_id,
            startItemId=episode["Id"],
            limit=2,
            fields=LIST_FIELDS,
        ).get("Items", [])
        for it in items:
            if it["Id"] != episode["Id"]:
                return it
        return None

    def set_played(self, item_id, played):
        method = "POST" if played else "DELETE"
        return self._request(method, f"/UserPlayedItems/{item_id}", params={"userId": self.user_id})

    def set_favorite(self, item_id, favorite):
        method = "POST" if favorite else "DELETE"
        return self._request(method, f"/UserFavoriteItems/{item_id}", params={"userId": self.user_id})

    # ---------------------------------------------------------------- afbeeldingen

    def image_url(self, item_id, image_type="Primary", tag=None, width=None, height=None, index=None):
        path = f"/Items/{item_id}/Images/{image_type}"
        if index is not None:
            path += f"/{index}"
        params = {"quality": 90}
        if width:
            params["fillWidth"] = int(width)
        if height:
            params["fillHeight"] = int(height)
        if tag:
            params["tag"] = tag
        return f"{self.server}{path}?{urlencode(params)}"

    # ------------------------------------------------------------------ afspelen

    def playback_info(self, item_id, profile, audio_index=None, subtitle_index=None,
                      media_source_id=None, allow_direct=True):
        body = {
            "UserId": self.user_id,
            "DeviceProfile": profile,
            "MaxStreamingBitrate": profile.get("MaxStreamingBitrate"),
            "EnableDirectPlay": allow_direct,
            "EnableDirectStream": allow_direct,
            "EnableTranscoding": True,
            "AllowVideoStreamCopy": True,
            "AllowAudioStreamCopy": True,
            "AutoOpenLiveStream": True,
            "IsPlayback": True,
        }
        if audio_index is not None:
            body["AudioStreamIndex"] = audio_index
        if subtitle_index is not None:
            body["SubtitleStreamIndex"] = subtitle_index
        if media_source_id:
            body["MediaSourceId"] = media_source_id
        return self._request(
            "POST", f"/Items/{item_id}/PlaybackInfo", params={"userId": self.user_id}, json=body
        )

    def absolute(self, url):
        """Maak een (relatieve) server-URL absoluut en voeg de API-sleutel toe."""
        if not urlparse(url).scheme:
            url = self.server + url
        if "api_key=" not in url.lower() and "apikey=" not in url.lower():
            url += ("&" if "?" in url else "?") + urlencode({"ApiKey": self.token})
        return url

    def direct_stream_url(self, item_id, media_source, kind="Videos"):
        params = {
            "static": "true",
            "mediaSourceId": media_source["Id"],
            "deviceId": self.device_id,
            "ApiKey": self.token,
        }
        if media_source.get("ETag"):
            params["Tag"] = media_source["ETag"]
        return f"{self.server}/{kind}/{item_id}/stream?{urlencode(params)}"

    def report_start(self, payload):
        self._request("POST", "/Sessions/Playing", json=payload)

    def report_progress(self, payload):
        self._request("POST", "/Sessions/Playing/Progress", json=payload)

    def report_stopped(self, payload):
        self._request("POST", "/Sessions/Playing/Stopped", json=payload)

    def stop_encoding(self, play_session_id):
        self._request(
            "DELETE",
            "/Videos/ActiveEncodings",
            params={"deviceId": self.device_id, "playSessionId": play_session_id},
        )
