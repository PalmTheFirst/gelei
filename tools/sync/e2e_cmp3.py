import sys, json, math, array, bisect
d = json.load(open(sys.argv[1])); ref = json.load(open("ref_meta.json"))
rl = [float(x) for x in open("ref_luma.txt")]; rp = sorted(ref["vpts"])
ra = array.array("h"); ra.frombytes(open("ref_audio.s16", "rb").read())
GV, GA = 0.01, 0.005
def grid_step(ts, vals, t0, t1, g):  # stapfunctie: laatste frame <= t
    out = []; t = t0
    while t < t1:
        i = bisect.bisect_right(ts, t) - 1; out.append(vals[max(i, 0)]); t += g
    return out
def z(xs):
    m = sum(xs) / len(xs); s = math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)) or 1
    return [(x - m) / s for x in xs]
def best(a, b, lags):
    res = []
    for lag in lags:
        lo = max(0, -lag); hi = min(len(a), len(b) - lag)
        if hi - lo < len(a): continue
        res.append((sum(a[i] * b[i + lag] for i in range(lo, hi)) / (hi - lo), lag))
    res.sort(reverse=True); return res[:2]
rps = [p / 1e9 for p in rp]
refV = z(grid_step(rps, rl, rps[0], rps[-1], GV)); refV0 = rps[0]
renv = [math.log(1e-3 + sum(x * x for x in ra[i:i + 40]) / 40) for i in range(0, len(ra) - 40, 40)]
refA = z(renv); refA0 = ref["a_start"] / 1e9
def epochs(xs):
    out = [[]]
    for i, x in enumerate(xs):
        if i and x[0] < xs[i - 1][0] - 0.5e9: out.append([])
        out[-1].append(x)
    return out
VE, AE = epochs(d["V"]), epochs(d["A"])
print("tijdvakken video", [len(e) for e in VE], "audio", [len(e) for e in AE])
for k in range(min(len(VE), len(AE))):
    V = [(t / 1e9, l) for t, l in VE[k]]; A = [(t / 1e9, e) for t, e in AE[k]]
    lo = max(V[0][0], A[0][0]) + 1.0; hi = min(V[-1][0], A[-1][0]) - 0.3
    if hi - lo < 4: print("tijdvak", k, "te kort"); continue
    tv = z(grid_step([t for t, _ in V], [l for _, l in V], lo, hi, GV))
    (cv, lag), (cv2, _) = best(tv, refV, range(-len(refV), len(refV)))
    off_v = lo - (refV0 + lag * GV)
    ta = z(grid_step([t for t, _ in A], [math.log(1e-9 + e) for _, e in A], lo, hi, GA))
    W = int(sys.argv[2]) if len(sys.argv) > 2 else 400
    guess = int(round((lo - off_v - refA0) / GA))
    (ca, alag), (ca2, _) = best(ta, refA, range(guess - W, guess + W))
    off_a = lo - (refA0 + alag * GA)
    print(f"tijdvak {k} ({hi - lo:.0f} s): beeld-corr {cv:.2f}/{cv2:.2f}, geluid-corr {ca:.2f}/{ca2:.2f} "
          f"[beeld {lo - off_v:.2f}, geluid {lo - off_a:.2f}] => geluid t.o.v. beeld {1000 * (off_a - off_v):+.0f} ms")
