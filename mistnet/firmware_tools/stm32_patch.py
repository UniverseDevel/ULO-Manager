#!/usr/bin/env python3
"""
STM32 firmware patcher for ULO head MCU.

Takes an existing valid firmware image, applies a minimal patch (replaces a
known string to prove the image was modified), and recomputes the CRC-32.

SAFETY NOTES:
- This only touches the head MCU (display, LEDs, sensors)
- The Android/network side is UNAFFECTED by head firmware changes
- A bad head image bricks the display — NOT the whole device
- The original firmware can always be re-flashed via the same FOTA path
- Keep the original .bin as your recovery image

WHAT THIS CANNOT DO:
- Enable SSH/ADB (those live on the APQ/Android side)
- Give network access (the MCU has no network stack)
- Access the filesystem (different processor entirely)

WHAT THIS CAN DO:
- Prove the FOTA flash path works end-to-end
- Modify display behaviour (e.g., show custom animations)
- Change sensor thresholds
- Alter IPC messages sent to the APQ (advanced — could potentially
  trigger APQ behaviours like reboot-to-recovery)
"""

import struct
import sys
import shutil
from pathlib import Path

from stm32_crc import stm32_crc32, verify_image


# Known safe strings in the firmware that can be replaced without breaking code.
# These are log/assert strings in .rodata — changing them proves the image is
# custom but does not alter program flow.
SAFE_PATCH_TARGETS = [
    # The boot banner — changes what appears in diagnostic output
    (b"===== Hello =====", b"===== CUSTOM ===="),
    # An animation name — purely cosmetic
    (b"Animation not found !", b"Anim. not found !!"),
]


def patch_image(input_path: str, output_path: str, patch_index: int = 0) -> bool:
    """
    Apply a safe string patch to the firmware and recompute CRC.

    Returns True if successful.
    """
    input_path = Path(input_path)
    output_path = Path(output_path)

    # Read original
    data = input_path.read_bytes()
    print(f"  Source:       {input_path}")
    print(f"  Size:         {len(data)} bytes")

    # Verify original CRC first
    payload = data[:-4]
    stored_crc = struct.unpack_from("<I", data, len(data) - 4)[0]
    computed_crc = stm32_crc32(payload)
    if stored_crc != computed_crc:
        print(f"  ERROR: Source image CRC is invalid! Refusing to patch.")
        print(f"         Stored=0x{stored_crc:08x}, Computed=0x{computed_crc:08x}")
        return False

    print(f"  Source CRC:   0x{stored_crc:08x} (valid)")

    # Apply patch
    if patch_index >= len(SAFE_PATCH_TARGETS):
        print(f"  ERROR: patch_index {patch_index} out of range (max {len(SAFE_PATCH_TARGETS)-1})")
        return False

    old_bytes, new_bytes = SAFE_PATCH_TARGETS[patch_index]

    if len(new_bytes) != len(old_bytes):
        print(f"  ERROR: Patch strings must be same length (old={len(old_bytes)}, new={len(new_bytes)})")
        return False

    offset = payload.find(old_bytes)
    if offset == -1:
        print(f"  ERROR: Target string not found in image: {old_bytes!r}")
        print(f"         This firmware version may not contain this string.")
        return False

    print(f"  Patch target: {old_bytes!r}")
    print(f"  Patch value:  {new_bytes!r}")
    print(f"  Offset:       0x{offset:08x}")

    # Apply the patch
    patched_payload = bytearray(payload)
    patched_payload[offset:offset + len(new_bytes)] = new_bytes

    # Recompute CRC
    new_crc = stm32_crc32(bytes(patched_payload))
    print(f"  New CRC:      0x{new_crc:08x}")

    # Assemble final image: patched payload + new CRC (little-endian)
    final_image = bytes(patched_payload) + struct.pack("<I", new_crc)

    # Verify size unchanged
    assert len(final_image) == len(data), "Image size changed — this should never happen"

    # Write output
    output_path.write_bytes(final_image)
    print(f"  Output:       {output_path}")
    print(f"  Status:       PATCHED")

    # Verify the output
    print(f"\n  Verifying output...")
    return verify_image(str(output_path))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python stm32_patch.py <input.bin> <output.bin> [patch_index]")
        print()
        print("Creates a minimally modified firmware image with valid CRC-32.")
        print("This proves the flash path works without changing device behaviour.")
        print()
        print("Available patches:")
        for i, (old, new) in enumerate(SAFE_PATCH_TARGETS):
            print(f"  {i}: {old!r} → {new!r}")
        print()
        print("SAFETY: Only modifies display/log strings. Does not alter program flow.")
        print("        The Android/network side is completely unaffected.")
        print("        Keep the original .bin for recovery.")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2]
    patch_idx = int(sys.argv[3]) if len(sys.argv) > 3 else 0

    print()
    if not patch_image(input_file, output_file, patch_idx):
        sys.exit(1)
