{
  description = "npt-get: prosty menedżer profilu Nix";
  inputs.nixpkgs.url = "nixpkgs";
  outputs = { self, nixpkgs }: {
    packages.x86_64-linux.default = let pkgs = nixpkgs.legacyPackages.x86_64-linux; in
      pkgs.writeShellApplication {
        name = "npt-get";
        runtimeInputs = [ pkgs.python3 ];
        text = ''export NPT_GET_SOURCE_BUILDER=${./source_build.py}; exec ${pkgs.python3}/bin/python3 ${./npt-get.py} "$@"'';
      };
  };
}
