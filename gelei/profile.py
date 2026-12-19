"""Bouwt een Jellyfin DeviceProfile op basis van de geïnstalleerde GStreamer-decoders.

Zo speelt de server alles direct af wat dit systeem zelf kan decoderen, en
transcodeert hij alleen wat niet lukt (bijv. HEVC zonder libav/VA-API).
"""

import sys

from gi.repository import Gst

_VIDEO = {
    "h264": ("avdec_h264", "vah264dec", "nvh264dec", "v4l2slh264dec", "openh264dec"),
    "hevc": ("avdec_h265", "vah265dec", "nvh265dec", "v4l2slh265dec"),
    "av1": ("dav1ddec", "vaav1dec", "nvav1dec", "av1dec", "avdec_av1"),
    "vp9": ("vavp9dec", "vp9dec", "avdec_vp9", "nvvp9dec"),
    "vp8": ("vavp8dec", "vp8dec", "avdec_vp8"),
    "mpeg2video": ("vampeg2dec", "mpeg2dec", "avdec_mpeg2video"),
    "mpeg4": ("avdec_mpeg4",),
}

_AUDIO = {
    "aac": ("fdkaacdec", "avdec_aac", "faad"),
    "mp3": ("mpg123audiodec", "avdec_mp3"),
    "opus": ("opusdec", "avdec_opus"),
    "flac": ("flacdec", "avdec_flac"),
    "vorbis": ("vorbisdec", "avdec_vorbis"),
    "ac3": ("a52dec", "avdec_ac3"),
    "eac3": ("avdec_eac3",),
    "dts": ("avdec_dca",),
    "truehd": ("avdec_truehd",),
    "alac": ("avdec_alac",),
}

_profiles = {}
_logged = False


def _has(names):
    return any(Gst.ElementFactory.find(n) for n in names)


def supported_codecs():
    video = [c for c, els in _VIDEO.items() if _has(els)]
    audio = [c for c, els in _AUDIO.items() if _has(els)] + ["pcm_s16le", "pcm_s24le"]
    return video, audio


def can_decode_h264():
    return _has(_VIDEO["h264"])


def device_profile(max_1080p=False):
    """max_1080p: alles boven 1080p laat de server naar 1080p transcoderen (voor systemen
    zonder GPU-versnelde weergave, waar 4K niet vloeiend te tekenen is)."""
    global _logged
    if max_1080p in _profiles:
        return _profiles[max_1080p]

    video, audio = supported_codecs()
    if not _logged:
        _logged = True
        print("Gelei: decoders gevonden voor video:", ", ".join(video) or "geen",
              "| audio:", ", ".join(audio), file=sys.stderr)
        if "h264" not in video:
            print("Gelei: geen H.264-decoder gevonden; getranscodeerde video kan niet afspelen",
                  file=sys.stderr)
        if max_1080p:
            print("Gelei: geen GPU-versnelde weergave; video boven 1080p wordt getranscodeerd",
                  file=sys.stderr)
    # Altijd naar H.264 transcoderen: dat is de enige codec die elke Jellyfin-server mag
    # encoderen (HEVC- en AV1-encoding staan standaard uit en geven dan een 500-fout).
    transcode_video = "h264"
    transcode_audio = ",".join(c for c in ("aac", "mp3") if c in audio) or "aac"

    size_limit = []
    if max_1080p:
        # Geldt voor direct afspelen én (via de H.264-regel) voor de transcode-uitvoer.
        size_limit = [
            {"Condition": "LessThanEqual", "Property": "Width", "Value": "1920", "IsRequired": False},
            {"Condition": "LessThanEqual", "Property": "Height", "Value": "1080", "IsRequired": False},
        ]
    codec_profiles = []
    for codec in set(video) | {transcode_video}:
        conditions = list(size_limit)
        if codec == "h264":
            conditions.append({"Condition": "LessThanEqual", "Property": "VideoBitDepth",
                               "Value": "8", "IsRequired": False})
        if conditions:
            codec_profiles.append({"Type": "Video", "Codec": codec, "Conditions": conditions})

    text_formats = ["srt", "subrip", "ass", "ssa", "vtt", "webvtt"]
    subtitle_profiles = [{"Format": f, "Method": "Embed"} for f in text_formats]
    # ASS/SSA ook als los bestand: de server kan die niet naar SRT omzetten en zou ze anders bij
    # transcoderen in het beeld branden (opnieuw coderen en eerst het hele bestand lezen).
    subtitle_profiles += [{"Format": f, "Method": "External"}
                          for f in ("srt", "subrip", "vtt", "webvtt", "ass", "ssa")]

    profile = {
        "Name": "Gelei (GStreamer)",
        "MaxStreamingBitrate": 120_000_000,
        "MaxStaticBitrate": 120_000_000,
        "MusicStreamingTranscodingBitrate": 384_000,
        "DirectPlayProfiles": [{
            "Type": "Video",
            "Container": "mkv,webm,mp4,m4v,mov",
            "VideoCodec": ",".join(video),
            "AudioCodec": ",".join(audio),
        }, {
            "Type": "Audio",
            "Container": "flac,mp3,ogg,oga,opus,webm,m4a,m4b,mp4,mov,aac,wav,wv,ape,mka",
            "AudioCodec": ",".join(audio),
        }],
        "TranscodingProfiles": [{
            "Type": "Video",
            "Container": "ts",
            "Protocol": "hls",
            "VideoCodec": transcode_video,
            "AudioCodec": transcode_audio,
            "Context": "Streaming",
            "MaxAudioChannels": "6",
            "MinSegments": 1,
            "BreakOnNonKeyFrames": True,
        }, {
            "Type": "Audio",
            "Container": "mp3" if "mp3" in audio else "aac",
            "Protocol": "http",
            "AudioCodec": "mp3" if "mp3" in audio else "aac",
            "Context": "Streaming",
            "MaxAudioChannels": "2",
        }],
        "ContainerProfiles": [],
        "CodecProfiles": codec_profiles,
        "SubtitleProfiles": subtitle_profiles,
    }
    _profiles[max_1080p] = profile
    return profile
