"""Philips Hue: lampen live laten meekleuren met video (Hue Entertainment API, bridge v2).

Onderdelen:
- Bridge vinden (mDNS, met discovery.meethue.com als terugval) en koppelen (knop op de bridge).
- CLIP v2-API over HTTPS. De bridge heeft een eigen certificaat; bij het koppelen onthouden we
  de vingerafdruk ervan en daarna accepteren we alleen nog die bridge (trust on first use).
- Streamen via DTLS 1.2 met een pre-shared key (UDP-poort 2100). Python kan zelf geen DTLS;
  we gebruiken OpenSSL (libssl, zit in elke GNOME-runtime) via ctypes.
- Kleuren: de engine levert kleine RGB-frames (64×36); elke lamp krijgt de kleur van het deel
  van het beeld dat bij zijn plek in de entertainmentruimte past.

Alles wat netwerk doet, draait buiten de GTK-thread.
"""

import collections
import ctypes
import ctypes.util
import hashlib
import http.client
import json
import math
import socket
import ssl
import struct
import sys
import threading
import time
import traceback
import urllib.request

from . import secretstore
from .i18n import _

APP_KEY_KIND = "hue-app-key"
CLIENT_KEY_KIND = "hue-client-key"
STREAM_PORT = 2100
HTTPS_PORT = 443
FRAME_WIDTH, FRAME_HEIGHT = 64, 36       # analyseformaat van de videoframes
SEND_HZ = 50                              # Hue raadt 50-60 Hz aan (UDP, de bridge stuurt 25 Hz door)

# (tijdconstante in s, verzadiging) per intensiteit, zoals in de Hue Sync-app.
INTENSITIES = {
    "subtle": (0.9, 1.0),
    "moderate": (0.35, 1.15),
    "high": (0.12, 1.3),
    "intense": (0.04, 1.5),
}

_keys = {"app": None, "client": None}     # uit de sleutelbos, gevuld door load()


class HueError(Exception):
    pass


class LinkButtonNotPressed(HueError):
    pass


# ------------------------------------------------------------------ instellingen


def settings(config):
    return config.setdefault("hue", {})


def load(config):
    """Sleutels uit de sleutelbos halen (blokkerend; achtergrondthread)."""
    _keys["app"] = secretstore.lookup(config, APP_KEY_KIND)
    _keys["client"] = secretstore.lookup(config, CLIENT_KEY_KIND)


def is_paired(config):
    s = config.get("hue") or {}
    return bool(s.get("ip") and _keys["app"] and _keys["client"])


# ------------------------------------------------------------- meldingen

_listeners = []


def add_listener(callback):
    """callback() wordt (op de GTK-thread) aangeroepen als een Hue-instelling verandert."""
    _listeners.append(callback)
    return callback


def remove_listener(callback):
    if callback in _listeners:
        _listeners.remove(callback)


def notify():
    for callback in list(_listeners):
        try:
            callback()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def is_configured(config):
    """Gekoppeld én een entertainmentruimte gekozen (dan kan Hue aan- en uitgezet worden)."""
    s = config.get("hue") or {}
    return bool(is_paired(config) and s.get("area"))


def is_active(config):
    """Meekleuren met films en series?"""
    s = config.get("hue") or {}
    return bool(is_paired(config) and s.get("enabled") and s.get("area"))


def is_active_music(config):
    """Meekleuren met muziek?"""
    s = config.get("hue") or {}
    return bool(is_paired(config) and s.get("music") and s.get("area"))


# ----------------------------------------------------------------- bridge zoeken


def _dns_name(data, offset):
    """Naam uit een DNS-pakket lezen (met compressie). Geeft (naam, offset na de naam)."""
    labels, jumped, end, guard = [], False, offset, 0
    while guard < 64:
        guard += 1
        length = data[offset]
        if length & 0xC0 == 0xC0:
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            if not jumped:
                end = offset + 2
            offset, jumped = pointer, True
            continue
        offset += 1
        if length == 0:
            break
        labels.append(data[offset:offset + length].decode("utf-8", "replace"))
        offset += length
    return ".".join(labels), (end if jumped else offset)


def _parse_mdns(data):
    """Hue-bridges uit één mDNS-antwoord: {ip: naam}. Het adres komt uit de A-records in het
    pakket, niet van de afzender (routers sturen antwoorden soms door tussen subnetten)."""
    qd, an, ns, ar = struct.unpack("!HHHH", data[4:12])
    offset = 12
    for _ in range(qd):
        _name, offset = _dns_name(data, offset)
        offset += 4
    names, addresses, is_hue = [], [], False
    for _ in range(an + ns + ar):
        name, offset = _dns_name(data, offset)
        rtype, _cls, _ttl, length = struct.unpack("!HHIH", data[offset:offset + 10])
        offset += 10
        rdata_offset = offset
        offset += length
        if rtype == 12 and name.lower() == "_hue._tcp.local":          # PTR → instantie
            is_hue = True
            instance, _o = _dns_name(data, rdata_offset)
            names.append(instance.split("._hue")[0])
        elif rtype == 1 and length == 4:                                 # A → IPv4-adres
            addresses.append(socket.inet_ntoa(data[rdata_offset:rdata_offset + 4]))
    if not is_hue:
        return {}
    name = names[0] if names else "Hue Bridge"
    return {ip: name for ip in addresses}


def _mdns_query(timeout=5.0):
    """Zoek _hue._tcp.local via multicast-DNS; geeft {ip: naam}."""
    def qname(name):
        return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"

    query = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0) + qname("_hue._tcp.local") + struct.pack("!HH", 12, 1)
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.settimeout(0.3)
        start = time.monotonic()
        sent = 0
        while time.monotonic() - start < timeout:
            # Twee keer vragen (begin en halverwege): UDP kan verloren gaan.
            if sent < 2 and time.monotonic() - start >= sent * timeout / 2:
                sock.sendto(query, ("224.0.0.251", 5353))
                sent += 1
            try:
                data, _addr = sock.recvfrom(9000)
            except socket.timeout:
                continue
            try:
                found.update(_parse_mdns(data))
            except (IndexError, struct.error, UnicodeDecodeError):
                continue
    except OSError as e:
        print("Gelei: mDNS-zoeken mislukt:", e, file=sys.stderr)
    finally:
        sock.close()
    return found


def _cloud_discovery():
    """Terugval: de officiële zoekdienst van Signify (geeft het lokale adres van je bridge)."""
    try:
        request = urllib.request.Request("https://discovery.meethue.com/",
                                         headers={"User-Agent": "Gelei"})
        with urllib.request.urlopen(request, timeout=8) as response:
            return {b["internalipaddress"]: "Hue Bridge" for b in json.loads(response.read()) if
                    b.get("internalipaddress")}
    except Exception:  # noqa: BLE001
        return {}


def bridge_info(ip):
    """Naam, id en model van een bridge (zonder sleutel). Gooit HueError als het geen bridge is."""
    try:
        status, data, _fp = _https(ip, "GET", "/api/0/config", None, None, None, timeout=4)
    except OSError as e:
        raise HueError(str(e)) from None
    if status != 200 or not isinstance(data, dict) or "bridgeid" not in data:
        raise HueError(_("geen Hue Bridge"))
    return {"ip": ip, "id": data.get("bridgeid"), "name": data.get("name") or "Hue Bridge",
            "model": data.get("modelid"), "api": data.get("apiversion")}


def discover():
    """Bridges op het netwerk: lijst van bridge_info-dicts. Blokkerend (enkele seconden).

    mDNS en de zoekdienst van Signify lopen tegelijk; dubbele bridges (zelfde id) tellen één keer.
    """
    results = {}

    def cloud():
        results["cloud"] = _cloud_discovery()

    thread = threading.Thread(target=cloud, daemon=True)
    thread.start()
    names = _mdns_query()
    thread.join(timeout=10)
    for ip, name in (results.get("cloud") or {}).items():
        names.setdefault(ip, name)
    print("Gelei: Hue-bridges gevonden op", ", ".join(names) or "geen adressen", file=sys.stderr)
    bridges = {}
    for ip, name in names.items():
        try:
            info = bridge_info(ip)
        except (HueError, OSError, ValueError):
            continue
        if name and name != "Hue Bridge" and info["name"] == "Hue Bridge":
            info["name"] = name
        bridges.setdefault(info["id"], info)
    return list(bridges.values())


# ------------------------------------------------------------------- HTTPS/CLIP


def _https(ip, method, path, body, app_key, fingerprint, timeout=8):
    """(status, json, vingerafdruk). Controleert de vingerafdruk als die bekend is."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE   # eigen certificaat van de bridge; we pinnen hieronder
    conn = http.client.HTTPSConnection(ip, HTTPS_PORT, timeout=timeout, context=context)
    try:
        conn.connect()
        cert = conn.sock.getpeercert(binary_form=True) or b""
        fp = hashlib.sha256(cert).hexdigest()
        if fingerprint and fp != fingerprint:
            raise HueError(_("het certificaat van de bridge is veranderd"))
        headers = {"Content-Type": "application/json"}
        if app_key:
            headers["hue-application-key"] = app_key
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        return response.status, data, fp
    finally:
        conn.close()


def pair(ip):
    """Eén koppelpoging. Geeft (app_key, client_key, vingerafdruk) of gooit LinkButtonNotPressed."""
    body = {"devicetype": f"gelei#{socket.gethostname()[:19]}", "generateclientkey": True}
    status, data, fp = _https(ip, "POST", "/api", body, None, None)
    item = data[0] if isinstance(data, list) and data else {}
    if "success" in item:
        return item["success"]["username"], item["success"]["clientkey"], fp
    error = item.get("error") or {}
    if error.get("type") == 101:
        raise LinkButtonNotPressed()
    raise HueError(error.get("description") or f"HTTP {status}")


class Bridge:
    def __init__(self, config):
        s = config.get("hue") or {}
        self.ip = s.get("ip")
        self.fingerprint = s.get("fingerprint")
        self.app_key = _keys["app"]
        self.client_key = _keys["client"]

    def clip(self, method, resource, body=None):
        status, data, _fp = _https(self.ip, method, "/clip/v2/resource/" + resource, body, self.app_key,
                                   self.fingerprint)
        if status == 403 or status == 401:
            raise HueError(_("de bridge accepteert de sleutel van Gelei niet meer; koppel opnieuw"))
        errors = (data or {}).get("errors") or []
        if status >= 400 or errors:
            raise HueError("; ".join(e.get("description", "") for e in errors) or f"HTTP {status}")
        return (data or {}).get("data") or []

    def areas(self):
        """Entertainmentruimtes: [{'id', 'name', 'channels': [(id, x, y, z)], 'lights': [rid]}]."""
        result = []
        for a in self.clip("GET", "entertainment_configuration"):
            channels = [(c["channel_id"], c["position"]["x"], c["position"]["y"], c["position"]["z"])
                        for c in a.get("channels") or []]
            lights = [ls["rid"] for ls in a.get("light_services") or [] if ls.get("rtype") == "light"]
            result.append({"id": a["id"], "name": (a.get("metadata") or {}).get("name") or a["id"],
                           "channels": channels, "lights": lights, "status": a.get("status")})
        return result

    def light_states(self, light_ids):
        states = {}
        for rid in light_ids:
            try:
                data = self.clip("GET", f"light/{rid}")
            except HueError:
                continue
            if data:
                states[rid] = data[0]
        return states

    def restore(self, states):
        for rid, st in states.items():
            body = {"on": {"on": bool((st.get("on") or {}).get("on"))}}
            if st.get("dimming"):
                body["dimming"] = {"brightness": st["dimming"].get("brightness", 100)}
            ct = st.get("color_temperature") or {}
            if ct.get("mirek_valid") and ct.get("mirek"):
                body["color_temperature"] = {"mirek": ct["mirek"]}
            elif (st.get("color") or {}).get("xy"):
                body["color"] = {"xy": st["color"]["xy"]}
            try:
                self.clip("PUT", f"light/{rid}", body)
            except HueError as e:
                print("Gelei: Hue-lamp herstellen mislukt:", e, file=sys.stderr)


# --------------------------------------------------------------- DTLS (OpenSSL)


def _load_openssl():
    names = [("libssl.so.3", "libcrypto.so.3")]
    found_ssl, found_crypto = ctypes.util.find_library("ssl"), ctypes.util.find_library("crypto")
    if found_ssl and found_crypto:
        names.append((found_ssl, found_crypto))
    for ssl_name, crypto_name in names:
        try:
            return ctypes.CDLL(ssl_name), ctypes.CDLL(crypto_name)
        except OSError:
            continue
    raise HueError(_("OpenSSL (libssl) niet gevonden"))


_PSK_CB = ctypes.CFUNCTYPE(ctypes.c_uint, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint,
                           ctypes.c_void_p, ctypes.c_uint)
_BIO_NOCLOSE = 0
_BIO_CTRL_DGRAM_SET_CONNECTED = 32
_SSL_CTRL_SET_MIN_PROTO_VERSION = 123
_SSL_CTRL_SET_MAX_PROTO_VERSION = 124
_DTLS1_2_VERSION = 0xFEFD


class DtlsPskClient:
    """Minimale DTLS 1.2-client met PSK (TLS_PSK_WITH_AES_128_GCM_SHA256), zoals Hue vereist."""

    def __init__(self, host, port, identity, psk, timeout=6.0):
        self._ssl = self._ctx = None
        libssl, libcrypto = _load_openssl()
        self.libssl, self.libcrypto = libssl, libcrypto
        for name, res, args in (
            ("DTLS_client_method", ctypes.c_void_p, []),
            ("SSL_CTX_new", ctypes.c_void_p, [ctypes.c_void_p]),
            ("SSL_CTX_free", None, [ctypes.c_void_p]),
            ("SSL_CTX_ctrl", ctypes.c_long, [ctypes.c_void_p, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]),
            ("SSL_CTX_set_cipher_list", ctypes.c_int, [ctypes.c_void_p, ctypes.c_char_p]),
            ("SSL_CTX_set_psk_client_callback", None, [ctypes.c_void_p, _PSK_CB]),
            ("SSL_new", ctypes.c_void_p, [ctypes.c_void_p]),
            ("SSL_free", None, [ctypes.c_void_p]),
            ("SSL_set_bio", None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]),
            ("SSL_connect", ctypes.c_int, [ctypes.c_void_p]),
            ("SSL_write", ctypes.c_int, [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]),
            ("SSL_shutdown", ctypes.c_int, [ctypes.c_void_p]),
            ("SSL_get_error", ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
        ):
            fn = getattr(libssl, name)
            fn.restype, fn.argtypes = res, args
        for name, res, args in (
            ("BIO_new_dgram", ctypes.c_void_p, [ctypes.c_int, ctypes.c_int]),
            ("BIO_ctrl", ctypes.c_long, [ctypes.c_void_p, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]),
            ("BIO_ADDR_new", ctypes.c_void_p, []),
            ("BIO_ADDR_free", None, [ctypes.c_void_p]),
            ("BIO_ADDR_rawmake", ctypes.c_int, [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t,
                                                ctypes.c_ushort]),
            ("ERR_get_error", ctypes.c_ulong, []),
            ("ERR_error_string_n", None, [ctypes.c_ulong, ctypes.c_char_p, ctypes.c_size_t]),
        ):
            fn = getattr(libcrypto, name)
            fn.restype, fn.argtypes = res, args

        identity_bytes = identity.encode()
        psk_bytes = bytes.fromhex(psk)

        def psk_cb(_ssl, _hint, identity_out, max_identity, psk_out, max_psk):
            if len(identity_bytes) + 1 > max_identity or len(psk_bytes) > max_psk:
                return 0
            ctypes.memmove(identity_out, identity_bytes + b"\0", len(identity_bytes) + 1)
            ctypes.memmove(psk_out, psk_bytes, len(psk_bytes))
            return len(psk_bytes)

        self._psk_cb = _PSK_CB(psk_cb)   # referentie vasthouden, anders ruimt Python hem op

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((host, port))
        tv = struct.pack("ll", int(timeout), int((timeout % 1) * 1e6))
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVTIMEO, tv)

        ctx = libssl.SSL_CTX_new(libssl.DTLS_client_method())
        if not ctx:
            raise HueError(self._error("SSL_CTX_new"))
        self._ctx = ctx
        libssl.SSL_CTX_ctrl(ctx, _SSL_CTRL_SET_MIN_PROTO_VERSION, _DTLS1_2_VERSION, None)
        libssl.SSL_CTX_ctrl(ctx, _SSL_CTRL_SET_MAX_PROTO_VERSION, _DTLS1_2_VERSION, None)
        if libssl.SSL_CTX_set_cipher_list(ctx, b"PSK-AES128-GCM-SHA256") != 1:
            raise HueError(self._error("cipher"))
        libssl.SSL_CTX_set_psk_client_callback(ctx, self._psk_cb)
        self._ssl = libssl.SSL_new(ctx)
        bio = libcrypto.BIO_new_dgram(self.sock.fileno(), _BIO_NOCLOSE)
        addr = libcrypto.BIO_ADDR_new()
        packed_ip = socket.inet_aton(socket.gethostbyname(host))
        ip_buf = ctypes.create_string_buffer(packed_ip, 4)
        libcrypto.BIO_ADDR_rawmake(addr, socket.AF_INET, ip_buf, 4, socket.htons(port))
        libcrypto.BIO_ctrl(bio, _BIO_CTRL_DGRAM_SET_CONNECTED, 0, addr)
        libcrypto.BIO_ADDR_free(addr)
        libssl.SSL_set_bio(self._ssl, bio, bio)
        result = libssl.SSL_connect(self._ssl)
        if result != 1:
            code = libssl.SSL_get_error(self._ssl, result)
            message = self._error(f"handshake (code {code})")
            self.close()
            raise HueError(message)

    def _error(self, what):
        err = self.libcrypto.ERR_get_error()
        if not err:
            return f"DTLS {what} mislukt"
        buf = ctypes.create_string_buffer(256)
        self.libcrypto.ERR_error_string_n(err, buf, 256)
        return f"DTLS {what}: {buf.value.decode(errors='replace')}"

    def send(self, data):
        if not self._ssl:
            raise HueError(_("verbinding gesloten"))
        n = self.libssl.SSL_write(self._ssl, data, len(data))
        if n <= 0:
            raise HueError(self._error("schrijven"))

    def close(self):
        if self._ssl:
            try:
                self.libssl.SSL_shutdown(self._ssl)
            except Exception:  # noqa: BLE001
                pass
            self.libssl.SSL_free(self._ssl)   # ruimt ook de BIO op
            self._ssl = None
        if self._ctx:
            self.libssl.SSL_CTX_free(self._ctx)
            self._ctx = None
        try:
            self.sock.close()
        except OSError:
            pass


def stream_message(area_id, seq, colors):
    """HueStream v2-bericht. colors: [(channel_id, r, g, b)] met waarden 0..1."""
    header = b"HueStream" + bytes([2, 0, seq & 0xFF, 0, 0, 0, 0]) + area_id.encode("ascii")
    body = b"".join(struct.pack(">BHHH", cid, *(max(0, min(65535, int(v * 65535 + 0.5))) for v in rgb))
                    for cid, *rgb in colors[:20])
    return header + body


# ------------------------------------------------------------------- kleuren

_TO_LINEAR = [((i / 255) / 12.92) if i <= 10 else (((i / 255) + 0.055) / 1.055) ** 2.4 for i in range(256)]


def _to_srgb(v):
    v = max(0.0, min(1.0, v))
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


class ColorMapper:
    """Rekent een klein RGB-frame om naar een kleur per kanaal van de entertainmentruimte."""

    def __init__(self, channels, width=FRAME_WIDTH, height=FRAME_HEIGHT):
        self.channels = channels
        self.width, self.height = width, height
        self._weights_for = None
        self._weights = []

    def _make_weights(self, top, bottom):
        """Per kanaal gewichten over de pixels: een zachte vlek rond zijn plek op het scherm."""
        w, h = self.width, self.height
        rows = max(1, bottom - top)
        weights = []
        for _cid, x, _y, z in self.channels:
            cx = (max(-1.0, min(1.0, x)) + 1) / 2 * (w - 1)
            cy = top + (1 - (max(-1.0, min(1.0, z)) + 1) / 2) * (rows - 1)
            sx, sy = w * 0.22, rows * 0.35
            cells = []
            for py in range(top, bottom):
                dy = (py - cy) / sy
                for px in range(w):
                    dx = (px - cx) / sx
                    g = math.exp(-(dx * dx + dy * dy))
                    if g > 0.05:
                        cells.append((py * w + px, g))
            weights.append(cells)
        self._weights = weights
        self._weights_for = (top, bottom)

    def _bars(self, data):
        """Zwarte balken boven/onder (letterbox) overslaan."""
        w, h = self.width, self.height

        def row_mean(y):
            row = data[y * w * 3:(y + 1) * w * 3]
            return sum(row) / len(row)

        top = 0
        while top < h // 3 and row_mean(top) < 6:
            top += 1
        bottom = h
        while bottom > h - h // 3 and row_mean(bottom - 1) < 6:
            bottom -= 1
        # Helemaal zwart beeld: gewoon alles gebruiken (geeft zwart).
        if bottom - top < h // 3:
            return 0, h
        return top, bottom

    def dominant_colors(self, data):
        """Per kanaal de overheersende (niet de gemiddelde) kleur in zijn deel van het beeld.
        Voor muziek: een gemiddelde over een stuk hoes is bijna altijd flets of grijs."""
        if self._weights_for is None:
            self._make_weights(0, self.height)
        out = {}
        for (cid, *_pos), cells in zip(self.channels, self._weights):
            bins = {}
            for idx, wgt in cells:
                i = idx * 3
                r8, g8, b8 = data[i], data[i + 1], data[i + 2]
                mx, mn = max(r8, g8, b8), min(r8, g8, b8)
                if mx < 26:
                    continue
                sat = (mx - mn) / mx
                key = _hue_bin(r8, g8, b8, mx, mn) if sat >= 0.15 else 12
                weight = wgt * (0.35 + sat) * (0.4 + mx / 255)
                acc = bins.setdefault(key, [0.0, 0.0, 0.0, 0.0])
                acc[0] += _TO_LINEAR[r8] * weight
                acc[1] += _TO_LINEAR[g8] * weight
                acc[2] += _TO_LINEAR[b8] * weight
                acc[3] += weight
            if not bins:
                continue
            # Grijs alleen als er in dit stuk echt (bijna) geen kleur is.
            colored = {k: v for k, v in bins.items() if k != 12}
            total = sum(v[3] for v in bins.values())
            pool = colored if colored and sum(v[3] for v in colored.values()) > 0.15 * total else bins
            key, acc = max(pool.items(), key=lambda kv: kv[1][3])
            out[cid] = vivid((acc[0] / acc[3], acc[1] / acc[3], acc[2] / acc[3]), 1.0 if key == 12 else 1.7)
        return out

    def colors(self, data, saturation=1.0):
        """data: bytes RGB (width×height×3). Geeft [(channel_id, r, g, b)] lineair 0..1."""
        top, bottom = self._bars(data)
        # Balken veranderen zelden; kleine verschillen negeren voorkomt steeds opnieuw rekenen.
        if self._weights_for is None or abs(self._weights_for[0] - top) > 1 or abs(self._weights_for[1] - bottom) > 1:
            self._make_weights(top, bottom)
        lut = _TO_LINEAR
        out = []
        for (cid, *_pos), cells in zip(self.channels, self._weights):
            r = g = b = total = 0.0
            for idx, wgt in cells:
                i = idx * 3
                r += lut[data[i]] * wgt
                g += lut[data[i + 1]] * wgt
                b += lut[data[i + 2]] * wgt
                total += wgt
            if total:
                r, g, b = r / total, g / total, b / total
            if saturation != 1.0:
                grey = 0.2126 * r + 0.7152 * g + 0.0722 * b
                r, g, b = (max(0.0, grey + (c - grey) * saturation) for c in (r, g, b))
            out.append((cid, r, g, b))
        return out


# --------------------------------------------------------------- de sessie


# Oude keuzelijst "Effect van geluid" (rustig/gemiddeld/sterk); nu schuifbalken in %.
AUDIO_STRENGTHS = {"calm": 0.35, "medium": 0.6, "strong": 0.9}   # oude instelling (vóór de schuifbalken)


def audio_percent(settings_, kind):
    """Sterkte van het geluidseffect in % voor kind "video" of "music" (0 = geen effect)."""
    value = settings_.get(f"{kind}_audio_amount")
    if value is None:
        old = AUDIO_STRENGTHS.get(settings_.get("audio_strength", "medium"), 0.6)
        # Muziek had vroeger diepte 0,15 + 0,4·a; nu 0,85·%: omrekenen zodat het hetzelfde voelt.
        value = round((0.15 + 0.4 * old) / 0.85 * 100) if kind == "music" else round(old * 100)
    return max(0, min(100, int(value)))
# Muziek: (overgangstijd kleuren in s, seconden per kleurstap) per intensiteit.
MUSIC_PACE = {"subtle": (2.5, 16), "moderate": (1.6, 10), "high": (1.0, 6), "intense": (0.5, 3)}

_active = {"session": None}
_active_lock = threading.Lock()


def _take_over(session):
    """Er kan maar één entertainmentstream tegelijk lopen: een vorige sessie eerst stoppen."""
    with _active_lock:
        previous, _active["session"] = _active["session"], session
    if previous is not None and previous is not session:
        previous.stop()
        if previous._thread is not None and previous._thread is not threading.current_thread():
            previous._thread.join(timeout=8)


def _release(session):
    with _active_lock:
        if _active["session"] is session:
            _active["session"] = None


def parse_spectrum(structure_text):
    """Magnitudes (dB) uit de tekst van een spectrum-bericht (PyGObject kan GstValueList niet lezen)."""
    start = structure_text.find("magnitude=")
    if start < 0:
        return None
    open_ = structure_text.find("{", start)
    close = structure_text.find("}", open_)
    try:
        return [float(x) for x in structure_text[open_ + 1:close].split(",")]
    except ValueError:
        return None


class AudioFeatures:
    """Volume (0..1, zelf-ijkend) en beats (op de bas) uit spectrum-metingen."""

    def __init__(self):
        self.loud = 0.0
        self.env = 0.0             # vloeiend volume (snel omhoog, langzaam omlaag)
        self.pulse = 0.0           # scherpe beat (film: flits)
        self.swell = 0.0           # zachte beat (muziek: aanzwellen)
        self.beats = 0             # telt op bij elke beat (muziek: kleuren doorschuiven)
        self._ref = -30.0          # luidste niveau van de laatste tijd (dB)
        self._bass_avg = None
        self._last_beat = 0.0
        self._last_t = None

    def update(self, t, magnitudes):
        if not magnitudes:
            return
        if self._last_t is None:
            self._last_t = t
        dt = max(0.0, min(0.5, t - self._last_t))
        self._last_t = t
        power = sum(10 ** (m / 10) for m in magnitudes)
        loud_db = 10 * math.log10(power + 1e-12)
        # Referentie zakt langzaam (3 dB/s), zodat zachte en harde nummers allebei bewegen.
        self._ref = max(loud_db, self._ref - 3.0 * dt, -60.0)
        self.loud = max(0.0, min(1.0, (loud_db - (self._ref - 30)) / 30))
        tau = 0.15 if self.loud > self.env else 0.8
        self.env += (self.loud - self.env) * (1 - math.exp(-dt / tau))
        # Bas: de onderste banden (bij 256 banden ≈ 0-180 Hz).
        bass_db = 10 * math.log10(sum(10 ** (m / 10) for m in magnitudes[:2]) + 1e-12)
        if self._bass_avg is None:
            self._bass_avg = bass_db
        rise = bass_db - self._bass_avg
        self._bass_avg += (bass_db - self._bass_avg) * (1 - math.exp(-dt / 0.35))
        if rise > 4.0 and t - self._last_beat > 0.18 and bass_db > self._ref - 25:
            self._last_beat = t
            self.pulse = max(self.pulse, min(1.0, 0.5 + (rise - 4.0) / 8))
            self.beats += 1

    def decay(self, dt):
        self.pulse *= math.exp(-dt / 0.18)
        tau = 0.08 if self.pulse > self.swell else 0.5
        self.swell += (self.pulse - self.swell) * (1 - math.exp(-dt / tau))


def _hue_bin(r, g, b, mx, mn):
    """Tint in 12 vakken (0..11)."""
    if mx == r:
        hue_ = ((g - b) / (mx - mn)) % 6
    elif mx == g:
        hue_ = (b - r) / (mx - mn) + 2
    else:
        hue_ = (r - g) / (mx - mn) + 4
    return int(hue_ / 6 * 12) % 12


def vivid(color, amount=1.7):
    """Verzadiging verhogen (lineair RGB) en op volle helderheid zetten; tint blijft gelijk.
    Gemiddelde kleuren van een hoes zijn altijd flets; als licht moeten ze sprekender zijn."""
    r, g, b = color
    grey = 0.2126 * r + 0.7152 * g + 0.0722 * b
    r, g, b = (max(0.0, grey + (c - grey) * amount) for c in (r, g, b))
    m = max(r, g, b)
    if m <= 1e-6:
        return (1.0, 1.0, 1.0)
    return (r / m, g / m, b / m)


def palette_from_rgba(data, width, height, stride, count=5):
    """De kleuren die het album bepalen (lineair 0..1, op volle helderheid).

    Per tint telt hoeveel van de hoes die kleur heeft, met een lichte voorkeur voor verzadigde
    kleuren; zo komen de hoofdkleuren van de hoes terug en niet alleen een fel detail.
    """
    bins = {}
    step = max(1, (width * height) // 5000)
    for i in range(0, width * height, step):
        y, x = divmod(i, width)
        o = y * stride + x * 4
        r, g, b = data[o] / 255, data[o + 1] / 255, data[o + 2] / 255
        mx, mn = max(r, g, b), min(r, g, b)
        if mx < 0.1:
            continue                                   # (bijna) zwart zegt niets over de kleur
        sat = (mx - mn) / mx
        if sat < 0.15:
            key = 12                                   # grijs/wit
        else:
            if mx == r:
                hue_ = ((g - b) / (mx - mn)) % 6
            elif mx == g:
                hue_ = (b - r) / (mx - mn) + 2
            else:
                hue_ = (r - g) / (mx - mn) + 4
            key = int(hue_ / 6 * 12) % 12
        weight = (0.35 + sat) * (0.4 + mx)
        acc = bins.setdefault(key, [0.0, 0.0, 0.0, 0.0])
        acc[0] += _TO_LINEAR[data[o]] * weight
        acc[1] += _TO_LINEAR[data[o + 1]] * weight
        acc[2] += _TO_LINEAR[data[o + 2]] * weight
        acc[3] += weight
    total = sum(acc[3] for acc in bins.values()) or 1
    ranked = sorted(((key, acc) for key, acc in bins.items()), key=lambda kv: -kv[1][3])
    colors = []
    for key, acc in ranked:
        if acc[3] / total < 0.04 or len(colors) >= count:
            continue                                   # te klein stukje van de hoes
        if key == 12 and len(ranked) > 1 and colors:
            continue                                   # grijs alleen als er weinig kleur is
        color = (acc[0] / acc[3], acc[1] / acc[3], acc[2] / acc[3])
        colors.append(vivid(color, 1.0 if key == 12 else 1.7))
    if not colors:
        colors = [(1.0, 0.55, 0.25)]                    # helemaal zwarte hoes: warm licht
    return colors


def cover_to_rgb(data, width, height, stride, out_w=FRAME_WIDTH, out_h=FRAME_HEIGHT):
    """Hoes (RGBA) verkleinen tot een klein RGB-beeld, zodat elke lamp de kleur van zijn deel krijgt."""
    out = bytearray(out_w * out_h * 3)
    for oy in range(out_h):
        for ox in range(out_w):
            r = g = b = n = 0
            for sy in (0.25, 0.75):
                y = min(height - 1, int((oy + sy) * height / out_h))
                for sx in (0.25, 0.75):
                    x = min(width - 1, int((ox + sx) * width / out_w))
                    o = y * stride + x * 4
                    r += data[o]; g += data[o + 1]; b += data[o + 2]; n += 1
            i = (oy * out_w + ox) * 3
            out[i], out[i + 1], out[i + 2] = r // n, g // n, b // n
    return bytes(out)


class HueSync:
    """Eén streamingsessie. mode "video": kleuren uit het beeld (feed), eventueel met geluid;
    mode "music": kleuren van de albumhoes (set_palette), bewegend op het geluid.
    feed() en feed_audio() mogen uit elke thread komen."""

    def __init__(self, config, on_error=None, mode="video"):
        s = config.get("hue") or {}
        self.mode = mode
        self.bridge = Bridge(config)
        self.area_id = s.get("area")
        self._settings = s            # zelfde dict als in de config: wijzigingen werken direct door
        self.fixed = False            # True = instellingen niet meer uit de config halen (test)
        self.refresh_settings()
        self._cover = None            # klein RGB-beeld van de hoes
        self._cover_colors = {}       # kanaal -> kleur van zijn deel van de hoes
        self._step = 0
        self._step_time = 0.0
        self._beats_seen = 0
        self.clock = None            # functie → looptijd (ns) van de pipeline, voor timing van geluid
        self.on_error = on_error
        self.mapper = None
        self.audio = AudioFeatures()
        self._audio_queue = collections.deque(maxlen=400)
        self._palette = [(1.0, 0.55, 0.25)]
        self._target = {}
        self._current = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.running = False
        self.error = None

    def refresh_settings(self):
        """Instellingen opnieuw lezen; gebeurt elk frame, zodat de knop in de speler direct werkt."""
        if self.fixed:
            return
        s = self._settings
        intensity = s.get("intensity", "moderate")
        self.tau, self.saturation = INTENSITIES.get(intensity, INTENSITIES["moderate"])
        self.music_fade, self.music_step_s = MUSIC_PACE.get(intensity, MUSIC_PACE["moderate"])
        self.brightness = max(0.05, min(1.0, (s.get("brightness") or 100) / 100))
        self.use_audio = self.mode == "music" or bool(s.get("video_audio"))

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="gelei-hue", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def stopped(self):
        return self._stop.is_set()

    def feed(self, data):
        mapper = self.mapper
        if mapper is None or len(data) < FRAME_WIDTH * FRAME_HEIGHT * 3:
            return
        colors = mapper.colors(data, self.saturation)
        with self._lock:
            for cid, r, g, b in colors:
                self._target[cid] = (r, g, b)

    def feed_audio(self, running_time, magnitudes):
        """Spectrum-meting; wordt toegepast als de pipeline die tijd echt laat horen."""
        if self.use_audio and magnitudes:
            self._audio_queue.append((running_time, magnitudes))

    def set_palette(self, colors, cover_rgb=None):
        """Muziek: albumkleuren en (optioneel) de hoes als klein RGB-beeld (cover_to_rgb)."""
        with self._lock:
            self._palette = list(colors) or [(1.0, 0.55, 0.25)]
            self._cover = cover_rgb
            self._cover_colors = {}
            self._step = 0
            self._step_time = time.monotonic()

    def _music_target(self, index, cid, palette, now):
        """Kleur voor een lamp: eerst zijn deel van de hoes, daarna langzaam door de albumkleuren."""
        if self._cover is not None and not self._cover_colors and self.mapper is not None:
            self._cover_colors = self.mapper.dominant_colors(self._cover)
        sequence = []
        own = self._cover_colors.get(cid)
        if own is not None:
            sequence.append(own)
        sequence += palette[index % len(palette):] + palette[:index % len(palette)]
        return sequence[self._step % len(sequence)]

    def _apply_audio(self, now_mono):
        """Metingen verwerken waarvan het moment nu te horen is (de meting loopt voor op het geluid)."""
        clock = self.clock
        now_rt = None
        if clock is not None:
            try:
                now_rt = clock()
            except Exception:  # noqa: BLE001
                now_rt = None
        queue = self._audio_queue
        while queue and (now_rt is None or queue[0][0] <= now_rt):
            rt, mags = queue.popleft()
            self.audio.update(rt / 1e9 if now_rt is not None else now_mono, mags)
        if queue and now_rt is not None and queue[0][0] - now_rt > 3e9:
            queue.clear()   # na een seek: oude tijdlijn weggooien

    def _frame(self, area, dt):
        self.refresh_settings()
        a = audio_percent(self._settings, "music" if self.mode == "music" else "video") / 100
        audio = self.audio
        if self.use_audio:
            audio.decay(dt)
        now = time.monotonic()
        music = self.mode == "music"
        if music:
            # Volgende kleurstap op een beat, maar hooguit eens per music_step_s seconden.
            if now - self._step_time >= self.music_step_s and (audio.beats != self._beats_seen or
                                                                now - self._step_time >= 2 * self.music_step_s):
                self._step += 1
                self._step_time = now
            self._beats_seen = audio.beats
            k_color = 1 - math.exp(-dt / self.music_fade)
            depth = 0.85 * a                             # 0 % = rustig licht, 100 % = volop bewegen
            level = 0.55 + depth * (audio.env - 0.5) * 1.6 + depth * 0.6 * audio.swell
            level = max(0.15, min(1.0, level))
        else:
            k_color = 1 - math.exp(-dt / self.tau)
            level = ((1 - a) + a * (0.3 + 0.7 * audio.env) + a * 0.9 * audio.pulse) if self.use_audio else 1.0
        frame = []
        with self._lock:
            target = dict(self._target)
            palette = list(self._palette)
        for index, (cid, *_pos) in enumerate(area["channels"]):
            if music:
                tr, tg, tb = self._music_target(index, cid, palette, now)
            else:
                tr, tg, tb = target.get(cid, (0.0, 0.0, 0.0))
            cr, cg, cb = self._current.get(cid, (0.0, 0.0, 0.0))
            cur = (cr + (tr - cr) * k_color, cg + (tg - cg) * k_color, cb + (tb - cb) * k_color)
            self._current[cid] = cur
            r, g, b = (c * level for c in cur)
            peak = max(r, g, b)
            if peak > 1:
                r, g, b = r / peak, g / peak, b / peak
            frame.append((cid, *(_to_srgb(c) * self.brightness for c in (r, g, b))))
        return frame

    def _run(self):
        client = None
        states = {}
        started = False
        _take_over(self)
        try:
            if self._stop.is_set():
                return
            area = next((a for a in self.bridge.areas() if a["id"] == self.area_id), None)
            if area is None:
                raise HueError(_("entertainmentruimte niet gevonden; kies hem opnieuw in Voorkeuren"))
            if not area["channels"]:
                raise HueError(_("deze entertainmentruimte heeft geen lampen"))
            states = self.bridge.light_states(area["lights"])
            self.mapper = ColorMapper(area["channels"])
            self.bridge.clip("PUT", f"entertainment_configuration/{self.area_id}", {"action": "start"})
            started = True
            client = DtlsPskClient(self.bridge.ip, STREAM_PORT, self.bridge.app_key, self.bridge.client_key)
            self.running = True
            print(f"Gelei: Hue-stream gestart ({self.mode}, {area['name']}, {len(area['channels'])} kanalen"
                  f"{', met geluid' if self.use_audio else ''})", file=sys.stderr)
            seq = 0
            last = time.monotonic()
            period = 1 / SEND_HZ
            while not self._stop.is_set():
                now = time.monotonic()
                dt, last = now - last, now
                if self.use_audio:
                    self._apply_audio(now)
                client.send(stream_message(self.area_id, seq, self._frame(area, dt)))
                seq += 1
                self._stop.wait(max(0.0, period - (time.monotonic() - now)))
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, HueError):
                traceback.print_exc()
            print("Gelei: Hue-stream:", e, file=sys.stderr)
            self.error = str(e)
            if self.on_error and not self._stop.is_set():
                self.on_error(str(e))
        finally:
            self.running = False
            if client is not None:
                client.close()
            if started:
                try:
                    self.bridge.clip("PUT", f"entertainment_configuration/{self.area_id}", {"action": "stop"})
                except Exception as e:  # noqa: BLE001
                    print("Gelei: Hue-stream stoppen:", e, file=sys.stderr)
            if states:
                time.sleep(0.3)   # de bridge eerst de sessie laten afronden
                self.bridge.restore(states)
            _release(self)
            print("Gelei: Hue-stream gestopt", file=sys.stderr)


def test_colors(config, seconds=4.5):
    """Korte test: rood, groen, blauw en wit over alle lampen. Blokkerend."""
    sync = HueSync(config)
    sync.fixed = True
    sync.tau = 0.15
    sync.use_audio = False
    sync.start()
    for color in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)):
        deadline = time.monotonic() + seconds / 4
        while time.monotonic() < deadline:
            if sync.mapper is not None:
                with sync._lock:
                    for cid, *_pos in sync.mapper.channels:
                        sync._target[cid] = color
            if not sync._thread.is_alive():
                break
            time.sleep(0.05)
    sync.stop()
    sync._thread.join(timeout=10)
    return sync
