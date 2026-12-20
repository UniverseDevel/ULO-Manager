# ULO BLE provisioning

Tools and reference for talking to the ULO camera over Bluetooth Low Energy.

The ULO exposes a GATT provisioning service over BLE. The official app uses it to
hand the camera WiFi credentials during setup. That path is **gated in the app by
"admin mode"** (a UX gate that needs the head's capacitive/position sensors), but
the gate is **app-side only** — the camera's BLE stack accepts connections and
characteristic writes regardless. So WiFi can be provisioned directly over GATT,
bypassing the app, which is useful when the app refuses (e.g. after a factory
reset, or when the head is wedged and its sensors are dead).

> ⚠️ Writing to the camera is a device change. These tools connect read-only by
> default; only `provision.py` writes. Treat any write to a wedged/odd camera as
> potentially state-changing and only run it deliberately.

## Device identity (important)

- The camera advertises a **random/private BLE address** that **rotates** and does
  **not** match the hardware MAC on the sticker. **Locate it by name**, not by a
  hard-coded address.
- The advertised name is normally `ulo_XXXX`, where `XXXX` is the last four hex
  digits of the sticker MAC. A malfunctioning head may advertise a different suffix.
- On Windows (WinRT/bleak) you **cannot connect to a bare MAC string** — the device
  must be discovered in the same session first. The scripts here always scan, then
  connect to the discovered object.

## Tools

| script | purpose | writes to device? |
|--------|---------|-------------------|
| `scan.py` | list nearby BLE devices, strongest first; filter by name | no |
| `gatt.py` | connect, dump the full GATT table, label every char, optional `--watch` to log notifications | no |
| `provision.py` | `--write`: WiFi provisioning over BLE; `--create-admin`: bootstrap the admin over HTTP | **yes** |

Static APK analysis that produced the map below lives in
`../../forensics/ble_apk_dump.py` (androguard disassembly of `com.ulo.camera`).

### Requirements

- Python 3.11+ for `provision.py`. HTTP-only `--create-admin` needs no BLE adapter or `bleak`.
- For Bluetooth operations, an enabled BLE adapter and `bleak` in the active Python environment.

### Run from `mistnet/ble`

```bash
python scan.py ulo             # find it by name and confirm advertising
python gatt.py ulo             # labeled GATT dump
python gatt.py ulo --watch 60  # dump, then log notifications for 60s
```

Keep the camera **powered and close** to the host; weak signal (rssi < ~-85) makes
the connect flaky.

### Targeting one device (multiple ULOs)

`--name` is a **substring** match (default `ulo`), so it can match several cameras.
`gatt.py` and `provision.py` **refuse to guess** when more than one device matches —
they list the matches and stop. Narrow it down with either:

- the **full advertised name**: `python gatt.py ulo_XXXX` or `python provision.py --name ulo_XXXX`
- the **exact BLE address** from `scan.py`: `--address XX:XX:XX:XX:XX:XX`
  (remember the ULO address is random/rotating — re-check it with `scan.py` first).

This matters most for `provision.py --write`: it will never write to an ambiguous
target, so you can't accidentally provision the wrong camera.

## GATT map

Provisioning **service**: `a3ceb858-9de1-11e7-abc4-cec278b6b50a`

`props=` in `gatt.py` lists the BLE operations the camera advertises for each
characteristic. **App role** describes how the Android app uses it. For example,
`ip` can be read directly or watched for notifications. Its `write` property does
not mean the camera accepts a new IP address or applies it to the network.

| Property | What the BLE client can request |
|----------|---------------------------------|
| `read` | Fetch the current value. A successful read can return an empty value. |
| `write` | Send a write request with a response. Acknowledgment does not prove the setting took effect. |
| `notify` | Subscribe to updates sent without an acknowledgment for each update. |
| `indicate` | Subscribe to updates that the client's BLE stack confirms individually. |

### ULO provisioning characteristics

All 15 advertised `notify,read,write` in the live dump (APK `13`). None advertised
`write-without-response`. The dump confirms properties, not that every write works.

| UUID | App field | Properties          | App role |
|------|-----------|---------------------|----------|
| `7e321084-9e01-11e7-abc4-cec278b6b50a` | `ssid` | `notify,read,write` | Write WiFi SSID |
| `85dd749a-9e01-11e7-abc4-cec278b6b50a` | `pwd` | `notify,read,write` | Write WiFi password |
| `50262240-d9af-11e7-9296-cec278b6b50a` | `timezone` | `notify,read,write` | Write timezone before SSID |
| `838c518a-3eff-11e8-b467-0ed5f89f718b` | `userToken` | `notify,read,write` | Write app user token |
| `838c4f14-3eff-11e8-b467-0ed5f89f718b` | `deviceToken` | `notify,read,write` | Device token |
| `ed3aab2e-9614-11e8-9eb6-529269fb1459` | `checkDeviceToken` | `notify,read,write` | Device-token check |
| `69a13270-0cb1-11e8-ba89-0ed5f89f718b` | `wifiList` | `notify,read,write` | Receive scan results until `**end**` |
| `90b2d87e-9e01-11e7-abc4-cec278b6b50a` | `ip` | `notify,read,write` | Receive the camera's IP after it joins WiFi |
| `01f2416e-75d9-11e8-adc0-fa7ae01bbebc` | `appVersion` | `notify,read,write` | Read APK version (`13` on firmware `10.1308`) |
| `838c482a-3eff-11e8-b467-0ed5f89f718b` | `internetStatus` | `notify,read,write` | Internet connectivity flag (`00`/`01`) |
| `d006b82c-493e-11e8-842f-0ed5f89f718b` | `configurationStatus` | `notify,read,write` | Configuration status |
| `22005854-7856-11e8-adc0-fa7ae01bbebc` | `fotaStatus` | `notify,read,write` | Firmware update status |
| `7fda2cf4-4140-11e8-842f-0ed5f89f718b` | `nodeResponse` | `notify,read,write` | Node response |
| `ae6cbefe-9de1-11e7-abc4-cec278b6b50a` | `search` | `notify,read,write` | Search/scan trigger (`startSearching`) |
| `c2dda86c-6b92-487d-9823-d77a61d81c40` | `language` | `notify,read,write` | Write language after timezone, before WiFi SSID |

Provisioning values are ASCII/UTF-8 plaintext. The app uses a single
`setValue(value.getBytes())` without application-level framing or chunking.
It requests an MTU of 64; the negotiated value can differ.

Source of the map: `BluetoothLeService.onBLEServiceDiscovered()` binds each UUID to
its `*_gattCharacterstics` field (string `equalsIgnoreCase` chain); the live values
were confirmed with `gatt.py`.

### Standard Bluetooth characteristics

| Service | UUID (short) | `props=` | Meaning |
|---------|--------------|----------|---------|
| Generic Access (`1800`) | `2a00` | `read` | Device name |
| Generic Access (`1800`) | `2a01` | `read` | Appearance |
| Generic Access (`1800`) | `2aa6` | `read` | Central address resolution |
| Generic Attribute (`1801`) | `2a05` | `indicate` | Service changed |

`gatt.py --watch` subscribes only to characteristics with `notify`, so it skips
the indication-only Service Changed characteristic.

## WiFi provisioning sequence

From the app (`WifiSsidActivity` + `BluetoothFragment$1` write-complete callbacks;
log strings `write timezone done → WRITE language → WRITE SSID → WRITE Password →
Start Getting IP`):

1. (optional) write **timezone** → `50262240`, then language.
2. (optional) write **userToken** → `838c518a`.
3. write **SSID** (plaintext) → `7e321084`.
4. on the SSID write-ack, after a short delay, write **password** (plaintext) → `85dd749a`.
5. the app then subscribes **`ip`** (`90b2d87e`) and watches **`internetStatus`**
   (`838c482a`) / **`configurationStatus`** (`d006b82c`) — when the camera joins the
   network it notifies its new IP and flips the status flags.

**Minimal path to get back online:** SSID then password (steps 3–4). The camera scan
list can be read first from `wifiList` (`69a13270`) up to the `**end**` marker.

## Admin account bootstrap (after a factory reset)

A factory reset sets `hasAdmin:false` and wipes the admin account, so the old
credentials are dead and the HTTP API can't be used until a new admin exists.
The camera's own web app creates it with an **unauthenticated** call:

```
POST http://<ULO_IP>/api/v1/admin          (422 can indicate missing fields)
Content-Type: application/json              (NO charset param, or the camera 415s)
{ "account": "admin", "name": "<display>", "email": "<email>",
  "password": "<password>",
  "pushSpy": false, "pushAlert": false, "emailSpy": false, "emailAlert": false,
  "notifications": [{"object":"movement","enabledInSpy":false,"enabledInAlert":false}] }
```

The **login username is the email**. Afterwards log in via `POST /api/v1/login`
with Basic auth `base64(email:password)`.

`provision.py --create-admin` reads `[camera]` credentials from `config.toml`
(`email` or `user`, `password`, optional `name`). It uses `--host` first, then the IP
learned over BLE during `--write`, then `[camera].host`. Run it
alone (no `--write`) when the camera is already on the network. Source:
`firmware/<ver>/webapp` — `pages/setup/new-admin` + `providers/login.service.ts`
(`createAdmin` → `POST ApiPaths.ADMIN`, `secured:false`).

## Scan-list format

`wifiList` (`69a13270`) streams discovered networks as plaintext entries, terminated
by the literal marker `**end**`. The app filters duplicate entries. `ssid=` is a
diagnostic log label, not a confirmed prefix in the notification data. See the
[APK findings](../../docs/ACCESS_RESEARCH.md#bluetooth-gatt-service).

## Secrets

The WiFi SSID and password are secrets: never hardcode them here or log them.
`provision.py` reads them from the git-ignored `../config.toml` (`[wifi]` section)
and masks the WiFi password, but prints the SSID even in previews. Treat GATT
dumps, notifications and console output as sensitive.
