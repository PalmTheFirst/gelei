# Gelei

A GNOME app for watching movies and shows from your Jellyfin server. Built with GTK 4,
libadwaita and GStreamer, so the app follows your GNOME theme, accent color and dark mode.

## Features

- Sign in to your Jellyfin server (an address without `http://` or a port works too; 8096 is tried)
- Tabs: *Home* plus one tab per library, using the names from your Jellyfin account
  (music last)
- Home page with a rotating featured banner of new movies and shows, *Continue watching*,
  *Next up* and recently added items
- Library view with sorting (name, recently added, year, rating, random)
- Music in its own space with *Overview*, *Albums* and *Artists*
  - overview with recently played, most played, recently added and artists
  - album and artist pages with a blurred background of the cover or artist photo
  - *Now Playing* sidebar on the right (Ctrl+P) with a large cover, queue, shuffle and repeat;
    in narrow windows a playback bar at the bottom
  - synced lyrics that follow the song (click a line to jump to it),
    from your Jellyfin server or online via [LRCLIB](https://lrclib.net); *Lyrics* tab
    in the Now Playing sidebar or Ctrl+L
  - background information from Wikipedia about the song, album and artist
    (e.g. how an album came about); can be turned off in Preferences
  - missing album covers and artist photos are looked up online (Cover Art Archive,
    Deezer, iTunes; can be turned off in Preferences)
  - edit metadata (administrators): edit an album via ⋮ on the album page, a track via
    right-click (or long press); *Take track numbers from titles…* turns
    "01 Title" into track number 1 with the title "Title"
  - *Discover*: suggestions for similar artists based on what you listen to most
    (via Deezer and ListenBrainz), with their albums and links to Bandcamp (buy) and Deezer
  - shows the quality of the track (e.g. *Hi-Res · FLAC · 24-bit · 192 kHz*)
  - info panel with all metadata, quality and playback method
- Detail pages for movies and shows, with seasons, episodes, watched/favorite and
  background information from Wikipedia (production, origins; no spoilers)
- Search (Ctrl+F)
- Admin panel for administrators (main menu → *Administration*): server info and who is
  watching or listening right now (and whether it is being transcoded), scan or fully refresh
  libraries, start/stop scheduled tasks, toggle user permissions (e.g. *manage subtitles*),
  recent activity, and save missing covers/artist photos to the server in one go.
  On album, artist, movie and show pages: *Refresh metadata* and *Save found cover/photo on the server*
- Built-in video player:
  - plays directly whatever your system can decode; the server only transcodes the rest
  - automatically falls back to transcoding if direct play fails
  - audio and subtitle selection, volume, fullscreen
  - online subtitle search (Dutch by default): if a movie or episode has none, Gelei searches
    for them itself and turns on a matching subtitle right away; otherwise you pick from a
    list (*Subtitles → Search online…*). Source: your Jellyfin server (if your account
    may manage subtitles) or OpenSubtitles.org. Adjust timing with G and H
  - info panel (I) with metadata, video/audio quality and whether/why it is being transcoded
  - resume where you left off; progress is reported to the server
  - automatically plays the next episode
  - keeps the screen on while watching

### Movie and show pages

- At the top of Movies, Shows and Collections there is an overview of the selected item:
  backdrop, year and rating, description, and the *Play* and *More info* buttons.
- A single click on a poster selects it and shows the overview; a double click or Enter opens
  the detail page. Use the arrow keys to move the selection.
- In a narrow window (phone width) there is no overview and a single click opens the item.
- The banners on Home and the overview scale with the window width, so in fullscreen most of
  the image stays visible.

## Developing in GNOME Builder

Open the `gelei` folder in GNOME Builder. There are two build configurations:

- **nl.gelei.Gelei.json (Flatpak)**: builds against GNOME runtime 51. Builder offers to
  download the GNOME SDK if it is not installed yet.
- **Host**: builds and runs with your own system's libraries.

Press ▶ to build and run; Builder does not install anything on your system.
You can also start quickly without building, from this folder: `python3 -m gelei`.

Test tools (fake Hue bridge, A/V sync measurement, scripted screenshots) are in
`tools/`; see `tools/README.md`.

Linting and type checking use `ruff.toml` and `pyrightconfig.json` (ruff and basedpyright,
the defaults in Zed). For type information about GTK, GStreamer and friends, install
[pygobject-stubs](https://pypi.org/project/pygobject-stubs/) (`pip install --user pygobject-stubs`).

## Installing as a Flatpak

```sh
flatpak-builder --user --install --force-clean build-dir nl.gelei.Gelei.json
flatpak run nl.gelei.Gelei
```

Or in Builder: choose the Flatpak configuration and use *Export* to create a `.flatpak` bundle.

## Requirements for the Host configuration (Fedora)

```sh
sudo dnf install meson python3-gobject gtk4 libadwaita \
    gstreamer1-plugins-good gstreamer1-plugins-bad-free gstreamer1-plugin-gtk4 \
    gstreamer1-plugin-openh264
```

Fedora does not ship an HEVC/H.265 decoder, so in the Host configuration such videos are
transcoded by the server (`sudo dnf swap ffmpeg-free ffmpeg --allowerasing` with RPM Fusion
fixes that). Gelei detects at startup which codecs are available.

## Codecs in the Flatpak

The GNOME runtime itself does not contain H.264 and HEVC decoders; they are in the
`codecs-extra` runtime extension. `flatpak install` normally pulls it in automatically,
but when developing in GNOME Builder you need to install it once yourself
(the version is listed in `flatpak info -m org.gnome.Platform//51`):

```sh
flatpak install flathub org.freedesktop.Platform.codecs-extra//26.08-extra
```

At startup Gelei prints in the console which decoders it found.

## Player keyboard shortcuts

| Key | Action |
|---|---|
| Space / K | Play/pause |
| ← / → | 10 seconds back/forward |
| ↑ / ↓ | Volume |
| M | Mute/unmute |
| I | Metadata and quality |
| F / double click | Fullscreen |
| G / H | Subtitles 0.1 s earlier / later |
| [ / ] | Audio 50 ms earlier / later (saved per device; also in the audio menu) |
| Esc | Leave fullscreen / back |

## Notes

- Requires Jellyfin 10.9 or newer.
- Without hardware-accelerated OpenGL (e.g. in a VM with llvmpipe) Gelei renders video
  without GL upload, because GStreamer can crash or hang there. Since 4K cannot be drawn
  smoothly that way, Gelei has the server transcode video above 1080p down to 1080p.
  You can force it with `GELEI_GL=1` (on) or `GELEI_GL=0` (off).

## Privacy and stored data

- Background information comes from Wikipedia and Wikidata (via the MusicBrainz, IMDb and
  TMDb IDs that Jellyfin knows). Gelei only sends names/IDs for this and keeps the results
  for 30 days in `~/.cache/gelei/webinfo`. Lyrics are stored in `~/.cache/gelei/lyrics`.
- The access token is stored in `~/.config/gelei/config.json` (readable only by you);
  your password is not stored.

## Philips Hue (lights that follow the picture)

Gelei can make Hue lights follow movies and shows live, using the Hue Entertainment API.

- **Required:** the square Hue Bridge (v2) or the Bridge Pro, and an entertainment area that you
  create in the Hue app (Settings → Entertainment areas).
- **Pairing:** *Preferences → Hue → Search for bridge* (or enter the IP address), then press the
  button on the bridge. The keys are stored in the GNOME keyring. Gelei remembers the bridge's
  certificate and from then on only talks to that bridge.
- **How it works:**
  - Alongside the video output, Gelei scales every frame down to 64×36 pixels.
  - Each light gets the color of the part of the picture that matches its position in the
    entertainment area; black bars are ignored.
  - Those colors are sent to the bridge 50 times per second over DTLS (UDP 2100). Python has no
    DTLS of its own, so `gelei/hue.py` uses OpenSSL (libssl) through ctypes.
- **Afterwards:** when playback stops, the lights return to their previous state.
- **Sound (optional):** for movies and shows Gelei can also react to the audio (brighter on loud
  sounds, flashes on the bass). The GStreamer `spectrum` element measures the audio; each
  measurement is applied at the moment you hear it.
- **Music (optional):**
  - Each light starts with the dominant color of its own part of the album cover.
  - The lights then drift slowly through the album's main colors. A new color step starts on a
    beat, with a long transition. *Intensity* sets how often: from every ~16 s to every ~3 s.
  - Brightness breathes with the volume, with a soft swell on the beat.
- **Strength of the sound effect:** movies and music each have their own slider (0–100 %).
  It applies immediately, also during playback. 0 % means brightness does not react to the
  audio. One minute after pausing, the lights return to their previous state. Only one stream
  runs at a time: if you start a movie, it takes over.
- **In the players:**
  - The video player has a Hue button in the bottom bar; for music it is in the
    *Now Playing* sidebar next to the volume.
  - Use it to turn Hue on or off and adjust the sound effect, brightness and intensity.
    This applies immediately, even in the middle of a movie or song. Turning it off returns
    the lights to their previous state.
  - The button only appears when a bridge is paired. In that case the picture analysis is
    always ready (even when Hue is off), so you can turn it on in the middle of a movie.
- **Settings:** intensity (how quickly and brightly the lights follow) and maximum brightness can
  be adjusted; *Test Lights* cycles through red, green, blue and white.
- **Note:** with a GPU, video is normally decoded without copying to system memory. When Hue is
  on, every frame is copied to system memory, which costs a bit more CPU.

## Languages

Gelei is available in Dutch and English. By default the app follows the system language;
for a language without a translation it uses English. In *Preferences → General* you can
choose a fixed language (takes effect after a restart).

- The strings in the source code are Dutch and wrapped in `_("…")` (gettext, see `gelei/i18n.py`).
- Translations are in `po/<language>.po`; `po/LINGUAS` lists the languages.
- Updating new or changed strings: `meson compile -C _build gelei-update-po`.
- Adding a language: add the code to `po/LINGUAS`, copy `po/gelei.pot` to
  `po/<language>.po`, translate it and add the language to `LANGUAGES` in `gelei/i18n.py`.
- When the app runs from the source folder (`python3 -m gelei`), it reads the `.po` files
  directly; an installed version uses the compiled `.mo` files.

## Wikipedia account (optional)

Wikimedia gives apps without an account only a few requests per minute. With your own free
Wikimedia account Gelei gets much more room. The source code contains no credentials of the
developer: every user signs in themselves.

1. Open *Preferences* (Ctrl+,) → *Wikipedia account* → *Log in with an access token*.
2. Use the button to create a personal OAuth 2.0 token on meta.wikimedia.org: enter a name,
   check *owner-only* and confirm. No extra permissions are needed.
3. Paste the *access token* into Gelei. Gelei verifies it and stores it in the GNOME keyring
   (in the Flatpak via the Secret portal).

Optionally you can also enter an email address or website. Wikimedia asks for this in the
User-Agent, so they can get in touch if something goes wrong.

Distributing Gelei yourself? Then set `PROJECT_URL` in `gelei/webinfo.py` to the project
page. It is included in the User-Agent sent to Wikimedia and LRCLIB.

## Subtitle search

Gelei searches for subtitles in the language set in *Preferences → Playback* (Dutch by default):

- **Through your Jellyfin server**, if your account may *manage subtitles* and the server has a
  subtitle plugin (e.g. OpenSubtitles). The subtitle is then stored on the server, so other
  apps see it too.
- **Directly through OpenSubtitles.org**, without an account. The subtitle is stored in
  `~/.cache/gelei/subtitles`; advertisement lines are removed.
- **Through OpenSubtitles.com**, which is larger and more up to date (for new movies often the
  only source, sometimes as an AI translation; those get the label *AI translation*). Searching
  works out of the box; downloading requires your own free API key (*Preferences → Playback*,
  created at opensubtitles.com/consumers). With a free account on top you may download more per
  day. Key and password are stored in the GNOME keyring.

Gelei draws subtitles found online over the video itself (without reloading the video).

To match the subtitle to your file, Gelei computes the *OpenSubtitles hash* of your video file
(from two small 64 kB chunks fetched from the server). A subtitle with the same hash belongs
exactly to your file; after that come the same release group and the same source
(WEB, BluRay, …). Gelei only turns a subtitle on automatically for such a match.

OpenSubtitles.org asks apps for their own registered *X-User-Agent*. For now Gelei uses their
generic test value; anyone distributing Gelei can request one and set it via
`GELEI_OPENSUBTITLES_UA` or `OS_USER_AGENT` in `gelei/subtitles.py`.

## License

Gelei is free software: you can redistribute it and/or modify it under the terms of the
GNU General Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version. See [LICENSE](LICENSE) for the full text.
