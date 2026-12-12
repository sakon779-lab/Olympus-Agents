"""Shared by the security evals: a throwaway project repo with an origin/main ref (so a finding's
`file:line` can be checked with no network), and the five facts a finding must name
(core/finding_record.py, security.finding_names_boundary) for evals that test something else."""
import os
import subprocess
import tempfile

ROUTE = "src/routes/passes.ts"


def fake_repo(lines: int = 40) -> str:
    d = tempfile.mkdtemp(prefix="finding_repo_")
    os.makedirs(os.path.join(d, "src", "routes"))
    with open(os.path.join(d, ROUTE), "w", encoding="utf-8") as fh:
        fh.write("".join(f"// line {i}\n" for i in range(1, lines + 1)))
    git = ["git", "-C", d, "-c", "user.email=eval@example.com", "-c", "user.name=eval"]
    subprocess.run(["git", "init", "-q", d], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "init"], check=True)
    subprocess.run(["git", "-C", d, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    return d


def use_fake_repo(fr, lines: int = 40) -> str:
    d = fake_repo(lines)
    fr.REPO_FOR = lambda key: d
    return d


FACTS = {
    "attacker": "anyone on the internet, no account; controls the body of POST /passes",
    "missing_control": "nothing checks the gateway's answer before the pass is written",
    "root_cause": f"{ROUTE}:12 — writes the pass without checking the charge",
    "gain": "a pass the attacker did not pay for",
    "blast_radius": "operator",
}
