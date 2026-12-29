#!/usr/bin/env python3
"""Build ShengAudio.driver (PadAudio EQ CoreAudio HAL plug-in) for macOS 27.3 (arm64e).

  build-iceland-audio-hal.py OUTDIR [TARGET]

Produces OUTDIR/ShengAudio.driver (signed ad hoc at UNIXNU_PAGE_SIZE) and OUTDIR/trust.json.
Consumed by UniXNU scripts/build-boot-runtime.py via board.toml [payload.runtime] audio_tool.
"""
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
PAD_AUDIO = DEVICE / "tools/PadAudio"


def find_sheng_root() -> Path:
    for cand in (
        DEVICE.parent / "UniXNU-sheng",
        DEVICE.parents[1] / "checkouts/UniXNU-sheng",
    ):
        if (cand / "hal/Info.plist").is_file():
            return cand
    raise SystemExit("Cannot locate UniXNU-sheng checkout (needed for ShengAudioAbi.h and hal/Info.plist)")


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(sys.argv[1]).resolve()
    target = sys.argv[2] if len(sys.argv) == 3 else "arm64e-apple-macos27.0"
    if "-apple-macos" not in target:
        raise SystemExit(f"iceland audio HAL expects a macOS target, got {target!r}")

    sheng = find_sheng_root()
    abi_dir = sheng / "kits/sheng" if (sheng / "kits/sheng/ShengAudioAbi.h").is_file() else sheng / "package"
    if not (abi_dir / "ShengAudioAbi.h").is_file():
        raise SystemExit(f"ShengAudioAbi.h not found under {abi_dir}")

    mac_sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    bundle = out / "ShengAudio.driver"
    shutil.rmtree(bundle, ignore_errors=True)
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    executable = contents / "MacOS/ShengAudio"

    subprocess.run(
        [
            "xcrun", "clang",
            "-target", target,
            "-isysroot", mac_sdk,
            "-I", str(abi_dir),
            "-I", str(PAD_AUDIO),
            "-O2", "-g0",
            "-Wall", "-Wextra", "-Wno-deprecated-declarations",
            "-bundle",
            "-fvisibility=hidden",
            "-Wl,-exported_symbol,_ShengAudio_Create",
            "-framework", "CoreFoundation",
            "-framework", "IOKit",
            str(PAD_AUDIO / "ShengAudioPlugIn_eq.c"),
            "-o", str(executable),
        ],
        check=True,
    )
    executable.chmod(0o755)

    info = plistlib.loads((sheng / "hal/Info.plist").read_bytes())
    info["CFBundleSupportedPlatforms"] = ["MacOSX"]
    info.pop("MinimumOSVersion", None)
    m = re.search(r"macos([0-9.]+)", target)
    info["LSMinimumSystemVersion"] = m.group(1) if m else "27.0"
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))

    pagesize = os.environ.get("UNIXNU_PAGE_SIZE", "4096")
    if pagesize not in ("4096", "16384"):
        raise SystemExit(f"UNIXNU_PAGE_SIZE must be 4096 or 16384, got {pagesize!r}")
    subprocess.run(
        [
            "codesign", "--force", "--sign", "-",
            "--pagesize", pagesize,
            "--identifier", "org.unixnu.sheng.audio",
            str(bundle),
        ],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--strict", str(bundle)], check=True)
    detail = subprocess.run(
        ["codesign", "--display", "--verbose=4", str(bundle)],
        capture_output=True, text=True, check=True,
    ).stderr
    cdhash = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M).group(1)
    (out / "trust.json").write_text(json.dumps({"cdhash": cdhash}, indent=2) + "\n", encoding="utf-8")
    (out / "extra-bundles.json").write_text("[]\n", encoding="utf-8")
    print(f"Built {bundle} (PadAudio EQ, pagesize={pagesize}) CDHash={cdhash}")


if __name__ == "__main__":
    main()
