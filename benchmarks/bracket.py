"""Time fresh CLI processes on the example assembly; optionally profile a warm export."""

import argparse
import subprocess
import sys
from cProfile import Profile
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

MODEL = Path(__file__).resolve().parents[1] / "examples" / "bracket.py"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--profile", metavar="FILE", help="cProfile the DXF/HTML export after loading the model")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    with TemporaryDirectory() as directory:
        for name, command in (
            ("build", ["build", MODEL, "--workspace", directory]),
            ("STEP", ["export", MODEL, "--formats", "step", "-o", directory]),
            ("DXF/HTML", ["export", MODEL, "--formats", "dxf,html", "-o", directory]),
        ):
            times = []
            for _ in range(args.runs):
                start = perf_counter()
                subprocess.run([sys.executable, "-m", "offshape.cli", *command],
                               check=True, stdout=subprocess.DEVNULL)
                times.append(perf_counter() - start)
            print(f"{name}: {median(times):.3f} s (median of {args.runs})", flush=True)

        if args.profile:
            from offshape.drawing import generate_four_view_svg
            from offshape.exporter import export_model
            from offshape.geometry import analyze_assembly
            from offshape.tessellator import tessellate_assembly
            from offshape.loader import load_model

            start = perf_counter()
            loaded = load_model(MODEL)
            print(f"Load model: {perf_counter() - start:.3f} s")
            for stage, inputs in (
                (analyze_assembly, (loaded.parts, loaded.keepouts)),
                (tessellate_assembly, (loaded.parts, loaded.keepouts)),
                (generate_four_view_svg, (loaded.parts,)),
            ):
                start = perf_counter()
                stage(*inputs)
                print(f"{stage.__name__}: {perf_counter() - start:.3f} s")
            with Profile() as profiler:
                export_model(loaded, directory, ["dxf", "html"])
            profiler.dump_stats(args.profile)


if __name__ == "__main__":
    main()
