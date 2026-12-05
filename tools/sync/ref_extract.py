# Origineel: HEVC-bytestream + AC-3-kern (zonder afhankelijke E-AC3-frames) rond START, LEN seconden.
import sys, json, os, array
import gi; gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib
Gst.init(None)
START, LEN = float(sys.argv[1]), float(sys.argv[2])
ITEM = os.environ["GELEI_TEST_ITEM"]  # Jellyfin item id of a movie/episode on your server
c = json.load(open(os.path.expanduser("~/.config/gelei/config.json")))
url = f"{c['server']}/Videos/{ITEM}/stream?static=true&mediaSourceId={ITEM}&ApiKey={c['token']}"
p = Gst.parse_launch(
    f'souphttpsrc location="{url}" ! matroskademux name=d '
    'd.video_0 ! queue max-size-time=0 max-size-bytes=0 max-size-buffers=0 ! h265parse ! video/x-h265,stream-format=byte-stream,alignment=au ! appsink name=v sync=false '
    'd.audio_0 ! queue max-size-time=0 max-size-bytes=0 max-size-buffers=0 ! ac3parse name=ap ! appsink name=a sync=false')
vf = open("ref.h265", "wb"); vpts = []
afile = open("ref_core.ac3", "wb"); ainfo = []
last = [None]
def drop_dup(pad, info):
    b = info.get_buffer()
    head = b.extract_dup(0, 6)
    if (head[5] >> 3) > 10:
        return Gst.PadProbeReturn.DROP   # E-AC3-uitbreiding (afhankelijke substream)
    return Gst.PadProbeReturn.OK
p.get_by_name("a").get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, drop_dup)
def on_v(sink):
    s = sink.emit("pull-sample"); b = s.get_buffer()
    vpts.append(b.pts); vf.write(b.extract_dup(0, b.get_size())); return Gst.FlowReturn.OK
def on_a(sink):
    s = sink.emit("pull-sample"); b = s.get_buffer()
    if not ainfo: ainfo.append(b.pts)
    afile.write(b.extract_dup(0, b.get_size())); return Gst.FlowReturn.OK
for n, f in (("v", on_v), ("a", on_a)):
    e = p.get_by_name(n); e.set_property("emit-signals", True); e.connect("new-sample", f)
loop = GLib.MainLoop()
def msg(_b, m):
    if m.type == Gst.MessageType.ERROR: print(m.parse_error()); loop.quit()
    elif m.type == Gst.MessageType.EOS: loop.quit()
bus = p.get_bus(); bus.add_signal_watch(); bus.connect("message", msg)
print("preroll", p.set_state(Gst.State.PAUSED), p.get_state(30 * Gst.SECOND)[0], flush=True)
print("seek", p.seek(1.0, Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, Gst.SeekType.SET, int(START * 1e9), Gst.SeekType.SET, int((START + LEN) * 1e9)), flush=True)
GLib.timeout_add_seconds(5, lambda: print("v", len(vpts), vpts[-1]/1e9 if vpts else None, "a", os.path.getsize("ref_core.ac3"), flush=True) or True)
p.set_state(Gst.State.PLAYING); loop.run(); p.set_state(Gst.State.NULL)
vf.close(); afile.close()
json.dump({"vpts": vpts, "a_start": ainfo[0]}, open("ref_meta.json", "w"))
print("video frames", len(vpts), "pts", min(vpts)/1e9, max(vpts)/1e9, "audio start", ainfo[0]/1e9, "audio bytes", os.path.getsize("ref_core.ac3"))
