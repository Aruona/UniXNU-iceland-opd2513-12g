#!/usr/bin/env python3
"""Build TurnipMetal.bundle (arm64e macOS) natively on a macOS runner for OPD2513 (Adreno 840).

Adapts yzddmr6/TurnipMetal's tools/metal_{backend,compiler,driver}.py (no Docker needed)
following AristraHane/AetherMetal's native macOS build pattern:
  1. Prepares pinned Mesa (from TurnipMetal/pins/mesa.lock.toml) + TurnipMetal's mesa/series.
  2. Builds host Mesa compiler + builtin_shaders.h, then arm64e Mesa compiler & driver archives.
  3. Downloads/unpacks pinned LLVM 21.1.8 source (SHA-256 verified) and builds the 12 bitcode libs.
  4. Builds libAdrenoCompiler.dylib (arm64e) and TurnipMetal.bundle (arm64e).
  5. Ad-hoc signs BOTH with --pagesize UNIXNU_PAGE_SIZE (default 4096), verifies with codesign --verify,
     and emits TurnipMetal.json with SHA-256 and CDHashes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request

DEVICE = Path(__file__).resolve().parents[1]
LLVM_LIBRARIES = (
    'BitReader', 'ScalarOpts', 'TransformUtils', 'Analysis', 'ProfileData',
    'Core', 'Remarks', 'BitstreamReader', 'BinaryFormat', 'TargetParser',
    'Support', 'Demangle',
)
DEPLOYMENT = '26.0'


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def ask(*args):
    return run(*args, capture_output=True, text=True).stdout.strip()


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def find_llvm_bin() -> Path:
    candidates = []
    if os.environ.get('LLVM'):
        candidates.append(Path(os.environ['LLVM']) / 'bin')
        candidates.append(Path(os.environ['LLVM']))
    brew = shutil.which('brew')
    if brew:
        for pkg in ('llvm@21', 'llvm@22', 'llvm'):
            p = subprocess.run([brew, '--prefix', pkg], capture_output=True, text=True)
            if p.returncode == 0 and p.stdout.strip():
                candidates.append(Path(p.stdout.strip()) / 'bin')
    candidates += [
        Path('/opt/homebrew/opt/llvm@22/bin'),
        Path('/opt/homebrew/opt/llvm/bin'),
        Path('/usr/local/opt/llvm/bin'),
        Path.home() / 'x64-tools/conda/bin',
    ]
    for c in candidates:
        if (c / 'clang++').is_file() and (c / 'llvm-ar').is_file() and (c / 'llvm-nm').is_file():
            return c
    raise SystemExit('Could not find Homebrew LLVM (need clang++, llvm-ar, llvm-nm)')


def unpack_llvm(tm_repo: Path, inputs: Path, llvm_root: Path):
    pin = tomllib.loads((tm_repo / 'pins/metal-compiler.lock.toml').read_text())['llvm']
    inputs.mkdir(parents=True, exist_ok=True)
    llvm_root.mkdir(parents=True, exist_ok=True)
    for name, expected_sha in pin['sha256'].items():
        tree = llvm_root / name
        stamp = llvm_root / f'{name}.sha256'
        if stamp.is_file() and stamp.read_text().strip() == expected_sha and tree.is_dir():
            continue
        archive = inputs / f'{name}-{pin["version"]}.src.tar.xz'
        if not archive.is_file() or digest(archive) != expected_sha:
            url = pin['url'].format(name=name)
            print(f'[turnipmetal] downloading {url}', flush=True)
            partial = archive.with_suffix(archive.suffix + '.partial')
            urllib.request.urlretrieve(url, partial)
            if digest(partial) != expected_sha:
                partial.unlink(missing_ok=True)
                raise SystemExit(f'SHA-256 mismatch for {archive.name}')
            partial.replace(archive)
        shutil.rmtree(tree, ignore_errors=True)
        tree.mkdir(parents=True)
        print(f'[turnipmetal] unpacking {archive.name}', flush=True)
        run('tar', '-xJf', archive, '-C', tree, '--strip-components=1')
        stamp.write_text(expected_sha + '\n')
    return pin['version']


def write_darwin_cross(path: Path, llvm_bin: Path, ld: str, sdk: Path, ccache: str | None) -> Path:
    flags = ['-target', 'arm64e-apple-macos14.0', '-isysroot', str(sdk), '-fstack-protector-strong']
    def tool(name: str):
        p = str(llvm_bin / name)
        return [ccache, p] if ccache else [p]
    text = (
        '[binaries]\n'
        f"c = {tool('clang')!r}\n"
        f"cpp = {tool('clang++')!r}\n"
        f"objc = {tool('clang')!r}\n"
        f"ar = {str(llvm_bin / 'llvm-ar')!r}\n"
        "pkg-config = '/usr/bin/false'\n"
        "[host_machine]\n"
        "system = 'darwin'\n"
        "subsystem = 'macos'\n"
        "kernel = 'xnu'\n"
        "cpu_family = 'aarch64'\n"
        "cpu = 'arm64'\n"
        "endian = 'little'\n"
        "[properties]\n"
        "needs_exe_wrapper = true\n"
        "[built-in options]\n"
        f"c_args = {flags!r}\n"
        f"c_link_args = {[*flags, '--ld-path=' + ld]!r}\n"
        f"cpp_args = {flags!r}\n"
        f"cpp_link_args = {[*flags, '--ld-path=' + ld]!r}\n"
        f"objc_args = {flags!r}\n"
        f"objc_link_args = {[*flags, '--ld-path=' + ld]!r}\n"
    )
    if not path.is_file() or path.read_text() != text:
        path.write_text(text)
    return path


def cdhash_of(exe: Path) -> str:
    detail = subprocess.run(
        ['codesign', '--display', '--verbose=4', str(exe)],
        capture_output=True, text=True, check=True,
    ).stderr
    m = re.search(r'^CDHash=([0-9a-f]{40})$', detail, re.M)
    if not m:
        raise SystemExit(f'No CDHash found for {exe}')
    return m.group(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--turnipmetal', type=Path, required=True, help='Patched TurnipMetal checkout')
    parser.add_argument('--work', type=Path, required=True, help='Build/cache work directory')
    parser.add_argument('--inputs', type=Path, required=True, help='Downloads cache (Mesa git, LLVM tarballs)')
    parser.add_argument('--pagesize', default=os.environ.get('UNIXNU_PAGE_SIZE', '4096'))
    parser.add_argument('--jobs', default=str(os.cpu_count() or 4))
    args = parser.parse_args()

    tm = args.turnipmetal.resolve()
    work = args.work.resolve()
    inputs = args.inputs.resolve()
    pagesize = str(args.pagesize)
    jobs = str(args.jobs)
    work.mkdir(parents=True, exist_ok=True)
    inputs.mkdir(parents=True, exist_ok=True)

    llvm_bin = find_llvm_bin()
    ccache = shutil.which('ccache')
    ld = '/usr/bin/ld'
    sdk = Path(ask('xcrun', '--sdk', 'macosx', '--show-sdk-path'))
    sdk_ver = ask('xcrun', '--sdk', 'macosx', '--show-sdk-version')
    print(f'[turnipmetal] llvm={llvm_bin} sdk={sdk} ({sdk_ver}) ccache={ccache} jobs={jobs} pagesize={pagesize}', flush=True)

    # Ensure Homebrew bison (macOS system bison is 2.3, Mesa needs >= 3.x) is first on PATH
    brew = shutil.which('brew')
    extra_paths = []
    if brew:
        b = subprocess.run([brew, '--prefix', 'bison'], capture_output=True, text=True)
        if b.returncode == 0 and b.stdout.strip():
            extra_paths.append(str(Path(b.stdout.strip()) / 'bin'))
    os.environ['PATH'] = ':'.join([*extra_paths, os.environ.get('PATH', '')])
    os.environ['TOOLCHAIN'] = f'macos-llvm-nopkg-{llvm_bin}-{digest(sdk / "SDKSettings.json")[:12]}'
    os.environ['PKG_CONFIG'] = '/usr/bin/false'
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['PYTHONHASHSEED'] = '1'
    os.environ['ZERO_AR_DATE'] = '1'
    os.environ['JOBS'] = jobs
    if ccache:
        os.environ.setdefault('CCACHE_DIR', str(inputs / 'ccache'))
        os.environ.setdefault('CCACHE_MAXSIZE', '8G')
        os.environ.setdefault('CCACHE_NOHASHDIR', '1')
        os.environ.setdefault('CCACHE_SLOPPINESS', 'include_file_ctime,include_file_mtime')
        os.environ.setdefault('CCACHE_COMPILERCHECK', 'content')
        os.environ.setdefault('CC', f'{ccache} cc')
        os.environ.setdefault('CXX', f'{ccache} c++')
        os.environ.setdefault('CC_FOR_BUILD', f'{ccache} cc')
        os.environ.setdefault('CXX_FOR_BUILD', f'{ccache} c++')

    # Import TurnipMetal's official build modules directly
    sys.path.insert(0, str(tm / 'tools'))
    sys.dont_write_bytecode = True
    import metal_backend as mb
    import metal_driver as md

    mb.LLVM = llvm_bin
    mb.LINKER = ld
    md.LLVM = llvm_bin
    md.LD = ld
    md.SDK = sdk
    md.SDK_VERSION = sdk_ver
    md.DEPLOYMENT = DEPLOYMENT

    # Verify chipID patch is active
    shader_abi = (tm / 'shader_abi.h').read_text(encoding='utf-8')
    if '0x44050a31' not in shader_abi:
        raise SystemExit('TurnipMetal/shader_abi.h is not patched for Adreno 840 (0x44050a31)!')

    # 1. Fetch & prepare pinned Mesa
    backend_out = work / 'backend'
    backend_out.mkdir(parents=True, exist_ok=True)
    mesa_store = inputs / 'mesa.git'
    mesa_tree = backend_out / 'mesa'
    print(f'[turnipmetal] fetching pinned Mesa {mb.PIN["commit"][:12]}...', flush=True)
    mb.fetch(mesa_store)
    print('[turnipmetal] preparing patched Mesa tree...', flush=True)
    mb.prepare(mesa_store, mesa_tree)

    # 2. Build host compiler + builtin_shaders.h
    release = ['buildtype=release', 'b_ndebug=true']
    checked = ['buildtype=debugoptimized']
    without_kernel = 'freedreno-kmds=wsl'
    print('[turnipmetal] building host Mesa Turnip compiler...', flush=True)
    host = mb.Build(mesa_tree, backend_out / 'build-host-compiler', [without_kernel, *checked], jobs=jobs)
    host.nm = llvm_bin / 'llvm-nm'
    host.ar = llvm_bin / 'llvm-ar'
    host.prefix = '_'
    host_lib = host.archive(backend_out / 'host-compiler/libturnip.a', vulkan=False)
    builtin_hdr = mb.builtin_shaders(host, host_lib, backend_out, sanitize=False)
    print(f'[turnipmetal] generated {builtin_hdr}', flush=True)

    # 3. Cross-build arm64e Mesa compiler & driver static archives
    cross = write_darwin_cross(backend_out / 'darwin.cross', llvm_bin, ld, sdk, ccache)
    print('[turnipmetal] building arm64e Mesa Turnip compiler...', flush=True)
    compiler_build = mb.Build(mesa_tree, backend_out / 'build-compiler', [without_kernel, *release], cross, jobs)
    compiler_lib = compiler_build.archive(backend_out / 'compiler/libturnip.a', vulkan=False)
    (backend_out / 'compiler/flags').write_text(compiler_build.flags())

    print('[turnipmetal] building arm64e Mesa Turnip backend...', flush=True)
    driver_build = mb.Build(
        mesa_tree,
        backend_out / 'build-driver',
        ['freedreno-kmds=darwin', f'turnip-builtin-shaders={builtin_hdr}', *release],
        cross,
        jobs,
    )
    adreno_lib = driver_build.archive(backend_out / 'driver/libadreno.a', vulkan=True)
    (backend_out / 'driver/flags').write_text(f'-isystem{mesa_tree / "include"}\n')
    print(f'[turnipmetal] built {compiler_lib.name} ({compiler_lib.stat().st_size} B), {adreno_lib.name} ({adreno_lib.stat().st_size} B)', flush=True)

    # 4. Build LLVM 21.1.8 bitcode-reader static libs for arm64e-apple-macos26.0
    comp_out = work / 'compiler'
    comp_out.mkdir(parents=True, exist_ok=True)
    llvm_src_root = comp_out / 'llvm'
    llvm_ver = unpack_llvm(tm, inputs, llvm_src_root)
    tblgen_build = comp_out / 'llvm-tblgen-host'
    tblgen_bin = tblgen_build / 'bin/llvm-tblgen'
    if not tblgen_bin.is_file():
        print('[turnipmetal] building matching host llvm-tblgen (LLVM ' + llvm_ver + ')...', flush=True)
        tblgen_opts = dict(
            CMAKE_OSX_SYSROOT=str(sdk),
            CMAKE_BUILD_TYPE='Release',
            CMAKE_C_COMPILER='/usr/bin/clang',
            CMAKE_CXX_COMPILER='/usr/bin/clang++',
            LLVM_TARGETS_TO_BUILD='',
            LLVM_BUILD_TOOLS='OFF',
            LLVM_INCLUDE_TESTS='OFF',
            LLVM_INCLUDE_UTILS='OFF',
            LLVM_INCLUDE_EXAMPLES='OFF',
            LLVM_INCLUDE_BENCHMARKS='OFF',
            LLVM_INCLUDE_DOCS='OFF',
            LLVM_ENABLE_ZLIB='OFF',
            LLVM_ENABLE_ZSTD='OFF',
            LLVM_ENABLE_LIBXML2='OFF',
            LLVM_ENABLE_LIBEDIT='OFF',
            LLVM_ENABLE_LIBPFM='OFF',
            LLVM_ENABLE_ASSERTIONS='OFF',
            LLVM_ENABLE_CRASH_OVERRIDES='OFF',
            LLVM_ENABLE_BACKTRACES='OFF',
        )
        if ccache:
            tblgen_opts['CMAKE_C_COMPILER_LAUNCHER'] = ccache
            tblgen_opts['CMAKE_CXX_COMPILER_LAUNCHER'] = ccache
        tblgen_build.mkdir(parents=True, exist_ok=True)
        run('cmake', '-G', 'Ninja', '-S', llvm_src_root / 'llvm', '-B', tblgen_build, *(f'-D{k}={v}' for k, v in tblgen_opts.items()))
        run('ninja', '-C', tblgen_build, '-j' + jobs, 'llvm-tblgen')
    llvm_build_dir = comp_out / 'llvm-build'
    target = ['-target', f'arm64e-apple-macos{DEPLOYMENT}', '-isysroot', str(sdk), '-fstack-protector-strong']
    cmake_opts = dict(
        CMAKE_SYSTEM_NAME='Darwin',
        CMAKE_SYSTEM_PROCESSOR='arm64',
        CMAKE_CROSSCOMPILING='ON',
        CMAKE_OSX_SYSROOT=str(sdk),
        CMAKE_BUILD_TYPE='MinSizeRel',
        CMAKE_C_COMPILER=str(llvm_bin / 'clang'),
        CMAKE_CXX_COMPILER=str(llvm_bin / 'clang++'),
        CMAKE_ASM_COMPILER=str(llvm_bin / 'clang'),
        CMAKE_AR=str(llvm_bin / 'llvm-ar'),
        CMAKE_RANLIB=str(llvm_bin / 'llvm-ranlib'),
        CMAKE_C_FLAGS=' '.join(target),
        CMAKE_CXX_FLAGS=' '.join(target),
        CMAKE_TRY_COMPILE_TARGET_TYPE='STATIC_LIBRARY',
        LLVM_NATIVE_TOOL_DIR=str(tblgen_build / 'bin'),
        LLVM_TABLEGEN=str(tblgen_bin),
        LLVM_HOST_TRIPLE='arm64e-apple-darwin25',
        LLVM_TARGETS_TO_BUILD='',
        LLVM_BUILD_TOOLS='OFF',
        LLVM_INCLUDE_TESTS='OFF',
        LLVM_INCLUDE_UTILS='OFF',
        LLVM_INCLUDE_EXAMPLES='OFF',
        LLVM_INCLUDE_BENCHMARKS='OFF',
        LLVM_INCLUDE_DOCS='OFF',
        LLVM_ENABLE_ZLIB='OFF',
        LLVM_ENABLE_ZSTD='OFF',
        LLVM_ENABLE_LIBXML2='OFF',
        LLVM_ENABLE_LIBEDIT='OFF',
        LLVM_ENABLE_LIBPFM='OFF',
        LLVM_ENABLE_ASSERTIONS='OFF',
        LLVM_ENABLE_CRASH_OVERRIDES='OFF',
        LLVM_ENABLE_BACKTRACES='OFF',
    )
    if ccache:
        cmake_opts['CMAKE_C_COMPILER_LAUNCHER'] = ccache
        cmake_opts['CMAKE_CXX_COMPILER_LAUNCHER'] = ccache
    archives = [p.read_text().strip() for p in sorted(llvm_src_root.glob('*.sha256'))]
    stamp = llvm_build_dir / 'options'
    wanted = '\n'.join([os.environ['TOOLCHAIN'], *archives, *(f'{k}={v}' for k, v in cmake_opts.items())])
    if not stamp.is_file() or stamp.read_text() != wanted:
        shutil.rmtree(llvm_build_dir, ignore_errors=True)
        llvm_build_dir.mkdir(parents=True)
        run('cmake', '-G', 'Ninja', '-S', llvm_src_root / 'llvm', '-B', llvm_build_dir, *(f'-D{k}={v}' for k, v in cmake_opts.items()))
        stamp.write_text(wanted)
    print('[turnipmetal] building LLVM bitcode reader libraries...', flush=True)
    run('ninja', '-C', llvm_build_dir, '-j' + jobs, *('LLVM' + n for n in LLVM_LIBRARIES))
    llvm_libs = [llvm_build_dir / f'lib/libLLVM{n}.a' for n in LLVM_LIBRARIES]

    # 5. Compile compiler/*.cpp -> libAdrenoCompiler.dylib
    comp_objs_dir = comp_out / 'objects'
    comp_objs_dir.mkdir(exist_ok=True)
    turnip_flags = [f for f in (backend_out / 'compiler/flags').read_text().splitlines() if f]
    comp_includes = [f'-isystem{llvm_src_root / "llvm/include"}', f'-isystem{llvm_build_dir / "include"}']
    comp_flags = [*target, '-std=c++20', '-O2', '-fno-rtti', '-fvisibility=hidden', '-Wall', *turnip_flags, *comp_includes]
    comp_prefix = [ccache, str(llvm_bin / 'clang++')] if ccache else [str(llvm_bin / 'clang++')]
    comp_sources = sorted((tm / 'compiler').glob('*.cpp'))
    pairs = [(s, comp_objs_dir / (s.stem + '.o')) for s in comp_sources]
    print(f'[turnipmetal] compiling {len(pairs)} shader compiler units...', flush=True)
    with ThreadPoolExecutor(int(jobs)) as pool:
        list(pool.map(lambda p: run(*comp_prefix, *comp_flags, '-c', p[0], '-o', p[1]), pairs))
    comp_objs = [o for _, o in pairs]
    plugin = comp_out / 'libMetalCompiler.dylib'
    run(
        ld, '-dylib', '-arch', 'arm64e', '-platform_version', 'macos', DEPLOYMENT, sdk_ver,
        '-syslibroot', sdk, '-dead_strip', '-S', '-x',
        '-install_name', '@rpath/' + plugin.name,
        '-exported_symbol', '_MTLCompiler*',
        '-o', plugin, *comp_objs, compiler_lib, *llvm_libs,
        '-lc++', '-lz', '-lSystem',
    )
    print(f'[turnipmetal] linked {plugin.name} ({plugin.stat().st_size} B)', flush=True)

    # 6. Compile driver/**/*.mm -> TurnipMetal bundle executable
    drv_out = work / 'driver'
    drv_out.mkdir(parents=True, exist_ok=True)
    md.FLAGS = [
        '-target', f'arm64e-apple-macos{DEPLOYMENT}', '-isysroot', str(sdk),
        '-std=c++20', '-O2', '-fobjc-arc', '-fno-exceptions',
        '-fvisibility=hidden', '-fstack-protector-strong', '-Wall',
    ]
    print('[turnipmetal] compiling Metal driver Objective-C++ units...', flush=True)
    drv_objs = md.compile_units(mesa_tree / 'include', drv_out / 'objects')
    drv_exe = drv_out / 'TurnipMetal'
    md.link(drv_objs, [adreno_lib], drv_out / 'frameworks', drv_exe, '-S')
    print(f'[turnipmetal] linked {drv_exe.name} ({drv_exe.stat().st_size} B)', flush=True)

    # 7. Assemble TurnipMetal.bundle & ad-hoc sign with native codesign --pagesize
    bundle = work / 'TurnipMetal.bundle'
    shutil.rmtree(bundle, ignore_errors=True)
    contents = bundle / 'Contents'
    macos_dir = contents / 'MacOS'
    res_dir = contents / 'Resources'
    macos_dir.mkdir(parents=True)
    res_dir.mkdir(parents=True)
    shutil.copyfile(tm / 'driver/Info.plist', contents / 'Info.plist')
    (contents / 'Info.plist').chmod(0o644)
    shutil.copyfile(drv_exe, macos_dir / 'TurnipMetal')
    (macos_dir / 'TurnipMetal').chmod(0o755)
    shutil.copyfile(plugin, res_dir / 'libAdrenoCompiler.dylib')
    (res_dir / 'libAdrenoCompiler.dylib').chmod(0o755)
    (res_dir / 'compiler.identity').write_bytes(md.compiler_identity(plugin))
    (res_dir / 'compiler.identity').chmod(0o644)

    for target_path, bid in (
        (res_dir / 'libAdrenoCompiler.dylib', 'org.erhai.TurnipMetal.compiler'),
        (bundle, 'org.erhai.TurnipMetal'),
    ):
        run('codesign', '--force', '--sign', '-', '--pagesize', pagesize, '--identifier', bid, target_path)
    run('codesign', '--verify', '--strict', res_dir / 'libAdrenoCompiler.dylib')
    run('codesign', '--verify', '--strict', bundle)

    tm_cdhash = cdhash_of(macos_dir / 'TurnipMetal')
    cc_cdhash = cdhash_of(res_dir / 'libAdrenoCompiler.dylib')
    meta = {
        'chip_id': '0x44050a31',
        'mesa': mb.PIN['commit'],
        'llvm': llvm_ver,
        'pagesize': int(pagesize),
        'turnipmetal_cdhash': tm_cdhash,
        'compiler_cdhash': cc_cdhash,
        'turnipmetal_size': (macos_dir / 'TurnipMetal').stat().st_size,
        'compiler_size': (res_dir / 'libAdrenoCompiler.dylib').stat().st_size,
        'compiler_sha256': digest(res_dir / 'libAdrenoCompiler.dylib'),
        'turnipmetal_sha256': digest(macos_dir / 'TurnipMetal'),
    }
    (work / 'TurnipMetal.json').write_text(json.dumps(meta, indent=2) + '\n', encoding='utf-8')
    print('[turnipmetal] SUCCESS:', json.dumps(meta), flush=True)


if __name__ == '__main__':
    main()
