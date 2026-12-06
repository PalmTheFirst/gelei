# Inhoud bij de sinks vastleggen (looptijd -> helderheid / geluidsenergie) en tegen het origineel leggen.
import sys, faulthandler, json, array, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
faulthandler.dump_traceback_later(170, exit=True)
from gelei import main  # noqa: F401  (sets the gi versions)
from gi.repository import Gst, GLib, Gio
Gst.init(None)
if os.environ.get("HLS2"):
    Gst.ElementFactory.find("hlsdemux2").set_rank(Gst.Rank.PRIMARY + 100); print("hlsdemux2 geforceerd")
from gelei.application import GeleiApplication
from gelei.player import PlayerPage
OUT = sys.argv[1]; ACTIONS = sys.argv[2] if len(sys.argv) > 2 else ""
app = GeleiApplication(); app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
ITEM = os.environ["GELEI_TEST_ITEM"]  # Jellyfin item id of a movie/episode on your server
V = []; A = []; marks = []
def rt_of(pad, b):
    ev = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
    if ev is None or b.pts == Gst.CLOCK_TIME_NONE: return None
    return ev.parse_segment().to_running_time(Gst.Format.TIME, b.pts)
def vprobe(pad, info):
    b = info.get_buffer(); rt = rt_of(pad, b)
    if rt is not None:
        ok, m = b.map(Gst.MapFlags.READ)
        if ok:
            d = m.data[::997]; V.append((rt, sum(d) / len(d))); b.unmap(m)
    return Gst.PadProbeReturn.OK
afmt = {}
def aprobe(pad, info):
    b = info.get_buffer(); rt = rt_of(pad, b)
    if rt is None: return Gst.PadProbeReturn.OK
    if not afmt:
        s = pad.get_current_caps().get_structure(0)
        afmt.update(fmt=s.get_string("format"), ch=s.get_int("channels")[1], rate=s.get_int("rate")[1])
    ok, m = b.map(Gst.MapFlags.READ)
    if ok:
        a = array.array("f" if afmt["fmt"] == "F32LE" else "h"); a.frombytes(bytes(m.data)); b.unmap(m)
        ch, rate = afmt["ch"], afmt["rate"]; step = rate // 200  # 5 ms
        nfr = len(a) // ch
        for i in range(0, nfr - step + 1, step):
            seg = a[i * ch:(i + step) * ch]
            mono = [sum(seg[j:j + ch]) for j in range(0, len(seg), ch * 2)]
            e = sum(x * x for x in mono) / (len(mono) or 1)
            A.append((rt + int(i * 1e9 / rate), e))
    return Gst.PadProbeReturn.OK
def setup():
    win = app.props.active_window
    page = PlayerPage(win, win.client.get_item(ITEM), int(float(os.environ.get("START", "3075")) * 1e7)); win.nav.push(page)
    pb = page.engine.playbin
    def added(_b, _bin, el):
        f = el.get_factory().get_name() if el.get_factory() else ""
        if f in ("pulsesink", "pipewiresink", "alsasink"):
            el.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, aprobe); print("audio sink", f)
    pb.connect("deep-element-added", added)
    vs = pb.get_property("video-sink"); it = vs.iterate_recurse()
    while True:
        r, e = it.next()
        if r != Gst.IteratorResult.OK: break
        if e.get_factory().get_name() == "gtk4paintablesink": e.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, vprobe)
    t = 15
    for act in [x for x in ACTIONS.split(",") if x]:
        def do(act=act):
            clk = pb.get_clock(); now = clk.get_time() - pb.get_base_time() if clk else 0
            marks.append((now, act)); print("actie", act, "op rt", now / 1e9, "pos", page.engine.position() / 1e9)
            if act.startswith("seek"): page._seek_relative(int(act[4:]))
            elif act == "pause": page.engine.pause()
            elif act == "play": page.engine.play()
            return False
        GLib.timeout_add_seconds(t, do); t += 12
    def done():
        json.dump({"V": V, "A": A, "marks": marks}, open(OUT, "w")); page.teardown()
        GLib.timeout_add_seconds(2, app.quit); return False
    GLib.timeout_add_seconds(t + 12, done)
    return False
app.connect_after("activate", lambda *_: GLib.timeout_add_seconds(3, setup))
app.run([])
