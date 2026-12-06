import sys, json, os, re, urllib.request
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from gelei import main  # noqa: F401  (sets the gi versions)
from gi.repository import Gst
Gst.init(None)
from gelei import api, profile
START, NSEG, OUT = float(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
extra = sys.argv[4] if len(sys.argv) > 4 else ""
# Decoders zoals de Flatpak ze heeft: uit zijn GStreamer-register (strings), anders die van de host.
import re as _re
_registry = os.path.expanduser("~/.var/app/nl.gelei.Gelei/cache/gstreamer-1.0/registry.x86_64.bin")
names = None
if os.path.exists(_registry):
    names = {n.decode() for n in _re.findall(rb"[a-z0-9_]{3,}", open(_registry, "rb").read())}
if names:
    profile._has = lambda els: any(e in names for e in els)
c = json.load(open(os.path.expanduser("~/.config/gelei/config.json")))
cl = api.JellyfinClient(c["server"], c["device_id"], c["token"], c["user_id"])
info = cl.playback_info(os.environ["GELEI_TEST_ITEM"], profile.device_profile(max_1080p=True))
url = cl.absolute(info["MediaSources"][0]["TranscodingUrl"])
for kv in extra.split("&"):
    if kv:
        k, v = kv.split("=")
        url = re.sub(rf"([?&]){k}=[^&]*", rf"\g<1>{k}={v}", url) if re.search(rf"[?&]{k}=", url) else url + f"&{k}={v}"
def get(u): return urllib.request.urlopen(urllib.request.Request(u, headers={"Authorization": cl._auth_header()}), timeout=180).read()
master = get(url).decode()
sub = next(l for l in master.splitlines() if l and not l.startswith("#"))
base = url.split("master.m3u8")[0]
pl = get(base + sub).decode()
segs = [l for l in pl.splitlines() if l and not l.startswith("#")]
durs = [float(x) for x in re.findall(r"#EXTINF:([\d.]+)", pl)]
n0 = 0; t = 0
while t + durs[n0] <= START: t += durs[n0]; n0 += 1
with open(OUT, "wb") as f:
    f.writelines(get(base + segs[n]) for n in range(n0, n0 + NSEG))
print("segment", n0, "playlist start", round(t, 3))
urllib.request.urlopen(urllib.request.Request(f"{c['server']}/Videos/ActiveEncodings?deviceId={c['device_id']}&playSessionId={info['PlaySessionId']}", method="DELETE", headers={"Authorization": cl._auth_header()}))
