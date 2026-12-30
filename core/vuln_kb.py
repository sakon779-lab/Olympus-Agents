# -*- coding: utf-8 -*-
"""The vulnerability KB — published advisories matched to the dependencies our projects ship.

A model knows the advisories of its training data and nothing after; downloading the world's
advisories every round to make up for it is out of the question (user, 26 Nov 2026). So the KB
keeps them, synced by DELTA, with no LLM:

1. **What we ship** — every lockfile on origin/main of every registered project (Apollo's own
   clone, read with `git show`, no working tree touched) plus the QA repo: package-lock.json
   (npm, every resolved package, direct or transitive) and requirements*.txt (PyPI, pinned
   lines; an unpinned line has no version to judge and is counted, never guessed).
2. **What changed in the world** — OSV publishes `<ecosystem>/modified_id.csv`, newest first.
   A round reads from the top until the cursor it left last time (a few KB: npm changed 44
   advisories and PyPI 9 in the 24 h measured on 26 Nov 2026) and opens only the advisories
   that changed. One that touches no package we ship is dropped right there.
3. **Who is exposed** — OSV's own matcher decides (`/v1/querybatch` with the exact versions),
   never a version-range reader of ours: it is asked only for a package/version that is NEW
   to us or a package an advisory just changed. A round where neither happened asks nothing.
4. **Is it exploited** — CISA's Known Exploited Vulnerabilities catalog, fetched again only
   when its catalogVersion moved.

Stored: the KB (`(:Advisory)-[:AFFECTS]->(:Dependency)-[:USED_BY {file}]->(:Repo)`, the repo
`-[:BELONGS_TO]->` its project's epic), `logs/security/vuln_state.json` (cursors + what was
asked + the exposures), `logs/security/vuln_exposures.jsonl` (every exposure that appeared or
went away, once). Phase 2 is OUR development cycle (user, 27 Nov 2026; someone else's URL
was dropped): a branch may not ADD a version with a published hole (`introduced`, Hephaestus's
DoD) and a hole found in what already ships becomes a fix card whose chain starts where the
project's security.auto_fix admits it (`fix_cards`) — OLY-48.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OSV_API = os.getenv("OSV_API", "https://api.osv.dev/v1")
OSV_FEED = os.getenv("OSV_FEED", "https://storage.googleapis.com/osv-vulnerabilities")
KEV_URL = os.getenv("KEV_URL", "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json")
BATCH = 500                     # OSV's querybatch takes up to 1000 queries per call
MAX_DELTA = int(os.getenv("VULN_MAX_DELTA", "5000"))   # more changed ids than this = ask everything again


def _dir() -> str:
    return os.getenv("VULN_DIR") or os.path.join(ROOT, "logs", "security")


def state_path() -> str:
    return os.path.join(_dir(), "vuln_state.json")


def ledger_path() -> str:
    return os.path.join(_dir(), "vuln_exposures.jsonl")


# ── 1. what we ship ──────────────────────────────────────────────────────────

def dep_key(eco: str, name: str, version: str) -> str:
    return f"{eco}|{name}|{version}"


def parse_package_lock(text: str, file: str = "package-lock.json") -> List[Dict]:
    """Every resolved package of an npm lockfile (v2/v3 `packages`, v1 `dependencies`)."""
    try:
        lock = json.loads(text)
    except ValueError:
        return []
    out, seen = [], set()
    pkgs = lock.get("packages")
    if isinstance(pkgs, dict):
        root = pkgs.get("") or {}
        direct = set(root.get("dependencies") or {}) | set(root.get("devDependencies") or {}) \
            | set(root.get("optionalDependencies") or {})
        for path, meta in pkgs.items():
            if not path or not isinstance(meta, dict) or meta.get("link") or "node_modules/" not in path:
                continue
            name = meta.get("name") or path.rsplit("node_modules/", 1)[1]
            ver = meta.get("version")
            if not ver or (name, ver) in seen:
                continue
            seen.add((name, ver))
            out.append({"eco": "npm", "name": name, "version": ver, "file": file,
                        "direct": path == f"node_modules/{name}" and name in direct,
                        "dev": bool(meta.get("dev"))})
        return out

    def walk(deps, top):
        for name, meta in (deps or {}).items():
            if not isinstance(meta, dict):
                continue
            ver = meta.get("version")
            if ver and (name, ver) not in seen and not str(ver).startswith(("file:", "link:")):
                seen.add((name, ver))
                out.append({"eco": "npm", "name": name, "version": ver, "file": file,
                            "direct": top, "dev": bool(meta.get("dev"))})
            walk(meta.get("dependencies"), False)
    walk(lock.get("dependencies"), True)
    return out


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*===?\s*([A-Za-z0-9.*+!_-]+)")


def parse_requirements(text: str, file: str = "requirements.txt") -> Tuple[List[Dict], List[str]]:
    """Pinned lines of a pip requirements file → deps; the names of unpinned lines."""
    out, unpinned = [], []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:")):
            continue
        m = _REQ.match(line.split(";", 1)[0])
        if m and "*" not in m.group(2):
            out.append({"eco": "PyPI", "name": m.group(1).lower().replace("_", "-"),
                        "version": m.group(2), "file": file, "direct": True, "dev": False})
        else:
            name = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
            if name:
                unpinned.append(name.group(1))
    return out, unpinned


def is_lockfile(path: str) -> Optional[str]:
    base = path.replace("\\", "/").rsplit("/", 1)[-1]
    if "node_modules/" in path:
        return None
    if base == "package-lock.json":
        return "npm"
    if re.fullmatch(r"requirements[\w.-]*\.txt", base):
        return "PyPI"
    return None


def _git(repo: str, *args: str) -> str:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:200] if (r.stderr or r.stdout).strip()
                           else f"git {' '.join(args)} failed")
    return r.stdout


def default_ref(repo: str) -> str:
    """origin's default branch (MVPIT's is master) — what the repo ships."""
    try:
        head = _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD").strip()
        if head.startswith("refs/remotes/"):
            return head[len("refs/remotes/"):]
    except RuntimeError:
        pass
    for ref in ("origin/main", "origin/master"):
        try:
            _git(repo, "rev-parse", "--verify", "-q", ref)
            return ref
        except RuntimeError:
            continue
    raise RuntimeError("no origin/main, origin/master or origin/HEAD")


def deps_of(repo: str, ref: Optional[str] = None) -> Tuple[List[Dict], Dict]:
    """Every dependency the repo ships at `ref` (origin's default branch), read with git (no
    checkout, no fetch)."""
    ref = ref or default_ref(repo)
    files = [p for p in _git(repo, "ls-tree", "-r", "--name-only", ref).splitlines() if is_lockfile(p)]
    deps, notes = [], {"files": files, "unpinned": {}}
    for f in files:
        text = _git(repo, "show", f"{ref}:{f}")
        if is_lockfile(f) == "npm":
            deps += parse_package_lock(text, f)
        else:
            d, un = parse_requirements(text, f)
            deps += d
            if un:
                notes["unpinned"][f] = un
    return deps, notes


def our_repos() -> List[Tuple[str, str, Optional[str]]]:
    """(name, path, epic) — every registered project's Apollo clone, plus the QA repo.
    The legacy pilots and retired projects are left out (their clones are an agent's or gone)."""
    out = []
    try:
        from a2a.choreography import _CODESYNC_LEGACY, _codesync_target
        from core.contract_store import project_prefixes
        for p in project_prefixes():
            if not p or p in _CODESYNC_LEGACY:
                continue
            t = _codesync_target(f"{p}-1")
            if t and os.path.isdir(t[0]):
                out.append((p, t[0], t[1]))
    except Exception as e:                                   # noqa: BLE001
        print(f"⚠️ vuln KB: registered projects unreadable: {str(e)[:160]}")
    qa = os.getenv("KB_SYNC_QA_REPO", r"D:\WorkSpace\qa-automation-repo_Artemis")
    if os.path.isdir(qa):
        out.append(("QA", qa, None))
    return out


# ── 2–4. the world ───────────────────────────────────────────────────────────

class Net:
    """The four calls the KB makes — a test passes its own."""

    def __init__(self):
        import requests
        self.r = requests
        self.calls: List[str] = []

    def lines(self, url: str) -> Iterable[str]:
        self.calls.append(f"GET {url}")
        resp = self.r.get(url, stream=True, timeout=60)
        resp.raise_for_status()
        try:
            for line in resp.iter_lines():
                if line:
                    yield line.decode("utf-8", "replace")
        finally:
            resp.close()

    def get_json(self, url: str) -> Dict:
        self.calls.append(f"GET {url}")
        resp = self.r.get(url, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def post_json(self, url: str, payload: Dict) -> Dict:
        self.calls.append(f"POST {url}")
        resp = self.r.post(url, json=payload, timeout=120)
        resp.raise_for_status()
        return resp.json()


def changed_since(net: Net, eco: str, cursor: Optional[str]) -> Tuple[List[str], Optional[str], bool]:
    """(ids changed after `cursor`, the newest timestamp, overflow). No cursor = only the newest
    timestamp is taken (the first round asks for every dependency anyway)."""
    ids, newest = [], None
    for line in net.lines(f"{OSV_FEED}/{eco}/modified_id.csv"):
        ts, _, vid = line.partition(",")
        newest = newest or ts
        if not cursor or ts <= cursor:
            break
        ids.append(vid.strip())
        if len(ids) > MAX_DELTA:
            return ids, newest, True
    return ids, newest, False


def query(net: Net, deps: List[Dict]) -> Dict[str, List[Dict]]:
    """dep_key → [{id, modified}] from OSV's own matcher."""
    out: Dict[str, List[Dict]] = {}
    for i in range(0, len(deps), BATCH):
        chunk = deps[i:i + BATCH]
        res = net.post_json(f"{OSV_API}/querybatch", {"queries": [
            {"package": {"ecosystem": d["eco"], "name": d["name"]}, "version": d["version"]} for d in chunk]})
        for d, r in zip(chunk, res.get("results") or []):
            vulns = list(r.get("vulns") or [])
            token = r.get("next_page_token")
            while token:                                       # rare: a package with hundreds of advisories
                more = net.post_json(f"{OSV_API}/query", {"package": {"ecosystem": d["eco"], "name": d["name"]},
                                                          "version": d["version"], "page_token": token})
                vulns += more.get("vulns") or []
                token = more.get("next_page_token")
            out[dep_key(d["eco"], d["name"], d["version"])] = [{"id": v["id"], "modified": v.get("modified")}
                                                               for v in vulns]
    return out


def severity(adv: Dict) -> str:
    if str(adv.get("id", "")).startswith("MAL-"):
        return "MALICIOUS"
    s = (adv.get("database_specific") or {}).get("severity")
    for a in adv.get("affected") or []:
        s = s or (a.get("database_specific") or {}).get("severity")
    return str(s or "UNKNOWN").upper().replace("MODERATE", "MEDIUM")


def fixed_in(adv: Dict, eco: str, name: str) -> List[str]:
    out = []
    for a in adv.get("affected") or []:
        p = a.get("package") or {}
        if p.get("ecosystem") != eco or str(p.get("name", "")).lower() != name.lower():
            continue
        for r in a.get("ranges") or []:
            out += [e["fixed"] for e in r.get("events") or [] if e.get("fixed")]
    return sorted(set(out))


def affected_packages(adv: Dict) -> List[Tuple[str, str]]:
    return [((a.get("package") or {}).get("ecosystem"), str((a.get("package") or {}).get("name", "")).lower())
            for a in adv.get("affected") or []]


def brief(adv: Dict) -> Dict:
    """What the KB keeps of an advisory (the full text stays at osv.dev)."""
    return {"id": adv["id"], "summary": (adv.get("summary") or "")[:300],
            "details": (adv.get("details") or "")[:4000], "aliases": adv.get("aliases") or [],
            "published": adv.get("published"), "modified": adv.get("modified"),
            "severity": severity(adv), "affected": affected_packages(adv), "raw_affected": adv.get("affected") or [],
            "url": f"https://osv.dev/vulnerability/{adv['id']}"}


def _names(vid: str, vulns: List[Dict], advisories: Dict[str, Dict]) -> set:
    """Every name of a hole, its twins' aliases included (KEV lists CVE ids)."""
    names = set((advisories.get(vid) or {}).get("aliases") or []) | {vid}
    for w in vulns:
        wa = set((advisories.get(w["id"]) or {}).get("aliases") or []) | {w["id"]}
        if wa & names:
            names |= wa
    return names


def same_hole(vulns: List[Dict], advisories: Dict[str, Dict]) -> List[Dict]:
    """One exposure per hole: PyPI's PYSEC-… and GitHub's GHSA-… often describe the same one and
    name each other in `aliases` (OLY's first round counted 106 UNKNOWN beside their GHSA twins).
    The copy that carries a severity is kept."""
    keep = []
    for v in vulns:
        a = advisories.get(v["id"]) or {}
        names = set(a.get("aliases") or []) | {v["id"]}
        twin = next((w for w in vulns if w["id"] != v["id"]
                     and (w["id"] in names or v["id"] in set((advisories.get(w["id"]) or {}).get("aliases") or []))
                     and (advisories.get(w["id"]) or {}).get("severity", "UNKNOWN") != "UNKNOWN"), None)
        if twin and (a.get("severity", "UNKNOWN") == "UNKNOWN" or twin["id"] < v["id"]):
            continue
        keep.append(v)
    return keep


# ── the round ────────────────────────────────────────────────────────────────

def _load() -> Dict:
    try:
        with open(state_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(st: Dict) -> None:
    os.makedirs(_dir(), exist_ok=True)
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, state_path())


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sync(repos: Optional[List[Tuple[str, str, Optional[str]]]] = None, net: Optional[Net] = None,
         full: bool = False, store: Optional[Callable[[Dict], None]] = None, say=print) -> Dict:
    """One round. Returns {new, gone, exposures, asked, fetched, deps, errors, ...}."""
    net = net or Net()
    repos = our_repos() if repos is None else repos
    st = {} if full else _load()
    st.setdefault("cursor", {})
    st.setdefault("asked", {})          # dep_key → [{id, modified}] (OSV's answer when last asked)
    st.setdefault("advisories", {})     # id → brief
    st.setdefault("exposures", {})      # "<repo>|<dep_key>|<id>" → exposure
    report = {"at": _now(), "errors": [], "asked": 0, "fetched": 0, "delta": {}, "new": [], "gone": [],
              "now_blocking": []}

    # 1. what we ship
    shipped: Dict[str, List[Dict]] = {}          # dep_key → [dep with repo]
    for name, path, epic in repos:
        try:
            deps, notes = deps_of(path)
        except Exception as e:                   # noqa: BLE001 — one repo must not hide the others
            report["errors"].append(f"{name}: {str(e)[:160]}")
            continue
        for d in deps:
            shipped.setdefault(dep_key(d["eco"], d["name"], d["version"]), []).append({**d, "repo": name, "epic": epic})
        if notes["unpinned"]:
            report.setdefault("unpinned", {})[name] = notes["unpinned"]
    report["deps"] = len(shipped)
    names = {(k.split("|")[0], k.split("|")[1].lower()) for k in shipped}
    # the ecosystems we have EVER shipped: a repo unreadable this round must not stop the feed
    ecos = sorted({e for e, _ in names} | {k.split("|")[0] for k in st["asked"]})

    # 2. what changed in the world → which packages must be asked again
    requery = set(k for k in shipped if k not in st["asked"])
    fresh: set = set()
    for eco in ecos:
        try:
            ids, newest, overflow = changed_since(net, eco, st["cursor"].get(eco))
        except Exception as e:                   # noqa: BLE001
            report["errors"].append(f"OSV feed {eco}: {str(e)[:160]}")
            continue
        report["delta"][eco] = len(ids)
        missed = 0
        if overflow:
            requery |= {k for k in shipped if k.startswith(eco + "|")}
        else:
            for vid in ids:
                try:
                    adv = net.get_json(f"{OSV_API}/vulns/{vid}")
                    report["fetched"] += 1
                except Exception as e:           # noqa: BLE001
                    report["errors"].append(f"{vid}: {str(e)[:120]}")
                    missed += 1
                    continue
                hit = {(e2, n) for e2, n in affected_packages(adv)} & names
                if hit:
                    st["advisories"][vid] = brief(adv)
                    fresh.add(vid)
                    requery |= {k for k in shipped if (k.split("|")[0], k.split("|")[1].lower()) in hit}
        # the cursor moves only past what was read: an advisory that could not be opened is
        # read again next round (the window starts at the old cursor)
        if newest and not missed:
            st["cursor"][eco] = newest

    # 3. who is exposed (OSV's matcher)
    to_ask = [shipped[k][0] for k in sorted(requery)]
    if to_ask:
        try:
            answers = query(net, to_ask)
            report["asked"] = len(to_ask)
            st["asked"].update(answers)
        except Exception as e:                   # noqa: BLE001
            report["errors"].append(f"OSV querybatch: {str(e)[:160]}")
    # an advisory is opened again only when OSV's index says it changed; the index and the
    # advisory itself write `modified` at different precision (micro- vs nanoseconds), so the
    # KB keeps the index's value it was opened for and compares that
    want: Dict[str, Optional[str]] = {}
    for k in shipped:
        for v in st["asked"].get(k, []):
            want.setdefault(v["id"], v.get("modified"))
    for vid in sorted(want):
        known = st["advisories"].get(vid)
        if known and vid in fresh:                         # opened from the change list this round
            known["indexed"] = want[vid]
            continue
        if known and (not want[vid] or known.get("indexed") == want[vid]):
            continue
        try:
            st["advisories"][vid] = {**brief(net.get_json(f"{OSV_API}/vulns/{vid}")), "indexed": want[vid]}
            report["fetched"] += 1
        except Exception as e:                   # noqa: BLE001
            report["errors"].append(f"{vid}: {str(e)[:120]}")

    # 4. exploited in the wild?
    try:
        kev_meta = st.get("kev") or {}
        if full or not kev_meta.get("checked") or kev_meta.get("checked", "")[:10] != report["at"][:10]:
            cat = net.get_json(KEV_URL)
            if cat.get("catalogVersion") != kev_meta.get("version"):
                st["kev"] = {"version": cat.get("catalogVersion"), "checked": report["at"],
                             "cves": sorted({v.get("cveID") for v in cat.get("vulnerabilities") or [] if v.get("cveID")})}
            else:
                st["kev"]["checked"] = report["at"]
    except Exception as e:                       # noqa: BLE001
        report["errors"].append(f"CISA KEV: {str(e)[:160]}")
    kev = set((st.get("kev") or {}).get("cves") or [])

    # exposures now
    now: Dict[str, Dict] = {}
    for k, users in shipped.items():
        for v in same_hole(st["asked"].get(k, []), st["advisories"]):
            adv = st["advisories"].get(v["id"]) or {"id": v["id"], "severity": "UNKNOWN", "aliases": []}
            eco, name, ver = k.split("|", 2)
            for u in users:
                ek = f"{u['repo']}|{k}|{v['id']}"
                if ek in now:
                    continue
                now[ek] = {"repo": u["repo"], "epic": u.get("epic"), "eco": eco, "package": name, "version": ver,
                           "file": u["file"], "direct": u["direct"], "dev": u["dev"], "id": v["id"],
                           "severity": adv.get("severity"), "summary": adv.get("summary", ""),
                           "kev": bool(kev & _names(v["id"], st["asked"].get(k, []), st["advisories"])),
                           "fixed": fixed_in({"affected": adv.get("raw_affected") or []}, eco, name),
                           "url": f"https://osv.dev/vulnerability/{v['id']}"}
    # a repo we could not read this round keeps its exposures — unknown is not "fixed"
    unread = {e.split(":", 1)[0] for e in report["errors"]} & {n for n, _, _ in repos}
    for ek, old in st["exposures"].items():
        if ek not in now and old["repo"] in unread:
            now[ek] = old
    first_seen = {ek: e.get("first_seen") for ek, e in st["exposures"].items()}
    for ek, e in now.items():
        e["first_seen"] = first_seen.get(ek) or report["at"]
        old = st["exposures"].get(ek)
        if old is None:
            report["new"].append(e)
            continue
        why = why_now_blocking(old, e)
        if why:
            e["blocking_since"], e["why_now"] = report["at"], why
            report["now_blocking"].append(e)
        elif old.get("blocking_since"):
            e["blocking_since"], e["why_now"] = old["blocking_since"], old.get("why_now")
    report["gone"] = [e for ek, e in st["exposures"].items() if ek not in now]
    baseline = not st.get("baseline_at")
    st["exposures"] = now
    st["baseline_at"] = st.get("baseline_at") or report["at"]
    st["last_round"] = {k: report[k] for k in ("at", "asked", "fetched", "delta", "deps")}
    report["exposures"] = list(now.values())
    report["baseline"] = baseline
    _save(st)

    if report["new"] or report["gone"] or report["now_blocking"]:
        try:
            with open(ledger_path(), "a", encoding="utf-8") as f:
                for e in report["new"]:
                    f.write(json.dumps({"event": "baseline" if baseline else "new", "at": report["at"], **e},
                                       ensure_ascii=False) + "\n")
                for e in report["now_blocking"]:
                    f.write(json.dumps({"event": "blocking", "at": report["at"], **e}, ensure_ascii=False) + "\n")
                for e in report["gone"]:
                    f.write(json.dumps({"event": "gone", "at": report["at"], **e}, ensure_ascii=False) + "\n")
        except OSError as e:
            report["errors"].append(f"ledger: {e}")
    if store is None and os.getenv("VULN_KB_STORES", "1") != "0":
        store = to_graph
    if store:
        try:
            store({"shipped": shipped, "advisories": st["advisories"], "exposures": now,
                   "repos": [(n, e) for n, _, e in repos]})
        except Exception as e:                   # noqa: BLE001
            report["errors"].append(f"graph: {str(e)[:160]}")
    return report


def to_graph(snap: Dict) -> None:
    """The KB copy: Repo → Dependency ← Advisory, the repo bound to its project's epic."""
    from core.tools.neo4j_ops import get_neo4j_driver
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            for name, epic in snap["repos"]:
                s.run("""MERGE (r:Repo {name: $name}) WITH r
                         OPTIONAL MATCH (t:Ticket {id: $epic})
                         FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (r)-[:BELONGS_TO]->(t))""",
                      name=name, epic=epic)
            rows = [{"key": k, "eco": u["eco"], "name": u["name"], "version": u["version"], "repo": u["repo"],
                     "file": u["file"], "direct": u["direct"], "dev": u["dev"]}
                    for k, us in snap["shipped"].items() for u in us]
            for i in range(0, len(rows), 1000):
                s.run("""UNWIND $rows AS x
                         MERGE (d:Dependency {id: x.key}) SET d.ecosystem = x.eco, d.name = x.name, d.version = x.version
                         WITH d, x MATCH (r:Repo {name: x.repo})
                         MERGE (d)-[u:USED_BY {file: x.file}]->(r) SET u.direct = x.direct, u.dev = x.dev""",
                      rows=rows[i:i + 1000])
            # a dependency a repo no longer ships leaves it
            s.run("""MATCH (d:Dependency)-[u:USED_BY]->(r:Repo) WHERE r.name IN $repos
                     AND NOT (d.id + '@' + r.name + '@' + u.file) IN $live DELETE u""",
                  repos=[n for n, _ in snap["repos"]],
                  live=[f"{x['key']}@{x['repo']}@{x['file']}" for x in rows])
            advs = [{"id": a["id"], "summary": a.get("summary", ""), "details": a.get("details", ""),
                     "aliases": a.get("aliases") or [], "severity": a.get("severity"), "published": a.get("published"),
                     "modified": a.get("modified"), "url": a.get("url")} for a in snap["advisories"].values()]
            s.run("""UNWIND $advs AS a MERGE (v:Advisory {id: a.id})
                     SET v.summary = a.summary, v.details = a.details, v.aliases = a.aliases, v.severity = a.severity,
                         v.published = a.published, v.modified = a.modified, v.url = a.url""", advs=advs)
            exp = [{"id": e["id"], "key": f"{e['eco']}|{e['package']}|{e['version']}", "kev": e["kev"],
                    "fixed": e["fixed"], "first_seen": e["first_seen"]} for e in snap["exposures"].values()]
            s.run("""UNWIND $exp AS e MATCH (v:Advisory {id: e.id}), (d:Dependency {id: e.key})
                     MERGE (v)-[a:AFFECTS]->(d) SET a.kev = e.kev, a.fixed = e.fixed, a.first_seen = e.first_seen
                     SET v.kev = e.kev""", exp=exp)
    finally:
        d.close()


_RANK = {"MALICIOUS": 0, "CRITICAL": 1, "HIGH": 2, "MEDIUM": 3, "LOW": 4, "UNKNOWN": 5}


def order(exposures: List[Dict]) -> List[Dict]:
    return sorted(exposures, key=lambda e: (not e.get("kev"), _RANK.get(e.get("severity") or "UNKNOWN", 5),
                                            e.get("dev"), not e.get("direct"), e["repo"], e["package"]))


def line(e: Dict) -> str:
    tags = [e.get("severity") or "?"] + (["KEV"] if e.get("kev") else []) \
        + (["dev"] if e.get("dev") else []) + ([] if e.get("direct") else ["transitive"])
    fix = f" → fixed in {', '.join(e['fixed'][:3])}" if e.get("fixed") else " → no fixed version yet"
    return (f"{e['repo']:<6} {e['package']}@{e['version']} [{' · '.join(tags)}] {e['id']}"
            f" — {(e.get('summary') or '').strip()[:90]}{fix}  ({e['file']})")


# ── phase 2: the development cycle (OLY-48, 27 Nov 2026) ─────────────────────
# The user narrowed phase 2 to OUR development cycle (27 Nov 2026; checking someone else's URL is
# dropped — ownership could not be shown). Two doors: a branch may not ADD a version with a known
# hole (here), and a hole found in what already ships becomes a fix card (choreography).

def _env(key: str) -> Optional[str]:
    """A .env value in a plain process too (os.getenv never sees .env: EMBEDDING_NUM_GPU, 5 Nov 2026)."""
    try:
        from core.config import env_value
        return env_value(key)
    except Exception:                            # noqa: BLE001
        return os.getenv(key)


def block_severities() -> List[str]:
    """Severities that stop a branch: VULN_BLOCK_SEVERITY (default HIGH) and everything above it.
    MALICIOUS always (it runs at install), and an advisory in CISA's KEV always."""
    floor = (_env("VULN_BLOCK_SEVERITY") or "HIGH").upper()
    rank = _RANK.get(floor, 2)
    return [s for s, r in _RANK.items() if r <= rank and s != "UNKNOWN"] or ["MALICIOUS"]


def introduced(repo: str, head: str = "HEAD", base: Optional[str] = None, net: Optional[Net] = None,
               state: Optional[Dict] = None) -> Dict:
    """What the branch at `head` ships that `base` (origin's default branch) does not, and which of
    those versions OSV knows a hole in. The KB's own answers are used where it has them (a version
    main already ships was asked); only a version new to us is asked. Read-only: the daemon owns
    the state file. Returns {new: [dep], exposures: [exposure], asked: n, errors: [..]}."""
    st = _load() if state is None else state
    out = {"new": [], "exposures": [], "asked": 0, "errors": []}
    base = base or default_ref(repo)
    head_deps, _ = deps_of(repo, head)
    base_deps, _ = deps_of(repo, base)
    had = {dep_key(d["eco"], d["name"], d["version"]) for d in base_deps}
    seen = set()
    for d in head_deps:
        k = dep_key(d["eco"], d["name"], d["version"])
        if k not in had and k not in seen:
            seen.add(k)
            out["new"].append(d)
    if not out["new"]:
        return out
    asked = dict(st.get("asked") or {})
    advisories = dict(st.get("advisories") or {})
    to_ask = [d for d in out["new"] if dep_key(d["eco"], d["name"], d["version"]) not in asked]
    net = net or (Net() if to_ask else None)
    if to_ask:
        try:
            asked.update(query(net, to_ask))
            out["asked"] = len(to_ask)
        except Exception as e:                   # noqa: BLE001 — the caller decides what unknown means
            out["errors"].append(f"OSV querybatch: {str(e)[:160]}")
    kev = set((st.get("kev") or {}).get("cves") or [])
    for d in out["new"]:
        k = dep_key(d["eco"], d["name"], d["version"])
        for v in asked.get(k, []):
            if v["id"] not in advisories:
                try:
                    advisories[v["id"]] = brief((net or Net()).get_json(f"{OSV_API}/vulns/{v['id']}"))
                except Exception as e:           # noqa: BLE001
                    out["errors"].append(f"{v['id']}: {str(e)[:120]}")
        for v in same_hole(asked.get(k, []), advisories):
            adv = advisories.get(v["id"]) or {"id": v["id"], "severity": "UNKNOWN", "aliases": []}
            out["exposures"].append({
                "eco": d["eco"], "package": d["name"], "version": d["version"], "file": d["file"],
                "direct": d["direct"], "dev": d["dev"], "id": v["id"], "severity": adv.get("severity"),
                "summary": adv.get("summary", ""),
                "kev": bool(kev & _names(v["id"], asked.get(k, []), advisories)),
                "fixed": fixed_in({"affected": adv.get("raw_affected") or []}, d["eco"], d["name"]),
                "url": f"https://osv.dev/vulnerability/{v['id']}"})
    return out


def stops_branch(e: Dict) -> bool:
    """A hole a branch must not bring in: malicious, or in KEV, or at/above the block severity in a
    dependency that ships (a dev tool's hole is named, never blocking) — and only when there is a
    version to move to (a hole nobody has fixed is a person's call)."""
    sev = (e.get("severity") or "UNKNOWN").upper()
    if sev == "MALICIOUS":
        return True
    if e.get("dev"):
        return False
    return bool(e.get("fixed")) and (bool(e.get("kev")) or sev in block_severities())


def why_now_blocking(old: Dict, e: Dict) -> str:
    """Why a hole already on record stops a branch NOW when it did not before (OLY-63) — said only
    for a change in the hole's own facts: a fixed release published, an entry in CISA KEV, a higher
    severity. A hole first seen with no fix was never "new" again, so the fix card it deserves the
    day a fix ships was never opened (OLY's orjson: one CRITICAL and two HIGH with no fixed
    version). A change of the block threshold is a person's act on the baseline and opens nothing."""
    if not stops_branch(e) or stops_branch(old):
        return ""
    why = []
    if e.get("fixed") and not old.get("fixed"):
        why.append(f"a fixed release was published ({', '.join(e['fixed'][:3])})")
    if e.get("kev") and not old.get("kev"):
        why.append("it was added to CISA KEV (exploited in the wild)")
    was, now = (old.get("severity") or "UNKNOWN").upper(), (e.get("severity") or "UNKNOWN").upper()
    if _RANK.get(now, 5) < _RANK.get(was, 5):
        why.append(f"its severity rose {was} → {now}")
    return "; ".join(why)


def how_to_move(e: Dict) -> str:
    fix = ", ".join((e.get("fixed") or [])[:3]) or "?"
    if (e.get("severity") or "").upper() == "MALICIOUS":
        return f"remove {e['package']} (a malicious package: never install it; find what pulled it in)"
    if e["eco"] == "npm":
        if e.get("direct"):
            return f"`npm install {e['package']}@<a fixed release>` (fixed in {fix})"
        return (f"move the dependency that pulls {e['package']} in to a release that takes a fixed one "
                f"(`npm ls {e['package']}`), or `npm update {e['package']}`; failing that an `overrides` entry "
                f"in package.json (fixed in {fix})")
    return f"pin `{e['package']}==<a fixed release>` in {e['file']} (fixed in {fix})"


def gate_text(found: Dict) -> Tuple[List[str], List[str]]:
    """(lines that refuse, lines that are only told) for a branch's `introduced` answer — ONE line
    per package version, every hole and every fixed release on it: told one advisory at a time,
    a developer moves to the first fix and is refused again for the next."""
    stop: Dict[str, List[Dict]] = {}
    tell: List[str] = []
    for e in order([dict(x, repo="branch") for x in found.get("exposures") or []]):
        where = f"{e['package']}@{e['version']} ({e['file']}{', dev' if e.get('dev') else ''}" \
                f"{'' if e.get('direct') else ', transitive'})"
        if stops_branch(e):
            stop.setdefault(where, []).append(e)
        else:
            why = "no fixed version yet" if not e.get("fixed") else ("a dev tool" if e.get("dev")
                                                                     else "below the block severity")
            tell.append(f"{where} — {e['id']} [{e.get('severity')}] {(e.get('summary') or '').strip()[:100]} ({why})")
    lines = []
    for where, es in stop.items():
        fixed = sorted({f for e in es for f in e.get("fixed") or []})
        holes = "; ".join(f"{e['id']} [{e.get('severity')}{' · KEV' if e.get('kev') else ''}] "
                          f"{(e.get('summary') or '').strip()[:70]}" for e in es[:4])
        more = f" (+{len(es) - 4} more)" if len(es) > 4 else ""
        lines.append(f"{where} — {len(es)} hole(s): {holes}{more} → "
                     f"{how_to_move(dict(es[0], fixed=fixed))}"
                     f"{'' if (es[0].get('severity') or '').upper() == 'MALICIOUS' else '; a release past EVERY one of them'}"
                     f"  {es[0]['url']}")
    return lines, tell


# ── door 2: a hole in what already ships becomes a fix card ──────────────────
# The user's call (27 Nov 2026): the card is opened AND its chain starts on its own where the
# project's `security.auto_fix` admits the hole's severity (the same rule as a red-team finding's
# fix card). A project not named in VULN_CARD_PROJECTS is only reported (MVPIT is another
# session's). One card per package version; a later hole in the same version is a comment on it.

_SEV_FOR_POLICY = {"MALICIOUS": "critical", "CRITICAL": "critical", "HIGH": "high", "MEDIUM": "medium",
                   "LOW": "low", "UNKNOWN": "info"}


def card_projects() -> List[str]:
    """Projects whose shipped holes open fix cards (VULN_CARD_PROJECTS, comma-separated). Empty = report only."""
    return [p.strip().upper() for p in (_env("VULN_CARD_PROJECTS") or "").split(",") if p.strip()]


def group_of(e: Dict) -> str:
    return f"{e['repo']}|{e['eco']}|{e['package']}|{e['version']}"


def card_groups(exposures: List[Dict], projects: Optional[List[str]] = None) -> Dict[str, List[Dict]]:
    """group → the exposures that would stop a branch, for the projects that get cards."""
    projects = card_projects() if projects is None else projects
    out: Dict[str, List[Dict]] = {}
    for e in order(exposures):
        if e["repo"].upper() in projects and stops_branch(e):
            out.setdefault(group_of(e), []).append(e)
    return out


def policy_severity(es: List[Dict]) -> str:
    """The severity a fix card is ranked by: its worst hole; a KEV entry counts as critical
    (exploited in the wild is the worst case there is)."""
    if any(e.get("kev") for e in es):
        return "critical"
    worst = min(es, key=lambda e: _RANK.get((e.get("severity") or "UNKNOWN").upper(), 5))
    return _SEV_FOR_POLICY.get((worst.get("severity") or "UNKNOWN").upper(), "info")


def card_text(es: List[Dict]) -> Tuple[str, str]:
    """(summary, body) of a dependency fix card — written to pass gate 0 (what / done / scope)."""
    e0 = es[0]
    fixed = sorted({f for e in es for f in e.get("fixed") or []})
    ids = [e["id"] for e in es]
    kind = ("direct" if e0.get("direct") else "transitive") + (", dev" if e0.get("dev") else "")
    summary = (f"[SECURITY] {e0['package']} {e0['version']} → a fixed release "
               f"({len(es)} published hole(s): {', '.join(ids[:2])}{'…' if len(ids) > 2 else ''})")
    holes = "\n".join(f"- {e['id']} [{e.get('severity')}{' · KEV' if e.get('kev') else ''}] "
                      f"{(e.get('summary') or '').strip()[:140]} — {e['url']}"
                      + (f" (on record since {(e.get('first_seen') or '')[:10]}; blocking now: {e['why_now']})"
                         if e.get("why_now") else "") for e in es)
    body = (
        "สิ่งที่ต้องการ / What is wanted\n"
        f"{e0['repo']} ships {e0['package']}@{e0['version']} ({e0['file']}, {kind}). The vulnerability KB "
        f"(OLY-48) matched it against published advisories: {len(es)} hole(s) that a fixed release closes.\n"
        f"{holes}\n"
        f"Move {e0['package']} to a release past every one of them (fixed in: {', '.join(fixed[:6]) or '?'}), "
        f"with the lockfile regenerated by the package manager, and nothing else.\n"
        + ("" if e0.get("direct") else
           f"{e0['package']} is transitive: move the dependency that pulls it in (`npm ls {e0['package']}` / "
           f"`pip show`), or pin it where the ecosystem allows (npm `overrides`).\n")
        + "\nเสร็จเมื่อ / Done when\n"
        f"- {e0['package']} on main is at a release none of these advisories affects: "
        f"`python -m tools.vuln_watch --show {e0['repo']}` no longer lists {', '.join(ids[:4])}.\n"
        "- the repo's declared checks and the regression pass unchanged.\n"
        "- the branch adds no other version with a published hole (completion.no_new_vulnerable_deps).\n"
        "\nนอกขอบเขต / Out of scope\n"
        "- no behaviour change: no endpoint, response, schema or UI change, so no acceptance obligation — "
        "the regression and the repo's checks are the proof. A design contract for this card declares "
        "files_to_touch = the manifest + lockfile only.\n"
        f"- other packages, unless the fixed release of {e0['package']} requires them (name them in the PR).\n")
    return summary, body


def _jira_create(like: str, summary: str, body: str, labels: List[str]) -> Dict:
    from core.tools.jira_ops import create_issue_like
    return create_issue_like(like, summary, body, labels=labels)


def _jira_comment(card: str, text: str) -> bool:
    from core.tools.jira_ops import add_issue_comment
    return add_issue_comment(card, text)


def _jira_like(epic: str) -> Optional[str]:
    from core.tools.jira_ops import newest_child_of
    return newest_child_of(epic)


def _decide(card: str, es: List[Dict]) -> Tuple[bool, str]:
    from core import security_probe as sp
    try:
        return sp.auto_fix_decision(sp.red_team_policy(card), {"severity": policy_severity(es)})
    except Exception as e:                       # noqa: BLE001 — unreadable policy = a person decides
        return False, f"the project's security policy could not be read ({str(e)[:120]})"


def _spawn(args: List[str], log_name: str) -> None:
    import sys
    log_dir = os.path.join(ROOT, "logs", "chain")
    os.makedirs(log_dir, exist_ok=True)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP \
            | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    with open(os.path.join(log_dir, log_name), "ab") as out:
        subprocess.Popen([sys.executable, *args], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, creationflags=flags,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def _start_chain(card: str) -> Tuple[bool, str]:
    """`python run_fullchain.py <card>` as its own detached process — only when no chain runs."""
    from core import chain_lock
    if chain_lock.held():
        return False, f"another chain is running ({chain_lock.holder() or 'pid unknown'})"
    _spawn([os.path.join(ROOT, "run_fullchain.py"), card], f"vuln_{card}.log")
    return True, "started"


def _start_proof(card: str) -> Tuple[bool, str]:
    """`python -m tools.vuln_prove <card>` detached — Ares holds the chain slot while it attacks."""
    from core import chain_lock
    if chain_lock.held():
        return False, f"another chain is running ({chain_lock.holder() or 'pid unknown'})"
    _spawn(["-m", "tools.vuln_prove", card], f"vuln_prove_{card}.log")
    return True, "started"


def _has_qa(card: str, es: List[Dict]) -> Tuple[bool, str]:
    """Can Ares prove it: the project's red team is not off, a QA target resolves, and the hole
    is in what runs there (a dev tool never reaches the deployed app)."""
    if all(e.get("dev") for e in es):
        return False, "only a dev tool carries it — nothing on the QA stack runs it"
    from core import security_probe as sp
    try:
        if sp.red_team_policy(card).get("mode") == "off":
            return False, "the project's red team is off"
        sp.targets_for(card)
        # a monorepo: a lockfile of an app the QA target does not serve never runs there (OLY-49 —
        # ONODE-80/82/83/84 each spent an Ares round proving that glob, cross-spawn and ws from
        # mobile/package-lock.json, the Expo client's toolchain, never reach the api). The target's
        # app is `target_app`, not the card's: a mobile card's red team still attacks the api.
        from core.roles import declared_project
        from core.tools.project_manifest import app_of_path
        proj = declared_project(card) or {}
        roots, target = proj.get("apps_roots") or {}, proj.get("target_app") or proj.get("app")
        if roots and target:
            runs = [e for e in es if not e.get("dev") and app_of_path(e.get("file"), roots) == target]
            if not runs:
                elsewhere = sorted({f"{e.get('file')} ({app_of_path(e.get('file'), roots) or 'no app'})"
                                    for e in es if not e.get("dev")})
                return False, (f"only another app's lockfile carries it ({', '.join(elsewhere)}) — "
                               f"the QA target serves the {target} app, which never loads it")
        return True, "the project has a QA stack"
    except Exception as e:                       # noqa: BLE001 — no target = no proof, never a guess
        return False, f"no QA stack to prove it on ({str(e)[:100]})"


PROOF_STALE_S = int(os.getenv("VULN_PROOF_STALE_S", "5400"))   # a proof process that never reported back


def card_record(card: str) -> Optional[Tuple[str, Dict]]:
    for g, rec in (_load().get("cards") or {}).items():
        if rec.get("card") == card:
            return g, rec
    return None


def card_exposures(group: str) -> List[Dict]:
    st = _load()
    es = [e for e in (st.get("exposures") or {}).values() if group_of(e) == group]
    ids = set(((st.get("cards") or {}).get(group) or {}).get("ids") or [])
    return order([e for e in es if not ids or e["id"] in ids] or es)


def update_card(group: str, **fields) -> None:
    """Read-modify-write ONE card record (vuln_prove and the daemon's round both write cards)."""
    st = _load()
    st.setdefault("cards", {}).setdefault(group, {}).update(fields)
    _save(st)


def advance_cards(*, start=None, prove=None, comment=None, say=print) -> List[Dict]:
    """Move every open card one step: proof pending → Ares starts; proof finished (or none
    possible) and auto → the chain starts. Run by every vuln_watch round and by vuln_prove when
    its round ends."""
    start, prove, comment = start or _start_chain, prove or _start_proof, comment or _jira_comment
    done = []
    for g, rec in list((_load().get("cards") or {}).items()):
        if rec.get("gone_at") or not rec.get("card"):
            continue
        card, proof = rec["card"], rec.get("proof")
        if proof == "running":
            started = rec.get("proof_started") or ""
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds()
            except ValueError:
                age = 0
            if age > PROOF_STALE_S:
                update_card(g, proof="done", proof_outcome="not-an-attack", proof_at=_now())
                comment(card, f"⚠️ The red-team proof started {started} never reported back — nothing is known "
                              "about reachability. The card goes ahead.")
                proof = "done"
            else:
                continue
        if proof == "pending":
            ok, how = prove(card)
            if ok:
                update_card(g, proof="running", proof_started=_now())
                done.append({"group": g, "card": card, "action": "proving"})
            continue
        if rec.get("auto") and rec.get("start") == "pending":
            ok, how = start(card)
            if ok:
                update_card(g, start="started")
                comment(card, "🛡️ Design starts now"
                              + (" (the red-team proof is done)." if rec.get("proof") else "."))
                done.append({"group": g, "card": card, "action": "started"})
    return done


def fix_cards(report: Dict, *, create=None, comment=None, like=None, decide=None, start=None,
              prove=None, has_qa=None, projects: Optional[List[str]] = None, say=print) -> List[Dict]:
    """Turn the round's NEW shipped holes — and the holes already on record that stop a branch only
    now (a fix was published, KEV listed them, severity rose: `now_blocking`, OLY-63) — into fix
    cards (the baseline never: it was a person's batch), prove each on the project's QA stack where there is one (tools/vuln_prove: Ares), then
    start its chain where the project's auto_fix admits it. Every round also moves the cards
    already open one step (advance_cards) and notes a card whose holes are gone from main."""
    create, comment, like = create or _jira_create, comment or _jira_comment, like or _jira_like
    decide, has_qa = decide or _decide, has_qa or _has_qa
    cards = _load().get("cards") or {}
    done: List[Dict] = []
    new = [] if report.get("baseline") else (report.get("new") or []) + (report.get("now_blocking") or [])
    for g, es in card_groups(new, projects).items():
        rec = cards.get(g)
        if rec and not rec.get("gone_at"):
            fresh = [e for e in es if e["id"] not in rec.get("ids", [])]
            if fresh:
                comment(rec["card"], "🛡️ vulnerability KB: more published hole(s) in the same version:\n"
                        + "\n".join(f"- {e['id']} [{e.get('severity')}] {(e.get('summary') or '')[:140]} — {e['url']}"
                                    + (f" (blocking now: {e['why_now']})" if e.get("why_now") else "")
                                    for e in fresh))
                update_card(g, ids=rec.get("ids", []) + [e["id"] for e in fresh])
                done.append({"group": g, "card": rec["card"], "action": "commented"})
            continue
        epic = es[0].get("epic")
        base = like(epic) if epic else None
        if not base:
            say(f"⚠️ {g}: no card under epic {epic or '?'} to make a fix card like — reported only")
            done.append({"group": g, "card": None, "action": "no-epic"})
            continue
        summary, body = card_text(es)
        res = create(base, summary, body, ["security", "dependency", es[0]["id"]])
        if not res.get("success"):
            say(f"⚠️ {g}: fix card not opened: {res.get('error')}")
            done.append({"group": g, "card": None, "action": "failed", "error": res.get("error")})
            continue
        card = res["key"]
        auto, why = decide(card, es)
        qa, qa_why = has_qa(card, es)
        update_card(g, card=card, ids=[e["id"] for e in es], opened_at=_now(), severity=policy_severity(es),
                    auto=auto, why=why, start="pending" if auto else "person",
                    proof="pending" if qa else None, proof_why=qa_why)
        proof_line = (" Ares proves it on the QA stack first." if qa else f" No red-team proof: {qa_why}.")
        comment(card, (f"🛡️ Design starts on its own: {why}." if auto else
                       f"🛡️ This fix card waits for a person: {why}. Start it with `python run_fullchain.py {card}`.")
                + proof_line)
        say(f"🛡️ {g} → fix card {card} ({'auto' if auto else 'person'}; {qa_why})")
        done.append({"group": g, "card": card, "action": "opened", "auto": auto, "proof": bool(qa)})
    done += advance_cards(start=start, prove=prove, comment=comment, say=say)
    # holes gone from main: the card's work reached main (or another change closed them)
    gone = {group_of(e) for e in report.get("gone") or []}
    still = {group_of(e) for e in report.get("exposures") or []}
    for g in gone - still:
        rec = (_load().get("cards") or {}).get(g)
        if rec and not rec.get("gone_at"):
            update_card(g, gone_at=_now())
            comment(rec["card"], "🛡️ vulnerability KB: main no longer ships these holes "
                                 f"({', '.join(rec.get('ids', [])[:4])}) — the Done-when line holds.")
            done.append({"group": g, "card": rec["card"], "action": "gone"})
    return done


# ── a lockfile diff a reviewer can read (gate 3, 27 Nov 2026) ────────────────

def lockfile_summary(repo: str, path: str, base: str, head: str = "HEAD", limit: int = 60) -> str:
    """What a lockfile change MEANS, read by the machine: every package whose resolved versions
    changed (old → new), added or removed. ONODE-80's gate 3 rejected the glob bump twice because
    the lockfile's hunks are left out of the reviewer's diff (machine output, thousands of lines)
    and nothing said what they did — "unverifiable, fail closed"."""
    def read(ref):
        try:
            text = _git(repo, "show", f"{ref}:{path}")
        except RuntimeError:
            return {}
        deps = parse_package_lock(text, path) if is_lockfile(path) == "npm" else parse_requirements(text, path)[0]
        out: Dict[str, set] = {}
        for d in deps:
            out.setdefault(d["name"], set()).add(d["version"])
        return out
    if not is_lockfile(path):
        return ""
    old, new = read(base), read(head)
    changed = sorted(n for n in set(old) & set(new) if old[n] != new[n])
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    lines = [f"MACHINE-READ LOCKFILE SUMMARY of {path} ({base} → {head}, every resolved version): "
             f"{len(changed)} package(s) changed version, {len(added)} added, {len(removed)} removed."]
    for n in changed[:limit]:
        lines.append(f"  ~ {n}: {', '.join(sorted(old[n]))} → {', '.join(sorted(new[n]))}")
    for n in added[:limit]:
        lines.append(f"  + {n}: {', '.join(sorted(new[n]))}")
    for n in removed[:limit]:
        lines.append(f"  - {n}: {', '.join(sorted(old[n]))}")
    if len(changed) + len(added) + len(removed) > 3 * limit:
        lines.append("  … (list cut)")
    return "\n".join(lines)
