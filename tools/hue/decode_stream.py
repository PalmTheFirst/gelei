# Leest de uitvoer van openssl s_server en haalt de HueStream-berichten eruit.
import sys, struct
data = open(sys.argv[1], "rb").read()
msgs = data.split(b"HueStream")[1:]
print("berichten:", len(msgs))
def show(m):
    area = m[7:43].decode(errors="replace"); ch = m[43:]
    out = []
    for i in range(0, len(ch) - 6, 7):
        cid, r, g, b = struct.unpack(">BHHH", ch[i:i + 7]); out.append(f"k{cid}=({r>>8},{g>>8},{b>>8})")
    return f"seq {m[2]:3d} kleurruimte {m[5]} ruimte {area[:8]}… " + " ".join(out)
for idx in sorted(set([0, 1, len(msgs) // 4, len(msgs) // 2, 3 * len(msgs) // 4, len(msgs) - 1])):
    if 0 <= idx < len(msgs): print(show(msgs[idx]))
