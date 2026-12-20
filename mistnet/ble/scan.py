#!/usr/bin/env python3
"""
mistnet/ble/scan.py - list nearby BLE devices, strongest signal first.

Standalone diagnostic: find the ULO's current (randomised) BLE address and
confirm it is advertising before trying to connect. The ULO uses a private/
random BLE address that rotates and does NOT match the sticker MAC, so always
locate it by NAME (default filter "ulo"), never by a hard-coded address.

Usage (from mistnet/ble on a BLE-capable host):
    python scan.py        # list everything
    python scan.py ulo    # only names containing "ulo"

Requires: bleak
"""
import asyncio
import sys

from bleak import BleakScanner

FILTER = sys.argv[1].lower() if len(sys.argv) > 1 else None


async def main() -> None:
    print(f"scanning ({'filter=' + FILTER if FILTER else 'all'}) ...")
    devs = await BleakScanner.discover(timeout=12, return_adv=True)
    rows = sorted(devs.values(), key=lambda x: x[1].rssi, reverse=True)
    for d, adv in rows:
        name = d.name or "(no name)"
        if FILTER and FILTER not in d.address.lower() and FILTER not in name.lower():
            continue
        print(f"{d.address}  rssi={adv.rssi:>4}  {name}")
        for u in adv.service_uuids:
            print(f"        svc {u}")


if __name__ == "__main__":
    asyncio.run(main())
