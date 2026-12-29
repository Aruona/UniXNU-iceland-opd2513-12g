#!/usr/bin/env python3
"""Build and stage native unixnu-wpa_supplicant + LaunchDaemon for OPD2513 macOS 27.3.

  build-iceland-wifi-userspace.py OUTDIR macos27

Uses UniXNU-sheng/drivers/Ath12kWifi/tools/build-supplicant.py (--target macos) to compile
wpa_supplicant 2.12 with the native -Dsheng kern_control backend. OPD2513 Wi-Fi firmware
(ODM bdwlan.elf + regdb.bin) is staged separately by scripts/stage-iceland-firmware.py.
"""
import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]


def find_ath12k_dir() -> Path:
    for cand in (
        DEVICE.parent / "UniXNU-sheng/drivers/Ath12kWifi",
        DEVICE.parents[1] / "checkouts/UniXNU-sheng/drivers/Ath12kWifi",
    ):
        if (cand / "tools/build-supplicant.py").is_file():
            return cand
    raise SystemExit("Cannot locate UniXNU-sheng/drivers/Ath12kWifi")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("target", choices=("macos27",))
    parser.add_argument("--page-size", choices=("4096", "16384"), default=os.environ.get("UNIXNU_PAGE_SIZE", "4096"))
    args = parser.parse_args()

    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").unlink(missing_ok=True)

    component = find_ath12k_dir()
    subprocess.run([sys.executable, str(component / "tools/build-supplicant.py"), "--target", "macos"], check=True)

    for sub in ("bin", "etc/wifi", "daemons"):
        (out / sub).mkdir(parents=True, exist_ok=True)

    binary = out / "bin/unixnu-wpa_supplicant"
    shutil.copy2(component / "out/wpa-macos/bin/wpa_supplicant", binary)
    binary.chmod(0o755)

    entitlements = out / "entitlements.plist"
    entitlements.write_bytes(plistlib.dumps({}))
    subprocess.run(
        [
            "codesign", "--force", "--sign", "-",
            "--pagesize", args.page_size,
            "--identifier", "org.unixnu.wifi.supplicant",
            "--entitlements", str(entitlements),
            str(binary),
        ],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--strict", str(binary)], check=True)
    detail = subprocess.run(
        ["codesign", "--display", "--verbose=4", str(binary)],
        check=True, capture_output=True, text=True,
    ).stderr
    match = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
    if not match:
        raise SystemExit("signed supplicant has no CDHash")

    (out / "etc/wifi/wpa_supplicant.conf").write_text(
        "# Networks arrive from the native Wi-Fi control channel.\nap_scan=1\n",
        encoding="utf-8",
    )
    job = {
        "Label": "org.unixnu.wifi.supplicant",
        "ProgramArguments": [
            "/private/var/ngpu/bin/unixnu-wpa_supplicant",
            "-Dsheng",
            "-ien0",
            "-c/private/var/ngpu/etc/wifi/wpa_supplicant.conf",
            "-q",
            "-s",
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 3,
        "UserName": "root",
        "Umask": 0o77,
        "ProcessType": "Interactive",
    }
    (out / "daemons/org.unixnu.wifi.supplicant.plist").write_bytes(plistlib.dumps(job))

    files = [
        p for sub in ("bin", "etc/wifi", "daemons")
        for p in sorted((out / sub).rglob("*")) if p.is_file()
    ]
    (out / "report.json").write_text(
        json.dumps(
            {
                "built": True,
                "target": args.target,
                "cdhash": match[1],
                "hardware_verified": False,
                "daemons_prefix": "Library/LaunchDaemons",
                "files": {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                "supplicant": json.loads((component / "out/wpa-macos/report.json").read_text(encoding="utf-8")),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Staged signed unixnu-wpa_supplicant (pagesize={args.page_size}) CDHash={match[1]}")


if __name__ == "__main__":
    main()
