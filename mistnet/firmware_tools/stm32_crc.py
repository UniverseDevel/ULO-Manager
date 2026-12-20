#!/usr/bin/env python3
"""
STM32 hardware CRC-32 computation.

The ULO head MCU uses the STM32 hardware CRC unit:
  - Polynomial: 0x04C11DB7 (standard CRC-32, but NOT bit-reflected)
  - Initial value: 0xFFFFFFFF
  - Input: 32-bit words, big-endian byte order within each word
  - No final XOR, no reflection

This matches the value stored as the last 4 bytes of every head firmware image.
"""

import struct


def stm32_crc32(data: bytes) -> int:
    """Compute STM32 hardware CRC-32 over data (must be 4-byte aligned)."""
    if len(data) % 4 != 0:
        raise ValueError(f"Data length {len(data)} is not 4-byte aligned")

    crc = 0xFFFFFFFF
    poly = 0x04C11DB7

    for offset in range(0, len(data), 4):
        # STM32 CRC unit reads 32-bit words as little-endian from memory,
        # then feeds them MSB-first into the shift register
        word = struct.unpack_from("<I", data, offset)[0]
        crc ^= word
        for _ in range(32):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ poly) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF

    return crc


def verify_image(path: str) -> bool:
    """Verify that an image's trailing CRC matches its content."""
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 8 or len(data) % 4 != 0:
        print(f"ERROR: {path} is not valid (size={len(data)}, not 4-byte aligned)")
        return False

    payload = data[:-4]
    stored_crc = struct.unpack_from("<I", data, len(data) - 4)[0]
    computed_crc = stm32_crc32(payload)

    match = stored_crc == computed_crc
    print(f"  Image:        {path}")
    print(f"  Size:         {len(data)} bytes ({len(data) // 1024} KiB)")
    print(f"  Stored CRC:   0x{stored_crc:08x}")
    print(f"  Computed CRC: 0x{computed_crc:08x}")
    print(f"  Status:       {'VALID' if match else 'MISMATCH'}")
    return match


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python stm32_crc.py <firmware.bin> [firmware2.bin ...]")
        print("Verifies STM32 hardware CRC-32 on ULO head firmware images.")
        sys.exit(1)

    all_valid = True
    for path in sys.argv[1:]:
        print()
        if not verify_image(path):
            all_valid = False

    sys.exit(0 if all_valid else 1)
