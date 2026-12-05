import urllib.request
from collections import OrderedDict

import sys

from gi.repository import Gdk, GLib

from .utils import image_pool, run_async

_MAX_CACHE = 300
_cache = OrderedDict()
_pending = {}


def _download(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return response.read()


def _fetch(url):
    return Gdk.Texture.new_from_bytes(GLib.Bytes.new(_download(url)))


def _smooth_resize_row(values, n_out):
    """Eén rij/kolom (lijst van (r, g, b)) vloeiend vergroten met smoothstep-interpolatie."""
    n_in = len(values)
    out = []
    for i in range(n_out):
        pos = (i + 0.5) * n_in / n_out - 0.5
        left = min(max(int(pos // 1), 0), n_in - 1)
        right = min(left + 1, n_in - 1)
        t = min(max(pos - left, 0.0), 1.0)
        t = t * t * (3 - 2 * t)
        a, b = values[left], values[right]
        out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t))
    return out


def _fetch_blurred(url):
    """Wazige versie van een afbeelding, één keer vooraf berekend.

    GSK-blur bij elke frame is duur zonder GPU; een sterk verkleinde afbeelding die vloeiend
    wordt vergroot, ziet er net zo uit en kost bij het tekenen niets. Dit gebruikt bewust
    alleen GTK zelf (geen GdkPixbuf/glycin), omdat glycin binnen een Flatpak kan falen.
    Geeft (texture, (r, g, b)) met de gemiddelde kleur (0..1).
    """
    texture = _fetch(url)
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = downloader.download_bytes()
    buf = data.get_data()
    w, h = texture.get_width(), texture.get_height()

    # 1. Verkleinen naar ~14 px breed door per cel een raster van punten te middelen.
    small_w = 14
    small_h = max(4, round(small_w * h / w))
    samples = 6
    xs = [[min(w - 1, int((i + (k + 0.5) / samples) * w / small_w)) * 4 for k in range(samples)]
          for i in range(small_w)]
    rows = []
    total = [0.0, 0.0, 0.0]
    for j in range(small_h):
        ys = [min(h - 1, int((j + (k + 0.5) / samples) * h / small_h)) * stride for k in range(samples)]
        row = []
        for i in range(small_w):
            r = g = b = 0
            for y in ys:
                for x in xs[i]:
                    o = y + x
                    r += buf[o]
                    g += buf[o + 1]
                    b += buf[o + 2]
            n = samples * samples
            row.append((r / n, g / n, b / n))
            total[0] += r / n
            total[1] += g / n
            total[2] += b / n
        rows.append(row)
    cells = small_w * small_h
    color = (total[0] / cells / 255, total[1] / cells / 255, total[2] / cells / 255)

    # 2. Het kleine raster nog wat verzachten (1-2-1-filter), tegen blokjes na het vergroten.
    def soften(grid):
        hgt, wid = len(grid), len(grid[0])
        result = []
        for j in range(hgt):
            row = []
            for i in range(wid):
                acc = [0.0, 0.0, 0.0]
                weight = 0
                for dj, wj in ((-1, 1), (0, 2), (1, 1)):
                    for di, wi in ((-1, 1), (0, 2), (1, 1)):
                        px = grid[min(max(j + dj, 0), hgt - 1)][min(max(i + di, 0), wid - 1)]
                        f = wj * wi
                        acc[0] += px[0] * f
                        acc[1] += px[1] * f
                        acc[2] += px[2] * f
                        weight += f
                row.append((acc[0] / weight, acc[1] / weight, acc[2] / weight))
            result.append(row)
        return result

    rows = soften(rows)

    # 3. Vloeiend vergroten (eerst horizontaal, dan verticaal).
    big_w, big_h = small_w * 16, small_h * 16
    wide = [_smooth_resize_row(row, big_w) for row in rows]
    out = bytearray(big_w * big_h * 3)
    for x in range(big_w):
        column = _smooth_resize_row([wide[j][x] for j in range(small_h)], big_h)
        o = x * 3
        for r, g, b in column:
            out[o] = int(r)
            out[o + 1] = int(g)
            out[o + 2] = int(b)
            o += big_w * 3
    blurred = Gdk.MemoryTexture.new(big_w, big_h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(bytes(out)), big_w * 3)
    return blurred, color


def _load(key, func, url, callback):
    if key in _cache:
        _cache.move_to_end(key)
        callback(_cache[key])
        return
    if key in _pending:
        _pending[key].append(callback)
        return
    _pending[key] = [callback]

    def done(result):
        _cache[key] = result
        while len(_cache) > _MAX_CACHE:
            _cache.popitem(last=False)
        for cb in _pending.pop(key, []):
            cb(result)

    def failed(e):
        _pending.pop(key, None)
        if key.startswith("blur:"):
            print(f"Gelei: wazige achtergrond mislukt: {e!r}", file=sys.stderr)

    run_async(func, url, on_done=done, on_error=failed, pool=image_pool)


def load_texture(url, callback):
    """Laad een afbeelding (met cache). Callback krijgt een Gdk.Texture, op de GTK-thread."""
    _load(url, _fetch, url, callback)


def load_blurred(url, callback):
    """Laad een wazige versie. Callback krijgt (Gdk.Texture, (r, g, b)), op de GTK-thread."""
    _load("blur:" + url, _fetch_blurred, url, callback)
