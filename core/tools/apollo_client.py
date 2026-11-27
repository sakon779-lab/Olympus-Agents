"""Apollo client — the shared read/write door to the knowledge base.

Phase 2 of the SA pipeline:
- `publish_design_contract`  : Prometheus stores its Design Contract into Apollo's KB
  (Postgres jira_knowledge) under key "<TICKET>-DESIGN", linked to the parent ticket.
- `ask_apollo`               : Hephaestus / Athena query the KB (requirement + design)
  instead of reading Jira/Neo4j/DB directly.

This keeps Apollo as the single knowledge boundary. In Mode 2 these are direct calls;
under A2A they become HTTP calls to Apollo without changing the agents.
"""
import os
import re
from core.ticket_key import TICKET_KEY
import json
import logging

from core.config import settings

logger = logging.getLogger("ApolloClient")

# contract อยู่ใน repo ของโปรเจกต์ (.olympus/contracts/) — core/contract_store.py บอกว่าใครเห็นสำเนาไหน
from core.contract_store import contract_from_git, contract_md_path, contract_path  # noqa: E402

_TICKET_RE = re.compile(rf"{TICKET_KEY}(?:-(?:DESIGN|DEPLOY))?")

# คำถามที่เคยตอบไปแล้วในโปรเซสนี้ (normalized question -> answer). เล็กและอยู่ในหน่วยความจำล้วน:
# หน้าที่ของมันคือกัน "ถามซ้ำจนหมด step" ไม่ใช่ทำ cache เพื่อความเร็ว — KB เปลี่ยนระหว่าง run
# ได้ก็จริง แต่ภายในรอบเดียวของ agent มันคงที่พอที่คำตอบเดิมจะยังใช้ได้
_ASK_CACHE = {}
_ASK_CACHE_MAX = 40


def publish_design_contract(issue_key: str) -> str:
    """Store Prometheus's saved Design Contract into Apollo's knowledge base.

    In the writer's process (Prometheus) the contract is first COMMITTED AND PUSHED on the
    card's branch in the project repo (.olympus/contracts/<KEY>.json) — the KB is a cache of what
    the repo holds, so nothing reaches the KB that is not in git — then upserted as
    "<issue_key>-DESIGN" (parent = <issue_key>) so Hephaestus and Athena can retrieve it via
    ask_apollo. Any other process (check_contract_drift --fix) publishes the copy on git.

    Args:
        issue_key: the PARENT Jira ticket the contract was designed for (e.g. SCRUM-29)
    """
    issue_key = issue_key.strip().upper().replace("-DESIGN", "")
    contract, git_line = _contract_to_publish(issue_key)
    if contract is None:
        return git_line
    # the contract on git just changed: readers in this process (the chain) must not answer from
    # a cache — its `app` decides which stack every later agent works in (monorepo)
    try:
        from core.contract_store import forget
        from core.roles import forget_declared
        forget(issue_key)
        forget_declared(issue_key)
    except Exception:  # noqa: BLE001
        pass

    from core.tools.knowledge_ops import save_knowledge

    design_key = f"{issue_key}-DESIGN"
    summary = f"Design Contract — {contract.get('summary', issue_key)}"
    # ticket_data makes save_knowledge ALSO write the contract into Neo4j (a :Ticket{type:'Design'}
    # node linked HAS_PARENT -> the real ticket) — not just the relational KB. Without it the two
    # graph-sync branches in save_knowledge are skipped and the contract never reaches the graph.
    contract_ticket_data = {
        "success": True,   # sync_ticket_to_graph short-circuits (returns False) without this
        "issue_key": design_key,
        "summary": summary,
        "status": "Designed",
        "issue_type": "Design",
        "parent_key": issue_key,
        "issue_links": [],
    }
    # SEMANTIC SEARCH: split the contract into its sections and let each carry its own embedding.
    # Publishing used to pass no vector at all, so every *-DESIGN ticket reached the graph with no
    # :Chunk and was reachable ONLY by exact key — "which contract defines POST /bookings?" found
    # nothing. `extracted_data` must be truthy for save_knowledge to reach the vector branch.
    from core.tools.chunking import contract_sections
    sections = contract_sections(contract)
    try:
        save_knowledge(
            issue_key=design_key,
            summary=summary,
            status="Designed",
            business_logic=contract.get("summary", ""),
            technical_spec=json.dumps(contract, indent=2, ensure_ascii=False),
            test_scenarios="",
            issue_type="Design",
            parent_key=issue_key,
            ticket_data=contract_ticket_data,
            extracted_data={"components": []} if sections else None,
            chunks=sections,
        )
    except Exception as e:
        logger.exception("publish_design_contract failed")
        return f"❌ Failed to store contract in Apollo KB: {e}"

    msg = (f"✅ Design Contract published to Apollo KB as '{design_key}' (linked to {issue_key}).\n"
           f"   Hephaestus & Athena can now retrieve it via ask_apollo(\"{design_key}\") "
           f"or ask_apollo(\"design contract for {issue_key}\").\n   {git_line}")

    # mirror to a linked Jira Subtask (idempotent — updates existing, best-effort so KB never blocks on Jira)
    from core.tools.jira_ops import create_or_update_design_subtask
    subtask_summary = f"Design Contract: {contract.get('summary', issue_key)}"
    jira_res = create_or_update_design_subtask(
        parent_key=issue_key,
        summary=subtask_summary,
        body_text=json.dumps(contract, indent=2, ensure_ascii=False),
    )
    if jira_res.get("success"):
        msg += (f"\n   🎫 Jira Subtask {jira_res['action']}: {jira_res['key']} — {jira_res['url']} "
                f"(traceable under {issue_key}).")
    else:
        msg += f"\n   ⚠️ Jira subtask mirror skipped: {jira_res.get('error')} (KB copy is authoritative)."
    return msg


def _contract_to_publish(issue_key: str) -> tuple:
    """(contract, note) — the copy that goes to the KB and how it got there; (None, error text).

    Writer's process: the file in this agent's own clone, committed + pushed first (see
    publish_design_contract). No local file: the copy the project's git already holds."""
    json_path = contract_path(issue_key)
    if os.path.exists(json_path):
        try:
            with open(json_path, encoding="utf-8") as f:
                contract = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            return None, f"❌ Could not read design contract: {e}"
        workspace = settings.AGENT_WORKSPACE
        rels = [os.path.relpath(json_path, workspace).replace("\\", "/")]
        md_path = contract_md_path(issue_key)
        if os.path.exists(md_path):
            rels.append(os.path.relpath(md_path, workspace).replace("\\", "/"))
        # a revision that retires `ui` retires its mockup too: the picture of a ui that no longer
        # exists would ride the PR into main and gate 1 would read it (ONODE-80, 27 Nov 2026: a
        # dependency bump was sent to Iris, then the ui was retired and her mockup stayed)
        ui_path = os.path.join(os.path.dirname(md_path), f"{issue_key.strip().upper()}.ui.html")
        if not contract.get("ui") and os.path.exists(ui_path):
            os.remove(ui_path)
            rels.append(os.path.relpath(ui_path, workspace).replace("\\", "/"))
        # A project that versions its database (.olympus/project.json "migrations") gets the card's
        # changeset file WRITTEN FROM THE CONTRACT here, on the same branch and in the same commit:
        # no model writes it, so it cannot say anything the contract does not (core/migrations).
        try:
            from core import migrations as _mg
            for rel in _mg.write_card(workspace, issue_key, contract, _mg.declared(issue_key)):
                if rel not in rels:
                    rels.append(rel)
            _mcfg = _mg.declared(issue_key)
            if _mcfg and _mg.changeset_sql(issue_key, contract):
                for rel in (_mg.card_rel(_mcfg, issue_key), _mcfg["changelog"]):
                    if rel not in rels and os.path.exists(os.path.join(workspace, rel)):
                        rels.append(rel)
        except ValueError as e:
            return None, f"❌ {e}"
        from core.tools.git_ops import commit_and_push_paths
        summary = str(contract.get("summary") or issue_key).strip()[:72]
        note = commit_and_push_paths(workspace, rels, f"Design({issue_key}): {summary}")
        if note.startswith("❌"):
            return None, (f"{note}\n   The contract is saved locally but NOT on the project's git, "
                          f"so Hephaestus cannot see it. Fix the push, then publish again.")
        return contract, note
    contract = contract_from_git(issue_key)
    if contract is None:
        return None, (f"❌ No design contract for {issue_key}: not in this workspace ({json_path}) "
                      f"and not on the project's git. Call save_design_contract for {issue_key} "
                      f"first.")
    return contract, "ℹ️ published from the copy on the project's git (no local file in this process)"


def contract_copies(issue_key: str) -> tuple:
    """คืน (on_disk, published, changed_sections) ของ contract ใบหนึ่ง — ที่เดียวที่รู้วิธีเทียบสองสำเนา

    `changed_sections` ว่าง = สองสำเนาตรงกัน **หรือมีสำเนาเดียว** (เทียบไม่ได้ คนละเรื่องกับเทียบแล้วผ่าน)
    ผู้เรียกจึงต้องตัดสินเองจาก on_disk/published ว่าหายไปข้างไหน

    แยกออกมาเพราะมีสองคนที่ต้องเทียบ: `get_design_contract` ตอน agent อ่านทีละใบ และ
    `tools/check_contract_drift.py` ที่กวาดทุกใบตามรอบ — เขียนวิธีเทียบไว้สองที่เมื่อไหร่
    มันจะตอบไม่เหมือนกันเงียบๆ ซึ่งเป็นตระกูลบั๊กเดียวกับที่ตัวมันเองมีไว้จับ
    ดู [[feedback-second-list-drift]]
    """
    key = issue_key.strip().upper().replace("-DESIGN", "")
    from knowledge_base.database import SessionLocal
    from knowledge_base.models import JiraKnowledge

    # "on disk" = the source copy: this process's own clone when it holds the file (Prometheus),
    # otherwise what the project's git holds (fetch + show out of the writer's clone — no working
    # tree is touched, so this is safe while Prometheus is running)
    on_disk = None
    json_path = contract_path(key)
    if os.path.exists(json_path):
        try:
            with open(json_path, encoding="utf-8") as f:
                on_disk = json.load(f)
        except (OSError, ValueError):
            on_disk = None                      # unreadable file → the KB copy is all there is
    else:
        on_disk = contract_from_git(key)

    session = SessionLocal()
    try:
        rec = session.query(JiraKnowledge).filter(
            JiraKnowledge.issue_key == f"{key}-DESIGN").first()
        published = json.loads(rec.technical_spec) if rec and rec.technical_spec else None
    except (ValueError, Exception):
        logger.warning(f"contract_copies({key}) failed to parse the published copy")
        published = None
    finally:
        session.close()

    changed = []
    if on_disk is not None and published is not None and on_disk != published:
        changed = (sorted(set(on_disk) ^ set(published))
                   or sorted(k for k in on_disk if on_disk.get(k) != published.get(k)))
    return on_disk, published, changed


def get_design_contract(issue_key: str) -> dict:
    """Fetch the parsed Design Contract dict for a ticket, or None.

    A contract lives in TWO places: `.olympus/contracts/<TICKET>.json` in the project's own
    repo, which is what save_design_contract writes (and publish commits), and the KB row `<TICKET>-DESIGN`,
    which publish_design_contract copies it into. Every reader — Themis, Athena, Hermes —
    reads the KB row, so an edited file that was never published changes nothing for anyone
    and says nothing about it.

    That cost a deploy today. PLRS-86's redirect entries were corrected in the file and a
    `smoke_expectation` added; Hermes went on failing its smoke against the old copy, and the
    corrected error_contract would have reached Athena and Artemis as if it had never been
    written. The file is the source and the KB row is a cache, so when they disagree the file
    wins and the staleness is reported rather than absorbed.
    """
    key = issue_key.strip().upper().replace("-DESIGN", "")
    on_disk, published, changed = contract_copies(key)
    if changed:
        logger.warning(
            f"⚠️ {key}: .olympus/contracts/{key}.json (project git) differs from the published "
            f"{key}-DESIGN record (sections: {changed[:6]}). Serving the FILE — run "
            f"publish_design_contract('{key}') so the KB stops answering with the old one.")
        return on_disk
    return published if published is not None else on_disk


def record_deploy_signal(issue_key: str, env_url: str, status: str = "deployed") -> str:
    """Record a deploy signal in the KB as '<TICKET>-DEPLOY' (Hermes → Artemis gate).

    Artemis's gate can read this via ask_apollo to confirm the QA env is up before
    running tests (the second of its two gates alongside the test CSV).
    """
    import time
    issue_key = issue_key.strip().upper().replace("-DEPLOY", "")
    from core.tools.knowledge_ops import save_knowledge
    payload = {"issue_key": issue_key, "env_url": env_url, "status": status,
               "signalled_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        save_knowledge(
            issue_key=f"{issue_key}-DEPLOY",
            summary=f"Deploy signal — {issue_key} {status} at {env_url}",
            status=status,
            business_logic=f"QA environment for {issue_key} is {status} at {env_url}",
            technical_spec=json.dumps(payload, indent=2, ensure_ascii=False),
            test_scenarios="",
            issue_type="Deploy",
            parent_key=issue_key,
        )
    except Exception as e:
        logger.exception("record_deploy_signal failed")
        return f"❌ Failed to record deploy signal: {e}"
    return f"✅ Deploy signal recorded: {issue_key}-DEPLOY ({status} @ {env_url})"


def _merge_time(issue_key: str):
    """When this ticket's work landed on the dev repo's main, from the squash-merge commit.
    Returned as NAIVE LOCAL time so it compares directly with a deploy record's `signalled_at`,
    which Hermes writes as local wall-clock (git's %cI carries an offset; a commit authored in
    another zone still converts correctly). None when the repo/commit can't be found."""
    import glob
    import subprocess
    from datetime import datetime
    from core.config import settings
    try:
        repos = glob.glob(os.path.join(settings.BASE_WORKSPACE_DIR, "*_Hephaestus"))
        for repo in repos:
            out = subprocess.run(
                ["git", "log", "--grep", issue_key, "-1", "--format=%cI", "origin/main"],
                cwd=repo, capture_output=True, text=True, timeout=15)
            stamp = (out.stdout or "").strip()
            if stamp:
                return datetime.fromisoformat(stamp).astimezone().replace(tzinfo=None)
    except Exception:
        pass
    return None


def _latest_project_deploy(prefix: str):
    """The newest deploy signal for ANY ticket in this project → (issue_key, when, env_url).
    Deploy records are keyed '<TICKET>-DEPLOY' and carry a `signalled_at` in their tech spec."""
    import json as _json
    from datetime import datetime
    try:
        from knowledge_base.database import SessionLocal
        from knowledge_base.models import JiraKnowledge
        session = SessionLocal()
        try:
            rows = (session.query(JiraKnowledge)
                    .filter(JiraKnowledge.issue_key.like(f"{prefix}-%-DEPLOY")).all())
        finally:
            session.close()
    except Exception:
        return None
    best = None
    for r in rows:
        spec = r.technical_spec
        if isinstance(spec, str):
            try:
                spec = _json.loads(spec)
            except Exception:
                spec = {}
        if not isinstance(spec, dict) or spec.get("status") != "deployed":
            continue
        try:
            when = datetime.fromisoformat(str(spec.get("signalled_at")))
        except Exception:
            continue
        if best is None or when > best[1]:
            best = (r.issue_key.replace("-DEPLOY", ""), when, spec.get("env_url") or "")
    return best


def deploy_gate_status(issue_key: str) -> tuple:
    """Artemis's deploy gate: is this ticket's code actually running on QA?
    Returns (ok: bool, detail: str).

    The direct signal is the ticket's own <TICKET>-DEPLOY record. But a card can be live
    WITHOUT one: a Claude-owned card (PLRS-47) never runs Hermes, and any card merged before
    someone else's deploy simply rides along in that image. Asking only "is there a deploy
    tagged with THIS ticket" answered a narrower question than the one that matters and
    blocked correctly-deployed work, so fall back to the real test — did a successful deploy
    of this project happen AFTER this ticket's code merged?
    """
    issue_key = issue_key.strip().upper()
    m = re.search(TICKET_KEY, issue_key)
    if m:
        issue_key = m.group(0)
    from core.tools.knowledge_ops import get_knowledge_from_sql
    data = get_knowledge_from_sql(f"{issue_key}-DEPLOY")
    if data and ("deployed" in data.lower() or "800" in data):
        env = "http://localhost:8001"
        mm = re.search(r"http://\S+", data)
        if mm:
            env = mm.group(0).rstrip(".")
        return True, f"deployed @ {env}"

    prefix = issue_key.split("-")[0]
    merged = _merge_time(issue_key)
    latest = _latest_project_deploy(prefix)
    if merged and latest and latest[1] >= merged:
        return True, (f"no {issue_key}-DEPLOY of its own, but its code merged "
                      f"{merged:%Y-%m-%d %H:%M} and {latest[0]} deployed "
                      f"{latest[1]:%Y-%m-%d %H:%M} — it rode along @ {latest[2]}")
    if merged and latest:
        return False, (f"{issue_key} merged {merged:%Y-%m-%d %H:%M} but the newest deploy "
                       f"({latest[0]}) is older ({latest[1]:%Y-%m-%d %H:%M}) — QA predates this "
                       f"code. Run Hermes deploy first.")
    return False, f"no deploy signal for {issue_key} — run Hermes deploy first"


def _remember(key: str, answer: str) -> str:
    """จำคำตอบไว้กันการถามซ้ำในรอบเดียวกัน — FIFO เล็กๆ ไม่ให้โตไม่จำกัด"""
    if key:
        if len(_ASK_CACHE) >= _ASK_CACHE_MAX:
            _ASK_CACHE.pop(next(iter(_ASK_CACHE)), None)
        _ASK_CACHE[key] = answer
    return answer


def ask_apollo(question: str = None, **kwargs) -> str:
    # MERGE every identifying part — never pick just one. An LLM commonly splits the ask across
    # kwargs: {"query": "design_contract", "issue_key": "PLRS-13"}. Taking the first non-empty one
    # dropped the ticket key, so the regex below found no key and the call silently degraded to a
    # semantic search that returned a DIFFERENT project's ticket (a PLRS-13 question came back with
    # WM-23) — the agent then designed against the wrong contract with no error anywhere.
    # The key also arrives NESTED: {"query": "design_contract", "params": {"issue_key": "PLRS-26"}}
    # (Athena, 2026-07-31) — so flatten one level of dict-valued kwargs into the merge as well.
    parts = [question] + [kwargs.get(k) for k in ("query", "issue_key", "ticket", "key")]
    for v in kwargs.values():
        if isinstance(v, dict):
            parts += [v.get(k) for k in ("query", "issue_key", "ticket", "key")]
    question = " ".join(str(p).strip() for p in parts if p and str(p).strip())
    if not question:
        return "Error: provide a 'question' argument (e.g. 'design contract for SCRUM-37')"

    # WRONG TOOL, not a missing answer. Apollo knows requirements, contracts and the graph — it
    # cannot see a workspace. Asked about git state or file contents it answers with the nearest
    # ticket text, which looks like an answer, so the agent asks again, and again: SCRUM-37 burned
    # 20 of Athena's 25 steps on "git status of qa-automation-repo_Athena", "what files exist",
    # "content of SCRUM-37.csv". Name the right verb instead of half-answering.
    _fs_q = re.search(r"\bgit (status|log|diff|history|branch)\b|\bworkspace\b|\bwhat files\b"
                      r"|\bfile (exists?|contents?)\b|\bcontent of the .*\.(csv|py|robot|md)\b"
                      r"|\blist (the )?files\b", question, re.IGNORECASE)
    if _fs_q:
        return ("❌ Wrong tool. Apollo is the knowledge base (Jira requirements, design contracts, "
                "code/test graph) — it cannot see your workspace, git state or file contents.\n"
                "Use these instead, they act on the real checkout:\n"
                "  • `list_files` — what exists in the workspace\n"
                "  • `read_file` — the actual content of a file\n"
                "  • `git_pull` / `git_setup_workspace` — refresh or prepare the checkout\n"
                "Ask Apollo only about the TICKET or its CONTRACT (e.g. "
                "'design contract for SCRUM-37', 'what does PLRS-97 require?').")

    # THE SAME QUESTION TWICE MEANS THE ANSWER WAS NOT USED. Repeating it cannot change the KB,
    # so the second ask is a step spent to stand still — hand back the same answer with that said
    # plainly, so the round moves on instead of grinding to its step cap.
    _key_q = " ".join(question.lower().split())
    _prev = _ASK_CACHE.get(_key_q)
    if _prev is not None:
        logger.info(f"ask_apollo: repeat question — returning the cached answer ({_key_q[:60]}…)")
        return ("ℹ️ You already asked this and the knowledge base has not changed. Same answer "
                "below — act on it, or use a DIFFERENT tool if it does not contain what you "
                f"need.\n\n{_prev}")
    """Query Apollo's knowledge base — requirements AND design contracts.

    Mentioning a ticket key (e.g. SCRUM-29) returns that ticket's knowledge; the linked
    design contract "<TICKET>-DESIGN" is included automatically. Falls back to semantic
    search when no key is present.

    Args:
        question: a natural-language question, ideally naming the ticket key.
    """
    from core.tools.knowledge_ops import get_knowledge_from_sql

    keys = _TICKET_RE.findall(question.upper())
    results = []
    seen = set()
    for key in keys:
        # a bare ticket key pulls its requirement + the linked design & deploy records;
        # an explicit suffixed key (…-DESIGN / …-DEPLOY) is looked up as-is.
        variants = (key,) if key.endswith(("-DESIGN", "-DEPLOY")) else (key, f"{key}-DESIGN", f"{key}-DEPLOY")
        for k in variants:
            if k in seen:
                continue
            seen.add(k)
            data = get_knowledge_from_sql(k)
            if data:
                results.append(data.strip())

    if results:
        return _remember(_key_q, "\n---\n".join(results))

    # semantic fallback (best-effort) — ส่ง question_text ด้วยเสมอ: ไม่ส่ง = reranker ไม่ถูกเรียก
    # (SCRUM-53 wiring) แล้วคำถามปลายเปิดของ agent จะเจอคลาส "แพ้ margin บาง" ที่ reranker ปิดไว้
    #
    # ...และต้องผูกโปรเจกต์ด้วย: ด่านกัน key หล่นข้างบนแก้เฉพาะคำถามที่ "มี" key อยู่แล้ว
    # คำถามปลายเปิดที่ไม่มี key เลยยังค้นทั้ง KB รวมกันเป็นกองเดียว — วัดจริง 25 ส.ค. หลังเอา
    # MVPitch เข้ากราฟ: "PktAnchorPair มีฟิลด์อะไร" ตอบด้วย PLRS-88 (สัญญา auth ของลานจอดรถ)
    # และ "hub_bench_enabled อยู่ตารางไหน" ตอบด้วย PLRS-99 — คนละโปรเจกต์ คนละโดเมน
    # ขอบเขตมาจากตั๋วของ run ปัจจุบัน (agent_context) หรือจะสั่งตรงด้วย project= ก็ได้
    # ตั้งใจไม่ fallback กลับไปค้นข้ามโปรเจกต์เมื่อในขอบเขตไม่เจอ: ตอบผิดโปรเจกต์แย่กว่าไม่ตอบ
    try:
        from core.llm_client import get_text_embedding
        from core.tools.neo4j_ops import search_knowledge_graph
        scope = kwargs.get("project") or kwargs.get("project_key")
        if not scope:
            from core.agent_context import get_issue_key
            scope = get_issue_key()
        vec = get_text_embedding(question)
        if vec:
            graph = search_knowledge_graph(vec, top_k=5, question_text=question,
                                           project_key=scope)
            if graph and graph.strip():
                return _remember(_key_q, f"🔎 Relevant context:\n{graph}")
    except Exception as e:
        logger.warning(f"ask_apollo semantic fallback failed: {e}")

    return "❓ No matching knowledge found. Name the ticket key (e.g. SCRUM-29) in your question."
