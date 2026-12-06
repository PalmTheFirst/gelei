# Nep-Hue Bridge voor tests: CLIP v2-API over HTTPS (geen echte bridge nodig).
import json, ssl, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT = int(sys.argv[1]); LOG = sys.argv[2]
APP_KEY, CLIENT_KEY = "test-app-key", "00112233445566778899aabbccddeeff"
AREA = "11111111-2222-3333-4444-555555555555"
LIGHTS = {"aaaa0000-0000-0000-0000-000000000001": "links", "aaaa0000-0000-0000-0000-000000000002": "midden",
          "aaaa0000-0000-0000-0000-000000000003": "rechts"}
state = {"pair_attempts": 0}
def log(*a):
    with open(LOG, "a") as f: f.write(" ".join(str(x) for x in a) + "\n")
class H(BaseHTTPRequestHandler):
    def log_message(self, format, *args): pass
    def _send(self, code, obj):
        body = json.dumps(obj).encode(); self.send_response(code)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def _auth(self):
        if self.headers.get("hue-application-key") != APP_KEY:
            self._send(403, {"errors": [{"description": "unauthorized user"}], "data": []}); return False
        return True
    def do_GET(self):
        if self.path == "/api/0/config":
            return self._send(200, {"name": "Nepbridge", "bridgeid": "001788FFFE123456", "modelid": "BSB002",
                                    "apiversion": "1.68.0"})
        if not self._auth(): return
        if self.path == "/clip/v2/resource/entertainment_configuration":
            return self._send(200, {"errors": [], "data": [{
                "id": AREA, "type": "entertainment_configuration", "metadata": {"name": "Woonkamer TV"},
                "status": "inactive",
                "channels": [{"channel_id": 0, "position": {"x": -1.0, "y": 0.8, "z": 0.0}},
                             {"channel_id": 1, "position": {"x": 0.0, "y": 1.0, "z": 0.6}},
                             {"channel_id": 2, "position": {"x": 1.0, "y": 0.8, "z": 0.0}}],
                "light_services": [{"rid": r, "rtype": "light"} for r in LIGHTS]}]})
        if self.path.startswith("/clip/v2/resource/light/"):
            rid = self.path.rsplit("/", 1)[1]
            return self._send(200, {"errors": [], "data": [{"id": rid, "on": {"on": True},
                "dimming": {"brightness": 42.0}, "color": {"xy": {"x": 0.45, "y": 0.41}},
                "color_temperature": {"mirek": 366, "mirek_valid": True}}]})
        self._send(404, {"errors": [{"description": "not found"}], "data": []})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api":
            state["pair_attempts"] += 1; log("PAIR poging", state["pair_attempts"], body)
            if state["pair_attempts"] < 3:
                return self._send(200, [{"error": {"type": 101, "address": "", "description": "link button not pressed"}}])
            return self._send(200, [{"success": {"username": APP_KEY, "clientkey": CLIENT_KEY.upper()}}])
        self._send(404, {})
    def do_PUT(self):
        n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
        if not self._auth(): return
        log("PUT", self.path.replace("/clip/v2/resource/", ""), json.dumps(body))
        self._send(200, {"errors": [], "data": [{"rid": self.path.rsplit("/", 1)[1]}]})
srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain("cert.pem", "key.pem")
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
print("nepbridge klaar", flush=True); srv.serve_forever()
