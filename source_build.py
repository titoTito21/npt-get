#!/usr/bin/env python3
"""Build common source layouts in an isolated environment, without installing."""
import os
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    source = root / 'source'
    env = os.environ.copy()
    env.update(HOME=str(root / 'home'), XDG_CONFIG_HOME=str(root / 'config'),
               XDG_RUNTIME_DIR=str(root / 'runtime'), XDG_CACHE_HOME=str(root / 'cache'),
               DBUS_SESSION_BUS_ADDRESS='disabled:', PATH=str(root / 'bin') + os.pathsep + env.get('PATH', ''))
    deps_file = root / 'dependencies'
    dependencies = deps_file.read_text().splitlines() if deps_file.is_file() else []
    for variable, suffixes in {
        'PATH': ['bin'], 'PKG_CONFIG_PATH': ['lib/pkgconfig', 'share/pkgconfig'],
        'CMAKE_PREFIX_PATH': [''], 'CPATH': ['include'], 'LIBRARY_PATH': ['lib'],
        'LD_LIBRARY_PATH': ['lib'],
    }.items():
        paths = [str(Path(dep) / suffix) for dep in dependencies for suffix in suffixes if (Path(dep) / suffix).is_dir()]
        if paths:
            env[variable] = os.pathsep.join(paths + ([env[variable]] if env.get(variable) else []))
    # Keep the speech stand-in first even when dependencies provide binaries.
    env['PATH'] = str(root / 'bin') + os.pathsep + env['PATH']
    env.pop('DISPLAY', None)
    env.pop('WAYLAND_DISPLAY', None)
    if shutil.which('spd-say', path=env['PATH']) != str(root / 'bin' / 'spd-say'):
        print('Speech stand-in is not active.', file=sys.stderr)
        return 1
    def run(args):
        print('+', ' '.join(args), flush=True)
        return subprocess.run(args, cwd=source, env=env, check=False).returncode
    if (source / 'PKGBUILD').is_file():
        packages = root / 'packages'
        packages.mkdir(exist_ok=True)
        env['PKGDEST'] = str(packages)
        if len(sys.argv) > 2 and sys.argv[2] == 'install':
            archives = sorted(packages.glob('*.pkg.tar.*'))
            if not archives:
                print('No AUR package archive was built.', file=sys.stderr); return 1
            stage = root / 'stage'
            stage.mkdir(exist_ok=True)
            for archive in archives:
                code = run(['bsdtar', '-xf', str(archive), '-C', str(stage)])
                if code: return code
            return 0
        makepkg = shutil.which('makepkg', path=env['PATH'])
        if not makepkg:
            print('makepkg was not found.', file=sys.stderr); return 1
        config = Path(makepkg).resolve().parent.parent / 'etc/makepkg.conf'
        return run(['makepkg', '--config', str(config), '--nodeps', '--nocheck', '--noconfirm', '--nosign'])
    if len(sys.argv) > 2 and sys.argv[2] == 'install':
        stage = root / 'stage'
        stage.mkdir(exist_ok=True)
        env['DESTDIR'] = str(stage)
        if (source / 'CMakeLists.txt').is_file():
            return run(['cmake', '--install', 'build'])
        if (source / 'meson.build').is_file():
            return run(['meson', 'install', '-C', 'build', '--no-rebuild'])
        return run(['make', 'install', 'prefix=/usr', 'PREFIX=/usr'])
    if (source / 'CMakeLists.txt').is_file():
        code = run(['cmake', '-S', '.', '-B', 'build', '-DCMAKE_INSTALL_PREFIX=/usr'])
        return code or run(['cmake', '--build', 'build'])
    if (source / 'meson.build').is_file():
        code = run(['meson', 'setup', 'build', '--prefix', '/usr'])
        return code or run(['meson', 'compile', '-C', 'build'])
    if (source / 'configure').is_file():
        code = run(['sh', './configure', '--prefix=/usr'])
        return code or run(['make'])
    if (source / 'Makefile').is_file() or (source / 'makefile').is_file():
        return run(['make'])
    print('No supported build system found (CMake, Meson, configure or Makefile).', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
