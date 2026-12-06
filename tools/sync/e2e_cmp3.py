import sys, json, math
from reference import GV, GA, best, grid_step, refA, refA0, refV, refV0, z
d = json.load(open(sys.argv[1]))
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
    guess = round((lo - off_v - refA0) / GA)
    (ca, alag), (ca2, _) = best(ta, refA, range(guess - W, guess + W))
    off_a = lo - (refA0 + alag * GA)
    print(f"tijdvak {k} ({hi - lo:.0f} s): beeld-corr {cv:.2f}/{cv2:.2f}, geluid-corr {ca:.2f}/{ca2:.2f} "
          f"[beeld {lo - off_v:.2f}, geluid {lo - off_a:.2f}] => geluid t.o.v. beeld {1000 * (off_a - off_v):+.0f} ms")
