#!/usr/bin/env python3
"""Build pure UniXNU Adreno 840 (SM8850P) kernel GPU driver archive for OPD2513 macOS 27.3 (26C5035r, arm64e).

Produces build/adreno740/libAdreno740.a consumed by build-xnu-4k-baseline.sh when CONFIG_XNU_NATIVE_ADRENO=y.
Uses ONLY clean upstream UniXNU kits (ArmSmmu4K, AdrenoFirmware, AdrenoPM4), drivers/Adreno740 core,
staged AGXAccelerator bound against IOGraphicsFamily IOAccelerator (26C5035r), A8XX register overrides,
and verified OPD2513 gen80200 firmware blobs.
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

DEVICE_DEFAULT = Path(__file__).resolve().parents[1]

EXPECTED_FIRMWARE = {
    'iceland_gmu_firmware': ('gen80200_gmu.bin', '259c6a9f3b59333da4d99a966dc313853b571989b35022464ceb38e9aaef4e8c'),
    'iceland_sqe_firmware': ('gen80200_sqe.fw', '1f1c7bae8050a9910902ec42b3d741ff3a68bc21114dea966a502ade2a9b606d'),
    'iceland_aqe_firmware': ('gen80200_aqe.fw', 'ed7916ca84e663d63fa94b0d40cc8c222e362e6cff860c539a8cca30d3721b68'),
    'iceland_zap_firmware': ('gen80200_zap.mbn', '752d1e45a472b648a7cf20945dbb75b2ea38ed249b2f40f5e5c3f4adf06cbb7e'),
}


def require(cond, msg):
    if not cond:
        raise SystemExit(f'FATAL: {msg}')


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(cmd, **kw):
    res = subprocess.run([str(x) for x in cmd], text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    if res.returncode != 0:
        raise SystemExit(f'Command failed ({res.returncode}): {cmd}\n{res.stdout[-5000:]}')
    return res.stdout


def globalize_macho_symbol(obj_path: Path, sym_name: str):
    data = bytearray(obj_path.read_bytes())
    magic, _, _, _, ncmds, _, _, _ = struct.unpack_from('<8I', data, 0)
    require(magic == 0xfeedfacf, f'Not 64-bit Mach-O: {obj_path}')
    off = 32
    symtab_off = dysymtab_off = None
    sections = []
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from('<II', data, off)
        if cmd == 0x19:
            nsects = struct.unpack_from('<I', data, off + 64)[0]
            sect_off = off + 72
            for _ in range(nsects):
                reloff, nreloc = struct.unpack_from('<II', data, sect_off + 56)
                sections.append((reloff, nreloc))
                sect_off += 80
        elif cmd == 0x02:
            symtab_off = off
        elif cmd == 0x0b:
            dysymtab_off = off
        off += cmdsize
    require(symtab_off is not None, f'No LC_SYMTAB in {obj_path}')
    symoff, nsyms, stroff, strsize = struct.unpack_from('<4I', data, symtab_off + 8)
    target_idx = None
    for i in range(nsyms):
        n_strx, n_type, _, _, _ = struct.unpack_from('<IBBHQ', data, symoff + i * 16)
        end = data.find(b'\0', stroff + n_strx, stroff + strsize)
        name = data[stroff + n_strx:end].decode('ascii', 'replace')
        if name == sym_name:
            target_idx = i
            data[symoff + i * 16 + 4] = n_type | 0x01
            break
    require(target_idx is not None, f'Symbol {sym_name} not found in {obj_path}')
    if dysymtab_off is not None:
        ilocalsym, nlocalsym, iextdefsym, nextdefsym = struct.unpack_from('<4I', data, dysymtab_off + 8)
        if ilocalsym <= target_idx < ilocalsym + nlocalsym and iextdefsym == ilocalsym + nlocalsym:
            swap_idx = ilocalsym + nlocalsym - 1
            if target_idx != swap_idx:
                a_off = symoff + target_idx * 16
                b_off = symoff + swap_idx * 16
                tmp = bytes(data[a_off:a_off + 16])
                data[a_off:a_off + 16] = data[b_off:b_off + 16]
                data[b_off:b_off + 16] = tmp
                for reloff, nreloc in sections:
                    for r in range(nreloc):
                        ro = reloff + r * 8
                        _, info = struct.unpack_from('<II', data, ro)
                        if (info >> 27) & 1:
                            snum = info & 0xffffff
                            if snum == target_idx:
                                struct.pack_into('<I', data, ro + 4, (info & ~0xffffff) | swap_idx)
                            elif snum == swap_idx:
                                struct.pack_into('<I', data, ro + 4, (info & ~0xffffff) | target_idx)
            struct.pack_into('<4I', data, dysymtab_off + 8, ilocalsym, nlocalsym - 1, iextdefsym - 1, nextdefsym + 1)
    obj_path.write_bytes(data)


def make_late(objcopy: str, src_o: Path, late_o: Path, src_filename: str):
    run([objcopy, '--remove-section=__DATA,__mod_init_func', str(src_o), str(late_o)])
    globalize_macho_symbol(late_o, f'__GLOBAL__sub_I_{src_filename}')


def macho(data: bytes):
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object expected')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(),
                                 'va': va, 'size': length, 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


def object_symbols(data: bytes):
    st = next(p for c, p, _ in macho(data)['commands'] if c == 2)
    sy, count, strings, _ = struct.unpack_from('<4I', data, st + 8)
    found = []
    for i in range(count):
        ix, kind, _, _, va = struct.unpack_from('<IBBHQ', data, sy + i * 16)
        found.append((data[strings + ix:data.index(b'\0', strings + ix)].decode(), va, kind))
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', type=Path, default=Path.cwd())
    parser.add_argument('--device', type=Path, default=Path(os.environ.get('UNIXNU_DEVICE', str(DEVICE_DEFAULT))))
    args = parser.parse_args()

    tree = args.tree.resolve()
    device = args.device.resolve()
    unixnu = (device.parent / 'UniXNU').resolve()
    a840_dir = device / 'package/adreno840'

    def locate(rel: str) -> Path:
        p = tree / rel
        return p if p.exists() else (unixnu / rel)

    adreno_dir = locate('drivers/Adreno740')
    metal_dir = locate('drivers/AdrenoMetal')
    smmu_dir = locate('kits/ArmSmmu4K')
    fw_kit_dir = locate('kits/AdrenoFirmware')
    pm4_dir = locate('kits/AdrenoPM4')
    default_fw_dir = device.parents[1] / 'inputs/gpu-fw'
    fw_dir = Path(os.environ.get('ICELAND_GPU_FW_DIR', str(default_fw_dir)))

    out = tree / 'build/adreno740'
    objs_dir = out / 'objs'
    objs_dir.mkdir(parents=True, exist_ok=True)

    objcopy = shutil.which('llvm-objcopy') or '/opt/unixnu-linux/llvm/bin/llvm-objcopy'
    recipe_path = tree / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
    c_recipe_path = tree / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
    rec = json.loads(recipe_path.read_text().strip().rstrip(','))
    c_rec = json.loads(c_recipe_path.read_text().strip().rstrip(','))

    clang_bin = rec['arguments'][0]
    asm_base = [clang_bin]
    for idx, tok in enumerate(rec['arguments']):
        if tok in ('-target', '-isysroot', '-arch') and idx + 1 < len(rec['arguments']):
            asm_base += [tok, rec['arguments'][idx + 1]]
        elif tok.startswith('--target='):
            asm_base.append(tok)

    common_includes = (
        '-I', str(a840_dir),
        '-I', str(adreno_dir),
        '-I', str(smmu_dir),
        '-I', str(fw_kit_dir),
        '-I', str(pm4_dir),
        '-I', str(metal_dir),
        '-I', str(tree / '.cache/xnu-work/osfmk'),
    )

    def compile_cpp(src: Path, dst: Path, extra=()):
        cmd, argv, i = [], rec['arguments'], 0
        while i < len(argv):
            val = argv[i]
            if val == rec['file']:
                cmd.append(str(src))
            elif val == '-o':
                cmd += ['-o', str(dst)]
                i += 1
            elif val in ('-MF', '-MT', '-MQ', '-MJ'):
                i += 1
            elif val in ('-MD', '-MMD', '-MP'):
                pass
            elif val == '-Xclang' and argv[i + 1].startswith('-W'):
                i += 1
            elif not val.startswith('-W'):
                cmd.append(val)
            i += 1
        cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unnecessary-virtual-specifier',
                '-Wno-c99-designator', '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
                '-Wno-missing-designated-field-initializers', '-Wno-unused-but-set-global', '-Wno-overloaded-virtual',
                *common_includes, *extra]
        run(cmd, cwd=rec['directory'])

    def compile_c(src: Path, dst: Path, extra=()):
        cmd, argv, i = [], c_rec['arguments'], 0
        while i < len(argv):
            val = argv[i]
            if val == c_rec['file']:
                cmd.append(str(src))
            elif val == '-o':
                cmd += ['-o', str(dst)]
                i += 1
            elif val in ('-MF', '-MT', '-MQ', '-MJ'):
                i += 1
            elif val in ('-MD', '-MMD', '-MP'):
                pass
            elif val == '-Xclang' and argv[i + 1].startswith('-W'):
                i += 1
            elif not val.startswith('-W'):
                cmd.append(val)
            i += 1
        cmd += ['-std=gnu11', '-ffreestanding', '-fno-builtin', '-Wall', '-Wextra', '-Werror',
                '-Wno-unused-parameter', '-Wno-unused-command-line-argument',
                '-Wno-missing-designated-field-initializers', *common_includes, *extra]
        run(cmd, cwd=c_rec['directory'])

    def assemble(src_s: Path, dst_o: Path):
        run([*asm_base, '-c', str(src_s), '-o', str(dst_o)])

    objects = []

    # 1. Embed verified OPD2513 gen80200 GPU firmware blobs
    fw_asm = ['\t.section __DATA,__const\n']
    for sym, (fname, expected_sha) in EXPECTED_FIRMWARE.items():
        fpath = fw_dir / fname
        require(fpath.is_file(), f'Missing GPU firmware: {fpath}')
        actual = sha(fpath)
        if actual != expected_sha:
            if os.environ.get('ICELAND_ALLOW_FW_MISMATCH') == '1':
                print(f'WARNING: SHA-256 mismatch for {fname}: got {actual}, want {expected_sha} (allowed)')
            else:
                require(False, f'SHA-256 mismatch for {fname}: got {actual}, want {expected_sha}')
        size = fpath.stat().st_size
        fw_asm.append(
            f'\t.p2align 4\n'
            f'\t.globl _{sym}\n'
            f'_{sym}:\n'
            f'\t.incbin "{fpath}"\n'
            f'\t.p2align 3\n'
            f'\t.globl _{sym}_size\n'
            f'_{sym}_size:\n'
            f'\t.quad {size}\n'
        )
    fw_s = objs_dir / 'iceland_gpu_firmware.S'
    fw_o = objs_dir / 'iceland_gpu_firmware.o'
    fw_s.write_text(''.join(fw_asm))
    assemble(fw_s, fw_o)
    objects.append(fw_o)

    # 2. Compile upstream UniXNU C kits (ArmSmmu4K, AdrenoFirmware, AdrenoPM4)
    c_sources = [
        smmu_dir / 'ArmSmmu4K.c',
        smmu_dir / 'ArmSmmu4KAudit.c',
        smmu_dir / 'ArmSmmu4KContext.c',
        smmu_dir / 'ArmSmmu4KLive.c',
        smmu_dir / 'ArmSmmu4KMmio.c',
        smmu_dir / 'ArmSmmu4KProgram.c',
        smmu_dir / 'ArmSmmu4KStreams.c',
        smmu_dir / 'ArmSmmu4KTableMemory.c',
        fw_kit_dir / 'AdrenoFirmware.c',
        fw_kit_dir / 'AdrenoHfi.c',
        pm4_dir / 'AdrenoPM4.c',
        a840_dir / 'IcelandCmdDb.c',
        a840_dir / 'IcelandGmu.c',
        a840_dir / 'IcelandHfi.c',
    ]
    for src in c_sources:
        dst = objs_dir / (src.stem + '.o')
        compile_c(src, dst)
        objects.append(dst)

    # Verify kernel arm64e PAC ABI on ArmSmmu4KLive.o (must NOT emit userspace blraaz)
    smmu_live_o = objs_dir / 'ArmSmmu4KLive.o'
    smmu_live_bytes = smmu_live_o.read_bytes()
    blraaz_cnt = blraa_cnt = 0
    for seg in macho(smmu_live_bytes)['segments']:
        for sec in seg['sections']:
            if sec['name'] == '__text':
                fo, sz = sec['fileoff'], sec['size']
                for off in range(fo, fo + sz, 4):
                    w = struct.unpack_from('<I', smmu_live_bytes, off)[0]
                    if (w & 0xfffffc1f) == 0xd63f081f:
                        blraaz_cnt += 1
                    elif (w & 0xfffffc00) == 0xd73f0800:
                        blraa_cnt += 1
    print(f'PAC audit ArmSmmu4KLive.o: blraa={blraa_cnt}, blraaz={blraaz_cnt}')
    require(blraaz_cnt == 0, f'ArmSmmu4KLive.o emitted {blraaz_cnt} userspace blraaz instructions (expected kernel blraa)!')

    # 3. Compile upstream UniXNU Adreno740 runtime + A8XX overrides + IcelandGpuPower
    cpp_sources = [
        adreno_dir / 'NativeAdrenoCpu.cpp',
        adreno_dir / 'NativeAdrenoGmuContext.cpp',
        adreno_dir / 'NativeAdrenoGmuMemory.cpp',
        adreno_dir / 'NativeAdrenoMemory.cpp',
        adreno_dir / 'NativeAdrenoPool.cpp',
        adreno_dir / 'NativeAdrenoSmmuContext.cpp',
        adreno_dir / 'NativeAdrenoSmmuMemory.cpp',
        adreno_dir / 'NativeAdrenoVm.cpp',
        adreno_dir / 'NativeAdrenoSubmit.cpp',
        adreno_dir / 'NativeAdrenoPreempt.cpp',
        adreno_dir / 'NativeAdrenoUserClient.cpp',
        adreno_dir / 'NativeAdrenoPublish.cpp',
        a840_dir / 'NativeAdrenoGpuContext.cpp',
        a840_dir / 'NativeAdrenoCpInit.cpp',
        a840_dir / 'NativeAdrenoIrq.cpp',
        a840_dir / 'NativeAdrenoTimer.cpp',
        a840_dir / 'NativeAdrenoRing.cpp',
        a840_dir / 'IcelandGpuPower.cpp',
    ]
    for src in cpp_sources:
        dst = objs_dir / (src.stem + '.o')
        extra = ('-include', str(a840_dir / 'NativeAdrenoGpuContext.h')) if src.name == 'NativeAdrenoPublish.cpp' else ()
        if src.name == 'IcelandGpuPower.cpp' and os.environ.get('ICELAND_TURNIPMETAL_DIR'):
            extra = (*extra, '-DICELAND_TURNIP_METAL=1')
        # The original Adreno740 header predates the idle-ring restore API.
        if src.name == 'NativeAdrenoRing.cpp' and 'restorePreemptState' not in (adreno_dir / 'NativeAdrenoRing.h').read_text():
            extra = ('-DICELAND_LEGACY_ADRENO_RING',)
        compile_cpp(src, dst, extra)
        objects.append(dst)

    # 3b. Optional TurnipMetal v1.1.0 kernel core (GpuDevice/GpuSpace/GpuUserClient + IOSurface bindings)
    tm_env = os.environ.get('ICELAND_TURNIPMETAL_DIR', '').strip()
    tm_dir = Path(tm_env).resolve() if tm_env else None
    if tm_dir and (tm_dir / 'kernel/GpuDevice.cpp').is_file():
        tm_kern = tm_dir / 'kernel'
        tm_smmu = tm_kern / 'ArmSmmu4K'
        tm_inc = ('-DICELAND_TURNIP_METAL=1', '-I', str(tm_kern), '-I', str(tm_smmu), '-I', str(tm_dir))

        # Compile ArmSmmu4KPaged.c from TurnipMetal (does not collide with UniXNU ArmSmmu4K.c)
        paged_o = objs_dir / 'ArmSmmu4KPaged.o'
        compile_c(tm_smmu / 'ArmSmmu4KPaged.c', paged_o, tm_inc)
        objects.append(paged_o)

        tm_cpps = [
            tm_kern / 'GpuCache.cpp',
            tm_kern / 'GpuDevice.cpp',
            tm_kern / 'GpuMemory.cpp',
            tm_kern / 'GpuResidency.cpp',
            tm_kern / 'GpuScheduler.cpp',
            tm_kern / 'GpuSpace.cpp',
            tm_kern / 'GpuSurfaceCache.cpp',
            tm_kern / 'GpuUserClient.cpp',
            tm_kern / 'GpuWindows.cpp',
            a840_dir / 'IcelandTurnipBridge.cpp',
        ]
        for src in tm_cpps:
            dst = objs_dir / ('turnip_' + src.stem + '.o')
            extra = (*tm_inc, '-std=c++20')
            compile_cpp(src, dst, extra)
            objects.append(dst)

        # Verify PAC ABI on TurnipMetal kernel objects (must NOT emit userspace blraaz)
        for check_o in (paged_o, objs_dir / 'turnip_GpuUserClient.o', objs_dir / 'turnip_IcelandTurnipBridge.o'):
            raw_o = check_o.read_bytes()
            blraaz = 0
            for seg in macho(raw_o)['segments']:
                for sec in seg['sections']:
                    if sec['name'] == '__text':
                        fo, sz = sec['fileoff'], sec['size']
                        for off in range(fo, fo + sz, 4):
                            w = struct.unpack_from('<I', raw_o, off)[0]
                            if (w & 0xfffffc1f) == 0xd63f081f:
                                blraaz += 1
            require(blraaz == 0, f'{check_o.name} emitted {blraaz} userspace blraaz instructions!')
        print('PAC audit TurnipMetal kernel objects: 0 blraaz')

        # Resolve IOSurface.kext symbols dynamically from the staged 26C5035r kernel collection
        iosurf_syms = [
            '__ZN13IOSurfaceRoot13lookupSurfaceEjP4task',
            '__ZN13IOSurfaceRoot28copyPortNameForSurfaceInTaskEP4taskP9IOSurfacePj',
            '__ZNK9IOSurface19getMemoryDescriptorEv',
            '__ZNK9IOSurface14getAllocOffsetEv',
            '__ZNK9IOSurface12getAllocSizeEv',
            '__ZN9IOSurface25deviceCacheForAcceleratorEPvjj',
            '__ZN20IOSurfaceDeviceCache14setControlFuncEPvPFvS0_PS_jyyE',
            '__ZN20IOSurfaceDeviceCache10setCurrentEv',
            '__ZN20IOSurfaceDeviceCache20processorDataUpdatedEb',
            '__ZN20IOSurfaceSharedEvent15signalCompletedEy',
        ]
        kc_plan = json.loads((tree / 'scripts/data/ioaccelerator-base-abi-26C5035r.json').read_text())
        kc_slide = int(kc_plan['collection_slide'], 16)
        kc_candidates = []
        for root_dir in (tree / '.cache', tree / 'build', tree.parent):
            if root_dir.is_dir():
                for p in root_dir.rglob('*'):
                    if p.is_file() and p.stat().st_size > 20 * 1024 * 1024 and (
                        'kernelcache' in p.name.lower() or 'kext' in p.name.lower() or 'collection' in p.name.lower() or '26c5035r' in p.name.lower()
                    ):
                        kc_candidates.append(p)
        resolved = {}
        for kc in kc_candidates:
            out_nm = subprocess.run(['xcrun', 'llvm-nm', '-n', str(kc)], capture_output=True, text=True)
            if out_nm.returncode != 0:
                continue
            hits = {}
            for line in out_nm.stdout.splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[2] in iosurf_syms:
                    hits[parts[2]] = int(parts[0], 16)
            if len(hits) == len(iosurf_syms):
                resolved = hits
                print(f'Resolved all {len(resolved)} IOSurface symbols from {kc.name}')
                break
        require(len(resolved) == len(iosurf_syms),
                f'Could not resolve all IOSurface symbols (found {len(resolved)}/{len(iosurf_syms)}): missing={sorted(set(iosurf_syms)-set(resolved))}')
        is_text, is_addrs = '.text\n.p2align 2\n', ''
        for name, addr in sorted(resolved.items()):
            is_addrs += f'.globl {name}.original\n.set {name}.original, {addr + kc_slide:#x}\n'
            is_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
        (objs_dir / 'iosurface-bindings.S').write_text(is_text)
        (objs_dir / 'iosurface-addresses.S').write_text(is_addrs)
        assemble(objs_dir / 'iosurface-bindings.S', objs_dir / 'iosurface-bindings.o')
        assemble(objs_dir / 'iosurface-addresses.S', objs_dir / 'iosurface-addresses.o')
        objects += [objs_dir / 'iosurface-bindings.o', objs_dir / 'iosurface-addresses.o']

    # 4. Build staged AGXAccelerator against macOS 27.3 (26C5035r) IOGraphicsFamily IOAccelerator ABI
    plan_path = tree / 'scripts/data/ioaccelerator-base-abi-26C5035r.json'
    require(plan_path.is_file(), f'Missing IOAccelerator ABI plan: {plan_path}')
    plan = json.loads(plan_path.read_text())
    require(not plan['operational_overrides'] and plan['instance_bytes'] == 136 and plan['virtual_entries'] == 272,
            'Unexpected macOS 27.3 IOAccelerator base ABI')
    acc_src = adreno_dir / 'NativeAdrenoAccelerator.cpp'
    acc_obj = objs_dir / 'NativeAdrenoAccelerator.o'
    acc_late = objs_dir / 'NativeAdrenoAccelerator.late.o'
    acc_extra = ('-Dnative_adreno_new_user_client=iceland_gpu_new_user_client',) if (tm_dir and (tm_dir / 'kernel/GpuDevice.cpp').is_file()) else ()
    compile_cpp(acc_src, acc_obj, acc_extra)
    raw = acc_obj.read_bytes()
    syms = object_symbols(raw)
    mangled = '13IOAccelerator'
    bindings = {
        f'__ZN{mangled}C2EPK11OSMetaClass': int(plan['protected_compatible_constructor_aliases'][0], 16),
        f'__ZN{mangled}D2Ev': int(plan['nondeleting_destructor'], 16),
        f'__ZN{mangled}10gMetaClassE': int(plan['metaclass'], 16),
    }
    undefined = {n for n, _, k in syms if k == 1 and mangled in n}
    extra = undefined - set(bindings)
    require(not extra and (undefined & set(bindings)), f'Unexpected IOAccelerator imports: {sorted(extra)}')
    slide = int(plan['collection_slide'], 16)
    text, addrs = '.text\n.p2align 2\n', ''
    for name, addr in sorted(bindings.items()):
        if name not in undefined:
            continue
        if name.endswith('gMetaClassE'):
            addrs += f'.globl {name}\n.set {name}, {addr + slide:#x}\n'
        else:
            addrs += f'.globl {name}.original\n.set {name}.original, {addr + slide:#x}\n'
            text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
    (objs_dir / 'acc-bindings.S').write_text(text)
    (objs_dir / 'acc-addresses.S').write_text(addrs)
    assemble(objs_dir / 'acc-bindings.S', objs_dir / 'acc-bindings.o')
    assemble(objs_dir / 'acc-addresses.S', objs_dir / 'acc-addresses.o')
    make_late(objcopy, acc_obj, acc_late, 'NativeAdrenoAccelerator.cpp')
    objects += [acc_late, objs_dir / 'acc-bindings.o', objs_dir / 'acc-addresses.o']

    # 5. Archive into build/adreno740/libAdreno740.a
    archive = out / 'libAdreno740.a'
    archive.unlink(missing_ok=True)
    run(['xcrun', 'ar', 'rcs', str(archive), *map(str, objects)])
    print(f'SUCCESS Adreno840 (OPD2513 pure UniXNU): {len(objects)} objects -> {archive} ({archive.stat().st_size} B)')


if __name__ == '__main__':
    main()
