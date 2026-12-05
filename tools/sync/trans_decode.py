import sys, json, array
import gi; gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib
Gst.init(None)
src = sys.argv[1]
p = Gst.parse_launch(f"filesrc location={src} ! tsdemux name=d "
    "d. ! queue ! h264parse ! decodebin ! videoconvert ! videoscale ! video/x-raw,format=GRAY8,width=480,height=200 ! appsink name=v sync=false "
    "d. ! queue ! aacparse ! decodebin ! audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=1,rate=8000 ! appsink name=a sync=false")
luma = []; aud = bytearray(); a0 = []
def on_v(s):
    b = s.emit("pull-sample").get_buffer(); d = b.extract_dup(0, b.get_size()); smp = d[::7]
    luma.append((b.pts, sum(smp) / len(smp))); return Gst.FlowReturn.OK
def on_a(s):
    b = s.emit("pull-sample").get_buffer()
    if not a0: a0.append(b.pts)
    aud.extend(b.extract_dup(0, b.get_size())); return Gst.FlowReturn.OK
for n, f in (("v", on_v), ("a", on_a)):
    e = p.get_by_name(n); e.set_property("emit-signals", True); e.connect("new-sample", f)
loop = GLib.MainLoop()
def msg(_b, m):
    if m.type == Gst.MessageType.ERROR: print(m.parse_error()); loop.quit()
    elif m.type == Gst.MessageType.EOS: loop.quit()
bus = p.get_bus(); bus.add_signal_watch(); bus.connect("message", msg)
p.set_state(Gst.State.PLAYING); loop.run(); p.set_state(Gst.State.NULL)
open(src + ".s16", "wb").write(aud)
json.dump({"luma": luma, "a_start": a0[0]}, open(src + ".json", "w"))
print("frames", len(luma), "v pts", luma[0][0] / 1e9, "a start", a0[0] / 1e9, "audio s", len(aud) / 16000)
