{
  lib,
  stdenv,
  fetchFromGitHub,
  cmake,
  ninja,
  rapidjson,
  freetype,
  fontconfig,
  libGL,
  libGLU,
  libxext,
  libxmu,
  libxi,
}:

stdenv.mkDerivation (finalAttrs: {
  pname = "opencascade-occt";
  version = "8.0.1";

  src = fetchFromGitHub {
    owner = "Open-Cascade-SAS";
    repo = "OCCT";
    tag = "V${builtins.replaceStrings [ "." ] [ "_" ] finalAttrs.version}";
    hash = "sha256-QgSfrWc6qxbiHBapyGa9+ixRi/dOXqMox8U2f+tCH8o=";
  };

  nativeBuildInputs = [
    cmake
    ninja
  ];

  buildInputs = [
    freetype
    fontconfig
    libGL
    libGLU
    libxext
    libxmu
    libxi
    rapidjson
  ];

  env.NIX_CFLAGS_COMPILE = "-fpermissive";

  cmakeFlags = [
    (lib.cmakeBool "USE_VTK" false)
    (lib.cmakeBool "USE_TK" false)
    (lib.cmakeBool "BUILD_MODULE_Draw" false)
    (lib.cmakeBool "USE_FREETYPE" true)
    (lib.cmakeBool "USE_RAPIDJSON" true)
    (lib.cmakeBool "BUILD_RELEASE_DISABLE_EXCEPTIONS" false)
    (lib.cmakeFeature "CMAKE_POLICY_VERSION_MINIMUM" "3.10")
  ];

  strictDeps = true;

  meta = {
    description = "Open CASCADE Technology 8.0.1 (no-VTK, pure source build)";
    homepage = "https://www.opencascade.org/";
    license = lib.licenses.lgpl21;
    platforms = lib.platforms.unix;
  };
})
