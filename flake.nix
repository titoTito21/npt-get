{
  description = "npt-get: Nix user profile manager";
  inputs.nixpkgs.url = "nixpkgs";
  outputs = { self, nixpkgs }: {
    packages.x86_64-linux.default = let pkgs = nixpkgs.legacyPackages.x86_64-linux; in
      pkgs.writeShellApplication {
        name = "npt-get";
        # These tools are part of the package closure, so profile installation
        # fetches them even when the host does not provide them on PATH.
        runtimeInputs = [ pkgs.python3 pkgs.nix pkgs.git pkgs.diffutils pkgs.coreutils pkgs.libarchive ];
        text = ''
          export NPT_GET_SOURCE_BUILDER=${./source_build.py}
          export NIX_CONFIG="''${NIX_CONFIG-}
          extra-experimental-features = nix-command flakes"
          exec ${pkgs.python3}/bin/python3 ${./npt-get.py} "$@"
        '';
      };
  };
}
