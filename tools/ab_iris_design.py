# -*- coding: utf-8 -*-
"""Iris, live, with no side effects — a design dry run (7 Nov 2026).

    python -m tools.ab_iris_design ONODE-24 [--out DIR] [--steps N]

Runs the real Iris loop (DeepSeek, the real card, the real contract from the KB, the real
project source through Apollo's clone, the real save gates — ui, mockup, design floor,
contrast, the project's tokens) with the three side effects of `save_ui_contract` stubbed:
the contract is written into DIR instead of Prometheus's clone, nothing is committed or
pushed, nothing is published to the KB. What lands in DIR is exactly what the real run would
have put on the card's branch: <KEY>.json (with the ui section), <KEY>.ui.html, and — when the
project has no design system yet — .olympus/design/tokens.css + design.md. The mockup is then
rendered to <KEY>.ui.png (QA repo's Playwright CLI) so a person can look at it.

Why a tool: the first thing the user asked after the design work was "show me before/after";
redrawing a DELIVERED card for real would rewrite its KB contract and push to its branch.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("key")
    ap.add_argument("--out", default="")
    ap.add_argument("--steps", type=int, default=20)
    a = ap.parse_args(argv)
    key = a.key.strip().upper()
    out = a.out or os.path.join("logs", "iris_dry", f"{key}_{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(out, exist_ok=True)

    settings.CURRENT_AGENT_NAME = "Iris"
    import agents.iris.agent as ia
    import agents.prometheus.agent as pa
    import core.tools.apollo_client as ac
    import core.tools.git_ops as go

    placed = []

    def _persist(contract, filename):
        p = os.path.join(out, filename)
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps(contract, ensure_ascii=False, indent=2))
        placed.append(filename)
        return p, p[:-5] + ".md"

    pa._ensure_design_workspace = lambda k: out
    pa._persist_contract = _persist
    go.commit_and_push_paths = lambda ws, rels, msg: placed.extend(rels) or f"✅ (dry run) would commit {rels}: {msg}"
    ac.publish_design_contract = lambda k: "✅ (dry run) would publish to the KB"

    print(f"🎨 Iris dry run on {key} → {out}", flush=True)
    res = ia.run_iris_task(f"Design the UI contract and mockup for Jira ticket {key}.", max_steps=a.steps)
    print("\n=== result ===\n" + str(res)[:2000], flush=True)
    from core.contract_store import contract_dir_in
    html = os.path.join(contract_dir_in(out), f"{key}.ui.html")
    if os.path.isfile(html):
        from core.design_system import render
        png = os.path.join(out, f"{key}.ui.png")
        ok = render(html, png)
        print(f"🖼️ rendered: {png if ok else '(no renderer — open the html in a browser)'}", flush=True)
    print(f"📁 files: {sorted(set(placed))}", flush=True)
    return 0 if os.path.isfile(html) else 1


if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    sys.exit(main())
