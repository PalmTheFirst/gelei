import sys, json, os, urllib.request, zlib, struct
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from gelei import main  # noqa: F401  (sets the gi versions)
from gi.repository import Gdk, GLib
from gelei import hue
c = json.load(open(os.path.expanduser("~/.config/gelei/config.json")))
def get(path):
    return json.load(urllib.request.urlopen(urllib.request.Request(c["server"] + path, headers={"X-Emby-Token": c["token"]})))
albums = get(f"/Users/{c['user_id']}/Items?Recursive=true&IncludeItemTypes=MusicAlbum&SortBy=SortName&Limit=200")["Items"]
want = sys.argv[2:] or [""]  # parts of album names to compare; default: the first albums
picked = [a for a in albums if any(w in a["Name"] for w in want) and a.get("ImageTags", {}).get("Primary")][:6]
S = 120; rows = []
chans = [(0, -1.0, 0.8, 0.0), (1, 0.0, 1.0, 0.6), (2, 1.0, 0.8, 0.0)]
srgb = lambda col: tuple(int(hue._to_srgb(v) * 255) for v in col)
for a in picked:
    url = f"{c['server']}/Items/{a['Id']}/Images/Primary?tag={a['ImageTags']['Primary']}&fillWidth={S}&fillHeight={S}&ApiKey={c['token']}"
    tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(urllib.request.urlopen(url).read()))
    d = Gdk.TextureDownloader.new(tex); d.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = d.download_bytes(); raw = data.get_data(); w, h = tex.get_width(), tex.get_height()
    pal = hue.palette_from_rgba(raw, w, h, stride)
    dom = hue.ColorMapper(chans).dominant_colors(hue.cover_to_rgb(raw, w, h, stride))
    lamps = [srgb(dom.get(cid, (1, 1, 1))) for cid, *_ in chans]
    rows.append((raw, w, h, stride, [srgb(p) for p in pal], lamps))
W = S + 20 + 3 * 50 + 20 + 5 * 50; H = len(rows) * (S + 10)
img = bytearray(b"\x20" * (W * H * 3))
def put(x, y, col):
    i = (y * W + x) * 3; img[i:i + 3] = bytes(col)
for ri, (raw, w, h, stride, pal, lampcols) in enumerate(rows):
    y0 = ri * (S + 10)
    for y in range(min(S, h)):
        for x in range(min(S, w)):
            o = y * stride + x * 4; put(x, y0 + y, raw[o:o + 3])
    for i, col in enumerate(lampcols):
        for y in range(30, 90):
            for x in range(S + 20 + i * 50, S + 20 + i * 50 + 44): put(x, y0 + y, col)
    for i, col in enumerate(pal):
        for y in range(30, 90):
            for x in range(S + 190 + i * 50, S + 190 + i * 50 + 44): put(x, y0 + y, col)
def png(path, w, h, rgb):
    raw = b"".join(b"\0" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    open(path, "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
png(sys.argv[1], W, H, bytes(img)); print("ok")
