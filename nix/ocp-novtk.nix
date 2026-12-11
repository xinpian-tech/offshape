{
  lib,
  stdenv,
  fetchurl,
  cmake,
  ninja,
  unzip,
  fmt,
  python,
  pybind11,
  toPythonModule,
  occt8,
  freetype,
  fontconfig,
  libGL,
  libGLU,
  libxext,
  libxmu,
  libxi,
  rapidjson,
}:

toPythonModule (
  stdenv.mkDerivation (finalAttrs: {
    pname = "cadquery-ocp-novtk";
    version = "8.0.1.1";

    # Pure C++ pybind11 binding source + .pyi stubs archive (zero binaries)
    src = fetchurl {
      url = "https://github.com/CadQuery/OCP/releases/download/${finalAttrs.version}/OCP_src_stubs_Linux.zip";
      hash = "sha256-u6tNyF/bqHrI8CThOj6dug4mj0sgTJxgxT7fJSLO1G4=";
    };

    nativeBuildInputs = [
      cmake
      ninja
      unzip
      python
    ];

    buildInputs = [
      occt8
      fmt
      pybind11
      python
      freetype
      fontconfig
      libGL
      libGLU
      libxext
      libxmu
      libxi
      rapidjson
    ];

    unpackPhase = ''
      runHook preUnpack
      mkdir -p source
      unzip -q "$src" -d source
      cd source
      runHook postUnpack
    '';

    postPatch = ''
      # Strip all VTK / IVtk sources and headers for pure novtk build
      rm -rf IVtk*.cpp IVtk*_tmpl.hxx vtk_pybind.h OCP-stubs/IVtk*

      ${python.pythonOnBuildForHost.interpreter} - <<'PY'
import glob
import re
from pathlib import Path

# 1. Patch CMakeLists.txt to remove VTK dependency and use -O2 for reasonable RAM usage
cmake_path = Path("CMakeLists.txt")
cmake = cmake_path.read_text(encoding="utf-8")
cmake = re.sub(r"find_package\(\s*VTK\b.*?\)", "", cmake, flags=re.S)
cmake = re.sub(r'message\(STATUS "VTK.*?\)\n?', "", cmake)
cmake = re.sub(r"\bVTK::\w+\b", "", cmake)
cmake = cmake.replace('CMAKE_CXX_FLAGS_RELEASE "-O3 "', 'CMAKE_CXX_FLAGS_RELEASE "-O1 "')
cmake_path.write_text(cmake, encoding="utf-8")

# 2. Remove IVtk references from OCP.cpp and collections_*.cpp
targets = ["OCP.cpp"] + sorted(glob.glob("collections_*.cpp"))
for fname in targets:
    p = Path(fname)
    lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
    filtered = [line for line in lines if "IVtk" not in line]
    p.write_text("".join(filtered), encoding="utf-8")
PY
    '';

    cmakeFlags = [
      "-G"
      "Ninja"
      "-DCMAKE_BUILD_TYPE=Release"
      "-DCMAKE_CXX_FLAGS_RELEASE=-O1"
      "-DPYTHON_SP_DIR=${placeholder "out"}/${python.sitePackages}"
      "-DOpenCASCADE_DIR=${occt8}/lib/cmake/opencascade"
      "-Dpybind11_DIR=${pybind11}/${python.sitePackages}/pybind11/share/cmake/pybind11"
    ];

    # Limit ninja parallelism to avoid OOM on large pybind11 translation units
    buildPhase = ''
      runHook preBuild
      jobs=$NIX_BUILD_CORES
      if [ "$jobs" -gt 6 ]; then
        jobs=6
      fi
      echo "Building OCP (novtk) with ninja -j $jobs"
      ninja -j "$jobs"
      runHook postBuild
    '';

    installPhase = ''
      runHook preInstall
      sp="$out/${python.sitePackages}"
      mkdir -p "$sp/OCP-stubs"
      ninja install

      # Verify the compiled extension module landed in site-packages
      ls -la "$sp"/OCP*.so
      cp -r "$NIX_BUILD_TOP/source/OCP-stubs/." "$sp/OCP-stubs/"

      # Standard PEP 566 dist-info metadata so importlib.metadata satisfies build123d
      dist_info="$sp/cadquery_ocp_novtk-${finalAttrs.version}.dist-info"
      mkdir -p "$dist_info"
      cat > "$dist_info/METADATA" <<EOF
Metadata-Version: 2.1
Name: cadquery-ocp-novtk
Version: ${finalAttrs.version}
Summary: Python wrapper for OpenCASCADE ${occt8.version} (no-VTK pure source build)
License: Apache-2.0
EOF
      cat > "$dist_info/WHEEL" <<EOF
Wheel-Version: 1.0
Generator: nix-source-build
Root-Is-Purelib: false
Tag: py3-none-any
EOF
      echo "nix" > "$dist_info/INSTALLER"
      runHook postInstall
    '';

    meta = {
      description = "OpenCASCADE Python bindings (OCP, no-VTK pure source build)";
      homepage = "https://github.com/CadQuery/OCP";
      license = lib.licenses.asl20;
      platforms = lib.platforms.linux;
    };
  })
)
