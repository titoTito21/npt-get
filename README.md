# npt-get

Menedżer profilu użytkownika Nix. Uruchom `npt-get --help`.

Przykłady: `npt-get search firefox`, `npt-get install firefox`, `npt-get list`, `npt-get remove firefox`, `npt-get upgrade`, `npt-get history`, `npt-get rollback`.

Instalacja używa nixpkgs lub jawnego odwołania do flake, np. `nixpkgs#hello`. Nix sam zarządza zależnościami. Aktualizacja obejmuje pakiety z informacją o źródle; pakiety dodane jako lokalna ścieżka mogą nie mieć możliwości aktualizacji. `purge` usuwa pakiet z profilu, ale nie usuwa danych ani konfiguracji.

`npt-get config NAZWA` otwiera istniejący plik `~/.config/NAZWA` w edytorze wskazanym przez EDITOR. `npt-get service status NAZWA.service` pokazuje stan usługi użytkownika. `enable` i `disable` zmieniają jej automatyczne uruchamianie, lecz jej nie uruchamiają ani nie zatrzymują. Dla wybranych pakietów `install` potrafi przygotować konfigurację usług systemowych.

Pythonowe biblioteki Nix mogą wymagać osobnego środowiska `python.withPackages`; sama instalacja biblioteki do profilu nie gwarantuje jej dostępności w interpreterze.

`npt-get system plan fenrir` sprawdza istniejącą usługę Fenrir. `npt-get system plan espeakup` zapisuje w prywatnym katalogu projekt konfiguracji do ręcznej oceny; nie jest to sprawdzona konfiguracja gotowa do uruchomienia. `npt-get system upgrade-plan` tworzy prywatną kopię /etc/nixos i aktualizuje w niej flake.lock. Kopia zawiera dane konfiguracji systemu. Konieczne są przegląd i zbudowanie konfiguracji, a zastosowanie wymaga osobnej zgody.

`npt-get upgrade` aktualizuje wszystkie możliwe do aktualizacji elementy profilu przez `nix profile upgrade --all`. Nie aktualizuje systemu, innych profili, pakietów bez źródła ani pakietów zablokowanych do konkretnej wersji. Nix nie zapewnia jednego polecenia aktualizującego dosłownie wszystkie niezależne profile i aplikacje.

`npt-get upgrade-all` przygotowuje nowy lock file w prywatnej kopii konfiguracji, buduje system i pokazuje różnice. Dopiero po wpisaniu TAK zmienia lock file w /etc/nixos, wykonuje `nixos-rebuild switch` oraz aktualizuje wykryte profile bieżącego użytkownika. Jeśli przebudowa systemu się nie powiedzie, lock file pozostanie zmieniony, a profile nie będą aktualizowane. Polecenie nie wykrywa dowolnych profili w innych lokalizacjach ani profili innych użytkowników. Pakiety bez aktualizowalnego źródła lub z przypiętą wersją mogą pozostać bez zmian. Przygotowanie może wymagać pobrania wielu danych i długiego budowania.

## Instalacja na NixOS

Potrzebujesz Nix z włączonymi funkcjami `nix-command` i `flakes`. Obecnie pakiet wspiera x86_64-linux. Sklonuj repozytorium, przejdź do jego katalogu i uruchom:

```sh
./install.sh
npt-get --help
```

Skrypt dodaje program do profilu bieżącego użytkownika; nie zmienia konfiguracji NixOS. Alternatywnie w katalogu repozytorium uruchom `nix profile add path:.`.

Uwaga: `upgrade-all` jest eksperymentalne i obecnie zakłada konfigurację `/etc/nixos#sona`. Nie korzystaj z niego na innej konfiguracji. Przed zastosowaniem zmian sprawdź różnice i wpływ na usługi, zwłaszcza czytnik ekranu. Pozostałe polecenia profilu nie wymagają tej konfiguracji.

## Instalacja pakietów wymagających usług systemowych

`npt-get install openssh` oraz `npt-get install cups` przygotowują konfigurację NixOS, budują ją i pokazują zmiany. OpenSSH włącza zdalny dostęp przez SSH. Dopiero po wpisaniu `TAK` program zapisuje konfigurację w `/etc/nixos` i wykonuje `nixos-rebuild switch`. Wymagane są uprawnienia sudo. Przełączenie może zmienić działające usługi lub sesję. Jeśli zawiedzie po zapisaniu plików, pozostają one zmienione.

Obsługiwany jest obecnie układ `/etc/nixos#sona` z `imports = [ ./hardware-configuration.nix ... ]`. Plik `npt-get-services.nix` jest zarządzany przez program; zmienionego ręcznie pliku program nie nadpisze. Fenrir i espeakup wymagają ręcznego sprawdzenia konfiguracji dostępności; `npt-get system plan fenrir` i `npt-get system plan espeakup` pomagają ją sprawdzić. Przepisów nie ma jeszcze dla innych pakietów systemowych. Zwykłe pakiety są instalowane do profilu użytkownika. Nie wszystkie zachowania apt-get są dostępne.

## Smart install

`npt-get install NAZWA` sprawdza pakiety pojedynczo, także kiedy podasz kilka nazw lub pełne odwołanie do flake. `npt-get smart NAZWA` sprawdza jeden pakiet. Program próbuje odczytać metadane i przepis Nix, a także wyszukuje opcje `enable` pasujące do nazwy pakietu lub głównego programu, także przy różnicach w wielkości liter, myślnikach i podkreśleniach w gałęziach `services`, `programs`, `hardware` i `virtualisation`. Fragmenty przepisu są wskazówkami, nie analizą całego kodu źródłowego aplikacji.

Wybierz `P`, by zainstalować w profilu, numer opcji, by przygotować zmianę systemu, lub `A`, by anulować. Włączenie opcji korzysta z pakietu ustawionego w konfiguracji NixOS, który może pochodzić z innego źródła niż wskazane odwołanie. Instalacja systemowa wymaga zbudowania systemu i osobnego potwierdzenia `TAK`. Jeśli instalujesz kilka pakietów, wcześniejsze kroki mogą zostać wykonane przed anulowaniem kolejnego.

Zgodność nazw nie gwarantuje prawidłowej lub kompletnej konfiguracji. Opcje o innych nazwach i dodatkowe ustawienia mogą wymagać ręcznej konfiguracji. Nie każdy pakiet udostępnia metadane. Wyszukiwanie opcji systemowych obsługuje obecnie `/etc/nixos#sona`. W przypadku Fenrir i espeakup program kieruje do ręcznego sprawdzenia dostępności.

`npt-get inspect NAZWA` pokazuje metadane i możliwe opcje bez instalacji lub zmian w konfiguracji. Dopasowanie jest wskazówką i nie zastępuje sprawdzenia dokumentacji pakietu.
