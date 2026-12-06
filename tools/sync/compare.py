import sys, json, array, math
import itertools
ref = json.load(open("ref_meta.json")); tr = json.load(open(sys.argv[1] + ".json"))
rl = [float(x) for x in open("ref_luma.txt")]
rp = sorted(ref["vpts"])
tp = [p for p, _ in tr["luma"]]; tl = [l for _, l in tr["luma"]]
def z(xs):
    d = [b - a for a, b in itertools.pairwise(xs)]
    m = sum(d) / len(d); s = math.sqrt(sum((x - m) ** 2 for x in d) / len(d)) or 1
    return [(x - m) / s for x in d]
def best(a, b, lags):
    res = []
    for lag in lags:
        pairs = [(a[i], b[i + lag]) for i in range(len(a)) if 0 <= i + lag < len(b)]
        if len(pairs) < len(a) // 3: continue
        res.append((sum(x * y for x, y in pairs) / len(pairs), lag))
    res.sort(reverse=True); return res[0], res[1]
zr, zt = z(rl), z(tl)
(cv, lag), second = best(zr, zt, range(-400, 400))
# offset: trans_pts - ref_pts voor overeenkomende frames
offs = [tp[i + lag + 1] - rp[i + 1] for i in range(len(zr)) if 0 <= i + lag + 1 < len(tp)]
off_v = sorted(offs)[len(offs) // 2] / 1e9
print(f"video: corr {cv:.2f} (2e {second[0]:.2f}), offset trans-ref {off_v:.3f} s")
def env(path, start):
    a = array.array("h"); a.frombytes(open(path, "rb").read())
    n = 40  # 5 ms bij 8 kHz
    e = [math.log(1e-3 + sum(x * x for x in a[i:i + n]) / n) for i in range(0, len(a) - n, n)]
    return e, start / 1e9
er, ar0 = env("ref_audio.s16", ref["a_start"]); et, at0 = env(sys.argv[1] + ".s16", tr["a_start"])
# grove schatting via video-offset, daarna rond die waarde zoeken
guess = round(((ar0 + off_v) - at0) / 0.005)
def zz(xs):
    m = sum(xs) / len(xs); s = math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)) or 1
    return [(x - m) / s for x in xs]
er, et = zz(er), zz(et)
(ca, alag), sec = best(er, et, range(guess - 400, guess + 400))
off_a = (at0 + alag * 0.005) - ar0
print(f"audio: corr {ca:.2f} (2e {sec[0]:.2f}), offset trans-ref {off_a:.3f} s")
print(f"==> audio t.o.v. beeld in de transcode: {1000 * (off_a - off_v):+.0f} ms (positief = geluid te laat)")
