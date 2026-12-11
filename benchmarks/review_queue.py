"""Time a review agent consuming an already published commit from disk."""

import argparse
from cProfile import Profile
import json
import statistics
import tempfile
import timeit
from pathlib import Path

from offshape.queue_wait import wait_for_commit
from offshape.workspace import Workspace


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commits", type=int, default=1000)
    parser.add_argument("--profile", metavar="FILE")
    args = parser.parse_args()
    if args.commits < 1:
        parser.error("--commits must be positive")

    with tempfile.TemporaryDirectory() as directory:
        ws = Workspace.from_path(Path(directory))
        for seq in range(1, args.commits + 1):
            path = ws.commit_dir(seq)
            path.mkdir(parents=True)
            (path / "commit.json").write_text(json.dumps({
                "seq": seq, "scene_rev": seq, "global_prompt": "Check the mounting holes",
                "annotations": [],
            }))

        def consume() -> None:
            found = wait_for_commit(ws, after=args.commits - 1, timeout=0)
            assert found and found[1]["seq"] == args.commits

        consume()
        times = timeit.repeat(consume, number=20, repeat=7)
        print(f"{args.commits} commits: {statistics.median(times) / 20 * 1000:.3f} ms/lookup")
        if args.profile:
            with Profile() as profile:
                consume()
            profile.dump_stats(args.profile)


if __name__ == "__main__":
    main()
