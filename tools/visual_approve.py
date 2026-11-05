# -*- coding: utf-8 -*-
"""A person approves screenshots as the reference pictures (visual regression, 5 Nov 2026).

    python -m tools.visual_approve <qa_repo>                      # report: what differs, what is new
    python -m tools.visual_approve <qa_repo> --new                # add every NEW shot as a baseline
    python -m tools.visual_approve <qa_repo> --replace ONODE-14-TC-004 [...]   # accept a changed picture
    python -m tools.visual_approve <qa_repo> --gate node_demo_mobile-visual --new

Replacing an existing baseline is a human act on purpose (look at the diff image first:
<shots>/<name>.diff.png). Commit the baselines/ files afterwards — the commit, in a PR someone
reviews, is the approval. Agents never call this: Artemis's propose_baselines adds NEW pictures
only, and his git_commit refuses a modified baseline.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core import visual  # noqa: E402


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    repo = argv[0]
    gate = None
    if "--gate" in argv:
        i = argv.index("--gate")
        gate = argv[i + 1]
        del argv[i:i + 2]
    if "--new" in argv:
        res = visual.approve(repo, gate_name=gate, overwrite=False)
        print(f"added {len(res['added'])} baseline(s): " + ", ".join(res["added"]))
        if res["refused"]:
            print(f"left {len(res['refused'])} existing baseline(s) untouched (use --replace <name> to accept a change)")
        return 0
    if "--replace" in argv:
        names = argv[argv.index("--replace") + 1:]
        if not names:
            print("--replace needs the shot names to accept")
            return 2
        res = visual.approve(repo, gate_name=gate, names=set(names), overwrite=True)
        print(f"replaced {len(res['replaced'])}: " + ", ".join(res["replaced"]))
        print(f"added {len(res['added'])}: " + ", ".join(res["added"]))
        return 0
    for r in visual.run_visual_gates(repo):
        print(r["output"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
