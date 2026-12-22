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
from pathlib import Path


def run(args):
    try:
        return subprocess.run(args, check=False).returncode
    except FileNotFoundError:
        print(f"Nie znaleziono programu: {args[0]}", file=sys.stderr)
        return 127


def package(value):
    if value.startswith('-') or not value:
        raise argparse.ArgumentTypeError('Nieprawidłowa nazwa pakietu')
    return value if '#' in value else 'nixpkgs#' + value


def config_path(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', value) or value in ('.', '..'):
        raise argparse.ArgumentTypeError('Podaj prostą nazwę katalogu konfiguracji')
    base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')).resolve()
    path = (base / value).resolve()
    if path.parent != base:
        raise argparse.ArgumentTypeError('Katalog musi znajdować się bezpośrednio w XDG_CONFIG_HOME')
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
        print('Brak konfiguracji flake NixOS w /etc/nixos.', file=sys.stderr); return 1
    profiles = user_profiles()
    print('Znalezione profile użytkownika:', flush=True)
    for profile in profiles: print(' ', profile, flush=True)
    print('Inne konta, niestandardowe lokalizacje i pakiety bez źródła wymagają osobnej obsługi.', flush=True)
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='upgrade-', dir=state))
    staged = folder / 'nixos'
    shutil.copytree(source, staged, symlinks=True)
    original = digest_tree(source)
    if original != digest_tree(staged):
        print('Konfiguracja zmieniła się podczas kopiowania. Przerwano.', file=sys.stderr); return 1
    print(f'Przygotowuję aktualizację w {staged}.', flush=True)
    code = run(['nix', 'flake', 'update', '--flake', str(staged)])
    if code: return code
    code = run(['nix', 'build', '--no-link', str(staged) + '#nixosConfigurations.sona.config.system.build.toplevel'])
    if code: return code
    print('Sprawdzam zmiany lock file:', flush=True)
    diff = run(['diff', '-u', str(source / 'flake.lock'), str(staged / 'flake.lock')])
    if diff not in (0, 1): return diff
    print('Zastosowanie zmieni /etc/nixos/flake.lock, uruchomi nixos-rebuild switch i może zmienić działające usługi. Następnie zaktualizuje wykryte profile.', flush=True)
    try:
        answer = input('Czy zastosować te zmiany? Wpisz TAK: ')
    except EOFError:
        print('Nie otrzymano potwierdzenia. Niczego nie zastosowano.'); return 1
    if answer != 'TAK': print('Anulowano. Niczego nie zastosowano.'); return 1
    if original != digest_tree(source):
        print('Konfiguracja systemu zmieniła się od przygotowania. Przerwano.', file=sys.stderr); return 1
    code = run(['sudo', 'install', '-m', '0644', str(staged / 'flake.lock'), str(source / 'flake.lock')])
    if code: return code
    code = run(['sudo', 'nixos-rebuild', 'switch', '--flake', '/etc/nixos#sona'])
    if code:
        print('Zastosowanie systemu nie powiodło się; flake.lock w /etc/nixos został zmieniony. Profile nie zostały zaktualizowane.', file=sys.stderr); return code
    failed = False
    for profile in profiles:
        print(f'Aktualizuję profil {profile}', flush=True)
        if run(['nix', 'profile', 'upgrade', '--profile', str(profile), '--all']): failed = True
    if failed: print('Co najmniej jeden profil nie został zaktualizowany.', file=sys.stderr)
    return 1 if failed else 0


# Each mapping enables an existing NixOS module. Never infer service settings
# from a package name: installing a package alone does not configure a service.
SYSTEM_RECIPES = {
    'openssh': ('services.openssh.enable', 'serwer SSH i dostęp zdalny'),
    'cups': ('services.printing.enable', 'usługa drukowania CUPS'),
}
MANAGED_HEADER = '# Plik zarządzany przez npt-get. Nie edytuj ręcznie.\n'


def system_install(names):
    source = Path('/etc/nixos')
    config = source / 'configuration.nix'
    module = source / 'npt-get-services.nix'
    if not (source / 'flake.nix').is_file() or not config.is_file():
        print('Wymagana jest konfiguracja /etc/nixos z flake i configuration.nix.', file=sys.stderr); return 1
    if config.is_symlink() or module.is_symlink():
        print('Dowiązania konfiguracji nie są obsługiwane.', file=sys.stderr); return 1
    original = digest_tree(source)
    original_config = config.read_text()
    import_line = 'imports = [ ./hardware-configuration.nix'
    module_import = './npt-get-services.nix'
    if module.exists():
        current = module.read_text()
        lines = current.splitlines()
        allowed = {f'  {option} = true;' for option, _ in SYSTEM_RECIPES.values()}
        if len(lines) < 3 or lines[0] != MANAGED_HEADER.strip() or lines[1] != '{ ... }: {' or lines[-1] != '}' or any(line not in allowed for line in lines[2:-1]):
            print('Istniejący plik npt-get-services.nix nie jest obsługiwany. Przerwano.', file=sys.stderr); return 1
        enabled = {line.strip().split(' = ')[0] for line in lines[2:-1]}
        if module_import not in original_config:
            print('Istniejący moduł nie jest importowany. Przerwano.', file=sys.stderr); return 1
        next_config = original_config
    else:
        if module_import in original_config or original_config.count(import_line) != 1:
            print('Nie rozpoznano sposobu importowania modułów w configuration.nix. Przerwano.', file=sys.stderr); return 1
        next_config = original_config.replace(import_line, import_line + ' ' + module_import, 1)
        enabled = set()
    selected = {SYSTEM_RECIPES[name][0] for name in names}
    if selected <= enabled:
        print('Wybrane przepisy są już w konfiguracji npt-get.'); return 0
    enabled |= selected
    new_module = MANAGED_HEADER + '{ ... }: {\n' + ''.join(f'  {option} = true;\n' for option in sorted(enabled)) + '}\n'
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='install-', dir=state))
    staged = folder / 'nixos'
    shutil.copytree(source, staged, symlinks=True)
    if digest_tree(staged) != original or digest_tree(source) != original:
        print('Konfiguracja zmieniła się podczas kopiowania. Przerwano.', file=sys.stderr); return 1
    (staged / 'configuration.nix').write_text(next_config)
    (staged / 'npt-get-services.nix').write_text(new_module)
    for name in names:
        print(f'{name}: zostanie włączona {SYSTEM_RECIPES[name][1]}.', flush=True)
    print(f'Projekt konfiguracji: {staged}. Buduję system przed zastosowaniem.', flush=True)
    code = run(['nix', 'build', '--no-link', str(staged) + '#nixosConfigurations.sona.config.system.build.toplevel'])
    if code: return code
    print('Zmiany w konfiguracji:', flush=True)
    code = run(['diff', '-u', str(config), str(staged / 'configuration.nix')])
    if code not in (0, 1): return code
    print(new_module, flush=True)
    print('Zastosowanie zmieni /etc/nixos i uruchomi nixos-rebuild switch; może zmienić uruchomione usługi i sesję.', flush=True)
    try:
        answer = input('Czy zastosować zmiany systemowe? Wpisz TAK: ')
    except EOFError:
        print('Nie otrzymano potwierdzenia. Niczego nie zastosowano.'); return 1
    if answer != 'TAK':
        print('Anulowano. Niczego nie zastosowano.'); return 1
    if digest_tree(source) != original:
        print('Konfiguracja systemu zmieniła się od przygotowania. Przerwano.', file=sys.stderr); return 1
    code = run(['sudo', 'install', '-m', '0644', str(staged / 'npt-get-services.nix'), str(module)])
    if code: return code
    if next_config != original_config:
        code = run(['sudo', 'install', '-m', '0644', str(staged / 'configuration.nix'), str(config)])
        if code:
            print('Nie udało się zmienić configuration.nix; plik modułu pozostał w /etc/nixos.', file=sys.stderr); return code
    code = run(['sudo', 'nixos-rebuild', 'switch', '--flake', '/etc/nixos#sona'])
    if code: print('Przełączenie nie powiodło się; pliki konfiguracji pozostały zmienione.', file=sys.stderr)
    return code


def main():
    p = argparse.ArgumentParser(prog='npt-get', description='Pakiety Nix w profilu użytkownika')
    sub = p.add_subparsers(dest='command', required=True)
    for name, aliases, helptext in [('install', ['add'], 'zainstaluj pakiety'), ('remove', ['purge'], 'usuń pakiety z profilu'), ('upgrade', [], 'zaktualizuj pakiety')]:
        q = sub.add_parser(name, aliases=aliases, help=helptext)
        q.add_argument('packages', nargs='+' if name != 'upgrade' else '*')
    system = sub.add_parser('system', help='przygotuj zmiany systemowe do przejrzenia')
    system.add_argument('action', choices=['plan', 'upgrade-plan'])
    system.add_argument('package', nargs='?', choices=['fenrir', 'espeakup'])
    s = sub.add_parser('search', help='wyszukaj w nixpkgs'); s.add_argument('query')
    sub.add_parser('upgrade-all', help='zaktualizuj system i wykryte profile użytkownika')
    sub.add_parser('list', help='wyświetl profil')
    sub.add_parser('history', help='wyświetl historię profilu')
    sub.add_parser('rollback', help='przywróć poprzednią generację profilu')
    c = sub.add_parser('config', help='otwórz plik konfiguracji użytkownika'); c.add_argument('name', type=config_path)
    svc = sub.add_parser('service', help='sprawdź lub włącz usługę użytkownika')
    svc.add_argument('action', choices=['status', 'enable', 'disable'])
    svc.add_argument('unit')
    a = p.parse_args()
    if a.command in ('install', 'add'):
        system_names = [x for x in a.packages if x in SYSTEM_RECIPES]
        if any(x in ('fenrir', 'espeakup') for x in a.packages):
            print('Fenrir i espeakup wymagają sprawdzenia konfiguracji dostępności. Użyj npt-get system plan NAZWA.', file=sys.stderr); return 1
        if system_names:
            if len(system_names) != len(a.packages):
                print('Instaluj pakiety systemowe i pakiety profilu osobno.', file=sys.stderr); return 1
            return system_install(system_names)
        return run(['nix', 'profile', 'add', *[package(x) for x in a.packages]])
    if a.command in ('remove', 'purge'):
        if any(x.startswith('-') for x in a.packages): p.error('Nieprawidłowa nazwa pakietu')
        if a.command == 'purge': print('Uwaga: konfiguracja i dane użytkownika pozostają na miejscu.', flush=True)
        return run(['nix', 'profile', 'remove', *a.packages])
    if a.command == 'upgrade':
        if any(x.startswith('-') for x in a.packages): p.error('Nieprawidłowa nazwa pakietu')
        
        if a.packages:
            return run(['nix', 'profile', 'upgrade', *a.packages])
        print('Aktualizuję pakiety profilu mające źródło aktualizacji. System NixOS wymaga osobnego planu: npt-get system upgrade-plan.', flush=True)
        return run(['nix', 'profile', 'upgrade', '--all'])
    if a.command == 'upgrade-all':
        return upgrade_all()
    if a.command == 'system':
        if a.action == 'plan' and not a.package: p.error('Podaj fenrir albo espeakup')
        if a.action == 'upgrade-plan' and a.package: p.error('Nie podawaj pakietu przy upgrade-plan')
        if a.package == 'fenrir':
            print('Fenrir: sprawdź istniejącą usługę. Sona może już nią zarządzać; nie tworzę drugiej usługi.', flush=True)
            return run(['systemctl', 'status', 'fenrir.service', '--no-pager'])
        state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'npt-get'
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix='plan-', dir=state))
        os.chmod(folder, 0o700)
        if a.action == 'upgrade-plan':
            shutil.copytree('/etc/nixos', folder / 'nixos', symlinks=True)
            print(f'Kopia konfiguracji: {folder / "nixos"}. Zawiera dane systemu; jest dostępna tylko dla właściciela.', flush=True)
            print('Aktualizuję lock file w kopii. Nie zmieniam /etc/nixos ani działającego systemu.', flush=True)
            code = run(['nix', 'flake', 'update', '--flake', str(folder / 'nixos')])
            if code: print('Aktualizacja kopii nie powiodła się.', file=sys.stderr); return code
            print(f'Plan zapisany w {folder / "nixos"}. Należy sprawdzić różnice i zbudować system przed zastosowaniem.', flush=True)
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
        print(f'Zapisano projekt: {draft}. Wymaga sprawdzenia, w tym współpracy z Fenrir. Nie zmieniono systemu.', flush=True)
        return 0
    if a.command == 'search':
        if a.query.startswith('-'): p.error('Nieprawidłowe wyszukiwanie')
        return run(['nix', 'search', 'nixpkgs', a.query])
    if a.command in ('list', 'history', 'rollback'):
        return run(['nix', 'profile', a.command])
    if a.command == 'config':
        if not a.name.is_file():
            print(f'Nie istnieje plik: {a.name}', file=sys.stderr); return 1
        editor = shlex.split(os.environ.get('EDITOR', 'nano'))
        if not editor: print('Zmienna EDITOR jest pusta.', file=sys.stderr); return 1
        return run([*editor, str(a.name)])
    if a.command == 'service':
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service', a.unit): p.error('Podaj nazwę jednostki zakończoną na .service')
        if a.action != 'status': print('Zmiana ustawień uruchamiania usługi użytkownika; nie uruchamiam ani nie zatrzymuję usługi.', flush=True)
        return run(['systemctl', '--user', a.action, a.unit])
    return 2

if __name__ == '__main__':
    sys.exit(main())
