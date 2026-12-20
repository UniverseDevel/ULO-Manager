#!/usr/bin/env python3
"""
mistnet/ble/gatt.py - connect to the ULO over BLE and dump its GATT table.

Locates the device by NAME (the BLE address is random/rotating), connects, and
prints every service, characteristic, its properties, and the current value of
readable characteristics. This is READ-ONLY: it reads values and (with --watch)
subscribes to notifications. It never writes application data to the device.

The ULO provisioning service is:
    a3ceb858-9de1-11e7-abc4-cec278b6b50a
Its characteristics carry ASCII values (e.g. version char reads b'13'). The
field->UUID mapping (which char is SSID / password / connect-trigger) must come
from the com.ulo.camera APK before any write is attempted.

Usage (from mistnet/ble on a BLE-capable host):
    python gatt.py                 # find "ulo", dump
    python gatt.py ulo_XXXX        # replace ulo_XXXX with the advertised name
    python gatt.py ulo --watch 60  # dump, then watch notifications for 60s

WinRT note: Windows cannot connect to a bare MAC string; the device must be
discovered in the same session first. This script always scans then connects to
the discovered object, which avoids BleakDeviceNotFoundError.

Requires: bleak
"""
import asyncio
import sys

from bleak import BleakClient, BleakScanner

PROV_SERVICE = "a3ceb858-9de1-11e7-abc4-cec278b6b50a"

# UUID -> (short name, role) decoded from the com.ulo.camera APK
# (BluetoothLeService.onBLEServiceDiscovered + WifiSsidActivity/BluetoothFragment).
# All values are ASCII/UTF-8 plaintext; writes are a single setValue(getBytes()).
CHAR_MAP = {
    # provisioning service
    "a3ceb858-9de1-11e7-abc4-cec278b6b50a": ("service", "ULO provisioning service"),
    # --- the WiFi provisioning path ---
    "7e321084-9e01-11e7-abc4-cec278b6b50a": ("ssid", "WRITE: WiFi SSID (plaintext)"),
    "85dd749a-9e01-11e7-abc4-cec278b6b50a": ("pwd", "WRITE: WiFi password (plaintext)"),
    "50262240-d9af-11e7-9296-cec278b6b50a": ("timezone", "WRITE: timezone (app sends before SSID)"),
    "838c518a-3eff-11e8-b467-0ed5f89f718b": ("userToken", "WRITE: user token (app account)"),
    "838c4f14-3eff-11e8-b467-0ed5f89f718b": ("deviceToken", "device token"),
    # --- read / notify back-channels ---
    "69a13270-0cb1-11e8-ba89-0ed5f89f718b": ("wifiList", "NOTIFY: scan results, '**end**' terminated"),
    "90b2d87e-9e01-11e7-abc4-cec278b6b50a": ("ip", "NOTIFY: camera IP after it joins WiFi"),
    "01f2416e-75d9-11e8-adc0-fa7ae01bbebc": ("appVersion", "READ: firmware APK version (e.g. '13')"),
    # --- status flags (ASCII '00'/'01') ---
    "838c482a-3eff-11e8-b467-0ed5f89f718b": ("internetStatus", "status flag: internet reachable"),
    "d006b82c-493e-11e8-842f-0ed5f89f718b": ("configurationStatus", "status flag: configured"),
    "22005854-7856-11e8-adc0-fa7ae01bbebc": ("fotaStatus", "status flag: FOTA"),
    "ed3aab2e-9614-11e8-9eb6-529269fb1459": ("checkDeviceToken", "status flag: device-token check"),
    "7fda2cf4-4140-11e8-842f-0ed5f89f718b": ("nodeResponse", "node response"),
    # --- aux (bound outside onBLEServiceDiscovered) ---
    "ae6cbefe-9de1-11e7-abc4-cec278b6b50a": ("search", "search/scan trigger (startSearching)"),
    "c2dda86c-6b92-487d-9823-d77a61d81c40": ("language", "WRITE: language after timezone, before WiFi SSID"),
    # --- standard GATT (generic access/attribute) ---
    "00002a00-0000-1000-8000-00805f9b34fb": ("gap.deviceName", "standard: device name (e.g. 'ulo_XXXX')"),
    "00002a01-0000-1000-8000-00805f9b34fb": ("gap.appearance", "standard: appearance"),
    "00002aa6-0000-1000-8000-00805f9b34fb": ("gap.carFlag", "standard: central address resolution"),
    "00002a05-0000-1000-8000-00805f9b34fb": ("gatt.svcChanged", "standard: service changed"),
}


def _label(uuid: str) -> str:
    name, role = CHAR_MAP.get(uuid.lower(), ("?", "unknown"))
    return f"{name:<20} {role}"


def _parse_args() -> tuple[str, int, str]:
    target = "ulo"
    watch = 0
    address = ""
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--watch":
            watch = int(args[i + 1]) if i + 1 < len(args) else 30
            i += 2
            continue
        if a == "--address":
            address = args[i + 1] if i + 1 < len(args) else ""
            i += 2
            continue
        target = a
        i += 1
    return target, watch, address


async def _find(target: str, address: str = ""):
    """Find exactly one device; refuse to guess if several match."""
    print(f"scanning for {'address ' + address if address else repr(target)} ...")
    devs = await BleakScanner.discover(timeout=12, return_adv=True)
    matches = []
    for d, adv in devs.values():
        if address:
            if d.address.lower() == address.lower():
                matches.append((d, adv))
        elif target.lower() in d.address.lower() or (d.name and target.lower() in d.name.lower()):
            matches.append((d, adv))

    if len(matches) > 1 and not address:
        exact = [m for m in matches if m[0].name and m[0].name.lower() == target.lower()]
        if len(exact) == 1:
            matches = exact
    if len(matches) > 1:
        print(f"AMBIGUOUS: {len(matches)} devices match — specify one with the full name or --address:")
        for d, adv in sorted(matches, key=lambda x: x[1].rssi, reverse=True):
            print(f"  {d.address}  rssi={adv.rssi:>4}  {d.name or '(no name)'}")
        return None
    if not matches:
        return None
    d, adv = matches[0]
    print(f"found: {d.address}  {d.name}  rssi={adv.rssi}")
    return d


async def main() -> None:
    target, watch, address = _parse_args()
    dev = await _find(target, address)
    if dev is None:
        print("no single target selected (not found, or ambiguous)")
        return

    async with BleakClient(dev, timeout=30) as client:
        print("connected:", client.is_connected)
        notify_chars = []
        for svc in client.services:
            tag = "  <-- PROVISIONING" if svc.uuid.lower() == PROV_SERVICE else ""
            print(f"\n[service] {svc.uuid}  {_label(svc.uuid)}{tag}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                print(f"  [char] {ch.uuid}")
                print(f"         {_label(ch.uuid)}  props={props}")
                if "notify" in ch.properties:
                    notify_chars.append(ch)
                if "read" in ch.properties:
                    try:
                        val = await client.read_gatt_char(ch.uuid)
                        print(f"         value={val!r}")
                    except Exception as e:  # noqa: BLE001
                        print(f"         read failed: {e}")

        if watch > 0:
            print(f"\n--- watching {len(notify_chars)} notify chars for {watch}s ---")
            print("    (poke the device via the ULO app now to capture its writes/notifications)")

            def _cb(uuid):
                def handler(_sender, data: bytearray):
                    print(f"  NOTIFY {uuid}  [{_label(uuid)}]  {data!r}")
                return handler

            for ch in notify_chars:
                try:
                    await client.start_notify(ch.uuid, _cb(ch.uuid))
                except Exception as e:  # noqa: BLE001
                    print(f"  could not subscribe {ch.uuid}: {e}")
            await asyncio.sleep(watch)


if __name__ == "__main__":
    asyncio.run(main())
