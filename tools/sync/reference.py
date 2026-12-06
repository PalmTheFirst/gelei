"""Shared helpers for e2e_cmp3.py and blocks.py: the original's reference signal and correlation."""
import array
import bisect
import json
import math

ref = json.load(open("ref_meta.json"))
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
