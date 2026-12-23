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
    libdirs = [str(Path(dep) / 'lib') for dep in dependencies if (Path(dep) / 'lib').is_dir()]
    if libdirs:
        linker_flags = ' '.join('-Wl,-rpath,' + path for path in libdirs)
        env['LDFLAGS'] = (env.get('LDFLAGS', '') + ' ' + linker_flags).strip()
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
            # Use makepkg's staged files. On NixOS fakeroot may record wrong
            # permissions in the Arch archive even when the staged files are correct.
            package_dirs = [p for p in (source / 'pkg').iterdir() if p.is_dir()]
            if not package_dirs:
                print('No staged AUR package files were found.', file=sys.stderr); return 1
            for package in package_dirs:
                shutil.copytree(package, stage, symlinks=True, dirs_exist_ok=True)
            # Retain Nix store dependencies and make them visible to ELF files.
            usr = stage / 'usr'
            if usr.is_dir() and dependencies:
                refs = usr / 'share/npt-get/dependencies'
                refs.mkdir(parents=True, exist_ok=True)
                for index, dep in enumerate(dependencies):
                    (refs / str(index)).symlink_to(dep)
                rpath = ':'.join(libdirs)
                for item in usr.rglob('*'):
                    if item.is_symlink() or not item.is_file(): continue
                    try:
                        with item.open('rb') as f: is_elf = f.read(4) == b'\x7fELF'
                    except OSError:
                        continue
                    if not is_elf: continue
                    probe = subprocess.run(['patchelf', '--print-rpath', str(item)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if probe.returncode == 0 and rpath:
                        code = run(['patchelf', '--add-rpath', rpath, str(item)])
                        if code: return code
                    interpreter = subprocess.run(['patchelf', '--print-interpreter', str(item)], env=env, capture_output=True, text=True)
                    if interpreter.returncode == 0 and interpreter.stdout.strip().startswith(('/lib/', '/lib64/')):
                        loader_name = Path(interpreter.stdout.strip()).name
                        loader = next((Path(dep) / 'lib' / loader_name for dep in dependencies if (Path(dep) / 'lib' / loader_name).is_file()), None)
                        if loader is None:
                            print('Cannot find a Nix dynamic loader for ' + str(item), file=sys.stderr); return 1
                        code = run(['patchelf', '--set-interpreter', str(loader), str(item)])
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
    if not (source / 'configure').is_file() and any((source / name).is_file() for name in ('configure.ac', 'configure.in')):
        code = run(['autoreconf', '--install', '--force'])
        if code: return code
        if not (source / 'configure').is_file():
            print('Autoreconf did not generate a configure script.', file=sys.stderr)
            return 1
    if (source / 'configure').is_file():
        code = run(['sh', './configure', '--prefix=/usr'])
        return code or run(['make'])
    if any((source / name).is_file() for name in ('Makefile', 'makefile', 'GNUmakefile')):
        return run(['make'])
    lang = env.get('LC_ALL') or env.get('LC_MESSAGES') or env.get('LANG', '')
    if lang.lower().split('.')[0].split('_')[0].split('@')[0] == 'pl':
        print('Nie znaleziono plików budowania projektu. Potrzebny jest meson.build, CMakeLists.txt, configure.ac lub Makefile.', file=sys.stderr)
    else:
        print('No project build files found. A meson.build, CMakeLists.txt, configure.ac or Makefile is needed.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
