# Bemfa bridge: control the holder from XiaoAI / Mi Home

No Xiaomi developer account is involved:

```
XiaoAI / Mi Home → Mi cloud → Bemfa (MQTT) → tools/bemfa_bridge.py → BLE → holder
```

Mi Home shows a **switch** (optionally a **sensor** for state), not a "sterilizer".
Background and limits: [mi-home.en.md](mi-home.en.md) §5.1.

---

## 1. Bemfa: key and topic

1. Log in at <https://cloud.bemfa.com> and copy the **private key** (it behaves like a password).
2. Create a topic; the last three characters pick the Mi Home category:
   - `shajun006` → switch (what we need)
   - `shajun004` → sensor (optional, for state)

> The console also offers `010`–`024` (`013` air purifier, `023` ventilator, ...), but the
> official XiaoAI/Mi Home page only promises `001`–`009` and says anything else becomes a plain
> node that is **not** synced to Mi Home. Whether `010+` shows up in a newer app is an experiment;
> even if it does, the extra fields buy nothing here — a manual run is a fixed 180 s with no fan
> speed or mode to map. Get the link working with `006` first. The bridge accepts both `on`/`off`
> strings and JSON such as `{"on": true}`, so switching to `013` later only changes `--topic`.
3. MQTT: `bemfa.com`, plain port `9501` (TLS `9503`); **the client id is the private key**,
   username/password empty.

## 2. Mi Home: bind the Bemfa account

1. Mi Home → My → Other platform devices → Add → 巴法 → log in with the Bemfa account.
2. The device syncs automatically as a switch named after the topic.
3. **Before wiring anything**, toggle it in Mi Home or ask XiaoAI to turn it on — this proves the
   account link. The Bemfa console can also push `on` / `off` by hand.

> Mi Home caches the device name; if you rename the topic, unbind and rebind.

## 3. Host: run the bridge

The bridge needs an always-on host **within BLE range** (10 m) of the holder: a Raspberry Pi,
NAS, old laptop or mini PC. A phone does not work — a browser page cannot keep an MQTT
connection or control BLE in the background.

```bash
pip install "paho-mqtt>=2" "bleak>=3,<4"

BEMFA_KEY=<private key> python tools/bemfa_bridge.py \
  --topic shajun006 \
  --sensor-topic shajun004 \
  --address AA:BB:CC:DD:EE:FF     # optional, but more reliable
```

Without `--address` it scans for the `QUANGE` / `Hi-` / `kHID` prefixes, like the web page.

### Verify in two steps

```bash
# BLE only: no MQTT, start one run
python tools/bemfa_bridge.py --once on

# MQTT only: pretend to be the bridge without touching BLE; toggle in Mi Home and watch
BEMFA_KEY=<key> python tools/bemfa_bridge.py --topic shajun006 --dry-run
```

Then drop `--dry-run` for the real bridge.

### Run as a service (systemd)

```ini
# /etc/systemd/system/quange-bemfa.service
[Unit]
Description=QUANGE BLE <-> Bemfa bridge
After=bluetooth.target network-online.target

[Service]
Environment=BEMFA_KEY=<private key>
ExecStart=/usr/bin/python3 /home/pi/QUANGE-Controller/tools/bemfa_bridge.py \
  --topic shajun006 --sensor-topic shajun004 --address AA:BB:CC:DD:EE:FF
Restart=always
RestartSec=5
User=pi

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now quange-bemfa
journalctl -u quange-bemfa -f
```

## 4. Behaviour and limits

| Item | Notes |
| --- | --- |
| `on` | start one sterilization run (`DB 02 04 01`) |
| `off` | stop (`DB 02 04 00`) |
| Latency | one scan + connect per command, typically 5–15 s; fails while a phone holds the link |
| State | after a successful command the bridge writes `on`/`off` to `shajun006/up`; add `--poll 300` to re-read the device every 5 min |
| Sensor | the `004` topic borrows only the switch field (`##on` / `##off`); the display may look odd — optional |
| Local schedule | the holder's own four slots keep running; the bridge is not involved |
| Logs / battery | not read; battery only comes with `--poll` |
| Exclusivity | the holder stops advertising while connected: the web app and the bridge cannot both control it |

## 5. Security and privacy

- The Bemfa key is a password: keep it out of the repo (environment or `EnvironmentFile=`).
- `9501` is plain MQTT; use `--port 9503` for TLS.
- Every command crosses the Mi cloud and Bemfa. If that is unacceptable, use the local routes in
  [mi-home.en.md](mi-home.en.md) §5.1 (C/D).

## 6. Troubleshooting

| Symptom | Fix |
| --- | --- |
| No switch in Mi Home | re-sync under Other platform devices → 巴法; check the topic ends in `006` |
| Tapping does nothing and no `[RX]` | check key/topic; run `--dry-run` first to prove MQTT |
| `[RX]` arrives but the device does nothing | look for `[!] write failed`; verify BLE alone with `--once on` |
| Intermittent | host too far, or a phone holds the link; pin `--address` and move closer |
| Mi Home state goes stale | that is the default (only after commands); use `--poll 300` or accept it |
