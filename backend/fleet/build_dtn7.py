"""Build the pinned DTN7 daemon for this Mac and optionally ARM64 Linux boats."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

COMMIT = '4d1f6e034034639e09404cc54450b5b2bf153eac'
URL = 'https://github.com/dtn7/dtn7-rs.git'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--linux-arm64', action='store_true', help='Also cross-build the Pi binary; requires rustup and uv')
    parser.add_argument('--state', default='state')
    args = parser.parse_args()
    state = Path(args.state).resolve()
    source, output = state / 'dtn7-src', state / 'dtn7-bin'
    def run(argv, **kw):
        subprocess.run([str(value) for value in argv], check=True, **kw)
    if not source.exists():
        run(['git', 'clone', '--depth', '1', '--branch', 'v0.21.0', URL, source])
    actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    if actual != COMMIT:
        raise ValueError('Build checkout must be the pinned v0.21.0 commit; refusing to change an existing checkout')
    patch = Path(__file__).with_name('dtn7-sled.patch').resolve()
    applied = subprocess.run(['git', '-C', str(source), 'apply', '--reverse', '--check', str(patch)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not applied:
        run(['git', '-C', source, 'apply', '--check', patch])
        run(['git', '-C', source, 'apply', patch])
    changes = subprocess.check_output(['git', '-C', str(source), 'diff', '--no-ext-diff', 'HEAD'])
    if changes != patch.read_bytes():
        raise ValueError('Build checkout has changes beyond the checked-in sled patch')
    build = ['--manifest-path', source / 'Cargo.toml', '--locked', '--release', '-p', 'dtn7', '--bin', 'dtnd',
             '--no-default-features', '--features', 'store_sled']
    run(['cargo', 'build', *build])
    output.mkdir(parents=True, exist_ok=True)
    import platform
    native = f'dtnd-{platform.system().lower()}-{platform.machine().replace("aarch64", "arm64")}'
    shutil.copy2(source / 'target/release/dtnd', output / native)
    binaries = [native]
    if args.linux_arm64:
        tools = state / 'dtn7-tools'
        python = tools / 'bin/python'
        if not python.exists():
            run(['uv', 'venv', '--python', sys.executable, tools])
        run(['uv', 'pip', 'install', '--python', python, 'cargo-zigbuild==0.25.0', 'ziglang==0.17.1'])
        zig = Path(subprocess.check_output([str(python), '-c', 'import ziglang;from pathlib import Path;print(Path(ziglang.__file__).parent/"zig")'], text=True).strip())
        link = tools / 'bin/zig'
        if not link.exists():link.symlink_to(zig)
        env = dict(os.environ, PATH=str(tools / 'bin') + os.pathsep + os.environ['PATH'])
        run(['rustup', 'target', 'add', 'aarch64-unknown-linux-musl'])
        run(['cargo', 'zigbuild', *build, '--target', 'aarch64-unknown-linux-musl'], env=env)
        shutil.copy2(source / 'target/aarch64-unknown-linux-musl/release/dtnd', output / 'dtnd-linux-arm64')
        binaries.append('dtnd-linux-arm64')
    manifest = dict(upstream=URL, version='0.21.0', commit=COMMIT, features=['store_sled'], patches={'dtn7-sled.patch': hashlib.sha256(patch.read_bytes()).hexdigest()}, binaries={
        name: hashlib.sha256((output / name).read_bytes()).hexdigest() for name in binaries})
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
