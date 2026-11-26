# -*- coding: utf-8 -*-
"""The vulnerability KB (core/vuln_kb.py, OLY-48) — no network, real git.

What is held here:
  1. lockfiles are read as they are: npm v3 + v1 (direct / transitive / dev), pip pinned and unpinned
  2. the first round asks OSV about every dependency and records a BASELINE (exit 0, not "new")
  3. a quiet round reads only the change lists — asks nothing, opens nothing
  4. an advisory changed upstream that touches a package we ship → only that package is asked again,
     the exposure is NEW (exit 3); one that touches nothing of ours is opened and dropped
  5. a version bump on origin/main → the new version is asked, the old exposure is GONE
  6. a feed that cannot be read keeps its cursor; a repo that cannot be read keeps its exposures
  7. OSV's index and the advisory write `modified` at different precision — no re-open on that
  8. KEV marks an exposure whose alias is in the catalog; the catalog is fetched once a day
  9. the daemon's round runs it as a step and reads its exit code
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["VULN_KB_STORES"] = "0"

from core.utils import force_utf8_output  # noqa: E402
from core import vuln_kb as vk  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ✅ " if cond else "  ❌ ") + msg)
    if not cond:
        FAILS.append(msg)


LOCK_V3 = {
    "name": "app", "lockfileVersion": 3, "packages": {
        "": {"name": "app", "dependencies": {"fastify": "^5"}, "devDependencies": {"vitest": "^3"}},
        "node_modules/fastify": {"version": "5.2.0"},
        "node_modules/vitest": {"version": "3.2.7", "dev": True},
        "node_modules/tinypool": {"version": "1.1.1", "dev": True},
        "node_modules/a/node_modules/fastify": {"version": "4.0.0"},
        "node_modules/local": {"link": True},
        "packages/x": {"version": "1.0.0"},
    }}


class FakeNet:
    def __init__(self):
        self.calls = []
        self.feed = {"npm": [], "PyPI": []}        # newest first: (ts, id)
        self.index = {}                             # dep_key → [(id, modified)]
        self.advs = {}                              # id → advisory json
        self.kev = {"catalogVersion": "1", "vulnerabilities": []}
        self.broken = set()

    def lines(self, url):
        self.calls.append(f"GET {url}")
        eco = url.split("/")[-2]
        if eco in self.broken:
            raise RuntimeError("feed down")
        for ts, vid in self.feed[eco]:
            yield f"{ts},{vid}"

    def get_json(self, url):
        self.calls.append(f"GET {url}")
        if url == vk.KEV_URL:
            return self.kev
        return self.advs[url.rsplit("/", 1)[1]]

    def post_json(self, url, payload):
        self.calls.append(f"POST {url}")
        res = []
        for q in payload["queries"]:
            k = vk.dep_key(q["package"]["ecosystem"], q["package"]["name"], q["version"])
            res.append({"vulns": [{"id": i, "modified": m} for i, m in self.index.get(k, [])]})
        return {"results": res}

    def asked(self):
        return [c for c in self.calls if c.startswith("POST")]

    def opened(self):
        return [c for c in self.calls if "/vulns/" in c]


def adv(vid, eco, name, fixed, modified, sev="HIGH", aliases=()):
    return {"id": vid, "summary": f"{name} hole", "modified": modified + "123Z", "aliases": list(aliases),
            "database_specific": {"severity": sev},
            "affected": [{"package": {"ecosystem": eco, "name": name},
                          "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": fixed}]}]}]}


def git(repo, *a):
    subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)


def make_repo(base, lock, reqs):
    repo = os.path.join(base, "app")
    os.makedirs(repo)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    commit(repo, lock, reqs)
    return repo


def commit(repo, lock, reqs):
    with open(os.path.join(repo, "package-lock.json"), "w") as f:
        json.dump(lock, f)
    with open(os.path.join(repo, "requirements.txt"), "w") as f:
        f.write(reqs)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def main():
    force_utf8_output()
    print("1. lockfiles")
    deps = vk.parse_package_lock(json.dumps(LOCK_V3))
    by = {(d["name"], d["version"]): d for d in deps}
    check(set(by) == {("fastify", "5.2.0"), ("vitest", "3.2.7"), ("tinypool", "1.1.1"), ("fastify", "4.0.0")},
          f"v3: every resolved package, links and workspaces left out ({sorted(by)})")
    check(by[("fastify", "5.2.0")]["direct"] and not by[("fastify", "4.0.0")]["direct"],
          "a nested copy of a direct dependency is transitive")
    check(by[("tinypool", "1.1.1")]["dev"] and not by[("tinypool", "1.1.1")]["direct"], "dev + transitive kept")
    v1 = vk.parse_package_lock(json.dumps({"lockfileVersion": 1, "dependencies": {
        "express": {"version": "4.17.1", "dependencies": {"qs": {"version": "6.7.0"}}}}}))
    check({(d["name"], d["version"], d["direct"]) for d in v1} == {("express", "4.17.1", True), ("qs", "6.7.0", False)},
          "v1 lockfile walked")
    pins, un = vk.parse_requirements("Flask_Cors==4.0.1  # web\nrequests>=2\nuvicorn[standard]==0.30.0 ; python_version>'3'\n"
                                     "-r other.txt\ngit+https://x\nnumpy\n")
    check([(d["name"], d["version"]) for d in pins] == [("flask-cors", "4.0.1"), ("uvicorn", "0.30.0")],
          "pinned pip lines (normalised name, extras and markers dropped)")
    check(un == ["requests", "numpy"], "unpinned lines are named, never judged")
    check(vk.is_lockfile("node_modules/x/package-lock.json") is None and vk.is_lockfile("a/requirements-dev.txt") == "PyPI",
          "lockfiles inside node_modules are not ours")

    base = tempfile.mkdtemp(prefix="vulnkb_")
    os.environ["VULN_DIR"] = os.path.join(base, "state")
    try:
        repo = make_repo(base, LOCK_V3, "aiohttp==3.13.3\n")
        repos = [("APP", repo, "APP-1")]
        net = FakeNet()
        net.feed = {"npm": [("2026-11-26T01:00:00Z", "OLD-1")], "PyPI": [("2026-11-26T01:00:00Z", "OLD-2")]}
        net.index = {"npm|fastify|5.2.0": [("GHSA-f1", "2026-11-01T00:00:00.000001Z")],
                     "PyPI|aiohttp|3.13.3": [("GHSA-a1", "2026-11-02T00:00:00.000001Z")]}
        net.advs = {"GHSA-f1": adv("GHSA-f1", "npm", "fastify", "5.3.0", "2026-11-01T00:00:00.000001"),
                    "GHSA-a1": adv("GHSA-a1", "PyPI", "aiohttp", "3.14.4", "2026-11-02T00:00:00.000001",
                                   aliases=["CVE-2026-1"])}
        net.kev = {"catalogVersion": "2026.11.25", "vulnerabilities": [{"cveID": "CVE-2026-1"}]}

        print("2. first round = baseline")
        r = vk.sync(repos, net)
        check(len(net.asked()) == 1 and r["asked"] == 5, f"one batch for every dependency (asked {r['asked']})")
        check(r["baseline"] and len(r["exposures"]) == 2, "two exposures recorded as the baseline")
        check(not r["errors"], f"no errors {r['errors']}")
        a1 = next(e for e in r["exposures"] if e["id"] == "GHSA-a1")
        check(a1["kev"] and a1["fixed"] == ["3.14.4"], "8. KEV alias marks the exposure; fixed version read")

        print("3. a quiet round")
        net.calls.clear()
        r = vk.sync(repos, net)
        check(net.asked() == [] and net.opened() == [], f"nothing asked or opened ({net.calls})")
        check(not any(vk.KEV_URL in c for c in net.calls), "KEV not fetched twice the same day")
        check(not r["new"] and not r["gone"] and not r["baseline"], "no new, nothing gone")
        print("7. index precision")
        check(vk._load()["advisories"]["GHSA-f1"]["modified"].endswith("123Z"), "the advisory's own `modified` kept")

        print("4. upstream change")
        net.calls.clear()
        net.feed["npm"] = [("2026-11-26T03:00:00Z", "GHSA-t1"), ("2026-11-26T02:00:00Z", "GHSA-other"),
                           ("2026-11-26T01:00:00Z", "OLD-1")]
        net.advs["GHSA-t1"] = adv("GHSA-t1", "npm", "tinypool", "2.1.1", "2026-11-26T03:00:00", sev="CRITICAL")
        net.advs["GHSA-other"] = adv("GHSA-other", "npm", "left-pad", "9", "2026-11-26T02:00:00")
        net.index["npm|tinypool|1.1.1"] = [("GHSA-t1", "2026-11-26T03:00:00.000001Z")]
        r = vk.sync(repos, net)
        check(r["delta"] == {"PyPI": 0, "npm": 2}, f"read the change list down to the cursor ({r['delta']})")
        check(r["asked"] == 1, f"only tinypool asked again (asked {r['asked']})")
        check(len(net.opened()) == 2, f"both changed advisories opened once, none re-opened ({net.opened()})")
        check([e["id"] for e in r["new"]] == ["GHSA-t1"] and r["new"][0]["severity"] == "CRITICAL", "tinypool is NEW")
        check(vk._load()["cursor"]["npm"] == "2026-11-26T03:00:00Z", "cursor moved to the newest")

        print("5. a version bump")
        lock2 = json.loads(json.dumps(LOCK_V3))
        lock2["packages"]["node_modules/fastify"]["version"] = "5.3.0"
        commit(repo, lock2, "aiohttp==3.13.3\n")
        net.calls.clear()
        r = vk.sync(repos, net)
        check(r["asked"] == 1, "the new version is asked")
        check([e["id"] for e in r["gone"]] == ["GHSA-f1"], "the old exposure is GONE")
        with open(vk.ledger_path(), encoding="utf-8") as f:
            events = [json.loads(x)["event"] for x in f]
        check(events.count("baseline") == 2 and events.count("new") == 1 and events.count("gone") == 1,
              f"ledger: baseline, new, gone ({events})")

        print("6. failures are not answers")
        net.calls.clear()
        net.broken = {"npm"}
        net.feed["npm"].insert(0, ("2026-11-26T09:00:00Z", "GHSA-later"))
        bad = [("APP", os.path.join(base, "missing"), "APP-1")]
        r = vk.sync(bad, net)
        check(any("OSV feed npm" in e for e in r["errors"]), "the feed error is reported")
        check(vk._load()["cursor"]["npm"] == "2026-11-26T03:00:00Z", "cursor kept where it was")
        check(any(e.startswith("APP:") for e in r["errors"]) and not r["gone"],
              "an unreadable repo keeps its exposures (unknown is not fixed)")
        net.broken = set()

        print("10. one exposure per hole")
        A = {"GHSA-x": {"severity": "HIGH", "aliases": ["CVE-1", "PYSEC-9"]},
             "PYSEC-9": {"severity": "UNKNOWN", "aliases": ["CVE-1", "GHSA-x"]},
             "GHSA-y": {"severity": "LOW", "aliases": []}}
        kept = [v["id"] for v in vk.same_hole([{"id": "PYSEC-9"}, {"id": "GHSA-x"}, {"id": "GHSA-y"}], A)]
        check(kept == ["GHSA-x", "GHSA-y"], f"the PYSEC twin of a GHSA is folded ({kept})")
        check("CVE-1" in vk._names("GHSA-x", [{"id": "PYSEC-9"}, {"id": "GHSA-x"}], A), "a twin's aliases count for KEV")

        print("9. the daemon's round")
        import run_kb_sync as ks
        ks.STATE_PATH = os.path.join(base, "kb_sync_state.json")      # never the daemon's own file
        seen = []

        def runner(args):
            seen.append(args[0])
            return (3, "1 new exposure(s)") if args[0] == "tools.vuln_watch" else (0, "")
        rep = ks.run_round(runner=runner)
        v = rep["steps"].get("vuln") or {}
        check("tools.vuln_watch" in seen and v.get("ok") and v.get("new"), f"vuln step: exit 3 = ok + new ({v})")
        rep = ks.run_round(runner=lambda a: (1, "x") if a[0] == "tools.vuln_watch" else (0, ""))
        check(rep["steps"]["vuln"]["ok"] is False, "exit 1 = the step failed")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n{'❌ ' + str(len(FAILS)) + ' FAILED' if FAILS else '✅ all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
