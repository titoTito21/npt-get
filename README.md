# npt-get

A command-line package manager for a Nix user profile on NixOS. It uses Polish when the system message locale is Polish and English otherwise.

## Install

You need Nix installed first. The installer enables `nix-command` and flakes for its own command and automatically fetches npt-get and its runtime dependencies, including Python, Git and Nix. The supplied flake supports x86_64-linux. NixOS system operations also require the host tools systemctl, sudo and nixos-rebuild.

```sh
./install.sh
npt-get --help
```

## Packages

```sh
npt-get search firefox
npt-get install firefox
npt-get list
npt-get remove firefox
npt-get upgrade
npt-get history
npt-get rollback
```

Install accepts nixpkgs names or flake references such as `nixpkgs#hello`. It inspects each package and offers profile installation or a matching NixOS option when available. Matches are hints; check the configuration before applying it. `purge` leaves user data and configuration in place.

To change user service startup settings after a successful install, name the systemd user unit:

```sh
npt-get install syncthing --enable-service syncthing.service
npt-get install syncthing --disable-service syncthing.service
```

Both options can be repeated. They use `systemctl --user enable` or `disable`; they do not start or stop services. The unit must already be visible to systemd. For system services, use an offered NixOS option and review the proposed system change. A package does not always provide a service or a NixOS option.

## Build from source

```sh
npt-get build speechd-el
npt-get build github:OWNER/REPOSITORY
npt-get build --source gitlab NAME
npt-get build gitlab:GROUP/REPOSITORY
npt-get build --source aur NAME
npt-get build aur:PACKAGE
npt-get build https://example.com/REPOSITORY.git
npt-get build ./my-project
```

A bare name searches AUR, GitHub and GitLab.com and asks you to choose a result. Use `--source github`, `--source gitlab` or `--source aur` to search just one source. The command copies or clones the source into a private build directory, detects CMake, Meson, configure or Make, and runs its build commands. Nix automatically supplies build tools including Meson, Make and Autotools; the project does not need a Nix expression. For an Autotools project with configure.ac or configure.in, npt-get generates the configure script and Makefile when needed. A project still needs its own build files. The path to the source and build output is printed. After a successful build, npt-get asks whether to install the result to the user Nix profile. If accepted, it generates a Nix expression for the built files and builds the resulting Nix package. The expression packages the already-built files, not a reproducible build from source. The project must support staged installation into `DESTDIR`; some projects require manual installation.

AUR packages use makepkg in a Nix environment, not an Arch system. npt-get attempts to match dependencies in `.SRCINFO` to nixpkgs; If a declared dependency is not found in nixpkgs, npt-get attempts to fetch and build it from AUR, including its dependencies. Cycles and missing dependencies stop the build. makepkg does not verify dependencies against an Arch database. Version constraints, virtual or split packages, differently named dependencies, Arch-specific paths, install scripts and binary compatibility can require manual work. Not every AUR package can be installed correctly on NixOS. Only files under `usr` are considered for profile installation.

npt-get looks for literal dependency declarations in the top-level CMake and Meson files and tries to add packages with matching nixpkgs names to the build environment. You can add a dependency explicitly with `--build-dep PACKAGE`, repeatable for multiple packages. Dependencies are used for the build and are not installed into the user profile.

Projects may need other dependencies or custom build steps. In that case the automatic build can fail and the project instructions must be followed. Build commands execute code from the project; review the source before building.

## Convert an Arch package

```sh
npt-get build ./example.pkg.tar.zst
npt-get convert-arch ./example.pkg.tar.zst --dep openssl
```

This experimental command builds a Nix derivation from a local Arch binary package archive. It copies files under `usr`, patches supported ELF binaries with Nix libraries and asks before installing the result. It reads declared runtime dependencies from `.PKGINFO` and tries to resolve their names in nixpkgs. Add other required nixpkgs libraries with `--dep`; this can be repeated. Version constraints and differently named or virtual dependencies are not resolved automatically. The build fails if required libraries cannot be resolved. The converter translates simple Arch post-install hooks for desktop, icon and MIME caches, GLib schemas, and plain messages. It supports a simple post-upgrade call to post-install. Unknown scripts and pacman transaction hooks are saved under the user state directory for review; they are not executed. System services, packages with files outside `usr`, and links outside the package require manual work. Generated caches can conflict with files from other packages in the same Nix profile. The command does not convert arbitrary PKGBUILD scripts or configure services and cannot guarantee that every Arch package will work on NixOS.

## Other commands

`npt-get inspect NAME` checks metadata and possible NixOS options. `npt-get config NAME` opens a file directly under the user configuration directory. `npt-get service status|enable|disable UNIT.service` manages user service startup settings.

`npt-get system plan fenrir` checks the existing service. `npt-get system plan espeakup` creates an unverified draft for review. `npt-get system upgrade-plan` updates a private copy of the NixOS flake lock file.

`npt-get upgrade-all` and system installation are experimental and assume `/etc/nixos#sona`. They build and show changes before requiring an explicit `TAK` confirmation. Applying them changes `/etc/nixos` and runs `nixos-rebuild switch`, which can change running services. If activation fails, configuration files may remain changed. `upgrade-all` only covers detected profiles and packages with upgradeable sources.
