"""Metadata en kwaliteit van media leesbaar maken (voor de info-panelen)."""

from urllib.parse import parse_qs, urlparse

from gi.repository import Gtk, Pango

from .i18n import _, decimal_sep, pgettext
from .utils import episode_code, format_runtime, format_time, ticks_to_seconds

LOSSLESS = {"flac", "alac", "ape", "wavpack", "wv", "truehd", "mlp", "tta"}

CODEC_NAMES = {
    "flac": "FLAC", "alac": "ALAC", "mp3": "MP3", "aac": "AAC", "opus": "Opus", "vorbis": "Vorbis",
    "ac3": "Dolby Digital", "eac3": "Dolby Digital Plus", "truehd": "Dolby TrueHD", "dts": "DTS",
    "ape": "Monkey's Audio", "wavpack": "WavPack", "h264": "H.264", "hevc": "HEVC (H.265)",
    "av1": "AV1", "vp9": "VP9", "vp8": "VP8", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4",
}

PLAY_METHODS = {
    "DirectPlay": _("Direct afspelen (origineel bestand)"),
    "DirectStream": _("Direct streamen (alleen omverpakt)"),
    "Transcode": _("Transcoderen door de server"),
}

REASONS = {
    "ContainerNotSupported": _("container niet ondersteund"),
    "VideoCodecNotSupported": _("videocodec niet ondersteund"),
    "AudioCodecNotSupported": _("audiocodec niet ondersteund"),
    "SubtitleCodecNotSupported": _("ondertitels moeten in beeld gebrand worden"),
    "VideoBitDepthNotSupported": _("bitdiepte video niet ondersteund"),
    "VideoProfileNotSupported": _("videoprofiel niet ondersteund"),
    "VideoLevelNotSupported": _("videoniveau niet ondersteund"),
    "VideoRangeTypeNotSupported": _("HDR-type niet ondersteund"),
    "AudioChannelsNotSupported": _("aantal audiokanalen niet ondersteund"),
    "AudioSampleRateNotSupported": _("samplefrequentie niet ondersteund"),
    "AudioBitDepthNotSupported": _("bitdiepte audio niet ondersteund"),
    "ContainerBitrateExceedsLimit": _("bitrate te hoog"),
    "VideoBitrateNotSupported": _("videobitrate te hoog"),
    "AudioBitrateNotSupported": _("audiobitrate te hoog"),
    "DirectPlayError": _("direct afspelen mislukte"),
}


def codec_name(codec):
    if not codec:
        return None
    if codec.startswith("pcm"):
        return "PCM (WAV)"
    return CODEC_NAMES.get(codec.lower(), codec.upper())


def is_lossless(codec):
    return bool(codec) and (codec.lower() in LOSSLESS or codec.lower().startswith("pcm"))


def fmt_bitrate(bps):
    if not bps:
        return None
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.1f} Mbps".replace(".", decimal_sep())
    return f"{round(bps / 1000)} kbps"


def fmt_samplerate(hz):
    if not hz:
        return None
    khz = hz / 1000
    return (f"{khz:g} kHz").replace(".", decimal_sep())


def fmt_size(size):
    if not size:
        return None
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return (f"{size:.1f} {unit}" if unit != "B" else f"{size} B").replace(".", decimal_sep())
        size /= 1000
    return None


def fmt_channels(stream):
    layout = (stream.get("ChannelLayout") or "").lower()
    names = {"mono": "Mono", "stereo": "Stereo", "5.1": "5.1 surround", "5.1(side)": "5.1 surround",
             "7.1": "7.1 surround"}
    if layout in names:
        return names[layout]
    ch = stream.get("Channels")
    if ch == 1:
        return "Mono"
    if ch == 2:
        return "Stereo"
    if ch:
        return _("{ch} kanalen").format(ch=ch)
    return None


def audio_quality_short(stream):
    """Bijv. 'FLAC · 24-bit · 96 kHz' of 'MP3 · 320 kbps'."""
    if not stream:
        return ""
    codec = stream.get("Codec") or ""
    parts = [codec_name(codec)]
    if is_lossless(codec):
        if stream.get("BitDepth"):
            parts.append(f"{stream['BitDepth']}-bit")
        parts.append(fmt_samplerate(stream.get("SampleRate")))
    else:
        parts.append(fmt_bitrate(stream.get("BitRate")))
    return " · ".join(p for p in parts if p)


def audio_quality_tag(stream):
    """'Hi-Res', 'Lossless' of None."""
    if not stream or not is_lossless(stream.get("Codec")):
        return None
    if (stream.get("BitDepth") or 0) > 16 or (stream.get("SampleRate") or 0) > 48000:
        return _("Hi-Res")
    return _("Lossless")


def transcode_info(source):
    """Doelformaat en redenen uit de TranscodingUrl van een mediabron."""
    url = (source or {}).get("TranscodingUrl")
    if not url:
        return None, None
    query = {k.lower(): v[0] for k, v in parse_qs(urlparse(url).query).items()}
    target = []
    if query.get("videocodec"):
        target.append(codec_name(query["videocodec"].split(",")[0]))
        if query.get("maxheight"):
            target.append(_("max. {maxheight}p").format(maxheight=query['maxheight']))
        if query.get("videobitrate"):
            target.append(fmt_bitrate(int(query["videobitrate"])))
    if query.get("audiocodec"):
        target.append(codec_name(query["audiocodec"].split(",")[0]))
        if query.get("audiobitrate"):
            target.append(fmt_bitrate(int(query["audiobitrate"])))
    reasons = [REASONS.get(r, r) for r in (query.get("transcodereasons") or "").split(",") if r]
    return " · ".join(t for t in target if t) or None, ", ".join(reasons) or None


def streams_of(source, stream_type):
    return [s for s in (source or {}).get("MediaStreams") or [] if s.get("Type") == stream_type]


def find_stream(source, index):
    for s in (source or {}).get("MediaStreams") or []:
        if s.get("Index") == index:
            return s
    return None


# ----------------------------------------------------------------- secties


def playback_rows(source, method):
    rows = [(_("Methode"), PLAY_METHODS.get(method, method))]
    if method != "DirectPlay":
        target, reasons = transcode_info(source)
        rows += [(_("Naar"), target), (_("Reden"), reasons)]
    return rows


def music_sections(track, source, method):
    track = track or {}
    artists = ", ".join(track.get("Artists") or [])
    number = track.get("IndexNumber")
    if number is not None and (track.get("ParentIndexNumber") or 1) > 1:
        number = _("{number} (schijf {disc})").format(number=number, disc=track['ParentIndexNumber'])
    metadata = [
        (_("Titel"), track.get("Name")),
        (_("Artiest"), artists or None),
        (_("Albumartiest"), track.get("AlbumArtist") if track.get("AlbumArtist") != artists else None),
        ("Album", track.get("Album")),
        (_("Nummer"), str(number) if number is not None else None),
        (_("Jaar"), str(track.get("ProductionYear") or "") or None),
        ("Genre", ", ".join(track.get("Genres") or []) or None),
        (_("Duur"), format_time(ticks_to_seconds(track.get("RunTimeTicks"))) if track.get("RunTimeTicks") else None),
    ]
    stream = (streams_of(source, "Audio") or [None])[0] or {}
    tag = audio_quality_tag(stream)
    quality = [
        (_("Formaat"), (codec_name(stream.get("Codec")) or "") + (f" ({tag})" if tag else "") if stream.get("Codec") else None),
        (_("Bitdiepte"), f"{stream['BitDepth']}-bit" if stream.get("BitDepth") and is_lossless(stream.get("Codec")) else None),
        (_("Samplefrequentie"), fmt_samplerate(stream.get("SampleRate"))),
        (_("Kanalen"), fmt_channels(stream)),
        ("Bitrate", fmt_bitrate(stream.get("BitRate") or (source or {}).get("Bitrate"))),
        ("Container", ((source or {}).get("Container") or "").upper() or None),
        (_("Bestandsgrootte"), fmt_size((source or {}).get("Size"))),
    ]
    return [(_("Nummer"), metadata), (_("Kwaliteit"), quality),
            (pgettext("kop", "Afspelen"), playback_rows(source, method))]


def video_sections(item, source, method, audio_index, subtitle_index):
    item = item or {}
    rating = " · ".join(x for x in (item.get("OfficialRating"),
                                    f"★ {item['CommunityRating']:.1f}".replace(".", decimal_sep()) if item.get("CommunityRating") else None) if x)
    metadata = [
        (_("Titel"), item.get("Name")),
        (_("Serie"), item.get("SeriesName")),
        (_("Aflevering"), episode_code(item) or None) if item.get("Type") == "Episode" else ("", None),
        (_("Jaar"), str(item.get("ProductionYear") or "") or None),
        (_("Duur"), format_runtime(item.get("RunTimeTicks"))),
        ("Genres", ", ".join(item.get("Genres") or []) or None),
        (_("Beoordeling"), rating or None),
    ]
    video = (streams_of(source, "Video") or [None])[0] or {}
    resolution = None
    if video.get("Width") and video.get("Height"):
        resolution = f"{video['Width']} × {video['Height']}"
        if video.get("DisplayTitle"):
            resolution += f" ({video['DisplayTitle'].split(' ')[0]})"
    codec = codec_name(video.get("Codec"))
    if codec and video.get("Profile"):
        codec += f" {video['Profile']}"
    fps = video.get("RealFrameRate") or video.get("AverageFrameRate")
    video_rows = [
        (_("Resolutie"), resolution),
        ("Codec", codec),
        (_("Bitdiepte"), f"{video['BitDepth']}-bit" if video.get("BitDepth") else None),
        (_("Dynamisch bereik"), video.get("VideoRangeType") or video.get("VideoRange")),
        (_("Framerate"), f"{fps:.3f}".rstrip("0").rstrip(".").replace(".", decimal_sep()) + " fps" if fps else None),
        ("Bitrate", fmt_bitrate(video.get("BitRate"))),
    ]
    audio = find_stream(source, audio_index) or (streams_of(source, "Audio") or [None])[0] or {}
    audio_rows = [
        (_("Spoor"), audio.get("DisplayTitle")),
        ("Codec", codec_name(audio.get("Codec"))),
        (_("Kanalen"), fmt_channels(audio)),
        (_("Samplefrequentie"), fmt_samplerate(audio.get("SampleRate"))),
        ("Bitrate", fmt_bitrate(audio.get("BitRate"))),
    ]
    sub = find_stream(source, subtitle_index) if subtitle_index not in (None, -1) else None
    file_rows = [
        ("Container", ((source or {}).get("Container") or "").upper() or None),
        (_("Totale bitrate"), fmt_bitrate((source or {}).get("Bitrate"))),
        (_("Bestandsgrootte"), fmt_size((source or {}).get("Size"))),
        (_("Ondertitels"), (sub or {}).get("DisplayTitle") if sub else _("Uit")),
    ]
    return [("Metadata", metadata), ("Video", video_rows), ("Audio", audio_rows), (_("Bestand"), file_rows),
            (pgettext("kop", "Afspelen"), playback_rows(source, method))]


def info_view(sections):
    """Bouw één raster met kopjes en sleutel/waarde-rijen (kolommen lijnen over alle secties uit)."""
    grid = Gtk.Grid(column_spacing=16, row_spacing=4, margin_top=12, margin_bottom=12,
                    margin_start=12, margin_end=12)
    row = 0
    for title, rows in sections:
        rows = [(k, v) for k, v in rows if v]
        if not rows:
            continue
        heading = Gtk.Label(label=title, xalign=0, margin_top=12 if row else 0, margin_bottom=2)
        heading.add_css_class("heading")
        grid.attach(heading, 0, row, 2, 1)
        row += 1
        for key, value in rows:
            k = Gtk.Label(label=key, xalign=0, yalign=0)
            k.add_css_class("dim-label")
            grid.attach(k, 0, row, 1, 1)
            v = Gtk.Label(label=value, xalign=0, wrap=True, selectable=True, max_width_chars=38,
                          wrap_mode=Pango.WrapMode.WORD_CHAR)
            grid.attach(v, 1, row, 1, 1)
            row += 1
    return grid
