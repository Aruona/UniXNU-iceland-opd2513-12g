#!/usr/bin/env python3
"""OPD2513 macOS 27.3 runtime builder wrapper.

1. Invokes upstream UniXNU scripts/build-boot-runtime.py to build NativeAdrenoMetal,
   boot-shims, ShengAudio.driver (PadAudio EQ), unixnu-wpa_supplicant, BT/Wi-Fi
   firmware blobs, desktop LaunchDaemons, and initial trustcache.
2. Compiles, ad-hoc signs (at UNIXNU_PAGE_SIZE), and verifies the 4 OPD2513 companion
   apps from tools/ into Applications/*.app inside NGPUADD2 (extracted to /Applications/
   by macos-addon-applications.patch).
3. Appends all 4 companion app CDHashes to kernel.macho.trustcache and updates generated.json.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]

COMPANION_APPS = [
    (
        "tools/PadMonitor",
        "一加平板3Pro控制台.app",
        "PadMonitor",
        "com.unixnu.padmonitor",
        ["-I" + str(DEVICE / "tools/PadAudio"),
         "-framework", "Cocoa", "-framework", "IOKit", "-framework", "CoreGraphics",
         "-framework", "CoreAudio", "-framework", "QuartzCore"],
    ),
    (
        "tools/PadFpsHud",
        "帧率浮窗.app",
        "PadFpsHud",
        "com.unixnu.padfpshud",
        ["-framework", "Cocoa", "-framework", "IOKit", "-framework", "QuartzCore"],
    ),
    (
        "tools/PadSwitchAndroid",
        "一键切换安卓.app",
        "PadSwitchAndroid",
        "com.unixnu.padswitchandroid",
        ["-framework", "Cocoa"],
    ),
    (
        "tools/PadUpdater",
        "UniXNU更新器.app",
        "PadUpdater",
        "com.unixnu.padupdater",
        ["-framework", "Cocoa", "-framework", "Security"],
    ),
]


def build_companion_apps(apps_root: Path, pagesize: str) -> list[str]:
    sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    hashes: list[str] = []
    for src_rel, app_name, bin_name, bid, extra_flags in COMPANION_APPS:
        src = DEVICE / src_rel
        app_dir = apps_root / app_name
        shutil.rmtree(app_dir, ignore_errors=True)
        macos_dir = app_dir / "Contents/MacOS"
        res_dir = app_dir / "Contents/Resources"
        macos_dir.mkdir(parents=True)
        res_dir.mkdir(parents=True)

        plist_dst = app_dir / "Contents/Info.plist"
        shutil.copy2(src / "Info.plist", plist_dst)
        plist_dst.chmod(0o644)
        icon = src / "AppIcon.icns"
        if icon.is_file():
            icon_dst = res_dir / "AppIcon.icns"
            shutil.copy2(icon, icon_dst)
            icon_dst.chmod(0o644)

        exe = macos_dir / bin_name
        subprocess.run(
            [
                "xcrun", "clang",
                "-arch", "arm64",
                "-mmacosx-version-min=15.0",
                "-isysroot", sdk,
                "-Os", "-fobjc-arc",
                str(src / "main.m"),
                *extra_flags,
                "-o", str(exe),
            ],
            check=True,
        )
        exe.chmod(0o755)
        subprocess.run(
            [
                "codesign", "--force", "--sign", "-",
                "--pagesize", pagesize,
                "--identifier", bid,
                str(app_dir),
            ],
            check=True,
        )
        subprocess.run(["codesign", "--verify", "--strict", str(app_dir)], check=True)
        detail = subprocess.run(
            ["codesign", "--display", "--verbose=4", str(exe)],
            capture_output=True, text=True, check=True,
        ).stderr
        m = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
        if not m:
            raise SystemExit(f"Companion app {app_name} has no CDHash")
        hashes.append(m.group(1))
        print(f"Built & signed Applications/{app_name} ({exe.stat().st_size} B, pagesize={pagesize}) CDHash={m.group(1)}")
    return hashes


def build_turnipmetal_hashes(bundle_dir: Path) -> list[str]:
    required = [
        bundle_dir / "Contents/MacOS/TurnipMetal",
        bundle_dir / "Contents/Resources/libAdrenoCompiler.dylib",
    ]
    hashes: list[str] = []
    for exe in required:
        if not exe.is_file():
            raise SystemExit(f"TurnipMetal bundle missing {exe}")
        subprocess.run(["codesign", "--verify", "--strict", str(exe)], check=True)
        detail = subprocess.run(
            ["codesign", "--display", "--verbose=4", str(exe)],
            capture_output=True, text=True, check=True,
        ).stderr
        m = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
        if not m:
            raise SystemExit(f"TurnipMetal binary {exe} has no CDHash")
        hashes.append(m.group(1))
        print(f"Verified TurnipMetal {exe.name} ({exe.stat().st_size} B) CDHash={m.group(1)}")
    return hashes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--turnipmetal-bundle", type=Path, default=None)
    args = parser.parse_args()

    request = json.loads(args.request.read_text(encoding="utf-8"))
    tree = Path(request["tree"]).resolve()
    out = Path(request["output"]).resolve()
    pagesize = str(request.get("page_size") or os.environ.get("UNIXNU_PAGE_SIZE", "4096"))
    tm_env = os.environ.get("ICELAND_TURNIPMETAL_BUNDLE", "").strip()
    tm_bundle = args.turnipmetal_bundle or (Path(tm_env) if tm_env else None)

    # 1. Run upstream build-boot-runtime.py
    subprocess.run(
        [sys.executable, str(tree / "scripts/build-boot-runtime.py"), "--request", str(args.request)],
        cwd=tree,
        check=True,
    )

    gen_path = out / "generated.json"
    generated = json.loads(gen_path.read_text(encoding="utf-8"))
    addon = Path(generated["gpu_addon"]) if generated.get("gpu_addon") else None
    trust = Path(generated["trust_cache"]) if generated.get("trust_cache") else None
    if addon is None or not addon.is_file():
        raise SystemExit("build-boot-runtime.py produced no gpu_addon; cannot bundle companion apps")

    # 2. Build companion apps, optionally add TurnipMetal.bundle under GPUBundles/, append CDHashes to trustcache
    with tempfile.TemporaryDirectory(prefix="iceland-apps-", dir=out) as td:
        apps_root = Path(td) / "Applications"
        apps_root.mkdir()
        extra_hashes = build_companion_apps(apps_root, pagesize)

        merged_addon = out / "iceland-complete-addon.bin"
        tmp_addon = Path(td) / "addon.bin"
        subprocess.run(
            [sys.executable, str(tree / "scripts/addon-add-dir.py"), str(addon), str(tmp_addon), "Applications", str(apps_root)],
            check=True,
        )

        if tm_bundle is not None and tm_bundle.is_dir():
            extra_hashes.extend(build_turnipmetal_hashes(tm_bundle))
            tmp_addon2 = Path(td) / "addon-tm.bin"
            subprocess.run(
                [sys.executable, str(tree / "scripts/addon-add-dir.py"), str(tmp_addon), str(tmp_addon2), "GPUBundles/TurnipMetal.bundle", str(tm_bundle)],
                check=True,
            )
            tmp_addon2.replace(merged_addon)
            print(f"Merged GPUBundles/TurnipMetal.bundle from {tm_bundle} into NGPUADD2")
        else:
            tmp_addon.replace(merged_addon)
        generated["gpu_addon"] = str(merged_addon)

        if trust is not None and trust.is_file() and extra_hashes:
            merged_trust = out / "iceland-complete-trust.bundle"
            tmp_trust = Path(td) / "trust.bundle"
            subprocess.run(
                [sys.executable, str(tree / "scripts/trust-append-module.py"), str(trust), str(tmp_trust), *extra_hashes],
                check=True,
            )
            tmp_trust.replace(merged_trust)
            generated["trust_cache"] = str(merged_trust)

    gen_path.write_text(json.dumps(generated, indent=2) + "\n", encoding="utf-8")
    print(f"iceland runtime complete: addon={generated['gpu_addon']} trust={generated['trust_cache']}")


if __name__ == "__main__":
    main()
