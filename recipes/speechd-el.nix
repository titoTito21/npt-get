{ pkgs ? import <nixpkgs> {} }:
pkgs.stdenv.mkDerivation {
  pname = "speechd-el";
  version = "2.12-unstable-2026-10-03";
  src = pkgs.fetchFromGitHub {
    owner = "brailcom";
    repo = "speechd-el";
    rev = "ac938ce803680c52599f47ae0fa0b054e58fba15";
    sha256 = "08dapvfbqq9rwb87y8jlpd7pf5xghvp6b41pvijmbv3281hnalip";
  };
  nativeBuildInputs = [ pkgs.emacs-nox pkgs.texinfo ];
  buildPhase = ''
    runHook preBuild
    substituteInPlace speechd-compile.el --replace-fail '(native (native-comp-available-p))' '(native nil)'
    make compile
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    install -Dm644 *.el *.elc -t "$out/share/emacs/site-lisp/speechd-el"
    runHook postInstall
  '';
}
