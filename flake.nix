{
  description = "Offshape — Lightweight local AI-CAD collaborative workbench (100% pure source build)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/d9479961b0aad699cf4ab2f6b5b4d8751dabeaea";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs =
    {
      self,
      nixpkgs,
      flake-utils,
    }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = import nixpkgs { inherit system; };
        python = pkgs.python312;
        pythonPackages = pkgs.python312Packages;

        occt8 = pkgs.callPackage ./nix/occt8.nix { };

        ocp-novtk = pkgs.callPackage ./nix/ocp-novtk.nix {
          inherit occt8 python;
          inherit (pythonPackages) pybind11 toPythonModule;
        };

        py-lib3mf = pkgs.callPackage ./nix/py-lib3mf.nix {
          inherit python;
          inherit (pythonPackages) toPythonModule;
        };

        cadPythonPackages = import ./nix/cad-python-packages.nix {
          inherit
            pkgs
            pythonPackages
            ocp-novtk
            py-lib3mf
            ;
          inherit (pkgs) lib;
        };

        web = pkgs.callPackage ./nix/web.nix { };

        offshapeDeps = [
          cadPythonPackages.build123d
          cadPythonPackages.ocp-tessellate
          ocp-novtk
          py-lib3mf
          pythonPackages.starlette
          pythonPackages.uvicorn
          pythonPackages.websockets
          pythonPackages.watchfiles
          pythonPackages.pydantic
          pythonPackages.pillow
          pythonPackages.typer
          pythonPackages.orjson
        ];

        offshape = pythonPackages.buildPythonApplication {
          pname = "offshape";
          version = "0.1.0";
          pyproject = true;

          src = pkgs.lib.fileset.toSource {
            root = ./.;
            fileset = pkgs.lib.fileset.unions [
              ./pyproject.toml
              ./SPEC.md
              ./src
            ];
          };

          preBuild = ''
            mkdir -p src/offshape/static
            cp -r ${web}/. src/offshape/static/
          '';

          build-system = [ pythonPackages.setuptools ];

          dependencies = offshapeDeps;

          makeWrapperArgs = [
            "--prefix"
            "PATH"
            ":"
            "${pkgs.lib.makeBinPath [ pkgs.typst ]}"
          ];

          doCheck = false;
          pythonImportsCheck = [ "offshape" ];
        };

        pythonEnv = python.withPackages (
          ps:
          offshapeDeps
          ++ [
            ps.pytest
            ps.coverage
            ps.httpx
          ]
        );
      in
      {
        packages = {
          inherit
            occt8
            ocp-novtk
            py-lib3mf
            web
            offshape
            pythonEnv
            ;
          inherit (cadPythonPackages)
            trianglesolver
            ocpsvg
            ocp-gordon
            threejs-materials
            bd-materials
            ocp-tessellate
            build123d
            ;
          default = offshape;
        };

        devShells.default = pkgs.mkShell {
          packages = [
            pythonEnv
            pkgs.typst
            pkgs.git
            pkgs.nodejs
            pkgs.esbuild
          ];
          shellHook = ''
            export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"
            export ESBUILD_BINARY_PATH="${pkgs.esbuild}/bin/esbuild"
          '';
        };
      }
    );
}
