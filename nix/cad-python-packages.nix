{
  lib,
  pkgs,
  pythonPackages,
  ocp-novtk,
  py-lib3mf,
}:

let
  inherit (pythonPackages)
    buildPythonPackage
    fetchPypi
    setuptools
    setuptools-scm
    wheel
    hatchling
    numpy
    scipy
    typing-extensions
    anytree
    ezdxf
    svgpathtools
    svgelements
    fonttools
    ipython
    webcolors
    requests
    cachetools
    pillow
    pygltflib
    platformdirs
    imagesize
    ;

  trianglesolver = buildPythonPackage rec {
    pname = "trianglesolver";
    version = "1.2";
    pyproject = true;

    src = fetchPypi {
      inherit pname version;
      hash = "sha256-SvGKreV51cDWQ4mz5lrq8Gz/JjGXYszYWeMmhVmnauo=";
    };

    build-system = [ setuptools ];
    doCheck = false;
    pythonImportsCheck = [ "trianglesolver" ];
  };

  ocpsvg = buildPythonPackage rec {
    pname = "ocpsvg";
    version = "0.7.0";
    pyproject = true;

    src = fetchPypi {
      inherit pname version;
      hash = "sha256-6KA0lehzlDOY32HhzQK9DW8PIGZlosn4ZDC3W9LswVI=";
    };

    build-system = [
      setuptools
      setuptools-scm
    ];

    postPatch = ''
      sed -i '/cadquery[-_]ocp[-_]proxy/d' pyproject.toml
    '';

    dependencies = [
      ocp-novtk
      svgpathtools
      svgelements
    ];

    doCheck = false;
    pythonImportsCheck = [ "ocpsvg" ];
  };

  ocp-gordon = buildPythonPackage rec {
    pname = "ocp-gordon";
    version = "0.3.1";
    pyproject = true;

    src = fetchPypi {
      pname = "ocp_gordon";
      inherit version;
      hash = "sha256-5V5pX9Qh5NwQ/pFjbn8vo3atgVcvqvdOe77Ut4x5GLc=";
    };

    build-system = [
      setuptools
      setuptools-scm
    ];

    postPatch = ''
      sed -i '/cadquery[-_]ocp[-_]proxy/d' pyproject.toml
    '';

    dependencies = [
      ocp-novtk
      numpy
      scipy
    ];

    doCheck = false;
    pythonImportsCheck = [ "ocp_gordon" ];
  };

  threejs-materials = buildPythonPackage rec {
    pname = "threejs-materials";
    version = "1.2.5";
    pyproject = true;

    src = fetchPypi {
      pname = "threejs_materials";
      inherit version;
      hash = "sha256-IMUVcJ0mrMsEOi6iiAHvfZ160MrXy7qZyzAEvSLcXEA=";
    };

    build-system = [
      setuptools
      hatchling
    ];

    dependencies = [
      numpy
      pillow
      pygltflib
      requests
      platformdirs
    ];

    doCheck = false;
    pythonImportsCheck = [ "threejs_materials" ];
  };

  bd-materials = buildPythonPackage rec {
    pname = "bd-materials";
    version = "0.2.6";
    pyproject = true;

    src = fetchPypi {
      pname = "bd_materials";
      inherit version;
      hash = "sha256-FQ7vtHSwqaRJaDmoTVVIFTrKmYwlShzj2ijr4iES714=";
    };

    build-system = [
      setuptools
      hatchling
    ];

    pythonRelaxDeps = [ "webcolors" ];

    dependencies = [
      threejs-materials
      webcolors
    ];

    doCheck = false;
    pythonImportsCheck = [ "bd_materials" ];
  };

  ocp-tessellate = buildPythonPackage rec {
    pname = "ocp-tessellate";
    version = "3.7.0";
    pyproject = true;

    src = fetchPypi {
      pname = "ocp_tessellate";
      inherit version;
      hash = "sha256-sc8kBPTeChRFVACgBZ4f3VEltX/0eT7mCtNo5DAJG0k=";
    };

    build-system = [
      setuptools
      wheel
    ];

    dependencies = [
      ocp-novtk
      webcolors
      numpy
      cachetools
      imagesize
      typing-extensions
    ];

    doCheck = false;
    pythonImportsCheck = [ "ocp_tessellate" ];
  };

  build123d = buildPythonPackage rec {
    pname = "build123d";
    version = "0.14.0";
    pyproject = true;

    src = pkgs.fetchFromGitHub {
      owner = "gumyr";
      repo = "build123d";
      tag = "v${version}";
      hash = "sha256-LAQexd2HoN6toKeE1RJas4tVbBF1UqXtDc74FYzx2no=";
    };

    env.SETUPTOOLS_SCM_PRETEND_VERSION = version;

    build-system = [
      setuptools
      setuptools-scm
      wheel
    ];

    pythonRelaxDeps = [ "webcolors" ];

    dependencies = [
      ocp-novtk
      typing-extensions
      numpy
      svgpathtools
      anytree
      ezdxf
      fonttools
      ipython
      ocpsvg
      ocp-gordon
      trianglesolver
      scipy
      webcolors
      requests
      py-lib3mf
      bd-materials
      threejs-materials
    ];

    doCheck = false;
    pythonImportsCheck = [ "build123d" ];
  };
in
{
  inherit
    trianglesolver
    ocpsvg
    ocp-gordon
    threejs-materials
    bd-materials
    ocp-tessellate
    build123d
    ;
}
