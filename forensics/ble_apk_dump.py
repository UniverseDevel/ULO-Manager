#!/usr/bin/env python3
"""
forensics/ble_apk_dump.py - static dump of the ULO app's BLE/provisioning code.

READ-ONLY static analysis of the com.ulo.camera APK with androguard. It never
executes the APK; it only parses the DEX and disassembles selected classes so we
can map each GATT characteristic UUID to its role (SSID / password / Rx-write /
Tx-notify / status) and read the provisioning write sequence.

Usage (from forensics with androguard installed):
    python -I ble_apk_dump.py <path-to.apk> <output.txt>
"""
import sys

from androguard.misc import AnalyzeAPK

# the 16 characteristic UUIDs + service UUID captured from the live device
UUIDS = [
    "a3ceb858-9de1-11e7-abc4-cec278b6b50a",  # provisioning service
    "ae6cbefe-9de1-11e7-abc4-cec278b6b50a",
    "7e321084-9e01-11e7-abc4-cec278b6b50a",
    "85dd749a-9e01-11e7-abc4-cec278b6b50a",
    "90b2d87e-9e01-11e7-abc4-cec278b6b50a",
    "50262240-d9af-11e7-9296-cec278b6b50a",
    "c2dda86c-6b92-487d-9823-d77a61d81c40",
    "69a13270-0cb1-11e8-ba89-0ed5f89f718b",
    "01f2416e-75d9-11e8-adc0-fa7ae01bbebc",
    "838c4f14-3eff-11e8-b467-0ed5f89f718b",
    "838c482a-3eff-11e8-b467-0ed5f89f718b",
    "d006b82c-493e-11e8-842f-0ed5f89f718b",
    "838c518a-3eff-11e8-b467-0ed5f89f718b",
    "7fda2cf4-4140-11e8-842f-0ed5f89f718b",
    "22005854-7856-11e8-adc0-fa7ae01bbebc",
    "ed3aab2e-9614-11e8-9eb6-529269fb1459",
]

# class-name substrings worth disassembling in full
TARGET_SUBSTRINGS = (
    "ble/BluetoothLeService",
    "BluetoothPresenter",
    "BluetoothFragment",
    "BleDeviceListActivity",
    "WifiSsidActivity",
    "PasswordUtils",
    "Provision",
    "IBluetoothResponse",
    "IBluetoothView",
    "BluetoothConnectionStateInterface",
)


def main() -> None:
    apk_path, out_path = sys.argv[1], sys.argv[2]
    print(f"analyzing {apk_path} ...", file=sys.stderr)
    a, d, dx = AnalyzeAPK(apk_path)
    dexes = d if isinstance(d, list) else [d]

    out = open(out_path, "w", encoding="utf-8")
    real_stdout = sys.stdout
    sys.stdout = out
    try:
        # ---- section 1: every method that references each UUID string ----
        print("=" * 70)
        print("UUID string xrefs (which method uses each UUID constant)")
        print("=" * 70)
        for u in UUIDS:
            print(f"\n--- {u} ---")
            try:
                for sa in dx.find_strings("^" + u + "$"):
                    for ref in sa.get_xref_from():
                        # ref is typically (ClassAnalysis, MethodAnalysis) or similar
                        try:
                            cls, meth = ref[0], ref[1]
                            print(f"   used in: {cls.name} -> {meth.name}{meth.descriptor}")
                        except Exception:
                            print(f"   used in: {ref}")
            except Exception as e:  # noqa: BLE001
                print(f"   (xref lookup failed: {e})")

        # ---- section 2: full disassembly of the BLE/provisioning classes ----
        print("\n\n" + "=" * 70)
        print("Disassembly of BLE / provisioning classes")
        print("=" * 70)
        for dex in dexes:
            for cls in dex.get_classes():
                name = cls.get_name()  # e.g. Lcom/ulo/camera/ble/BluetoothLeService;
                if not any(s in name for s in TARGET_SUBSTRINGS):
                    continue
                print("\n\n" + "#" * 70)
                print(f"# CLASS {name}")
                print("#" * 70)
                for m in cls.get_methods():
                    try:
                        m.show()  # androguard's own disassembly, with resolved refs
                    except Exception as e:  # noqa: BLE001
                        print(f"   (could not show {m.get_name()}: {e})")
    finally:
        sys.stdout = real_stdout
        out.close()
    print(f"done -> {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
