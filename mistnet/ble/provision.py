#!/usr/bin/env python3
"""
mistnet/ble/provision.py - get a factory-reset ULO back online and owned.

Two steps, each behind its own explicit flag:

  1. --write        WiFi provisioning over BLE. Replicates the app's GATT write
                    sequence, bypassing the app's "admin mode" UX gate (which is
                    app-side only; the camera accepts the writes regardless). The
                    camera joins WiFi and reports its new IP on the 'ip' notify.

  2. --create-admin Create the admin account over HTTP (POST /api/v1/admin,
                    unauthenticated; 422 indicates rejection). After a
                    factory reset hasAdmin=false, so the old creds are dead and a
                    new admin must be bootstrapped before the HTTP API is usable.

Run both together for end-to-end recovery, or --create-admin alone if the camera
is already on the network (uses [camera].host / --host; no BLE needed).

With NO action flag it is a DRY RUN: connects over BLE, reads state, prints the
WiFi sequence it WOULD write (password redacted), and exits.

All credentials come from config.toml (git-ignored); none are ever printed:
    [wifi]
    ssid       = "YourNetwork"
    password   = "..."          # WiFi PSK
    timezone   = ""             # optional, only with --extras
    user_token = ""             # optional, only with --extras
    [camera]
    host       = "CAMERA_IP"       # fallback target for --create-admin
    user       = "you@example.com" # admin LOGIN name = the email
    password   = "..."             # admin password
    name       = "Admin"           # optional display name
    email      = ""                # optional; defaults to [camera].user

Usage (from mistnet/ble):
    python provision.py                                    # dry-run preview
    python provision.py --write                            # WiFi only
    python provision.py --create-admin                     # admin only (camera already online)
    python provision.py --write --create-admin --watch 45  # full recovery

Requires: Python 3.11+ (tomllib). Only BLE operations require bleak.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bleak import BleakClient

# provisioning characteristic UUIDs (see ble/README.md)
SSID_UUID = "7e321084-9e01-11e7-abc4-cec278b6b50a"
PWD_UUID = "85dd749a-9e01-11e7-abc4-cec278b6b50a"
TIMEZONE_UUID = "50262240-d9af-11e7-9296-cec278b6b50a"
USERTOKEN_UUID = "838c518a-3eff-11e8-b467-0ed5f89f718b"
APPVERSION_UUID = "01f2416e-75d9-11e8-adc0-fa7ae01bbebc"
IP_UUID = "90b2d87e-9e01-11e7-abc4-cec278b6b50a"
INTERNET_STATUS_UUID = "838c482a-3eff-11e8-b467-0ed5f89f718b"
CONFIG_STATUS_UUID = "d006b82c-493e-11e8-842f-0ed5f89f718b"
WIFILIST_UUID = "69a13270-0cb1-11e8-ba89-0ed5f89f718b"

WATCH_UUIDS = {
    IP_UUID: "ip",
    INTERNET_STATUS_UUID: "internetStatus",
    CONFIG_STATUS_UUID: "configurationStatus",
    WIFILIST_UUID: "wifiList",
}

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


# ----------------------------------------------------------------------------- config
def load_config(config_path: Path) -> dict:
    if not config_path.is_file():
        sys.exit(f"config not found: {config_path}")
    with open(config_path, "rb") as f:
        return tomllib.load(f)


def admin_creds(camera: dict) -> tuple[str, str, str]:
    """(email, password, name) for admin creation; email defaults to [camera].user."""
    email = camera.get("email") or camera.get("user")
    password = camera.get("password")
    name = camera.get("name") or "Admin"
    if not email or not password:
        sys.exit("[camera] needs user/email + password in config.toml for --create-admin")
    return email, password, name


# ----------------------------------------------------------------------------- BLE
async def find_device(name: str, timeout: int, address: str | None = None):
    """Find exactly one target. Refuses to guess if more than one matches."""
    from bleak import BleakScanner

    print(f"scanning for {'address ' + address if address else repr(name)} ...")
    devs = await BleakScanner.discover(timeout=timeout, return_adv=True)

    matches = []
    for d, adv in devs.values():
        if address:
            if d.address.lower() == address.lower():
                matches.append((d, adv))
        elif name.lower() in d.address.lower() or (d.name and name.lower() in d.name.lower()):
            matches.append((d, adv))

    if not matches:
        return None

    if len(matches) > 1 and not address:
        exact = [m for m in matches if m[0].name and m[0].name.lower() == name.lower()]
        if len(exact) == 1:
            matches = exact

    if len(matches) > 1:
        print(f"\nAMBIGUOUS: {len(matches)} devices match — refusing to guess which to provision:")
        for d, adv in sorted(matches, key=lambda x: x[1].rssi, reverse=True):
            print(f"  {d.address}  rssi={adv.rssi:>4}  {d.name or '(no name)'}")
        print("\nRe-run targeting ONE of them, e.g.:")
        print(f"  --name {matches[0][0].name!r}        (exact advertised name)")
        print(f"  --address {matches[0][0].address}   (exact BLE address this scan)")
        sys.exit("aborted: multiple matches")

    d, adv = matches[0]
    print(f"found: {d.address}  {d.name}  rssi={adv.rssi}")
    return d


async def _write(client: BleakClient, uuid: str, value: str, label: str, *, secret: bool = False) -> None:
    shown = "<redacted>" if secret else repr(value)
    print(f"  write {label:<10} ({uuid})  <- {shown}")
    await client.write_gatt_char(uuid, value.encode("utf-8"), response=True)
    await asyncio.sleep(1.0)  # let the device process + fire its write-complete path


async def ble_provision(args, wifi: dict) -> str | None:
    """Do the BLE WiFi write (or dry-run preview). Returns the learned IP, if any."""
    from bleak import BleakClient

    ssid = wifi.get("ssid")
    password = wifi.get("password")
    if not ssid or not password:
        sys.exit("[wifi] ssid and password must be set in config.toml")

    dev = await find_device(args.name, args.timeout, args.address)
    if dev is None:
        sys.exit("target not found in scan (is it powered and close?)")

    learned_ip: str | None = None

    async with BleakClient(dev, timeout=30) as client:
        print("connected:", client.is_connected)
        try:
            ver = await client.read_gatt_char(APPVERSION_UUID)
            print(f"  appVersion = {ver!r}")
        except Exception as e:  # noqa: BLE001
            print(f"  appVersion read failed: {e}")

        plan = []
        if args.extras and wifi.get("timezone"):
            plan.append(("timezone", TIMEZONE_UUID, wifi["timezone"], False))
        if args.extras and wifi.get("user_token"):
            plan.append(("userToken", USERTOKEN_UUID, wifi["user_token"], False))
        plan.append(("ssid", SSID_UUID, ssid, False))
        plan.append(("password", PWD_UUID, password, True))

        if not args.write:
            print("\nDRY RUN (no --write). Planned WiFi sequence:")
            for label, uuid, value, secret in plan:
                shown = "<redacted>" if secret else repr(value)
                print(f"  would write {label:<10} ({uuid})  <- {shown}")
            print("\nRe-run with --write to actually provision WiFi.")
            return None

        ip_box = {"ip": None}

        def make_cb(nm):
            def cb(_sender, data: bytearray):
                text = data.decode("utf-8", "replace")
                print(f"  NOTIFY {nm}: {data!r}")
                if nm == "ip" and text.strip() and text.count(".") == 3:
                    ip_box["ip"] = text.strip()
            return cb

        for uuid, nm in WATCH_UUIDS.items():
            try:
                await client.start_notify(uuid, make_cb(nm))
            except Exception as e:  # noqa: BLE001
                print(f"  (could not subscribe {nm}: {e})")

        print("\nWRITING provisioning sequence:")
        for label, uuid, value, secret in plan:
            await _write(client, uuid, value, label, secret=secret)

        print(f"\nwatching ip / status for {args.watch}s (camera should join WiFi)...")
        await asyncio.sleep(args.watch)
        learned_ip = ip_box["ip"]
        if learned_ip:
            print(f"camera reported IP: {learned_ip}")
        else:
            print("no IP captured from the 'ip' notify (will fall back to [camera].host)")

    return learned_ip


# ----------------------------------------------------------------------------- HTTP admin
def _http_json(method: str, url: str, body: dict | None, timeout: float = 8.0) -> tuple[int, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")  # no charset param (camera 415s on it)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _validation_detail(body: str, password: str, email: str) -> str:
    try:
        error = json.loads(body)
    except ValueError:
        error = body
    if isinstance(error, dict):
        for key in ("message", "detail", "error", "errors", "reason", "code"):
            if error.get(key):
                error = error[key]
                break
        else:
            return "No recognized error detail."
    if not error:
        return "No error detail returned."
    text = error if isinstance(error, str) else json.dumps(error, ensure_ascii=False)
    for value in (password, email):
        if value:
            text = text.replace(json.dumps(value, ensure_ascii=False)[1:-1], "<redacted>")
            text = text.replace(value, "<redacted>")
    return repr(text[:400])


def create_admin(ip: str, port: int, email: str, password: str, name: str) -> None:
    base = f"http://{ip}:{port}/api/v1"

    # check current state first (no auth)
    code, body = _http_json("GET", f"{base}/state", None)
    if code != 200:
        sys.exit(f"GET /state returned HTTP {code}; admin creation cancelled.")
    try:
        st = json.loads(body)
    except ValueError:
        sys.exit("Invalid JSON from /state; admin creation cancelled.")
    if not isinstance(st, dict) or st.get("hasAdmin") is not False:
        sys.exit("Camera did not confirm hasAdmin=false; admin creation cancelled.")

    payload = {
        "account": "admin",
        "name": name,
        "email": email,
        "password": password,
        "pushSpy": False,
        "pushAlert": False,
        "emailSpy": False,
        "emailAlert": False,
        "notifications": [{"object": "movement", "enabledInSpy": False, "enabledInAlert": False}],
    }
    print(f"  POST {base}/admin  (account=admin)")
    code, body = _http_json("POST", f"{base}/admin", payload)
    if code == 422:
        sys.exit(f"HTTP 422: admin creation rejected. Camera: {_validation_detail(body, password, email)}")
    if code not in (200, 201):
        sys.exit(f"Admin creation failed (HTTP {code}).")

    # verify
    code, body = _http_json("GET", f"{base}/state", None)
    try:
        state = json.loads(body) if code == 200 else None
    except ValueError:
        state = None
    if not isinstance(state, dict) or state.get("hasAdmin") is not True:
        sys.exit("Admin request accepted, but creation could not be verified.")
    print("  Admin creation verified (hasAdmin=true).")
    print(f"  login now with email {email!r} (password from config) via /api/v1/login.")


# ----------------------------------------------------------------------------- main
async def run(args) -> None:
    cfg = load_config(Path(args.config))
    wifi = cfg.get("wifi", {})
    camera = cfg.get("camera", {})

    # BLE phase: for --write, and for the default dry-run preview.
    # Skipped when only creating the admin on an already-online camera.
    learned_ip = None
    if args.write or not args.create_admin:
        learned_ip = await ble_provision(args, wifi)

    # HTTP admin phase
    if args.create_admin:
        email, password, name = admin_creds(camera)
        target = args.host or learned_ip or camera.get("host")
        if not target:
            sys.exit("no target IP for --create-admin (set [camera].host, pass --host, or run with --write)")
        print(f"\ncreating admin on {target}:{args.port} ...")
        create_admin(target, args.port, email, password, name)


def main() -> None:
    ap = argparse.ArgumentParser(description="Provision ULO WiFi over BLE and/or bootstrap its admin account.")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="path to config.toml (default: ../config.toml)")
    ap.add_argument("--name", default="ulo", help="BLE name substring (default: ulo); full name e.g. 'ulo_XXXX' disambiguates")
    ap.add_argument("--address", default=None, help="exact BLE address (overrides --name); ULO address is random/rotating")
    ap.add_argument("--timeout", type=int, default=12, help="BLE scan timeout seconds")
    ap.add_argument("--write", action="store_true", help="actually write WiFi over BLE (default is dry-run preview)")
    ap.add_argument("--extras", action="store_true", help="also send timezone/user_token from [wifi]")
    ap.add_argument("--watch", type=int, default=45, help="seconds to watch ip/status after writing")
    ap.add_argument("--create-admin", action="store_true", help="create the admin account over HTTP using [camera] creds")
    ap.add_argument("--host", default=None, help="camera IP for --create-admin (else learned-IP or [camera].host)")
    ap.add_argument("--port", type=int, default=80, help="camera HTTP port (default 80)")
    args = ap.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
