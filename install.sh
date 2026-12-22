#!/usr/bin/env bash
set -euo pipefail
if ! command -v nix >/dev/null 2>&1; then
  echo 'Nie znaleziono Nix. Zainstaluj Nix i włącz flakes oraz nix-command.' >&2
  exit 1
fi
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ ! -f "$project_dir/flake.nix" ]]; then
  echo 'Uruchom skrypt z katalogu repozytorium npt-get.' >&2
  exit 1
fi
nix profile add "path:$project_dir"
printf '%s\n' 'Zainstalowano npt-get w profilu użytkownika.' 'Uruchom npt-get --help. Jeśli polecenie nie jest widoczne, otwórz nowy terminal.'
