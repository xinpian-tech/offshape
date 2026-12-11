{
  lib,
  buildNpmPackage,
  esbuild,
}:

buildNpmPackage {
  pname = "offshape-web";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ../web;
    fileset = lib.fileset.unions [
      ../web/package.json
      ../web/package-lock.json
      ../web/tsconfig.json
      ../web/index.html
      ../web/scripts
      ../web/tests/measurements.test.mjs
      ../web/src
    ];
  };

  npmDepsHash = "sha256-Y+1iFD9MS8MYplNvM5YO36WPG5JB8r+Meoq8t+9nxB4=";
  npmFlags = [ "--ignore-scripts" ];

  nativeBuildInputs = [ esbuild ];
  ESBUILD_BINARY_PATH = "${esbuild}/bin/esbuild";

  buildPhase = ''
    runHook preBuild
    npm run typecheck
    npm test
    npm run build
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out"
    cp -r dist/. "$out/"
    runHook postInstall
  '';

  meta = {
    description = "Offshape static Web 3D CAD & 2D engineering drawing workbench";
    license = lib.licenses.mit;
    platforms = lib.platforms.all;
  };
}
