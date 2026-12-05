# Test tools

Standalone scripts for testing Gelei without real hardware or without changing anything on the
server. They are not part of the app and are not installed. Run them from the folder they are in.

Scripts that play a specific movie or episode read its Jellyfin item id from the
`GELEI_TEST_ITEM` environment variable (find it in the Jellyfin web UI URL, `…/details?id=…`).

## Driving the app and taking screenshots (`uitest_basis.py`)

Starts Gelei from source, runs steps with `GLib.timeout_add` and takes screenshots.

- Uses the test config in `~/.config/gelei` (or `XDG_CONFIG_HOME=…` for a separate copy).
- `secretstore.store` is disabled, so tests never write anything to the keyring.
- Copy the file and replace the steps at the bottom with what you want to test.

## Philips Hue without a real bridge (`hue/`)

1. **Certificate for the fake bridge** (once):
   ```sh
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
     -keyout key.pem -out cert.pem -days 30 -subj "/CN=001788fffe123456"
   ```
2. **Fake bridge** (CLIP v2 over HTTPS; "button pressed" on the 3rd pairing attempt; one
   entertainment area with three lights left, top-center and right; logs start, stop and
   restore of the lights):
   ```sh
   python3 fakebridge.py 18443 bridge.log &
   ```
3. **Streaming side** (DTLS-PSK on UDP 2100). Keep stdin open, otherwise s_server stops right away:
   ```sh
   sleep 120 | openssl s_server -dtls1_2 -accept 127.0.0.1:2100 -nocert \
     -psk 00112233445566778899aabbccddeeff -psk_identity test-app-key \
     -cipher PSK-AES128-GCM-SHA256 -naccept 3 -quiet > stream.bin
   ```
4. **Point Gelei at the fake bridge:** set `hue.HTTPS_PORT = 18443` in the test script and
   `"hue": {"ip": "127.0.0.1", …}` in the config.
5. **Analysis:**
   - `decode_stream.py stream.bin`: which colors the lights received.
   - `smooth_metric.py stream.bin`: how jittery it was (jump per 20 ms).
   - `palettes.py out.png [album name …]`: album colors and light colors of a few covers side by side.

## Measuring audio/video sync (`sync/`)

Compares the *content* (brightness per frame and audio energy) with the original file using
cross-correlation. This shows whether the server or the client is drifting.

- **Original:** `ref_extract.py START LEN` fetches the original via HTTP Range (read-only).
  - HEVC: decode with `dec265` from codecs-extra, then `lumastream.py`.
  - Audio: only the AC-3 core of E-AC3, with `a52dec`.
- **Server transcode:** `trans_fetch.py` + `trans_decode.py` + `compare.py`.
- **In the app:**
  - `e2e.py` records what the sinks receive (`START=…`, actions such as `seek10`, `pause,play`).
  - `e2e_cmp3.py e2e.json 2000` compares per time window with the original.
  - Use windows of at least 20 s: short chunks (`blocks.py`) are too unreliable.
