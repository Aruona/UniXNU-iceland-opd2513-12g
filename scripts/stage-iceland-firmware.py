#!/usr/bin/env python3
"""Stage OPD2513 Bluetooth (WCN7860) and ODM Wi-Fi (Peach) firmware blobs into NGPUADD2.

  stage-iceland-firmware.py OUTDIR

Reads private device blobs staged under device/.cache/firmware/ (never committed to public repos):
  - bt/brhbtfw20.tlv          -> /private/var/ngpu/firmware/bt/brhbtfw20.tlv
  - bt/brhbtnv20.bin          -> /private/var/ngpu/firmware/bt/brhbtnv20.bin
  - wifi/peach/bdwlan.elf     -> /private/var/ngpu/firmware/wifi/peach/bdwlan.elf
  - wifi/peach/regdb.bin      -> /private/var/ngpu/firmware/wifi/peach/regdb.bin
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
REQUIRED = (
    "bt/brhbtfw20.tlv",
    "bt/brhbtnv20.bin",
    "wifi/peach/bdwlan.elf",
    "wifi/peach/regdb.bin",
)


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]).resolve()
    dst_root = out / "firmware"
    shutil.rmtree(dst_root, ignore_errors=True)
    dst_root.mkdir(parents=True, exist_ok=True)

    src_root = DEVICE / ".cache/firmware"
    staged = {}
    for rel in REQUIRED:
        src = src_root / rel
        if not src.is_file() or src.stat().st_size == 0:
            raise SystemExit(f"Missing required OPD2513 firmware blob: {src}")
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        dst.chmod(0o644)
        staged[f"firmware/{rel}"] = {
            "bytes": dst.stat().st_size,
            "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
        }
        print(f"Staged firmware/{rel} ({dst.stat().st_size} B)")

    (out / "report.json").write_text(
        json.dumps(
            {
                "firmware_prefix": "firmware",
                "directory": "firmware",
                "files": staged,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
