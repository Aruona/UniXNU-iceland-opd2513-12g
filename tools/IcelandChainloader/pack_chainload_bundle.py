#!/usr/bin/env python3
"""Pack SILICIUM_UEFI.fd + packed UNXNFAT1 payload into unixnu-boot.bin for IcelandChainloader.efi."""

import argparse
import hashlib
import struct
import sys
from pathlib import Path

FD_SIZE = 0x00300000  # 3 MiB (uefi-iceland Resources/Configs/iceland.toml)
MAX_PAYLOAD = 256 * 1024 * 1024


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fd", required=True, type=Path, help="Path to SILICIUM_UEFI.fd (3 MiB)")
    ap.add_argument("--payload", type=Path, help="Path to packed UNXNFAT1 payload (optional)")
    ap.add_argument("-o", "--output", required=True, type=Path, help="Output unixnu-boot.bin path")
    args = ap.parse_args()

    fd = args.fd.read_bytes()
    if len(fd) != FD_SIZE:
        raise SystemExit(f"ERROR: expected FD size {FD_SIZE} bytes, got {len(fd)}")
    if fd[0x28:0x2C] != b"_FVH":
        raise SystemExit("ERROR: SILICIUM_UEFI.fd missing _FVH signature at offset 0x28")

    out = bytearray(fd)
    if args.payload is not None:
        pay = args.payload.read_bytes()
        if len(pay) < 24 or len(pay) > MAX_PAYLOAD:
            raise SystemExit(f"ERROR: payload size out of range: {len(pay)}")
        if pay[:8] != b"UNXNFAT1":
            raise SystemExit("ERROR: payload is not UNXNFAT1 packed format (use uefi-chunks / embedded payload)")
        out.extend(pay)
        pad = (-len(out)) & 0xFFF
        if pad:
            out.extend(b"\x00" * pad)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(out)
    digest = hashlib.sha256(out).hexdigest()
    print(f"OK wrote {args.output} ({len(out)} bytes, sha256={digest})")
    print(f"  FD size     : {len(fd)} bytes (0x{len(fd):x})")
    print(f"  Payload size: {len(out) - len(fd)} bytes (0x{len(out) - len(fd):x})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
