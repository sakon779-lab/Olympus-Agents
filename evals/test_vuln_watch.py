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
 11. a branch may not ADD a version with a published hole (Hephaestus's DoD,
     completion.no_new_vulnerable_deps): only what main does not ship is judged, the KB's own
     answers are reused, malicious / KEV / HIGH+ with a fixed release stops it, a dev tool or a
     hole nobody fixed is only told, OSV down never blocks, a branch with no lockfile asks nothing
 12. a NEW hole in what ships opens ONE fix card per package version (projects in
     VULN_CARD_PROJECTS only), written to pass gate 0; its chain starts where auto_fix admits it,
     waits while another chain runs and starts next round; a later hole is a comment; gone is noted;
     the baseline opens nothing. 12b: one chain at a time is an OS lock (real processes)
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

        print("11. a branch may not bring a hole in")
        git(repo, "checkout", "-qb", "feature/APP-7-hephaestus-x")
        lock = json.loads(subprocess.run(["git", "-C", repo, "show", "origin/main:package-lock.json"],
                                         capture_output=True, text=True, check=True).stdout)   # what main ships now
        P = lock["packages"]
        P[""]["dependencies"].update({"lodash": "^4", "evil": "1", "nofix": "1", "kevpkg": "1", "mild": "1"})
        P["node_modules/lodash"] = {"version": "4.17.20"}
        P["node_modules/evil"] = {"version": "1.0.0", "dev": True}
        P["node_modules/nofix"] = {"version": "1.0.0"}
        P["node_modules/kevpkg"] = {"version": "2.0.0"}
        P["node_modules/mild"] = {"version": "1.0.0"}
        P["node_modules/devtool"] = {"version": "1.0.0", "dev": True}
        with open(os.path.join(repo, "package-lock.json"), "w") as f:
            json.dump(lock, f)
        git(repo, "commit", "-qam", "deps")                       # origin/main stays where it was
        net.calls.clear()
        net.index.update({
            "npm|lodash|4.17.20": [("GHSA-l1", "m")], "npm|evil|1.0.0": [("MAL-e1", "m")],
            "npm|nofix|1.0.0": [("GHSA-n1", "m")], "npm|kevpkg|2.0.0": [("GHSA-k1", "m")],
            "npm|mild|1.0.0": [("GHSA-m1", "m")], "npm|devtool|1.0.0": [("GHSA-d1", "m")]})
        nf = adv("GHSA-n1", "npm", "nofix", "x", "2026-11-27T00:00:00")
        nf["affected"][0]["ranges"][0]["events"] = [{"introduced": "0"}]
        net.advs.update({
            "GHSA-l1": adv("GHSA-l1", "npm", "lodash", "4.17.21", "2026-11-27T00:00:00"),
            "MAL-e1": adv("MAL-e1", "npm", "evil", "9", "2026-11-27T00:00:00", sev=None),
            "GHSA-n1": nf,
            "GHSA-k1": adv("GHSA-k1", "npm", "kevpkg", "2.0.1", "2026-11-27T00:00:00", sev="MODERATE",
                           aliases=["CVE-2026-1"]),
            "GHSA-m1": adv("GHSA-m1", "npm", "mild", "1.0.1", "2026-11-27T00:00:00", sev="MODERATE"),
            "GHSA-d1": adv("GHSA-d1", "npm", "devtool", "1.0.1", "2026-11-27T00:00:00", sev="CRITICAL")})
        found = vk.introduced(repo, net=net)
        got = sorted(d["name"] for d in found["new"])
        check(got == ["devtool", "evil", "kevpkg", "lodash", "mild", "nofix"], f"only versions main does not ship ({got})")
        q = [c for c in net.calls if c.startswith("POST")]
        check(len(q) == 1 and found["asked"] == 6, f"one batch, the new versions only ({found['asked']})")
        stop, tell = vk.gate_text(found)
        joined = " | ".join(stop)
        check(any("lodash@4.17.20" in x and "npm install lodash@" in x and "4.17.21" in x for x in stop),
              "a HIGH hole in a direct dependency stops it, with the release that closes it")
        check(any("evil@1.0.0" in x and "malicious" in x for x in stop), "a malicious package stops it, dev or not")
        check(any("kevpkg@2.0.0" in x and "KEV" in x for x in stop), "a MEDIUM hole in CISA's KEV stops it")
        check("mild@" not in joined and any("mild@" in x and "below the block severity" in x for x in tell),
              "a MEDIUM hole outside KEV is only told")
        check(any("devtool@" in x and "a dev tool" in x for x in tell), "a dev tool's CRITICAL is only told")
        check(any("nofix@" in x and "no fixed version yet" in x for x in tell), "a hole nobody fixed is only told")
        os.environ["VULN_BLOCK_SEVERITY"] = "CRITICAL"
        stop2, _ = vk.gate_text(found)
        check(not any("lodash@" in x for x in stop2) and any("kevpkg@" in x for x in stop2),
              "VULN_BLOCK_SEVERITY=CRITICAL lets HIGH through, KEV still stops")
        os.environ.pop("VULN_BLOCK_SEVERITY")
        net.calls.clear()
        again = vk.introduced(repo, net=net, state={"asked": {"npm|lodash|4.17.20": [{"id": "GHSA-l1"}]},
                                                    "advisories": {"GHSA-l1": vk.brief(net.advs["GHSA-l1"])}})
        q = [c for c in net.calls if c.startswith("POST")]
        check(found["asked"] == 6 and again["asked"] == 5 and not any("GHSA-l1" in c for c in net.calls),
              "the KB's own answer is reused, not asked again")

        print("11b. the developer's Definition of Done")
        from core.config import settings
        settings.CURRENT_AGENT_NAME = "Hephaestus"
        from agents.hephaestus import agent as heph
        real_net = vk.Net
        vk.Net = lambda: net
        try:
            net.calls.clear()
            check(heph._vuln_gaps(repo, "APP-7", ["src/app.ts"]) == "" and not net.calls,
                  "no lockfile on the branch = nothing asked")
            txt = heph._vuln_gaps(repo, "APP-7", ["package-lock.json", "src/app.ts"])
            check(txt.startswith("❌ REJECTED (completion.no_new_vulnerable_deps)") and "lodash@4.17.20" in txt
                  and "mild@" not in txt, "the DoD refuses, naming only what stops the branch")
            os.environ["OLYMPUS_POLICY_COMPLETION_NO_NEW_VULNERABLE_DEPS"] = "advisory"
            check(heph._vuln_gaps(repo, "APP-7", ["package-lock.json"]) == "", "advisory under the project's policy")
            os.environ.pop("OLYMPUS_POLICY_COMPLETION_NO_NEW_VULNERABLE_DEPS")
            net.post_json = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("OSV down"))
            check(heph._vuln_gaps(repo, "APP-7", ["package-lock.json"]) == "", "OSV not answering never blocks")
        finally:
            vk.Net = real_net

        print("12. a hole in what ships becomes ONE fix card")
        os.environ["VULN_DIR"] = os.path.join(base, "state12")
        made, said, started = [], [], []
        busy = {"on": False}

        def create(like, summary, body, labels):
            made.append({"like": like, "summary": summary, "body": body, "labels": labels})
            return {"success": True, "key": f"{like.split('-')[0]}-{100 + len(made)}", "url": "u"}

        def comment(card, text):
            said.append((card, text))
            return True

        def start(card):
            if busy["on"]:
                return False, "another chain is running (123 APP-9)"
            started.append(card)
            return True, "started"

        auto = {"APP": (True, "severity high is within security.auto_fix (high and above)")}

        def decide(card, es):
            return auto.get(card.split("-")[0], (False, "security.auto_fix is off for this project"))

        def ex(repo, pkg, ver, vid, sev="HIGH", fixed=("2.0.0",), dev=False, kev=False):
            return {"repo": repo, "epic": f"{repo}-1", "eco": "npm", "package": pkg, "version": ver,
                    "file": "package-lock.json", "direct": True, "dev": dev, "id": vid, "severity": sev,
                    "summary": f"{pkg} hole", "kev": kev, "fixed": list(fixed), "url": f"https://osv.dev/vulnerability/{vid}"}

        kw = dict(create=create, comment=comment, like=lambda epic: epic.replace("-1", "-50"), decide=decide,
                  start=start, projects=["APP", "OTHER"], say=lambda *_: None)
        a1, a2 = ex("APP", "lodash", "4.17.20", "GHSA-1"), ex("APP", "lodash", "4.17.20", "GHSA-2", sev="CRITICAL")
        rep = {"baseline": False, "new": [a1, a2, ex("APP", "mild", "1.0.0", "GHSA-3", sev="MEDIUM"),
                                          ex("APP", "devtool", "1.0.0", "GHSA-4", dev=True),
                                          ex("MVPIT", "next", "16.2.6", "GHSA-5", sev="CRITICAL")],
               "gone": [], "exposures": []}
        rep["exposures"] = list(rep["new"])
        done = vk.fix_cards(rep, **kw)
        check(len(made) == 1 and "lodash 4.17.20" in made[0]["summary"] and made[0]["like"] == "APP-50",
              f"one card for the package version, made like the epic's newest card ({[m['summary'] for m in made]})")
        b = made[0]["body"]
        check(all(s in b for s in ("สิ่งที่ต้องการ / What is wanted", "เสร็จเมื่อ / Done when", "นอกขอบเขต / Out of scope",
                                   "GHSA-1", "GHSA-2", "2.0.0", "tools.vuln_watch --show APP")),
              "the card names every hole, the fixed release and how Done is checked")
        from core.card_ready import check as card_check
        verdict = card_check(made[0]["summary"], b, "Story")
        ok = verdict.get("ready")
        check(ok is True, f"the card passes gate 0 (card_ready) as written ({verdict})")
        check(made[0]["labels"][:2] == ["security", "dependency"], "labelled security + dependency")
        check(started == ["APP-101"] and any("starts on its own" in t for c, t in said if c == "APP-101"),
              "the chain starts where the project's auto_fix admits it, and the card says why")
        check(not any("mild" in m["summary"] or "devtool" in m["summary"] or "next" in m["summary"] for m in made),
              "a MEDIUM hole, a dev tool, and a project not named (MVPIT) open no card")

        said.clear()
        rep2 = {"baseline": False, "new": [a1, ex("APP", "lodash", "4.17.20", "GHSA-6")], "gone": [], "exposures": [a1]}
        vk.fix_cards(rep2, **kw)
        check(len(made) == 1 and any(c == "APP-101" and "GHSA-6" in t for c, t in said),
              "a later hole in the same version is a comment on its card, not a second card")

        busy["on"] = True
        rep3 = {"baseline": False, "new": [ex("APP", "qs", "6.7.0", "GHSA-7")], "gone": [], "exposures": []}
        vk.fix_cards(rep3, **kw)
        rec = vk._load()["cards"]["APP|npm|qs|6.7.0"]
        check(rec["start"] == "pending" and "APP-102" not in started, "another chain running = the start waits")
        busy["on"] = False
        vk.fix_cards({"baseline": False, "new": [], "gone": [], "exposures": []}, **kw)
        check("APP-102" in started and vk._load()["cards"]["APP|npm|qs|6.7.0"]["start"] == "started",
              "the next round starts it")

        rep4 = {"baseline": False, "new": [ex("OTHER", "lodash", "4.17.20", "GHSA-1")], "gone": [], "exposures": []}
        vk.fix_cards(rep4, **kw)
        check(len(started) == 2 and any(c == "OTHER-103" and "waits for a person" in t for c, t in said),
              "a project whose auto_fix is off gets the card and waits for a person")

        said.clear()
        vk.fix_cards({"baseline": False, "new": [], "gone": [a1], "exposures": []}, **kw)
        check(any(c == "APP-101" and "no longer ships" in t for c, t in said)
              and vk._load()["cards"]["APP|npm|lodash|4.17.20"].get("gone_at"), "holes gone from main are noted on the card")
        n = len(made)
        vk.fix_cards({"baseline": True, "new": [ex("APP", "zz", "1.0.0", "GHSA-9")], "gone": [], "exposures": []}, **kw)
        check(len(made) == n, "the baseline opens no card (it was a person's batch)")

        print("12b. one chain at a time")
        from core import chain_lock
        os.environ["CHAIN_LOCK"] = os.path.join(base, "chain.lock")
        check(not chain_lock.held(), "no chain = free")
        holder = subprocess.Popen([sys.executable, "-c",
                                   "import sys,time; sys.path.insert(0, sys.argv[1]); from core import chain_lock; "
                                   "print(chain_lock.claim('APP-9'), flush=True); time.sleep(30)", ROOT],
                                  stdout=subprocess.PIPE, text=True)
        try:
            check(holder.stdout.readline().strip() == "True", "a chain process claims the slot")
            check(chain_lock.held() and "APP-9" in chain_lock.holder(), "another process sees it held, and by whom")
            check(not chain_lock.claim("APP-10"), "a second chain cannot claim it")
        finally:
            holder.kill()
            holder.wait()
        import time
        t_end = time.time() + 5                    # Windows frees a dead process's lock a moment later
        while chain_lock.held() and time.time() < t_end:
            time.sleep(0.2)
        check(not chain_lock.held(), "the OS frees it when the chain process ends")
        os.environ.pop("CHAIN_LOCK")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print(f"\n{'❌ ' + str(len(FAILS)) + ' FAILED' if FAILS else '✅ all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
