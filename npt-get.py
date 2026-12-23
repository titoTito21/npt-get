#!/usr/bin/env python3
import argparse
import json
import hashlib
import getpass
import shutil
import tempfile
import os
import re
import shlex
import subprocess
import sys
import urllib.request
import urllib.parse
from pathlib import Path


def polish():
    lang = os.environ.get('LC_ALL') or os.environ.get('LC_MESSAGES') or os.environ.get('LANG', '')
    return bool(re.match(r'^pl(?:[_\-.@]|$)', lang, re.I))


def tr(pl, en):
    return pl if polish() else en


def detected_dependencies(source_dir):
    """Find literal dependency declarations; dynamic expressions need manual input."""
    found = []
    patterns = [('meson.build', r"\bdependency\s*\(\s*['\"]([A-Za-z0-9_+.-]+)['\"]"),
                ('CMakeLists.txt', r'\bfind_package\s*\(\s*([A-Za-z0-9_+.-]+)')]
    for filename, pattern in patterns:
        path = source_dir / filename
        if path.is_file() and path.stat().st_size <= 1000000:
            for name in re.findall(pattern, path.read_text(errors='replace'), re.IGNORECASE):
                if name not in found:
                    found.append(name)
    srcinfo = source_dir / '.SRCINFO'
    if srcinfo.is_file() and srcinfo.stat().st_size <= 1000000:
        for line in srcinfo.read_text(errors='replace').splitlines():
            match = re.match(r'^\s*(?:depends|makedepends|checkdepends)(?:_[a-zA-Z0-9_]+)?\s*=\s*([A-Za-z0-9_+.-]+)', line)
            if match and match.group(1) not in found: found.append(match.group(1))
    return found


def source_build_command(root, helper):
    packages = ['python3', 'gnumake', 'cmake', 'meson', 'ninja', 'pkg-config', 'stdenv.cc',
                'autoconf', 'automake', 'libtool', 'm4', 'gettext',
                'emacs-nox', 'texinfo', 'pacman', 'patchelf', 'fakeroot', 'file', 'binutils', 'libarchive', 'zstd']
    return ['nix', 'shell', *('nixpkgs#' + p for p in packages), '--command', 'python3', helper, str(root)]


def aur_loader_path():
    result = subprocess.run(['nix', 'build', '--no-link', '--print-out-paths', 'nixpkgs#glibc'], text=True, capture_output=True, check=False)
    if result.returncode:
        print(result.stderr, file=sys.stderr); return None
    return next((p for p in result.stdout.splitlines() if p.startswith('/nix/store/')), None)


def parse_arch_install_script(script):
    """Translate a small, explicit subset of Arch install hooks without executing shell."""
    actions, messages = set(), []
    upgrade_actions = set()
    function = None
    delegates_install = False
    seen_install = False
    lifecycle = r'(?:pre_install|post_install|pre_upgrade|post_upgrade|pre_remove|post_remove)'
    for number, line in enumerate(script.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if function is None and re.fullmatch(r'(?:function\s+)?' + lifecycle + r'\s*\(\s*\)\s*\{\s*(?::|true|return\s+0)\s*;?\s*\}', line):
            if re.match(r'(?:function\s+)?post_install\b', line): seen_install = True
            continue
        if function is None and re.fullmatch(r'post_upgrade\s*\(\s*\)\s*\{\s*post_install\s+(?:"\$1"|\$1)\s*;?\s*\}', line):
            delegates_install = True
            continue
        header = re.fullmatch(r'(?:function\s+)?(' + lifecycle + r')\s*\(\s*\)\s*\{', line)
        if header and function is None:
            function = header.group(1)
            if function == 'post_install': seen_install = True
            continue
        if line == '}' and function:
            function = None
            continue
        if not function:
            raise ValueError(f'{number}: {line}')
        try:
            tokens = shlex.split(line.removesuffix(';'), comments=True, posix=True)
        except ValueError:
            raise ValueError(f'{number}: {line}') from None
        if not tokens:
            continue
        if tokens in ([':'], ['true'], ['return', '0']):
            continue
        if function == 'post_upgrade' and tokens == ['post_install', '$1']:
            delegates_install = True
            continue
        if function not in ('post_install', 'post_upgrade'):
            raise ValueError(f'{number}: {line}')
        if tokens[0] == 'echo' and not any('$' in item or '`' in item for item in tokens):
            if function != 'post_install' or (len(tokens) > 1 and tokens[1].startswith('-')) or any(any(c in item for c in ';|&><') for item in tokens):
                raise ValueError(f'{number}: {line}')
            messages.append(' '.join(tokens[1:]))
            continue
        executable = tokens[0]
        if executable in ('update-desktop-database', '/usr/bin/update-desktop-database'):
            if all(x in ('-q', '--quiet', '/usr/share/applications') for x in tokens[1:]):
                (upgrade_actions if function == 'post_upgrade' else actions).add('desktop')
                continue
        if executable in ('glib-compile-schemas', '/usr/bin/glib-compile-schemas'):
            if tokens[1:] == ['/usr/share/glib-2.0/schemas']:
                (upgrade_actions if function == 'post_upgrade' else actions).add('schemas')
                continue
        if executable in ('update-mime-database', '/usr/bin/update-mime-database'):
            if tokens[1:] == ['/usr/share/mime']:
                (upgrade_actions if function == 'post_upgrade' else actions).add('mime')
                continue
        if executable in ('gtk-update-icon-cache', '/usr/bin/gtk-update-icon-cache'):
            flags = [value for value in tokens[1:] if value.startswith('-')]
            paths = [value for value in tokens[1:] if not value.startswith('-')]
            if paths == ['/usr/share/icons/hicolor'] and all(
                re.fullmatch(r'-[qft]+', flag) or flag in ('--force', '--quiet', '--ignore-theme-index')
                for flag in flags
            ):
                (upgrade_actions if function == 'post_upgrade' else actions).add('icons')
                continue
        raise ValueError(f'{number}: {line}')
    if function is not None:
        raise ValueError('incomplete function')
    if delegates_install and not seen_install:
        raise ValueError('post_install is not defined')
    if delegates_install and messages:
        raise ValueError('upgrade hook repeats install messages')
    if not upgrade_actions.issubset(actions):
        raise ValueError('upgrade hook differs from install hook')
    return actions, messages


def save_hook_review(text, filename='arch.install'):
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get/hook-reviews'
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='review-', dir=state))
    saved = folder / filename
    saved.write_text(text)
    return saved


def arch_hook_files(archive):
    listing = subprocess.run(['bsdtar', '-tf', str(archive)], text=True,
                             capture_output=True, check=False)
    if listing.returncode:
        raise ValueError('cannot list package archive')
    return [entry for entry in listing.stdout.splitlines()
            if entry.removeprefix('./').startswith(('usr/share/libalpm/hooks/', 'etc/pacman.d/hooks/'))
            and entry.endswith('.hook')]


def arch_install_plan(archives):
    actions, messages = set(), []
    for archive in archives:
        try:
            hooks = arch_hook_files(archive)
            if hooks:
                for hook in hooks:
                    text = read_arch_member(archive, hook.removeprefix('./'))
                    if text is None:
                        raise ValueError(f'cannot read {hook}')
                    saved = save_hook_review(text, 'transaction.hook')
                    print(tr(f'Hak pacmana wymaga osobnej konfiguracji NixOS. Zapisano: {saved}', f'Pacman transaction hook needs separate NixOS configuration. Saved: {saved}'), file=sys.stderr)
                return None
            script = read_arch_member(archive, '.INSTALL')
        except (OSError, ValueError) as exc:
            print(tr(f'Nie udało się sprawdzić skryptu instalacyjnego: {exc}', f'Could not inspect install script: {exc}'), file=sys.stderr)
            return None
        if script is None:
            continue
        try:
            found, notes = parse_arch_install_script(script)
        except ValueError as exc:
            print(tr(f'Nie można automatycznie przetłumaczyć skryptu instalacyjnego: {exc}', f'Cannot automatically translate install script: {exc}'), file=sys.stderr)
            try:
                saved = save_hook_review(script)
                print(tr(f'Skrypt do sprawdzenia: {saved}', f'Script saved for review: {saved}'), file=sys.stderr)
            except OSError as save_error:
                print(tr(f'Nie udało się zapisać skryptu: {save_error}', f'Could not save script: {save_error}'), file=sys.stderr)
            return None
        actions.update(found)
        messages.extend(notes)
    return actions, list(dict.fromkeys(messages))


def nix_install_actions(actions):
    inputs, commands = [], []
    if 'desktop' in actions:
        inputs.append('pkgs.desktop-file-utils')
        commands.append('test -d "$out/share/applications"; update-desktop-database -q "$out/share/applications"')
    if 'schemas' in actions:
        inputs.append('pkgs.glib')
        commands.append('test -d "$out/share/glib-2.0/schemas"; glib-compile-schemas "$out/share/glib-2.0/schemas"')
    if 'mime' in actions:
        inputs.append('pkgs.shared-mime-info')
        commands.append('test -d "$out/share/mime"; update-mime-database "$out/share/mime"')
    if 'icons' in actions:
        inputs.append('pkgs.gtk3')
        commands.append('test -d "$out/share/icons/hicolor"; gtk-update-icon-cache -q -f -t "$out/share/icons/hicolor"')
    return ' '.join(inputs), '\n    '.join(commands)


def show_install_messages(messages):
    for message in messages:
        print(message, flush=True)



def package_staged_output(root, content, name, actions=()):
    """Generate and build a Nix expression for the already-built files."""
    relative = content.relative_to(root).as_posix()
    if relative not in ('stage/usr', 'stage/usr/local'):
        print(tr('Nieprawidłowy katalog pakietu.', 'Invalid package staging directory.'), file=sys.stderr); return None
    package_name = 'npt-' + (re.sub(r'[^A-Za-z0-9+._-]+', '-', name).strip('-') or 'package')
    inputs, commands = nix_install_actions(actions)
    expression = """{ pkgs ? import <nixpkgs> {} }:
pkgs.runCommand PACKAGE { src = ./SOURCE; nativeBuildInputs = [ INPUTS ]; } ''
  mkdir -p "$out"
  cp -a "$src/." "$out/"
  chmod -R u+w "$out"
  COMMANDS
''
""".replace('PACKAGE', json.dumps(package_name)).replace('SOURCE', relative).replace('INPUTS', inputs).replace('COMMANDS', commands)
    recipe = root / 'npt-package.nix'
    recipe.write_text(expression)
    link = root / 'nix-result'
    print(tr(f'Tworzę pakiet Nix: {name}', f'Creating Nix package: {name}'), flush=True)
    if run(['nix', 'build', '--file', str(recipe), '--out-link', str(link)]): return None
    if not link.is_symlink():
        print(tr('Nie znaleziono wyniku Nix.', 'Nix build output was not found.'), file=sys.stderr); return None
    store = str(link.resolve())
    return store if store.startswith('/nix/store/') else None


def build_aur_dependency(name, parent, helper, active, cache):
    """Build an AUR dependency and return store paths for its full dependency graph."""
    if name in cache: return cache[name]
    if name in active:
        print(tr(f'Cykliczna zależność AUR: {name}', f'Cyclic AUR dependency: {name}'), file=sys.stderr)
        return None
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+\-]*', name): return None
    active.add(name)
    try:
        root = Path(tempfile.mkdtemp(prefix='aur-dep-', dir=parent))
        for directory in ('home', 'config', 'runtime', 'cache', 'bin'):
            (root / directory).mkdir(mode=0o700)
        standin = root / 'bin/spd-say'
        standin.write_text('#!/bin/sh\nexit 0\n'); standin.chmod(0o755)
        if run(['git', 'clone', '--depth', '1', '--', 'https://aur.archlinux.org/' + name + '.git', str(root / 'source')]):
            return None
        if not (root / 'source/.SRCINFO').is_file():
            print(tr(f'Brak .SRCINFO dla {name}.', f'Missing .SRCINFO for {name}.'), file=sys.stderr); return None
        paths = []
        for dep in detected_dependencies(root / 'source'):
            try:
                result = subprocess.run(['nix', 'build', '--no-link', '--print-out-paths', 'nixpkgs#' + dep], text=True, capture_output=True, check=False)
            except OSError as exc:
                print(str(exc), file=sys.stderr); return None
            if result.returncode:
                found = build_aur_dependency(dep, parent, helper, active, cache)
                if found is None: return None
                paths.extend(found)
            else:
                paths.extend(p for p in result.stdout.splitlines() if p.startswith('/nix/store/'))
                outputs = subprocess.run(['nix', 'eval', '--json', 'nixpkgs#' + dep + '.outputs'], text=True, capture_output=True, check=False)
                try: has_dev = outputs.returncode == 0 and 'dev' in json.loads(outputs.stdout)
                except (ValueError, TypeError): has_dev = False
                if has_dev:
                    dev = subprocess.run(['nix', 'build', '--no-link', '--print-out-paths', 'nixpkgs#' + dep + '.dev'], text=True, capture_output=True, check=False)
                    if dev.returncode: return None
                    paths.extend(p for p in dev.stdout.splitlines() if p.startswith('/nix/store/'))
        loader = aur_loader_path()
        if not loader: return None
        paths = list(dict.fromkeys([*paths, loader]))
        (root / 'dependencies').write_text('\n'.join(paths))
        command = source_build_command(root, helper)
        print(tr(f'Buduję zależność AUR: {name}', f'Building AUR dependency: {name}'), flush=True)
        if run(command): return None
        plan = arch_install_plan(sorted((root / 'packages').glob('*.pkg.tar.*')))
        if plan is None or run(command + ['install']): return None
        actions, messages = plan
        stage = root / 'stage'
        content = next((p for p in (stage / 'usr/local', stage / 'usr') if p.is_dir() and any(p.iterdir())), None)
        if content is None:
            print(tr(f'Brak plików instalacyjnych zależności {name}.', f'No installable files for dependency {name}.'), file=sys.stderr); return None
        store = package_staged_output(root, content, name, actions)
        if store is None: return None
        show_install_messages(messages)
        cache[name] = [*paths, store]
        return cache[name]
    finally:
        active.remove(name)


def build_package(source, build_deps=None, source_kind="auto"):
    """Fetch and build common projects without a package-specific recipe."""
    if source.startswith('-') or not source:
        print(tr('Nieprawidłowe źródło.', 'Invalid source.'), file=sys.stderr); return 1
    display_name = Path(source.rstrip('/')).name.removesuffix('.git')
    local = Path(source).expanduser()
    if local.is_file() and '.pkg.tar' in local.name:
        return convert_arch_archive(str(local), build_deps or [])
    if not local.exists() and re.fullmatch(r'[A-Za-z0-9_.-]+', source):
        sources = ('aur', 'github', 'gitlab') if source_kind == 'auto' else (source_kind,)
        items = []
        for kind in sources:
            if kind == 'github':
                url = 'https://api.github.com/search/repositories?' + urllib.parse.urlencode({'q': source + ' in:name', 'per_page': 5})
            elif kind == 'gitlab':
                url = 'https://gitlab.com/api/v4/projects?' + urllib.parse.urlencode({'search': source, 'simple': 'true', 'per_page': 5})
            else:
                url = 'https://aur.archlinux.org/rpc/v5/search/' + urllib.parse.quote(source, safe='')
            try:
                req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'npt-get'})
                with urllib.request.urlopen(req, timeout=15) as response:
                    data = json.load(response)
                if kind == 'github':
                    entries = [(i.get('full_name', ''), i.get('html_url', '')) for i in data.get('items', [])]
                elif kind == 'gitlab':
                    entries = [(i.get('path_with_namespace', ''), i.get('web_url', '')) for i in data]
                else:
                    entries = [(i.get('Name', ''), 'https://aur.archlinux.org/packages/' + i.get('Name', '')) for i in data.get('results', [])[:5]]
                items.extend((kind, name, url) for name, url in entries)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                print(tr(f'Nie udało się przeszukać {kind}: {exc}', f'Could not search {kind}: {exc}'), file=sys.stderr)
        if not items:
            print(tr('Nie znaleziono repozytorium.', 'No repository found.'), file=sys.stderr); return 1
        for i, (kind, name, url) in enumerate(items, 1): print(f'{i}. [{kind.upper()}] {name} - {url}')
        try: answer = input(tr('Wybierz numer repozytorium (inne: anuluj): ', 'Choose a repository number (other: cancel): ')).strip()
        except EOFError: return 1
        if not answer.isascii() or not answer.isdigit() or not 1 <= int(answer) <= len(items): return 1
        kind, name, url = items[int(answer) - 1]
        if kind == 'aur':
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+\-]*', name): return 1
            source = 'https://aur.archlinux.org/' + name + '.git'
        else:
            host = 'github.com' if kind == 'github' else 'gitlab.com'
            if not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+', name): return 1
            source = 'https://' + host + '/' + name + '.git'
        display_name = name.rsplit('/', 1)[-1]
    elif source.startswith('gitlab:'):
        name = source[len('gitlab:'):]
        if not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+', name):
            print(tr('Nieprawidłowy adres GitLab.', 'Invalid GitLab reference.'), file=sys.stderr); return 1
        source = 'https://gitlab.com/' + name + '.git'
    elif source.startswith('aur:'):
        name = source[len('aur:'):]
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+\-]*', name):
            print(tr('Nieprawidłowa nazwa AUR.', 'Invalid AUR package name.'), file=sys.stderr); return 1
        source = 'https://aur.archlinux.org/' + name + '.git'
        display_name = name
    elif source.startswith('github:'):
        name = source[len('github:'):]
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', name):
            print(tr('Nieprawidłowy adres GitHub.', 'Invalid GitHub reference.'), file=sys.stderr); return 1
        source = 'https://github.com/' + name + '.git'
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get/builds'
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='build-', dir=state))
    for directory in ('home', 'config', 'runtime', 'cache', 'bin'):
        (root / directory).mkdir(mode=0o700)
    standin = root / 'bin/spd-say'
    standin.write_text('#!/bin/sh\nexit 0\n'); standin.chmod(0o755)
    if local.is_dir():
        shutil.copytree(local.resolve(), root / 'source', symlinks=True, ignore=shutil.ignore_patterns('.git'))
    elif source.startswith(('https://', 'http://', 'ssh://')):
        code = run(['git', 'clone', '--depth', '1', '--', source, str(root / 'source')])
        if code: return code
    else:
        print(tr('Podaj katalog projektu lub adres repozytorium Git.', 'Provide a project directory or a Git repository URL.'), file=sys.stderr); return 1
    build_deps = build_deps or []
    for dep in build_deps:
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*', dep):
            print(tr('Nieprawidłowa nazwa zależności: ', 'Invalid dependency name: ') + dep, file=sys.stderr); return 1
    detected = detected_dependencies(root / 'source')
    dep_paths = []
    unresolved = []
    helper = os.environ.get('NPT_GET_SOURCE_BUILDER', str(Path(__file__).resolve().with_name('source_build.py')))
    aur_cache = {}
    for dep in dict.fromkeys(build_deps + detected):
        explicit = dep in build_deps
        print(tr(f'Sprawdzam zależność: {dep}', f'Checking dependency: {dep}'), flush=True)
        try:
            names = [dep] if explicit or dep.lower() == dep else [dep, dep.lower()]
            for name in names:
                result = subprocess.run(['nix', 'build', '--no-link', '--print-out-paths', 'nixpkgs#' + name], text=True, capture_output=True, check=False)
                if not result.returncode: break
        except OSError as exc:
            print(str(exc), file=sys.stderr); return 1
        if result.returncode:
            if explicit:
                print(result.stderr, file=sys.stderr); return result.returncode
            print(tr(f'Nie znaleziono {dep} pod tą nazwą w nixpkgs. Może być potrzebna inna nazwa.', f'{dep} was not found under that name in nixpkgs. It may have a different name.'), file=sys.stderr)
            if (root / 'source/PKGBUILD').is_file():
                paths = build_aur_dependency(dep, state, helper, {display_name}, aur_cache)
                if paths is not None:
                    dep_paths.extend(p for p in paths if p not in dep_paths)
                    continue
            unresolved.append(dep)
            continue
        for path in result.stdout.splitlines():
            if path.startswith('/nix/store/') and path not in dep_paths: dep_paths.append(path)
        # Development files are often a separate output in Nixpkgs.
        outputs = subprocess.run(['nix', 'eval', '--json', 'nixpkgs#' + name + '.outputs'], text=True, capture_output=True, check=False)
        try: has_dev = outputs.returncode == 0 and 'dev' in json.loads(outputs.stdout)
        except (ValueError, TypeError): has_dev = False
        if has_dev:
            dev = subprocess.run(['nix', 'build', '--no-link', '--print-out-paths', 'nixpkgs#' + name + '.dev'], text=True, capture_output=True, check=False)
            if dev.returncode:
                print(dev.stderr, file=sys.stderr); return dev.returncode
            for path in dev.stdout.splitlines():
                if path.startswith('/nix/store/') and path not in dep_paths: dep_paths.append(path)
    if (root / 'source/PKGBUILD').is_file():
        if not (root / 'source/.SRCINFO').is_file():
            print(tr('Brak .SRCINFO: nie można sprawdzić zależności pakietu AUR.', 'Missing .SRCINFO: cannot inspect AUR dependencies.'), file=sys.stderr)
            return 1
        if unresolved:
            print(tr('Przerwano: nie udało się zbudować zależności AUR.', 'Aborted: failed to build AUR dependencies.'), file=sys.stderr)
            return 1
        loader = aur_loader_path()
        if not loader: return 1
        if loader not in dep_paths: dep_paths.append(loader)
    (root / 'dependencies').write_text('\n'.join(dep_paths))
    print(tr(f'Źródła i wynik budowania: {root}', f'Source and build output: {root}'), flush=True)
    print(tr('Programy projektu zostaną uruchomione podczas budowania.', 'Project build commands will be executed.'), flush=True)
    command = source_build_command(root, helper)
    code = run(command)
    if code: return code
    actions, messages = set(), []
    if (root / 'source/PKGBUILD').is_file():
        plan = arch_install_plan(sorted((root / 'packages').glob('*.pkg.tar.*')))
        if plan is None: return 1
        actions, messages = plan
    while True:
        try:
            answer = input(tr(f'Czy chcesz zainstalować zbudowany pakiet {display_name}? [t/n] ', f'Do you want to install the built package {display_name}? [y/n] ')).strip().lower()
        except EOFError:
            print(tr('Pominięto instalację.', 'Installation skipped.')); return 0
        if answer == 'n': return 0
        if answer == ('t' if polish() else 'y'): break
    code = run(command + ['install'])
    if code: return code
    stage = root / 'stage'
    candidates = [stage / 'usr/local', stage / 'usr']
    content = next((p for p in candidates if p.is_dir() and any(p.iterdir())), None)
    if content is None:
        print(tr('Projekt nie umieścił plików w katalogu instalacji. Sprawdź instrukcję projektu.', 'The project did not place files in the installation directory. Check its instructions.'), file=sys.stderr); return 1
    store_path = package_staged_output(root, content, display_name, actions)
    if store_path is None: return 1
    code = run(['nix', 'profile', 'add', store_path])
    if not code: show_install_messages(messages)
    return code


def read_arch_member(path, name):
    for member in (name, './' + name):
        result = subprocess.run(['bsdtar', '-xOf', str(path), member], text=True,
                                capture_output=True, check=False)
        if result.returncode == 0:
            return result.stdout
    listing = subprocess.run(['bsdtar', '-tf', str(path)], text=True,
                             capture_output=True, check=False)
    if listing.returncode:
        raise ValueError('cannot list package archive')
    if any(entry.removeprefix('./') == name for entry in listing.stdout.splitlines()):
        raise ValueError(f'cannot read {name}')
    return None


def arch_archive_dependencies(path):
    """Read package metadata without extracting files to the user's filesystem."""
    metadata = read_arch_member(path, '.PKGINFO')
    if metadata is None: return None
    found = []
    for line in metadata.splitlines():
        match = re.match(r'^\s*depend\s*=\s*([A-Za-z0-9_+@.:-]+)', line)
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return found


def convert_arch_archive(archive, dependencies):
    """Convert a supported Arch binary archive into a Nix derivation."""
    path = Path(archive).expanduser().resolve()
    if not path.is_file() or '.pkg.tar' not in path.name:
        print(tr('Podaj istniejące archiwum pakietu Arch (.pkg.tar.*).', 'Provide an existing Arch package archive (.pkg.tar.*).'), file=sys.stderr)
        return 1
    if any(not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_+.-]*', dep) or '..' in dep for dep in dependencies):
        print(tr('Nieprawidłowa nazwa zależności.', 'Invalid dependency name.'), file=sys.stderr)
        return 1
    try:
        declared = arch_archive_dependencies(path)
    except (OSError, ValueError) as exc:
        print(tr(f'Nie udało się odczytać pakietu: {exc}', f'Could not read the package: {exc}'), file=sys.stderr)
        return 1
    if declared is None:
        print(tr('Brak metadanych .PKGINFO; nie można sprawdzić zależności.', 'No .PKGINFO metadata; dependencies cannot be checked.'), file=sys.stderr)
        return 1
    plan = arch_install_plan([path])
    if plan is None: return 1
    actions, messages = plan
    aliases = {'gcc-libs': 'stdenv.cc.cc.lib'}
    resolved = list(dependencies)
    missing = []
    for dep in declared:
        attr = aliases.get(dep, dep)
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_+.-]*', attr) or '..' in attr:
            missing.append(dep)
            continue
        if attr in resolved:
            continue
        try:
            result = subprocess.run(['nix', 'eval', '--raw', 'nixpkgs#' + attr + '.outPath'],
                                    text=True, capture_output=True, check=False)
        except OSError as exc:
            print(str(exc), file=sys.stderr); return 1
        if result.returncode or not result.stdout.startswith('/nix/store/'):
            missing.append(dep)
        else:
            resolved.append(attr)
    if missing:
        print(tr('Nie znaleziono zależności w nixpkgs: ', 'Dependencies not found in nixpkgs: ') + ', '.join(missing), file=sys.stderr)
        print(tr('Konwersja wymaga ręcznego dopasowania tych zależności.', 'These dependencies need manual mapping before conversion.'), file=sys.stderr)
        return 1
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get/conversions'
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='arch-', dir=state))
    shutil.copyfile(path, folder / 'source.pkg')
    inputs = ' '.join(
        '(pkgs.lib.attrByPath [ ' + ' '.join(json.dumps(part) for part in dep.split('.')) + ' ] (throw "Missing package") pkgs)'
        for dep in dict.fromkeys(resolved))
    hook_inputs, _ = nix_install_actions(actions)
    _, hook_commands = nix_install_actions(actions - {'desktop', 'icons'})
    _, post_commands = nix_install_actions(actions & {'desktop', 'icons'})
    package_name = 'arch-' + (re.sub(r'[^A-Za-z0-9+._-]+', '-', path.name.split('.pkg.tar', 1)[0]).strip('-') or 'package')
    expression = '''{ pkgs ? import <nixpkgs> {} }:
pkgs.stdenv.mkDerivation {
  pname = PACKAGE_NAME;
  version = "1";
  src = ./source.pkg;
  dontUnpack = true;
  dontConfigure = true;
  dontBuild = true;
  nativeBuildInputs = [ pkgs.libarchive pkgs.autoPatchelfHook HOOK_INPUTS ];
  buildInputs = [ pkgs.stdenv.cc.cc.lib pkgs.zlib INPUTS ];
  postFixup = ''
    POST_COMMANDS
  '';
  installPhase = ''
    runHook preInstall
    bsdtar -tf "$src" > "$TMPDIR/entries"
    while IFS= read -r entry; do
      case "$entry" in
        usr|usr/|usr/*|./usr|./usr/|./usr/*|.PKGINFO|./.PKGINFO|.BUILDINFO|./.BUILDINFO|.MTREE|./.MTREE|.INSTALL|./.INSTALL) ;;
        *) echo "Unsupported archive entry: $entry" >&2; exit 1 ;;
      esac
      case "$entry" in */../*|../*|*/..|/\u002a) echo "Unsafe archive entry: $entry" >&2; exit 1 ;; esac
    done < "$TMPDIR/entries"
    mkdir -p "$TMPDIR/extract" "$out"
    bsdtar -xf "$src" -C "$TMPDIR/extract"
    test -d "$TMPDIR/extract/usr" || { echo "No usr directory in package" >&2; exit 1; }
    while IFS= read -r -d "" link; do
      target=$(readlink "$link")
      case "$target" in /*) echo "Absolute link requires manual conversion: $link" >&2; exit 1 ;; esac
      resolved=$(realpath -m "$(dirname "$link")/$target")
      case "$resolved" in "$TMPDIR/extract/usr"/*) ;; *) echo "Link leaves package: $link" >&2; exit 1 ;; esac
    done < <(find "$TMPDIR/extract/usr" -type l -print0)
    cp -a "$TMPDIR/extract/usr/." "$out/"
    HOOK_COMMANDS
    runHook postInstall
  '';
}
'''.replace('HOOK_INPUTS', hook_inputs).replace('HOOK_COMMANDS', hook_commands).replace('POST_COMMANDS', post_commands).replace('INPUTS', inputs).replace('PACKAGE_NAME', json.dumps(package_name))
    recipe = folder / 'package.nix'
    recipe.write_text(expression)
    result_link = folder / 'result'
    print(tr(f'Przepis konwersji: {recipe}', f'Conversion expression: {recipe}'), flush=True)
    print(tr('Buduję pakiet Nix z wykrytymi zależnościami.', 'Building the Nix package with detected dependencies.'), flush=True)
    code = run(['nix', 'build', '--file', str(recipe), '--out-link', str(result_link)])
    if code: return code
    if not result_link.is_symlink():
        print(tr('Nie znaleziono wyniku budowania.', 'Build output was not found.'), file=sys.stderr); return 1
    output = str(result_link.resolve())
    print(tr(f'Gotowy pakiet: {output}', f'Converted package: {output}'), flush=True)
    while True:
        try: answer = input(tr(f'Czy zainstalować {path.name}? [t/n] ', f'Install {path.name}? [y/n] ')).strip().lower()
        except EOFError: return 0
        if answer == 'n': return 0
        if answer == ('t' if polish() else 'y'):
            code = run(['nix', 'profile', 'add', output])
            if not code: show_install_messages(messages)
            return code



def configure_user_services(enable, disable):
    units = [(unit, action) for action, values in [('enable', enable), ('disable', disable)] for unit in values]
    for unit, _ in units:
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service', unit):
            print(tr('Nieprawidłowa nazwa usługi: ', 'Invalid service name: ') + unit, file=sys.stderr); return 1
    if set(enable) & set(disable):
        print(tr('Nie można jednocześnie włączyć i wyłączyć usługi.', 'Cannot enable and disable the same service.'), file=sys.stderr); return 1
    for unit, action in units:
        code = run(['systemctl', '--user', action, unit])
        if code: return code
    return 0


def run(args):
    try:
        return subprocess.run(args, check=False).returncode
    except FileNotFoundError:
        print(tr(f"Nie znaleziono programu: {args[0]}", f"Program not found: {args[0]}"), file=sys.stderr)
        return 127


def package(value):
    if value.startswith('-') or not value:
        raise argparse.ArgumentTypeError(tr('Nieprawidłowa nazwa pakietu', 'Invalid package name'))
    return value if '#' in value else 'nixpkgs#' + value


def config_path(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', value) or value in ('.', '..'):
        raise argparse.ArgumentTypeError(tr('Podaj prostą nazwę katalogu konfiguracji', 'Enter a simple configuration name'))
    base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')).resolve()
    path = (base / value).resolve()
    if path.parent != base:
        raise argparse.ArgumentTypeError(tr('Katalog musi znajdować się bezpośrednio w XDG_CONFIG_HOME', 'The path must be directly inside XDG_CONFIG_HOME'))
    return path


def digest_tree(folder):
    hashes = {}
    for path in folder.rglob('*'):
        if path.is_file() and not path.is_symlink():
            hashes[str(path.relative_to(folder))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def user_profiles():
    roots = [Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'nix/profiles',
             Path('/nix/var/nix/profiles/per-user') / getpass.getuser()]
    result = []
    seen = set()
    for root in roots:
        if not root.is_dir(): continue
        for path in sorted(root.iterdir()):
            if not path.is_symlink() or re.search(r'-[0-9]+-link$', path.name): continue
            resolved = path.resolve()
            if resolved in seen or not (resolved / 'manifest.json').exists(): continue
            seen.add(resolved)
            result.append(path)
    return result


def upgrade_all():
    source = Path('/etc/nixos')
    if not (source / 'flake.nix').is_file() or not (source / 'flake.lock').is_file():
        print(tr('Brak konfiguracji flake NixOS w /etc/nixos.', 'No NixOS flake configuration in /etc/nixos.'), file=sys.stderr); return 1
    profiles = user_profiles()
    print(tr('Znalezione profile użytkownika:', 'User profiles found:'), flush=True)
    for profile in profiles: print(' ', profile, flush=True)
    print(tr('Inne konta, niestandardowe lokalizacje i pakiety bez źródła wymagają osobnej obsługi.', 'Other accounts, custom paths and packages without a source require separate handling.'), flush=True)
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='upgrade-', dir=state))
    staged = folder / 'nixos'
    shutil.copytree(source, staged, symlinks=True)
    original = digest_tree(source)
    if original != digest_tree(staged):
        print(tr('Konfiguracja zmieniła się podczas kopiowania. Przerwano.', 'Configuration changed during copying. Aborted.'), file=sys.stderr); return 1
    print(tr(f'Przygotowuję aktualizację w {staged}.', f'Preparing upgrade in {staged}.'), flush=True)
    code = run(['nix', 'flake', 'update', '--flake', str(staged)])
    if code: return code
    code = run(['nix', 'build', '--no-link', str(staged) + '#nixosConfigurations.sona.config.system.build.toplevel'])
    if code: return code
    print(tr('Sprawdzam zmiany lock file:', 'Checking lock file changes:'), flush=True)
    diff = run(['diff', '-u', str(source / 'flake.lock'), str(staged / 'flake.lock')])
    if diff not in (0, 1): return diff
    print(tr('Zastosowanie zmieni /etc/nixos/flake.lock, uruchomi nixos-rebuild switch i może zmienić działające usługi. Następnie zaktualizuje wykryte profile.', 'Applying changes updates /etc/nixos/flake.lock, runs nixos-rebuild switch and may change running services. It then upgrades the detected profiles.'), flush=True)
    try:
        answer = input(tr('Czy zastosować te zmiany? Wpisz TAK: ', 'Apply these changes? Type TAK: '))
    except EOFError:
        print(tr('Nie otrzymano potwierdzenia. Niczego nie zastosowano.', 'No confirmation received. Nothing was applied.')); return 1
    if answer != 'TAK': print(tr('Anulowano. Niczego nie zastosowano.', 'Cancelled. Nothing was applied.')); return 1
    if original != digest_tree(source):
        print(tr('Konfiguracja systemu zmieniła się od przygotowania. Przerwano.', 'System configuration changed since preparation. Aborted.'), file=sys.stderr); return 1
    code = run(['sudo', 'install', '-m', '0644', str(staged / 'flake.lock'), str(source / 'flake.lock')])
    if code: return code
    code = run(['sudo', 'nixos-rebuild', 'switch', '--flake', '/etc/nixos#sona'])
    if code:
        print(tr('Zastosowanie systemu nie powiodło się; flake.lock w /etc/nixos został zmieniony. Profile nie zostały zaktualizowane.', 'System activation failed; /etc/nixos/flake.lock has changed. Profiles were not upgraded.'), file=sys.stderr); return code
    failed = False
    for profile in profiles:
        print(tr(f'Aktualizuję profil {profile}', f'Upgrading profile {profile}'), flush=True)
        if run(['nix', 'profile', 'upgrade', '--profile', str(profile), '--all']): failed = True
    if failed: print(tr('Co najmniej jeden profil nie został zaktualizowany.', 'At least one profile was not upgraded.'), file=sys.stderr)
    return 1 if failed else 0


# Each mapping enables an existing NixOS module. Never infer service settings
# from a package name: installing a package alone does not configure a service.
SYSTEM_RECIPES = {
    'openssh': ('services.openssh.enable', tr('serwer SSH i dostęp zdalny', 'SSH server and remote access')),
    'cups': ('services.printing.enable', tr('usługa drukowania CUPS', 'CUPS printing service')),
}
MANAGED_HEADER = '# Plik zarządzany przez npt-get. Nie edytuj ręcznie.\n'


def system_install(names, detected_options=None):
    detected_options = detected_options or {}
    recipes = dict(SYSTEM_RECIPES)
    recipes.update(detected_options)
    source = Path('/etc/nixos')
    config = source / 'configuration.nix'
    module = source / 'npt-get-services.nix'
    if not (source / 'flake.nix').is_file() or not config.is_file():
        print(tr('Wymagana jest konfiguracja /etc/nixos z flake i configuration.nix.', 'An /etc/nixos flake and configuration.nix are required.'), file=sys.stderr); return 1
    if config.is_symlink() or module.is_symlink():
        print(tr('Dowiązania konfiguracji nie są obsługiwane.', 'Configuration symlinks are not supported.'), file=sys.stderr); return 1
    original = digest_tree(source)
    original_config = config.read_text()
    import_line = 'imports = [ ./hardware-configuration.nix'
    module_import = './npt-get-services.nix'
    if module.exists():
        current = module.read_text()
        lines = current.splitlines()
        allowed_line = re.compile(r'  (?:services|programs|hardware|virtualisation)\.[A-Za-z0-9_-]+\.enable = true;')
        if len(lines) < 3 or lines[0] != MANAGED_HEADER.strip() or lines[1] != '{ ... }: {' or lines[-1] != '}' or any(not allowed_line.fullmatch(line) for line in lines[2:-1]):
            print(tr('Istniejący plik npt-get-services.nix nie jest obsługiwany. Przerwano.', 'Existing npt-get-services.nix is not supported. Aborted.'), file=sys.stderr); return 1
        enabled = {line.strip().split(' = ')[0] for line in lines[2:-1]}
        if module_import not in original_config:
            print(tr('Istniejący moduł nie jest importowany. Przerwano.', 'Existing module is not imported. Aborted.'), file=sys.stderr); return 1
        next_config = original_config
    else:
        if module_import in original_config or original_config.count(import_line) != 1:
            print(tr('Nie rozpoznano sposobu importowania modułów w configuration.nix. Przerwano.', 'Cannot identify the imports in configuration.nix. Aborted.'), file=sys.stderr); return 1
        next_config = original_config.replace(import_line, import_line + ' ' + module_import, 1)
        enabled = set()
    selected = {recipes[name][0] for name in names}
    if any(not re.fullmatch(r'(?:services|programs|hardware|virtualisation)\.[A-Za-z0-9_-]+\.enable', option) for option in selected):
        print(tr('Nieprawidłowa opcja usługi.', 'Invalid service option.'), file=sys.stderr); return 1
    if selected <= enabled:
        print(tr('Wybrane przepisy są już w konfiguracji npt-get.', 'Selected options are already in the npt-get configuration.')); return 0
    enabled |= selected
    new_module = MANAGED_HEADER + '{ ... }: {\n' + ''.join(f'  {option} = true;\n' for option in sorted(enabled)) + '}\n'
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='install-', dir=state))
    staged = folder / 'nixos'
    shutil.copytree(source, staged, symlinks=True)
    if digest_tree(staged) != original or digest_tree(source) != original:
        print(tr('Konfiguracja zmieniła się podczas kopiowania. Przerwano.', 'Configuration changed during copying. Aborted.'), file=sys.stderr); return 1
    (staged / 'configuration.nix').write_text(next_config)
    (staged / 'npt-get-services.nix').write_text(new_module)
    for name in names:
        print(tr(f'{name}: zostanie włączona {recipes[name][1]}.', f'{name}: will enable {recipes[name][1]}.'), flush=True)
    print(tr(f'Projekt konfiguracji: {staged}. Buduję system przed zastosowaniem.', f'Configuration draft: {staged}. Building the system before applying.'), flush=True)
    code = run(['nix', 'build', '--no-link', str(staged) + '#nixosConfigurations.sona.config.system.build.toplevel'])
    if code: return code
    print(tr('Zmiany w konfiguracji:', 'Configuration changes:'), flush=True)
    code = run(['diff', '-u', str(config), str(staged / 'configuration.nix')])
    if code not in (0, 1): return code
    print(new_module, flush=True)
    print(tr('Zastosowanie zmieni /etc/nixos i uruchomi nixos-rebuild switch; może zmienić uruchomione usługi i sesję.', 'Applying changes modifies /etc/nixos and runs nixos-rebuild switch; running services and the session may change.'), flush=True)
    try:
        answer = input(tr('Czy zastosować zmiany systemowe? Wpisz TAK: ', 'Apply system changes? Type TAK: '))
    except EOFError:
        print(tr('Nie otrzymano potwierdzenia. Niczego nie zastosowano.', 'No confirmation received. Nothing was applied.')); return 1
    if answer != 'TAK':
        print(tr('Anulowano. Niczego nie zastosowano.', 'Cancelled. Nothing was applied.')); return 1
    if digest_tree(source) != original:
        print(tr('Konfiguracja systemu zmieniła się od przygotowania. Przerwano.', 'System configuration changed since preparation. Aborted.'), file=sys.stderr); return 1
    code = run(['sudo', 'install', '-m', '0644', str(staged / 'npt-get-services.nix'), str(module)])
    if code: return code
    if next_config != original_config:
        code = run(['sudo', 'install', '-m', '0644', str(staged / 'configuration.nix'), str(config)])
        if code:
            print(tr('Nie udało się zmienić configuration.nix; plik modułu pozostał w /etc/nixos.', 'Failed to change configuration.nix; the module file remains in /etc/nixos.'), file=sys.stderr); return code
    code = run(['sudo', 'nixos-rebuild', 'switch', '--flake', '/etc/nixos#sona'])
    if code: print(tr('Przełączenie nie powiodło się; pliki konfiguracji pozostały zmienione.', 'Switch failed; configuration files remain changed.'), file=sys.stderr)
    return code


def nix_json(args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=90, check=False)
        if result.returncode:
            return None, result.stderr.strip() or tr('Nix zwrócił błąd.', 'Nix returned an error.')
        return json.loads(result.stdout), None
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)


def package_name(reference):
    """Use a flake's attribute as a search hint, never as a Nix expression."""
    ref = package(reference)
    attribute = ref.rsplit('#', 1)[-1]
    if not attribute or any(c in attribute for c in ('\n', '\r', '\0')):
        raise ValueError(tr('Nieprawidłowa nazwa pakietu', 'Invalid package name'))
    return attribute.rsplit('.', 1)[-1]


def inspect_package(reference):
    """Inspect metadata and exact-name NixOS options; results are only hints."""
    ref = package(reference)
    hint = package_name(reference)
    meta, meta_error = nix_json(['nix', 'eval', '--json', f'{ref}.meta', '--apply',
        'm: { description = m.description or null; homepage = m.homepage or null; position = m.position or null; mainProgram = m.mainProgram or null; }'])
    groups, option_error = nix_json(['nix', 'eval', '--json',
        '/etc/nixos#nixosConfigurations.sona.options', '--apply',
        'x: builtins.mapAttrs (_: builtins.attrNames) (builtins.intersectAttrs { services = null; programs = null; hardware = null; virtualisation = null; } x)'])
    found = []
    aliases = [hint]
    if isinstance(meta, dict) and isinstance(meta.get('mainProgram'), str):
        aliases.append(meta['mainProgram'])
    aliases = [value for value in dict.fromkeys(aliases)
               if re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_-]*', value)]
    normalize = lambda value: re.sub(r'[-_]', '', value).lower()
    candidates = []
    if isinstance(groups, dict):
        for group in ('services', 'programs', 'hardware', 'virtualisation'):
            entries = groups.get(group, [])
            if not isinstance(entries, list): continue
            for alias in aliases:
                for entry in entries:
                    if not isinstance(entry, str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_-]*', entry): continue
                    if entry == alias:
                        reason = tr(f'dokładna nazwa {alias}', f'exact name {alias}')
                    elif len(normalize(alias)) >= 4 and normalize(entry) == normalize(alias):
                        reason = tr(f'nazwa podobna do {alias}', f'name similar to {alias}')
                    else:
                        continue
                    candidate = (group, entry, reason)
                    if not any((g, e) == (group, entry) for g, e, _ in candidates): candidates.append(candidate)
    if len(candidates) > 12:
        candidates = candidates[:12]
        option_error = tr('Znaleziono więcej niż 12 możliwych opcji; pokazano pierwsze 12.', 'More than 12 possible options found; showing the first 12.')
    for group, entry, reason in candidates:
        path = f'{group}.{entry}.enable'
        opt, error = nix_json(['nix', 'eval', '--json',
            f'/etc/nixos#nixosConfigurations.sona.options.{path}', '--apply',
            'x: { description = x.description; type = x.type.name; }'])
        if isinstance(opt, dict) and opt.get('type') == 'bool':
            found.append({'path': path, 'description': opt.get('description', ''), 'reason': reason})
        elif error: option_error = tr('Niektórych dopasowanych opcji nie udało się sprawdzić; mogą nie mieć opcji enable.', 'Some matching options could not be checked; they may not have an enable option.')
    hints = []
    if isinstance(meta, dict) and isinstance(meta.get('position'), str):
        path = meta['position'].rsplit(':', 1)[0]
        if path.startswith('/nix/store/') and path.endswith('.nix'):
            try:
                src = Path(path)
                if src.stat().st_size <= 200000:
                    for line in src.read_text(errors='replace').splitlines():
                        if re.search(r'\b(systemd|service|daemon|udev)\b', line, re.I):
                            hints.append(line.strip()[:200])
                            if len(hints) == 5: break
            except OSError:
                pass
    return meta, meta_error, found, option_error, hints


def inspect_report(reference):
    try:
        package_name(reference)
    except (ValueError, argparse.ArgumentTypeError) as exc:
        print(str(exc), file=sys.stderr); return None
    print(tr(f'Sprawdzam metadane pakietu {reference} i opcje NixOS...', f'Checking package metadata for {reference} and NixOS options...'), flush=True)
    meta, meta_error, options, option_error, hints = inspect_package(reference)
    if meta_error:
        print(tr(f'Nie udało się odczytać metadanych: {meta_error}', f'Could not read metadata: {meta_error}'), file=sys.stderr)
    if isinstance(meta, dict):
        if meta.get('description'): print(tr(f'Opis: {meta["description"]}', f'Description: {meta["description"]}'))
        if meta.get('homepage'): print(tr(f'Strona projektu: {meta["homepage"]}', f'Project website: {meta["homepage"]}'))
        if meta.get('position'): print(tr(f'Przepis Nix: {meta["position"]}', f'Nix expression: {meta["position"]}'))
        if meta.get('mainProgram'): print(tr(f'Główny program: {meta["mainProgram"]}', f'Main program: {meta["mainProgram"]}'))
    for line in hints: print(tr(f'Wskazówka z przepisu: {line}', f'Expression hint: {line}'))
    if option_error:
        print(tr(f'Nie udało się w pełni sprawdzić opcji systemowych: {option_error}', f'Could not fully check system options: {option_error}'), file=sys.stderr)
    if options:
        for i, opt in enumerate(options, 1):
            reason = opt.get('reason')
            print(f'{i}. {opt["path"]}: {opt["description"]}' + (f' ({reason})' if reason else ''))
        print(tr('Dopasowanie nie dowodzi związku z pakietem ani kompletności konfiguracji. Opcja używa pakietu z konfiguracji NixOS, niekoniecznie podanego źródła.', 'A match does not prove a connection or a complete configuration. The option uses the package configured in NixOS, not necessarily the requested source.'))
    else:
        print(tr('Nie znaleziono pasującej opcji. To nie dowodzi, że konfiguracja systemu jest zbędna.', 'No matching option found. System configuration may still be necessary.'))
    return options


def smart_install(reference):
    options = inspect_report(reference)
    if options is None: return 1
    print(tr('Wybierz P, aby zainstalować w profilu, numer opcji, aby przygotować zmianę systemu, albo A, aby anulować.', 'Choose P to install to the profile, an option number to prepare a system change, or A to cancel.'), flush=True)
    try: choice = input(tr('Wybór: ', 'Choice: ')).strip().upper()
    except EOFError:
        print(tr('Brak odpowiedzi. Anulowano.', 'No response. Cancelled.')); return 1
    if choice == 'P': return run(['nix', 'profile', 'add', package(reference)])
    if choice.isascii() and choice.isdigit() and 1 <= int(choice) <= len(options):
        opt = options[int(choice) - 1]
        return system_install([reference], {reference: (opt['path'], opt['description'])})
    print(tr('Anulowano.', 'Cancelled.')); return 1


def install_packages(references):
    for ref in references:
        try: hint = package_name(ref)
        except (ValueError, argparse.ArgumentTypeError) as exc:
            print(str(exc), file=sys.stderr); return 1
        if hint in ('fenrir', 'espeakup'):
            print(tr(f'{hint} wymaga sprawdzenia dostępności. Użyj npt-get system plan {hint}.', f'{hint} requires an accessibility review. Use npt-get system plan {hint}.'), file=sys.stderr); return 1
    for ref in references:
        hint = package_name(ref)
        # Built-in mappings only apply to unqualified nixpkgs references.
        is_nixpkgs = ref == hint or ref == 'nixpkgs#' + hint
        if is_nixpkgs and hint in SYSTEM_RECIPES:
            code = system_install([hint])
        else:
            code = smart_install(ref)
        if code:
            if len(references) > 1:
                print(tr('Przerwano. Pakiety z wcześniejszych kroków mogą już być zainstalowane.', 'Aborted. Packages from earlier steps may already be installed.'), file=sys.stderr)
            return code
    return 0


def main():
    p = argparse.ArgumentParser(prog='npt-get', description=tr('Pakiety Nix w profilu użytkownika', 'Nix packages in the user profile'))
    sub = p.add_subparsers(dest='command', required=True)
    for name, aliases, helptext in [('install', ['add'], tr('zainstaluj pakiety', 'install packages')), ('remove', ['purge'], tr('usuń pakiety z profilu', 'remove packages from the profile')), ('upgrade', [], tr('zaktualizuj pakiety', 'upgrade packages'))]:
        q = sub.add_parser(name, aliases=aliases, help=helptext)
        q.add_argument('packages', nargs='+' if name != 'upgrade' else '*')
        if name == 'install':
            q.add_argument('--enable-service', action='append', default=[], metavar='UNIT', help=tr('włącz automatyczne uruchamianie usługi użytkownika', 'enable a user service at login'))
            q.add_argument('--disable-service', action='append', default=[], metavar='UNIT', help=tr('wyłącz automatyczne uruchamianie usługi użytkownika', 'disable a user service at login'))
    build = sub.add_parser('build', help=tr('zbuduj projekt ze źródeł', 'build a project from source'))
    build.add_argument('source')
    build.add_argument('--source', dest='source_kind', choices=['auto', 'github', 'gitlab', 'aur'], default='auto', help=tr('źródło wyszukiwania', 'search source'))
    converter = sub.add_parser('convert-arch', help=tr('konwertuj archiwum pakietu Arch do Nix', 'convert an Arch package archive to Nix'))
    converter.add_argument('archive')
    converter.add_argument('--dep', action='append', default=[], metavar='PACKAGE', help=tr('dodaj bibliotekę z nixpkgs', 'add a nixpkgs library'))
    build.add_argument('--build-dep', action='append', default=[], metavar='PACKAGE', help=tr('dodaj zależność z nixpkgs do kompilacji', 'add a nixpkgs build dependency'))
    system = sub.add_parser('system', help=tr('przygotuj zmiany systemowe do przejrzenia', 'prepare system changes for review'))
    system.add_argument('action', choices=['plan', 'upgrade-plan'])
    system.add_argument('package', nargs='?', choices=['fenrir', 'espeakup'])
    smart = sub.add_parser('smart', help=tr('sprawdź pakiet i opcje systemu', 'inspect a package and system options')); smart.add_argument('package')
    inspect = sub.add_parser('inspect', help=tr('sprawdź pakiet bez instalowania', 'inspect a package without installing it')); inspect.add_argument('package')
    s = sub.add_parser('search', help=tr('wyszukaj w nixpkgs', 'search nixpkgs')); s.add_argument('query')
    sub.add_parser('upgrade-all', help=tr('zaktualizuj system i wykryte profile użytkownika', 'upgrade the system and detected user profiles'))
    sub.add_parser('list', help=tr('wyświetl profil', 'show the profile'))
    sub.add_parser('history', help=tr('wyświetl historię profilu', 'show profile history'))
    sub.add_parser('rollback', help=tr('przywróć poprzednią generację profilu', 'restore the previous profile generation'))
    c = sub.add_parser('config', help=tr('otwórz plik konfiguracji użytkownika', 'open a user configuration file')); c.add_argument('name', type=config_path)
    svc = sub.add_parser('service', help=tr('sprawdź lub włącz usługę użytkownika', 'inspect or enable a user service'))
    svc.add_argument('action', choices=['status', 'enable', 'disable'])
    svc.add_argument('unit')
    a = p.parse_args()
    if a.command == 'convert-arch':
        return convert_arch_archive(a.archive, a.dep)
    if a.command == 'build':
        return build_package(a.source, a.build_dep, a.source_kind)
    if a.command in ('install', 'add'):
        units = a.enable_service + a.disable_service
        if any(not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service', unit) for unit in units) or set(a.enable_service) & set(a.disable_service):
            p.error(tr('Nieprawidłowe lub sprzeczne nazwy usług.', 'Invalid or conflicting service names.'))
        code = install_packages(a.packages)
        return code if code else configure_user_services(a.enable_service, a.disable_service)
    if a.command == 'smart':
        return install_packages([a.package])
    if a.command == 'inspect':
        return 0 if inspect_report(a.package) is not None else 1
    if a.command in ('remove', 'purge'):
        if any(x.startswith('-') for x in a.packages): p.error(tr('Nieprawidłowa nazwa pakietu', 'Invalid package name'))
        if a.command == 'purge': print(tr('Uwaga: konfiguracja i dane użytkownika pozostają na miejscu.', 'Note: user configuration and data remain in place.'), flush=True)
        return run(['nix', 'profile', 'remove', *a.packages])
    if a.command == 'upgrade':
        if any(x.startswith('-') for x in a.packages): p.error(tr('Nieprawidłowa nazwa pakietu', 'Invalid package name'))
        
        if a.packages:
            return run(['nix', 'profile', 'upgrade', *a.packages])
        print(tr('Aktualizuję pakiety profilu mające źródło aktualizacji. System NixOS wymaga osobnego planu: npt-get system upgrade-plan.', 'Upgrading profile packages with an update source. NixOS requires a separate plan: npt-get system upgrade-plan.'), flush=True)
        return run(['nix', 'profile', 'upgrade', '--all'])
    if a.command == 'upgrade-all':
        return upgrade_all()
    if a.command == 'system':
        if a.action == 'plan' and not a.package: p.error(tr('Podaj fenrir albo espeakup', 'Specify fenrir or espeakup'))
        if a.action == 'upgrade-plan' and a.package: p.error(tr('Nie podawaj pakietu przy upgrade-plan', 'Do not specify a package with upgrade-plan'))
        if a.package == 'fenrir':
            print(tr('Fenrir: sprawdź istniejącą usługę. Sona może już nią zarządzać; nie tworzę drugiej usługi.', 'Fenrir: check the existing service. Sona may already manage it; no second service will be created.'), flush=True)
            return run(['systemctl', 'status', 'fenrir.service', '--no-pager'])
        state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix='plan-', dir=state))
        os.chmod(folder, 0o700)
        if a.action == 'upgrade-plan':
            shutil.copytree('/etc/nixos', folder / 'nixos', symlinks=True)
            print(tr(f'Kopia konfiguracji: {folder / "nixos"}. Zawiera dane systemu; jest dostępna tylko dla właściciela.', f'Configuration copy: {folder / "nixos"}. It contains system data and is accessible only to its owner.'), flush=True)
            print(tr('Aktualizuję lock file w kopii. Nie zmieniam /etc/nixos ani działającego systemu.', 'Updating the lock file in the copy. /etc/nixos and the running system are unchanged.'), flush=True)
            code = run(['nix', 'flake', 'update', '--flake', str(folder / 'nixos')])
            if code: print(tr('Aktualizacja kopii nie powiodła się.', 'Failed to update the copy.'), file=sys.stderr); return code
            print(tr(f'Plan zapisany w {folder / "nixos"}. Należy sprawdzić różnice i zbudować system przed zastosowaniem.', f'Plan saved in {folder / "nixos"}. Review the differences and build the system before applying.'), flush=True)
            return 0
        draft = folder / 'espeakup.nix'
        draft.write_text('''# Projekt do sprawdzenia. Nie jest włączony do systemu.
# Uwaga: Fenrir i Speakup mogą mówić równocześnie.
{ pkgs, ... }: {
  boot.kernelModules = [ "speakup_soft" ];
  systemd.services.espeakup = {
    description = "Speakup speech synthesizer";
    wantedBy = [ "multi-user.target" ];
    after = [ "sound.target" ];
    serviceConfig.ExecStart = "${pkgs.espeakup}/bin/espeakup --foreground";
  };
}
''')
        print(tr(f'Zapisano projekt: {draft}. Wymaga sprawdzenia, w tym współpracy z Fenrir. Nie zmieniono systemu.', f'Draft saved: {draft}. Review it, including compatibility with Fenrir. The system was not changed.'), flush=True)
        return 0
    if a.command == 'search':
        if a.query.startswith('-'): p.error(tr('Nieprawidłowe wyszukiwanie', 'Invalid search'))
        return run(['nix', 'search', 'nixpkgs', a.query])
    if a.command in ('list', 'history', 'rollback'):
        return run(['nix', 'profile', a.command])
    if a.command == 'config':
        if not a.name.is_file():
            print(tr(f'Nie istnieje plik: {a.name}', f'File does not exist: {a.name}'), file=sys.stderr); return 1
        editor = shlex.split(os.environ.get('EDITOR', 'nano'))
        if not editor: print(tr('Zmienna EDITOR jest pusta.', 'EDITOR is empty.'), file=sys.stderr); return 1
        return run([*editor, str(a.name)])
    if a.command == 'service':
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service', a.unit): p.error(tr('Podaj nazwę jednostki zakończoną na .service', 'Enter a unit name ending in .service'))
        if a.action != 'status': print(tr('Zmiana ustawień uruchamiania usługi użytkownika; nie uruchamiam ani nie zatrzymuję usługi.', 'Changing user service startup settings; the service will not be started or stopped.'), flush=True)
        return run(['systemctl', '--user', a.action, a.unit])
    return 2

if __name__ == '__main__':
    sys.exit(main())
