# Onrust van een Hue-stream: hoe hard springen helderheid en kleur per 20 ms?
import struct, sys, statistics
import itertools
msgs = open(sys.argv[1], "rb").read().split(b"HueStream")[1:]
sess, prev = [[]], None
for m in msgs:
    if prev is not None and m[2] == 0 and prev != 255: sess.append([])
    sess[-1].append(m); prev = m[2]
music = sess[0][250:]          # eerste 5 s overslaan (opstarten)
def vals(m):
    ch = m[43:]
    return [struct.unpack(">BHHH", ch[j:j + 7])[1:] for j in range(0, len(ch) - 6, 7)]
bright, color = [], []
for a, b in itertools.pairwise(music):
    for (ra, ga, ba), (rb, gb, bb) in zip(vals(a), vals(b)):
        bright.append(abs(max(rb, gb, bb) - max(ra, ga, ba)) / 655.35)
        color.append(max(abs(rb - ra), abs(gb - ga), abs(bb - ba)) / 655.35)
lvl = [max(v[0]) / 655.35 for v in map(vals, music)]
print(f"{len(music)} berichten | helderheidssprong per 20 ms: gem {statistics.mean(bright):.2f}% max {max(bright):.1f}% "
      f"| kleursprong max {max(color):.1f}% | helderheid lamp 1 tussen {min(lvl):.0f}% en {max(lvl):.0f}%")
