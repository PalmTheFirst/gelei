# Leest YUV420 (8 of 16 bit) van stdin, schrijft gemiddelde helderheid per frame (steekproef).
import sys, array
w, h, bps = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
ysz = w * h * bps; fsz = ysz * 3 // 2
out = []
f = sys.stdin.buffer
while True:
    buf = f.read(fsz)
    if len(buf) < fsz: break
    y = memoryview(buf)[:ysz]
    if bps == 2:
        a = array.array("H"); a.frombytes(y[: (ysz // 2) * 2]); s = a[::211]
    else:
        s = bytes(y[::211])
    out.append(sum(s) / len(s))
print("\n".join(f"{v:.3f}" for v in out))
