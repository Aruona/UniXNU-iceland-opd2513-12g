#!/usr/bin/env python3
"""Compile Ath12kWifi kernel objects for OPD2513 (WCN7860 / Peach 17cb:110e).

Runs upstream Ath12kWifi tools/fetch-sources.sh + tools/prepare.sh, then applies
device/patches/ath12k/series (WCN7860 hw_params, QDSS QMI 0x44, Peach host_cap,
MSDU purge, per-vdev TX power, async-SBS disable) plus the QCC2072/WCN7860 RX
descriptor layout fix in wifi7/dp_rx.c before compiling and symbol-prefixing.
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
PATCHES = DEVICE / "patches/ath12k"


def find_llvm_bin() -> Path:
    for cand in (
        Path(os.environ.get("LLVM_BIN", "")) if os.environ.get("LLVM_BIN") else None,
        Path("/usr/local/opt/llvm/bin"),
        Path("/opt/homebrew/opt/llvm/bin"),
    ):
        if cand and (cand / "llvm-nm").is_file() and (cand / "llvm-objcopy").is_file():
            return cand
    nm = shutil.which("llvm-nm")
    if nm:
        p = Path(nm).resolve().parent
        if (p / "llvm-objcopy").is_file():
            return p
    prefix = subprocess.run(["brew", "--prefix", "llvm"], check=True, capture_output=True, text=True).stdout.strip()
    return Path(prefix) / "bin"


def ensure_real_file(path: Path) -> None:
    if path.is_symlink():
        data = path.read_bytes()
        path.unlink()
        path.write_bytes(data)


def apply_wcn7860_patches(module: Path) -> list[dict]:
    tree = module / "out/ath12k-src"
    series = [
        l.strip()
        for l in (PATCHES / "series").read_text(encoding="utf-8").splitlines()
        if l.strip() and not l.startswith("#")
    ]
    applied = []
    for name in series:
        pfile = PATCHES / name
        ptext = pfile.read_text(encoding="utf-8")
        targets = sorted(set(re.findall(r"^\+\+\+ b/(\S+)$", ptext, re.M)))
        if not targets:
            raise SystemExit(f"ath12k patch has no targets: {pfile}")
        for rel in targets:
            ensure_real_file(tree / rel)
        res = subprocess.run(
            ["patch", "--batch", "--forward", "--fuzz=2", "-p1", "-i", str(pfile)],
            cwd=tree,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if res.returncode != 0:
            raise SystemExit(f"Failed applying {name}:\n{res.stdout}")
        applied.append({"patch": name, "sha256": hashlib.sha256(pfile.read_bytes()).hexdigest()})
        print(f"Applied WCN7860 ath12k patch: {name}")

    # Patch wifi7/dp_rx.c AWDL RX filter to use QCC2072/WCN7860 RX descriptor offsets
    # instead of hard-coded WCN7850 offsets (independent of AWDL patch context drift).
    dprx = tree / "wifi7/dp_rx.c"
    ensure_real_file(dprx)
    s = dprx.read_text(encoding="utf-8")
    old_restore = "\t\treturn ath12k_dp_rxdma_ring_sel_config_wcn7850(ab);"
    new_restore = "\t\treturn ab->hw_params->hw_ops->rxdma_ring_sel_config(ab);"
    assert s.count(old_restore) == 1, f"expected 1 rxdma_ring_sel_config_wcn7850 return in wifi7/dp_rx.c, got {s.count(old_restore)}"
    s = s.replace(old_restore, new_restore, 1)
    old_offs = (
        "\ttlv_filter.rx_header_offset = offsetof(struct hal_rx_desc_wcn7850, pkt_hdr_tlv);\n"
        "\ttlv_filter.rx_mpdu_start_offset =\n"
        "\t\tath12k_hal_rx_desc_get_mpdu_start_offset_wcn7850();\n"
        "\ttlv_filter.rx_msdu_end_offset =\n"
        "\t\tath12k_hal_rx_desc_get_msdu_end_offset_wcn7850();"
    )
    new_offs = (
        "\tif (ab->hw_params->hw_ops->rxdma_ring_sel_config ==\n"
        "\t    ath12k_dp_rxdma_ring_sel_config_qcc2072) {\n"
        "\t\ttlv_filter.rx_header_offset = offsetof(struct hal_rx_desc_qcc2072, pkt_hdr_tlv);\n"
        "\t\ttlv_filter.rx_mpdu_start_offset =\n"
        "\t\t\tath12k_hal_rx_desc_get_mpdu_start_offset_qcc2072();\n"
        "\t\ttlv_filter.rx_msdu_end_offset =\n"
        "\t\t\tath12k_hal_rx_desc_get_msdu_end_offset_qcc2072();\n"
        "\t} else {\n"
        "\t\ttlv_filter.rx_header_offset = offsetof(struct hal_rx_desc_wcn7850, pkt_hdr_tlv);\n"
        "\t\ttlv_filter.rx_mpdu_start_offset =\n"
        "\t\t\tath12k_hal_rx_desc_get_mpdu_start_offset_wcn7850();\n"
        "\t\ttlv_filter.rx_msdu_end_offset =\n"
        "\t\t\tath12k_hal_rx_desc_get_msdu_end_offset_wcn7850();\n"
        "\t}"
    )
    assert s.count(old_offs) == 1, f"expected 1 WCN7850 AWDL RX offset block in wifi7/dp_rx.c, got {s.count(old_offs)}"
    s = s.replace(old_offs, new_offs, 1)
    dprx.write_text(s, encoding="utf-8")

    # Add diagnostic ath12k_info on QDSS download success so boot logs verify QDSS QMI 0x44
    qmi_c = tree / "qmi.c"
    ensure_real_file(qmi_c)
    qs = qmi_c.read_text(encoding="utf-8")
    old_qdss = (
        "\t\tret = ath12k_qmi_wlanfw_qdss_dnld_send(ab);\n"
        "\t\tif (ret < 0)\n"
        "\t\t\tath12k_warn(ab, \"qmi qdss config not downloaded (%d), continuing\\n\",\n"
        "\t\t\t\t    ret);\n"
        "\t\tret = 0;"
    )
    new_qdss = (
        "\t\tret = ath12k_qmi_wlanfw_qdss_dnld_send(ab);\n"
        "\t\tif (ret < 0)\n"
        "\t\t\tath12k_warn(ab, \"qmi qdss config not downloaded (%d), continuing\\n\",\n"
        "\t\t\t\t    ret);\n"
        "\t\telse\n"
        "\t\t\tath12k_info(ab, \"qmi qdss config downloaded ok\\n\");\n"
        "\t\tret = 0;"
    )
    assert old_qdss in qs, "QDSS callsite not found in qmi.c"
    qs = qs.replace(old_qdss, new_qdss, 1)
    old_hc_dbg = '\tath12k_dbg(ab, ATH12K_DBG_QMI, "host capability: host memory on demand %u\\n",'
    new_hc_dbg = '\tath12k_info(ab, "qmi host capability: on_demand=%u mlo=%u\\n", req.nw_on_demand_mem, ab->ag->mlo_capable);\n\tath12k_dbg(ab, ATH12K_DBG_QMI, "host capability: host memory on demand %u\\n",'
    assert old_hc_dbg in qs, "host capability dbg anchor missing in qmi.c"
    qs = qs.replace(old_hc_dbg, new_hc_dbg, 1)
    qmi_c.write_text(qs, encoding="utf-8")

    # Sanity-verify WCN7860 0x110e is present in generated tree
    pci_c = (tree / "wifi7/pci.c").read_text(encoding="utf-8")
    hw_c = (tree / "wifi7/hw.c").read_text(encoding="utf-8")
    assert "WCN7860_DEVICE_ID" in pci_c and "0x110e" in pci_c, "WCN7860_DEVICE_ID missing in wifi7/pci.c"
    assert "ATH12K_HW_WCN7860_HW20" in hw_c and "wcn7860 hw2.0" in hw_c, "WCN7860 hw_params missing in wifi7/hw.c"
    return applied


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit("usage: build-iceland-ath12k-wifi.py <Ath12kWifi dir> <output dir>")
    module = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "build-report.json").unlink(missing_ok=True)
    raw = out / "raw"
    raw.mkdir(exist_ok=True)

    # Resolve kernel target triple from UniXNU-sheng/scripts/kernel_target.py
    sheng_scripts = module.parents[1] / "scripts"
    sys.path.insert(0, str(sheng_scripts))
    from kernel_target import TRIPLE

    subprocess.run(["bash", str(module / "tools/fetch-sources.sh")], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["bash", str(module / "tools/prepare.sh")], check=True, stdout=subprocess.DEVNULL)
    wcn_patches = apply_wcn7860_patches(module)

    clang = subprocess.run(["xcrun", "-f", "clang"], check=True, capture_output=True, text=True).stdout.strip()
    resource = subprocess.run([clang, "-print-resource-dir"], check=True, capture_output=True, text=True).stdout.strip() + "/include"
    flags = [
        "-target", TRIPLE, "-mkernel", "-Os", "-g0", "-ffreestanding", "-fno-builtin", "-fno-common",
        "-fno-strict-aliasing", "-fwrapv", "-fno-stack-protector", "-Wno-incompatible-pointer-types",
        "-Wno-error", "-fno-delete-null-pointer-checks", "-mgeneral-regs-only", "-momit-leaf-frame-pointer",
        "-std=gnu11", "-w", f"-fmacro-prefix-map={module}=Ath12kWifi",
        "-DCONFIG_ATH12K_DEBUG", "-DCONFIG_CFG80211=1", "-DCONFIG_MAC80211=1",
        "-DCONFIG_MAC80211_STA_HASH_MAX_SIZE=0", '-DCONFIG_MAC80211_RC_DEFAULT=""',
        "-nostdinc", "-isystem", str(module / "shim/libc"), "-isystem", resource, "-include", "lx_pci.h",
        "-I", str(module / "shim/include"), "-I", str(module / "include"), "-I", str(module / "out/pinned"),
        "-I", str(module / "src"), "-I", str(module / "out"),
    ]
    trees = {
        "ath12k": ["-I", str(module / "out/ath12k-src"), "-I", str(module / "out/ath12k-src/wifi7")],
        "mhi": ["-I", str(module / "out/mhi-src")],
        "qmi": ["-I", str(module / "out/os-src")],
    }
    trees.update({name: ["-I", str(module / "out" / name)] for name in ("mac80211", "cfg80211")})
    trees["generated"] = trees["cfg80211"]
    trees["crypto"] = ["-I", str(module / "shim/crypto"), "-I", str(module / "out/crypto")]

    jobs = []
    for line in (module / "tools/sources.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        tree, _, name = line.partition(":") if ":" in line else ("", "", line)
        if tree == "ath12k":
            src = module / "out/ath12k-src" / name
        elif tree == "mhi":
            src = module / "out/mhi-src" / name
        elif tree == "qmi":
            src = module / "out/os-src" / name
        elif tree in ("mac80211", "cfg80211", "crypto"):
            src = module / "out" / tree / name
        elif tree == "generated":
            src = module / "out" / name
        else:
            src = module / name
        obj = out / (("w7_" if "/wifi7/" in str(src) else tree + "_" if tree else "") + src.stem + ".o")
        extra = trees.get(tree, trees["ath12k"] if name.startswith("src/") else [])
        if name.startswith("src/nw_cfg80211_") or name == "src/nw_awdl_bridge.c":
            extra = trees["cfg80211"]
        if name == "src/nw_fils.c":
            extra = trees["mac80211"]
        if name == "src/nw_crypto_mac80211.c":
            extra = trees["crypto"] + trees["mac80211"]
        if tree == "crypto" and name == "aes-siv.c":
            extra = [*extra, "-Daes_siv_encrypt=nw_aes_siv_encrypt", "-Daes_siv_decrypt=nw_aes_siv_decrypt"]
        jobs.append((src, obj, extra))

    def build(job):
        src, obj, extra = job
        raw_obj = raw / obj.name
        dependencies = raw_obj.with_suffix(".d")
        identity = raw_obj.with_suffix(".inputs.json")
        command = [clang, "-c", *extra, *flags, "-MD", "-MF", str(dependencies), str(src), "-o", str(raw_obj)]
        if raw_obj.exists() and identity.exists():
            record = json.loads(identity.read_text(encoding="utf-8"))
            if (
                record.get("schema") == 1
                and record.get("command") == command
                and record.get("object_sha256") == hashlib.sha256(raw_obj.read_bytes()).hexdigest()
                and all(
                    Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
                    for path, digest in record.get("dependencies", {}).items()
                )
            ):
                return raw_obj
        r = subprocess.run(command, capture_output=True, text=True)
        if r.returncode:
            sys.stderr.write(r.stderr)
            raise SystemExit(f"compile failed: {src}")
        obj.with_suffix(".command.json").write_text(json.dumps(command) + "\n", encoding="utf-8")
        header_paths = shlex.split(dependencies.read_text(encoding="utf-8").replace("\\\n", "").partition(":")[2])
        identity.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "command": command,
                    "object_sha256": hashlib.sha256(raw_obj.read_bytes()).hexdigest(),
                    "dependencies": {
                        str(Path(path).absolute()): hashlib.sha256(Path(path).read_bytes()).hexdigest()
                        for path in header_paths
                    },
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return raw_obj

    with ThreadPoolExecutor(8) as pool:
        raw_objects = list(pool.map(build, jobs))

    keep = {
        "_nw_wifi_start", "_nw_wifi_step", "_nw_wifi_stop", "_nw_wifi_stats", "_nw_wifi_set_events",
        "_nw_wifi_scan", "_nw_wifi_scan_frequencies", "_nw_wifi_bss_count", "_nw_wifi_bss_get",
        "_nw_wifi_connect", "_nw_wifi_disconnect", "_nw_wifi_teardown_pending", "_nw_wifi_tx",
        "_nw_wifi_status_get", "_nw_wifi_where", "_nw_wifi_power", "_nw_wifi_tx_packet",
        "_nw_wifi_tx_packet_ex", "_nw_wifi_link_state", "_nw_wifi_diag_summary", "_nw_wifi_country_get",
        "_nw_wifi_tx_reasons", "_nw_wifi_buffer_stats_get", "_nw_wifi_buffer_pool_configure",
        "_nw_wifi_buffer_pool_trim", "_nw_wifi_irq_mode", "_nw_wifi_irq_pending", "_nw_wifi_wait_ms",
        "_nw_wifi_poll", "_nw_wifi_m3_request", "_nw_wifi_m3_state",
        "_nw_wifi_control_transport_set", "_nw_wifi_control_attach", "_nw_wifi_control_detach",
        "_nw_wifi_control_receive", "_nw_wifi_control_writable", "_nw_wifi_control_stats_get",
        "_nw_wifi_awdl_set_events", "_nw_wifi_awdl_configure", "_nw_wifi_awdl_tx",
        "_nw_wifi_awdl_status_get", "_nw_wifi_awdl_set_chanseq", "_nw_wifi_awdl_sleep_quiesce",
        "_nw_wifi_awdl_tx_action", "_nw_wifi_awdl_set_service_tlvs", "_nw_awdl_diag_rxcfg",
        "_nw_wifi_set_platform",
    }
    objs = [o for _, o, _ in jobs]
    names = set()
    llvm = find_llvm_bin()
    for o in raw_objects:
        r = subprocess.run([str(llvm / "llvm-nm"), "-g", "--defined-only", str(o)], check=True, capture_output=True, text=True)
        for line in r.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[2] not in keep:
                names.add(parts[2])
    mapping = out / "rename.txt"
    mapping.write_text("".join(f"{n} _nwk{n}\n" for n in sorted(names)), encoding="utf-8")
    for o in objs:
        shutil.copyfile(raw / o.name, o)
        subprocess.run([str(llvm / "llvm-objcopy"), f"--redefine-syms={mapping}", str(o)], check=True)
    (out / "build-report.json").write_text(
        json.dumps(
            {
                "runtime": "mainline",
                "wcn7860_patches": wcn_patches,
                "objects": [
                    {
                        "path": str(obj),
                        "source": str(src),
                        "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
                        "object_sha256": hashlib.sha256(obj.read_bytes()).hexdigest(),
                    }
                    for src, obj, _ in jobs
                ],
                "source_identity": json.loads((module / "out/source-identity.json").read_text(encoding="utf-8")),
                "flags": flags,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Built {len(objs)} Ath12kWifi objects with WCN7860/Peach (0x110e) support -> {out}")


if __name__ == "__main__":
    main()
