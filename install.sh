#!/usr/bin/env bash
set -euo pipefail

language="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
message() {
  case "$language" in
    pl|pl[_\-.@]*) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$2" ;;
  esac
}

if ! command -v nix >/dev/null 2>&1; then
  message 'Nie znaleziono Nix. Zainstaluj Nix przed instalacją npt-get.' 'Nix was not found. Install Nix before installing npt-get.' >&2
  exit 1
fi
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ ! -f "$project_dir/flake.nix" ]]; then
  message 'Nie znaleziono flake.nix w katalogu npt-get.' 'Could not find flake.nix in the npt-get directory.' >&2
  exit 1
fi
message 'Instaluję npt-get i jego zależności w profilu użytkownika.' 'Installing npt-get and its dependencies in the user profile.'
nix --extra-experimental-features 'nix-command flakes' profile add "path:$project_dir"
message 'Zainstalowano npt-get. Uruchom npt-get --help.' 'Installed npt-get. Run npt-get --help.'
