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
      ../web/src
    ];
  };

  npmDepsHash = "sha256-2t+N0mxGeeuZAiVQKAKLz4DSi27NaYtxhLe9qXO863U=";
  npmFlags = [ "--ignore-scripts" ];

  nativeBuildInputs = [ esbuild ];
  ESBUILD_BINARY_PATH = "${esbuild}/bin/esbuild";

  buildPhase = ''
    runHook preBuild
    npm run typecheck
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
