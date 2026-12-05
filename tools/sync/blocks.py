# Per blok van 3 s: welk moment van het origineel toont het beeld, en welk moment speelt het geluid?
import sys, json, math, array, bisect
exec(open("e2e_cmp3.py").read().split("bounds = [")[0].split("def epochs")[0])
d = json.load(open(sys.argv[1]))
def epochs(xs):
    out = [[]]
    for i, x in enumerate(xs):
        if i and x[0] < xs[i - 1][0] - 0.5e9: out.append([])
        out[-1].append(x)
    return out
VE, AE = epochs(d["V"]), epochs(d["A"])
B = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
for k in range(min(len(VE), len(AE))):
    V = [(t / 1e9, l) for t, l in VE[k]]; A = [(t / 1e9, e) for t, e in AE[k]]
    t = max(V[0][0], A[0][0]); end = min(V[-1][0], A[-1][0])
    print(f"--- tijdvak {k}: looptijd {t:.2f} - {end:.2f}")
    while t + B <= end:
        tv = z(grid_step([x for x, _ in V], [l for _, l in V], t, t + B, GV))
        ta = z(grid_step([x for x, _ in A], [math.log(1e-9 + e) for _, e in A], t, t + B, GA))
        (cv, lag), (cv2, lag2) = best(tv, refV, range(-len(tv), len(refV)))
        (ca, alag), (ca2, alag2) = best(ta, refA, range(-len(ta), len(refA)))
        cv_ = refV0 + lag * GV; ca_ = refA0 + alag * GA
        print(f"rt {t:6.2f}: beeld {cv_:8.2f} (corr {cv:.2f}/{cv2:.2f})  geluid {ca_:8.2f} (corr {ca:.2f}/{ca2:.2f})  verschil {1000*(cv_-ca_):+7.0f} ms")
        t += B
