import sys, faulthandler, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
faulthandler.dump_traceback_later(170, exit=True)
OUT = sys.argv[1]
from gelei import main  # noqa: F401  (zet gi-versies)
from gelei import i18n, hue, secretstore
i18n.setup(os.environ.get("GELEI_TEST_LANG", ""), None)
hue.HTTPS_PORT = 18443
secretstore.store = lambda *a, **k: False      # sleutelbos van de gebruiker niet aanraken
from gi.repository import Gst, GLib, Gio, Gtk, Graphene, Adw
Gst.init(None)
from gelei.application import GeleiApplication
app = GeleiApplication(); app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)


def win():
    return app.props.active_window


def shot(name, widget=None):
    w = widget or win()
    p = Gtk.WidgetPaintable.new(w); snap = Gtk.Snapshot()
    p.snapshot(snap, w.get_width(), w.get_height()); node = snap.to_node()
    if node is None:
        return
    tex = w.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w.get_width(), w.get_height()))
    if tex:
        tex.save_to_png(f"{OUT}/{name}.png"); print("shot", name, flush=True)


steps = []


def step(delay, fn):
    steps.append((delay, fn))


def run(i=0):
    if i >= len(steps):
        app.quit(); return False
    d, fn = steps[i]

    def go():
        try:
            fn()
        except Exception:
            import traceback; traceback.print_exc()
        run(i + 1); return False
    GLib.timeout_add(d, go); return False


st = {}


def prefs():
    from gelei.preferences import PreferencesDialog
    d = PreferencesDialog(app); st["d"] = d; d.present(win())
    pages = []

    def walk(w):
        if isinstance(w, Adw.PreferencesPage): pages.append(w)
        c = w.get_first_child()
        while c:
            walk(c); c = c.get_next_sibling()
    walk(d)
    st["hue"] = next(p for p in pages if p.__class__.__name__ == "HuePage")
    d.set_visible_page(st["hue"])


def play():
    st["d"].close()
    item = win().client.get_item(os.environ["GELEI_TEST_ITEM"])
    from gelei.player import PlayerPage
    p = PlayerPage(win(), item, int(3075 * 1e7)); st["p"] = p; win().nav.push(p)
    print("hue-sessie aangemaakt:", p.hue is not None, flush=True)


step(4000, prefs)
step(1500, lambda: shot("1_ongekoppeld"))
step(100, lambda: st["hue"]._try_address("127.0.0.1"))
step(2500, lambda: shot("2_gevonden"))
step(100, lambda: st["hue"]._pair({"ip": "127.0.0.1", "name": "Nepbridge", "id": "x"}))
step(800, lambda: shot("3_knop"))
step(5000, lambda: shot("4_gekoppeld"))
step(100, lambda: st["hue"].enabled_row.set_active(True))
step(500, lambda: shot("5_aan"))
step(500, play)
step(20000, lambda: shot("6_speler"))
step(100, lambda: (print("hue draait:", st["p"].hue.running, "fout:", st["p"].hue.error, flush=True), win().nav.pop()))
step(4000, lambda: print("na stoppen draait:", st["p"].hue.running, flush=True))
app.connect_after("activate", lambda *_: (win().set_default_size(1280, 820), run()))
app.run([])
