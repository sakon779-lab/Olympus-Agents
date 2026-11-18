import sys
import subprocess
import os
import logging
import shutil
import re
import time
from core.config import settings
from core.tools.cmd_ops import run_command

logger = logging.getLogger("GitOps")


# ==============================================================================
# 🔇 HELPER: Auth URL helpers (token-in-URL approach, works on Windows)
# ==============================================================================
def _redact(text: str) -> str:
    """Replace GitHub token with *** in log/error output."""
    token = settings.GITHUB_TOKEN
    if token and text:
        return text.replace(token, "***")
    return text


def _get_auth_url(url: str) -> str:
    """Embed token in URL for subprocess use. Logs are redacted by _redact()."""
    token = settings.GITHUB_TOKEN
    if token and "github.com" in url and "https://" in url:
        # Strip any existing token first to avoid doubling
        clean_url = re.sub(r"https://[^@]+@", "https://", url)
        return clean_url.replace("https://", f"https://{token}@", 1)
    return url


def _strip_auth_from_url(url: str) -> str:
    """Remove embedded token from URL for clean comparison."""
    return re.sub(r"https://[^@]+@", "https://", url)


def _pr_states(workspace: str, branch: str):
    """{"OPEN","MERGED","CLOSED"} of the PRs whose head is `branch`; None when GitHub can't be asked.

    A seam on purpose: evals stub it, and a repo that is not on GitHub (a local bare origin, a
    machine without `gh`) answers None — the caller then keeps the ahead-of-base rule alone."""
    # stdin closed: under an MCP server the inherited stdin IS the protocol pipe. Every failure is
    # PRINTED (it lands in the job log): this used to return None silently, and on the PLRS-50 MCP
    # round (2 Nov 2026) the rule quietly fell back and resumed a rejected PR's branch.
    try:
        r = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "all",
                            "--json", "state", "--jq", ".[].state"],
                           cwd=workspace, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as e:
        print(f"⚠️ could not ask GitHub for the PR state of {branch}: {type(e).__name__}: {e}")
        return None
    if r.returncode != 0:
        print(f"⚠️ could not ask GitHub for the PR state of {branch}: gh exit {r.returncode}: "
              f"{_redact((r.stderr or r.stdout or '').strip())[:300]}")
        return None
    return {s.strip().upper() for s in r.stdout.splitlines() if s.strip()}


SWEEP_TTL_S = 900
_SWEPT_REFS: dict = {}     # clone -> when a sweep last fetched ALL its feature branches


def fetch_feature_refs(workspace: str) -> bool:
    """ONE fetch of every feature branch of this clone, for a reader that is about to ask about
    many cards (the contract drift check, a coverage sweep). For SWEEP_TTL_S the per-card lookups
    in THIS process read the refs it brought instead of asking origin once per card.

    18 Nov 2026: the contract drift check asks `contract_from_git` for each of 80 contracts, and
    each call fetched that card's branch pattern — 80 round trips. On a network that reset more
    than half of all new connections (19 s each, then the retries) the check passed its 1800 s
    limit on every KB round and the Jenkins job stayed yellow all night. An agent's round never
    calls this: it must see a branch pushed seconds ago, so its lookup always asks origin."""
    try:
        run_git_cmd('git fetch --quiet --prune origin "+refs/heads/feature/*:refs/remotes/origin/feature/*"',
                    cwd=workspace, timeout=180)
    except Exception:  # noqa: BLE001 — origin did not answer: the per-card lookups ask as before
        return False
    _SWEPT_REFS[os.path.normcase(os.path.abspath(workspace))] = time.time()
    return True


def _resumable_branch(workspace: str, issue_key: str, agent_name: str, base_branch: str):
    """The previous round's branch for this card when it still holds work to continue, else None.

    Every round names its branch feature/<KEY>-<agent>-<job_id>, so a rerun never landed on the
    branch the last round pushed: SCRUM-37 (25 Aug 2026) got 11 branches in one afternoon, and
    its three 'REVISION … on the SAME branch' rounds each started from origin/main without the
    code the reviewer had just accepted. The newest prior branch that is still ahead of the base
    is the one to continue; a branch at 0 ahead (merged, or never pushed anything) is left alone.

    A branch far BEHIND the base (more than OLYMPUS_RESUME_MAX_BEHIND commits, default 30) is
    history, not the last round — resume exists for revision rounds days apart, not to reopen
    work main has moved 73 commits past (PLRS-50's August branches, 2 Nov 2026). This rule needs
    no GitHub, so it holds even when the PR state cannot be asked.

    A branch whose PR was MERGED or CLOSED is finished business too, whatever `ahead` says. A
    squash merge leaves the branch reading "1 ahead" forever: PLRS-50 (1 Nov 2026) would have
    resumed PR #52 — merged three months earlier, 73 commits behind main — and its sibling was
    PR #51, closed as rejected. An OPEN PR, or no PR yet, is work in progress and is resumed.
    When GitHub cannot be asked, the ahead-of-base rule decides alone.
    """
    pattern = f"feature/{issue_key}-{agent_name}-*"
    # --prune is scoped to this refspec: a branch deleted on origin stops being a candidate.
    # A SWEEP that just fetched every feature branch of this clone (fetch_feature_refs) has them
    # already: asking origin again per card is 80 round trips for the contract drift check.
    if time.time() - _SWEPT_REFS.get(os.path.normcase(os.path.abspath(workspace)), 0) > SWEEP_TTL_S:
        run_git_cmd(f'git fetch --quiet --prune origin "+refs/heads/{pattern}:refs/remotes/origin/{pattern}"',
                    cwd=workspace, timeout=120, check=False)
    refs = run_git_cmd(f'git for-each-ref --sort=-committerdate --format="%(refname:short)" '
                       f'"refs/remotes/origin/{pattern}"', cwd=workspace, check=False)
    for ref in [r.strip() for r in str(refs).splitlines() if r.strip()]:
        ahead = run_git_cmd(f"git rev-list --count origin/{base_branch}..{ref}",
                            cwd=workspace, check=False).strip()
        if not (ahead.isdigit() and int(ahead) > 0):
            continue
        branch = ref[len("origin/"):] if ref.startswith("origin/") else ref
        max_behind = int(os.getenv("OLYMPUS_RESUME_MAX_BEHIND", "30") or 30)
        behind = run_git_cmd(f"git rev-list --count {ref}..origin/{base_branch}",
                             cwd=workspace, check=False).strip()
        if behind.isdigit() and int(behind) > max_behind:
            print(f"⏭️ not resuming {branch}: {behind} commits behind origin/{base_branch} "
                  f"(limit {max_behind}) — stale history, not the last round")
            continue
        states = _pr_states(workspace, branch)
        if states and "OPEN" not in states and states & {"MERGED", "CLOSED"}:
            print(f"⏭️ not resuming {branch}: its PR is {'/'.join(sorted(states))}")
            continue
        return branch
    return None


def _unused_branch_name(workspace: str, branch: str) -> str:
    """`branch`, or `branch-r2`, `-r3`… when a PR on that name is already MERGED or CLOSED.

    A fresh branch must not reuse a finished PR's name. Every reader decides "is this branch live
    work?" by its PR state, and the PR state belongs to the NAME: Prometheus's fixed
    feature/<KEY>-hephaestus-design was recreated for ONODE-10's revision under the name of PR #8,
    already merged — so Hephaestus, Athena's amend gate and contract_from_git all skipped it as
    finished, and the revised contract (its modifies.cases and test_layers) reached nobody
    (3 Nov 2026). Unique job ids never collide; only a fixed one can. When GitHub cannot be asked,
    the name is kept — the old behaviour."""
    candidate, n = branch, 1
    while n < 20:
        states = _pr_states(workspace, candidate)
        if not states or "OPEN" in states or not (states & {"MERGED", "CLOSED"}):
            if candidate != branch:
                print(f"🌿 {branch} belongs to a finished PR — this round works on {candidate}")
            return candidate
        n += 1
        candidate = f"{branch}-r{n}"
    return candidate


def _catch_up_with_base(workspace: str, base_branch: str) -> str:
    """Bring a RESUMED branch up to date with origin/<base> by a merge (never a rebase: the
    branch is pushed and its PR is open, so its history must not be rewritten).

    ONODE-12: Artemis resumed a branch cut before the CSV it implements was corrected on main
    (qa#220). His workspace still held the old CSV, so the fidelity gate compared the spec with
    the wrong rows, found nothing, and a stale assertion went green. A conflict is never
    resolved here — the merge is aborted and the agent is told which files collide."""
    behind = run_git_cmd(f"git rev-list --count HEAD..origin/{base_branch}",
                         cwd=workspace, check=False).strip()
    if not behind.isdigit() or int(behind) == 0:
        return ""
    try:
        run_git_cmd(f"git merge --no-edit origin/{base_branch}", cwd=workspace)
        return (f"🔀 Merged {behind} new commit(s) from origin/{base_branch} into this branch — "
                f"files the card depends on (its CSV, its contract) may have changed since the "
                f"last round; read them again before trusting what you wrote then.")
    except Exception:
        conflicts = run_git_cmd("git diff --name-only --diff-filter=U", cwd=workspace,
                                check=False).strip().replace("\n", ", ")
        run_git_cmd("git merge --abort", cwd=workspace, check=False)
        return (f"⚠️ This branch is {behind} commit(s) behind origin/{base_branch} and merging "
                f"them conflicts in: {conflicts or 'unknown files'}. The branch was left as it "
                f"was. Resolve it deliberately (git_pull from {base_branch}) before you rely on "
                f"any file main has changed.")


def _merge_remote_branch(workspace: str, branch: str) -> tuple:
    """Bring the commits origin/<branch> has and this checkout lacks INTO it, by a merge.
    → (state, text): "none" (nothing to bring / no such remote branch) · "merged" (text = what came)
    · "conflict" (the merge was aborted, the branch is as it was; text = the files).

    The card's branch is SHARED: the designer publishes contract revisions onto it while the
    developer's clone sits on the same branch between rounds. ONODE-69 (16 Nov 2026): four revisions
    of the contract were pushed there; the developer's clone resumed "already on the branch", never
    took them, and his next push — a non-fast-forward — was FORCED. Every revision vanished from the
    branch, the PR merged the first draft of the contract over the latest one, and gate 2 then
    refused the delivered CSV for citing obligations "this card's contract does not have"."""
    run_git_cmd(f"git fetch origin {branch}", cwd=workspace, timeout=90, check=False)
    if not run_git_cmd(f"git rev-parse --verify --quiet origin/{branch}", cwd=workspace, check=False).strip():
        return "none", ""
    behind = run_git_cmd(f"git rev-list --count HEAD..origin/{branch}", cwd=workspace, check=False).strip()
    if not behind.isdigit() or int(behind) == 0:
        return "none", ""
    subjects = run_git_cmd(f'git log --format="%an: %s" HEAD..origin/{branch}', cwd=workspace,
                           check=False).strip().splitlines()
    files = run_git_cmd(f"git diff --name-only HEAD...origin/{branch}", cwd=workspace,
                        check=False).strip().replace("\n", ", ")
    what = "; ".join(s.strip()[:110] for s in subjects[:5]) + (f" (+{len(subjects) - 5} more)" if len(subjects) > 5 else "")
    try:
        run_git_cmd(f"git merge --no-edit origin/{branch}", cwd=workspace)
    except Exception:  # noqa: BLE001
        conflicts = run_git_cmd("git diff --name-only --diff-filter=U", cwd=workspace,
                                check=False).strip().replace("\n", ", ")
        run_git_cmd("git merge --abort", cwd=workspace, check=False)
        return "conflict", (f"origin/{branch} has {behind} commit(s) this checkout lacks ({what}) and merging "
                            f"them conflicts in: {conflicts or 'unknown files'}")
    return "merged", (f"{behind} commit(s) that were pushed to this branch by someone else ({what}) — files "
                      f"changed: {files[:400] or 'none'}")


def _declared_checks_note(workspace: str) -> str:
    """One line naming the checks the repo declares in .olympus/gates.json ("" when it declares
    none or the file cannot be read — run_repo_gates is where a broken file is reported).

    Why (15 Nov 2026): the record of what finished rounds did (core/worked) showed Hephaestus
    reading .olympus/gates.json on 22 of 22 ONODE cards and Artemis on 16 of 24 — a turn per
    round to learn the same commands. The workspace is already here; say them once."""
    try:
        from core.tools.repo_gates import load_gates
        gates = load_gates(workspace)
    except Exception:  # noqa: BLE001
        return ""
    if not gates:
        return ""
    parts = []
    for g in gates[:12]:
        cond = [f"only if {g['if_exists']} exists" if g.get("if_exists") else "",
                f"only when the branch touches {g['when_changed']}" if g.get("when_changed") else ""]
        cond = ", ".join(c for c in cond if c)
        parts.append(f"`{g['run']}`" + (f" ({cond})" if cond else ""))
    return "\n📋 Checks this repo declares (.olympus/gates.json): " + " · ".join(parts)


def _resume_brief(workspace: str, branch: str, base_branch: str) -> str:
    """What the agent reads instead of the code it would otherwise rewrite from scratch."""
    # --no-merges: the catch-up merge from base is not work of this card
    log = run_git_cmd(f"git log --oneline --no-decorate --no-merges origin/{base_branch}..HEAD",
                      cwd=workspace, check=False).strip()
    stat = run_git_cmd(f"git diff --stat origin/{base_branch}...HEAD",
                       cwd=workspace, check=False).strip()
    lines = stat.splitlines()
    if len(lines) > 40:
        stat = "\n".join(lines[:40]) + f"\n… ({len(lines) - 40} more lines)"
    n = len(log.splitlines())
    return (f"♻️ RESUMED {branch} — a previous round of this card already pushed {n} commit(s) "
            f"here, and they are checked out now.\n"
            f"Commits so far:\n{log}\n"
            f"Files changed vs origin/{base_branch}:\n{stat}\n"
            f"Continue from this state: read those files before writing, do NOT re-implement what "
            f"is already there, and push to this same branch — an open PR on it updates itself. "
            f"Discarding this work is a human's call (OLYMPUS_FRESH_START=1), not yours.")


def _message_file(text: str) -> str:
    """A commit message or PR body as a UTF-8 file. A multi-line text through `shell=True` on
    Windows is cut at its first newline: every agent PR on 10 Nov 2026 carried only its first
    line (qa#310's body was '## What'; app PR bodies were 10 characters) and every agent commit
    only its subject. A file passes the text whole, quotes and newlines included."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="olympus_msg_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(str(text or ""))
    return path


def _run_args(args: list, cwd: str, timeout: int = 60) -> str:
    """run_git_cmd's twin for an argument LIST (no shell): nothing in an argument is re-parsed."""
    env = os.environ.copy()
    env.update({"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
                "GIT_ASKPASS": "echo", "SSH_ASKPASS": "echo"})
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env, input="", timeout=timeout)
    if r.stdout.strip():
        logger.info(f"   [Git Output]: {_redact(r.stdout.strip()[:200])}...")
    if r.returncode != 0:
        logger.error(f"❌ Command Failed: {_redact(' '.join(str(a) for a in args[:3]))}")
        logger.error(f"   Stderr: {_redact(r.stderr)}")
        raise subprocess.CalledProcessError(r.returncode, " ".join(str(a) for a in args[:3]),
                                            output=r.stdout, stderr=r.stderr)
    return r.stdout


GIT_NET_RETRIES = int(os.getenv("GIT_NET_RETRIES", "3"))
GIT_NET_BACKOFF_S = float(os.getenv("GIT_NET_BACKOFF_S", "3"))
_TRANSPORT = ("connection was reset", "recv failure", "could not resolve host", "failed to connect to",
              "connection timed out", "operation timed out", "the remote end hung up unexpectedly",
              "unexpected disconnect", "early eof", "rpc failed", "ssl_error_syscall", "schannel: failed",
              "gnutls recv error", "openssl ssl_read", "connection refused", "http 502", "http 503", "http 504",
              "error: 502", "error: 503", "error: 504")
_REMOTE_VERBS = (" fetch", " pull", " push", " ls-remote", " clone", " remote update", " remote show")


def transport_failure(stderr) -> bool:
    """The network failed, not git: nothing was decided, so the command may be asked again. An
    auth refusal, a non-fast-forward, a missing ref are ANSWERS and are never retried."""
    low = str(stderr or "").lower()
    if "authentication failed" in low or "permission denied" in low or "non-fast-forward" in low:
        return False
    return any(sig in low for sig in _TRANSPORT)


def _talks_to_remote(command: str) -> bool:
    cmd = " " + str(command or "").lower()
    return any(v + " " in cmd + " " for v in _REMOTE_VERBS)


def run_git_cmd(command: str, cwd: str, timeout: int = 60, check: bool = True) -> str:
    """รัน Git แบบปิดปาก + ปิดหู (No Input) + มีเวลาตาย (Timeout)
    check=False: return stdout silently even on non-zero exit (best-effort commands)."""
    try:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"
        env["GIT_ASKPASS"] = "echo"
        env["SSH_ASKPASS"] = "echo"

        def _once():
            return subprocess.run(
                command,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                env=env,
                input="",
                timeout=timeout
            )

        result = _once()
        # A TRANSPORT failure is asked again; anything git itself says is not. 17 Nov 2026: for
        # hours about every other connection to github.com was reset. Hermes's `git fetch origin
        # main` died on one, the deploy "failed" and the card was told main may be broken; the KB
        # round's coverage check said "could not check". With check=False it is worse: a fetch that
        # failed returns "" and the caller reads stale refs as the truth. Fetching, pushing the
        # same refs and listing are safe to repeat.
        tries = 0
        while (result.returncode != 0 and tries < GIT_NET_RETRIES
               and transport_failure(result.stderr) and _talks_to_remote(command)):
            tries += 1
            logger.warning(f"🌐 git could not reach the remote ({_redact(result.stderr.strip().splitlines()[-1])[:140]}) "
                           f"— trying again ({tries}/{GIT_NET_RETRIES})")
            time.sleep(GIT_NET_BACKOFF_S * tries)
            result = _once()

        if result.stdout.strip():
            logger.info(f"   [Git Output]: {_redact(result.stdout.strip()[:200])}...")

        if result.returncode != 0:
            if check:
                logger.error(f"❌ Git Command Failed: {_redact(command)}")
                logger.error(f"   Stderr: {_redact(result.stderr)}")
                raise subprocess.CalledProcessError(
                    result.returncode, _redact(command),
                    output=_redact(result.stdout), stderr=_redact(result.stderr)
                )
            return result.stdout.strip()

        return result.stdout.strip()

    except subprocess.TimeoutExpired as e:
        logger.error(f"⏰ Git Timeout ({timeout}s): {_redact(command)}")
        logger.error(f"   Stderr (Before kill): {_redact(str(e.stderr))}")
        if os.path.exists(cwd) and "clone" in command:
            shutil.rmtree(cwd, ignore_errors=True)
        raise e
    except Exception as e:
        raise e


def fetch_origin(workspace: str, *refs: str, timeout: int = 120) -> bool:
    """`git fetch --quiet origin [refs…]` in `workspace`, a transport failure asked again
    (run_git_cmd). True = origin answered. The ONE way to refresh refs: nine places ran their own
    `subprocess.run(["git", "fetch", …])` and each read a reset connection as "nothing new"."""
    try:
        run_git_cmd(("git fetch --quiet origin " + " ".join(refs)).strip(), cwd=workspace, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 — the caller decides what stale refs mean for it
        return False


def _get_current_branch() -> str:
    """Helper to get current branch name."""
    try:
        return run_git_cmd("git branch --show-current", cwd=settings.AGENT_WORKSPACE).strip()
    except:
        return None

# ==============================================================================
# 🔧 GIT SETUP
# ==============================================================================
def _unrouted_project(issue_key: str):
    """The project prefix of this card when no DEV_REPO_URL_<PREFIX> exists for it, else None.

    TARGET_REPO_URL falls back to DEV_REPO_URL (the PLRS repo) when a prefix has no repo of its
    own. That fallback is right for a run with no ticket at all, and wrong for a card of a project
    nobody registered: SOB2-4 was a correct key away from being implemented in the parking-lot
    repo, silently. Not knowing which repo is a reason to stop, never to guess one in use."""
    from core.agent_context import get_issue_key
    from core.config import env_value
    from core.ticket_key import TICKET_KEY
    if settings.is_qa_agent:
        return None  # QA agents share QA_REPO_URL by design; no per-project routing to miss
    for key in (get_issue_key(), issue_key):
        m = re.fullmatch(TICKET_KEY, str(key or "").strip().upper())
        if m:
            prefix = m.group(0).split("-")[0]
            return None if env_value(f"DEV_REPO_URL_{prefix}") else prefix
    return None  # no ticket in play (e.g. "design-read") → the default repo is the intended one


def _setup_toolchain(issue_key: str, workspace: str):
    """The running agent's toolchain for this card (core/toolchain.py), None when the agent has
    no stack axis. A bad .olympus/project.json raises ValueError — setup reports it, loudly."""
    try:
        from core.roles import forget_declared, load_role, stack_for
        agent = settings.CURRENT_AGENT_NAME
        if not load_role(agent).stack:
            return None
        forget_declared(issue_key)          # the checkout exists now: read the repo, not the cache
        stack = stack_for(agent, issue_key)
    except (FileNotFoundError, OSError, KeyError):
        return None
    from core.toolchain import load
    return load(agent, stack, workspace)


def git_setup_workspace(issue_key: str, base_branch: str = "main", agent_name: str = "ai-agent",
                        job_id: str = None) -> str:
    unrouted = _unrouted_project(issue_key)
    if unrouted:
        return (f"❌ Error: no repository is configured for project '{unrouted}'. "
                f"Set DEV_REPO_URL_{unrouted}=<git url> in .env (and restart the MCP server). "
                f"Refusing to fall back to the default repo — that is another project's code. "
                f"This is a configuration problem a human must fix; do not retry.")
    remote_url = settings.TARGET_REPO_URL
    auth_url = _get_auth_url(remote_url)
    agent_workspace = settings.AGENT_WORKSPACE

    # ✅ สูตรการตั้งชื่อ Branch
    if job_id:
        feature_branch = f"feature/{issue_key}-{agent_name}-{job_id}"
    else:
        feature_branch = f"feature/{issue_key}-{agent_name}"

    logger.info(f"🔧 Agent '{agent_name}' setup...")
    logger.info(f"🌿 Job ID: {job_id}")
    logger.info(f"   📂 Workspace: {agent_workspace}")
    logger.info(f"   🌿 Target Branch: {feature_branch}")

    try:
        # STEP 0: Zombie Cleanup
        if os.path.exists(agent_workspace):
            git_folder = os.path.join(agent_workspace, ".git")
            if not os.path.exists(git_folder):
                logger.warning(f"⚠️ Corrupt workspace found. Deleting...")
                shutil.rmtree(agent_workspace, ignore_errors=True)

        # STEP 1: Clone or verify existing workspace
        if not os.path.exists(agent_workspace):
            logger.info(f"⬇️ Cloning repository...")
            os.makedirs(agent_workspace, exist_ok=True)
            run_git_cmd(f'git clone --quiet --no-checkout "{auth_url}" .', cwd=agent_workspace)
        else:
            try:
                current_remote = run_git_cmd("git config --get remote.origin.url", cwd=agent_workspace)
                # Compare without tokens to avoid false mismatches when token changes
                if _strip_auth_from_url(current_remote.strip().rstrip("/")) != _strip_auth_from_url(remote_url.strip().rstrip("/")):
                    logger.warning(f"⚠️ Remote URL mismatch. Re-cloning...")
                    shutil.rmtree(agent_workspace, ignore_errors=True)
                    os.makedirs(agent_workspace, exist_ok=True)
                    run_git_cmd(f'git clone --quiet --no-checkout "{auth_url}" .', cwd=agent_workspace)
            except subprocess.CalledProcessError:
                # git config failed → workspace is broken → re-clone
                logger.warning(f"⚠️ Could not read remote config. Re-cloning...")
                shutil.rmtree(agent_workspace, ignore_errors=True)
                os.makedirs(agent_workspace, exist_ok=True)
                run_git_cmd(f'git clone --quiet --no-checkout "{auth_url}" .', cwd=agent_workspace)

        # STEP 1.5: Always update remote URL to current auth token
        # This ensures push/pull work even if token was rotated
        run_git_cmd(f'git remote set-url origin "{auth_url}"', cwd=agent_workspace)

        # Remove any stale http.extraheader (the pre-d4870ca approach) — auth is token-in-URL now.
        #
        # ⚠️ อย่า "แก้กลับ" ไปใช้ -c http.extraheader เพราะดูปลอดภัยกว่า — มันเคยถูกใช้แล้วและพัง:
        # บน Windows การส่ง -c http.extraheader ผ่าน subprocess ที่ shell=True ล้มเงียบเพราะ quoting
        # (d4870ca, 20 พ.ค. 2026) ของที่เปลี่ยนมาใช้คือวิธีที่พิสูจน์แล้วว่าทำงานจริงบนเครื่องนี้
        #
        # ราคาที่จ่ายและรู้ตัว (ตรวจ 22 ต.ค. 2026): token อยู่เป็น plaintext ใน .git/config ของทุก
        # workspace และโผล่ใน `git remote -v` กับข้อความ error ของ git — ชั้น log ปิดด้วย _redact()
        # ซึ่งทดสอบกับ token จริงแล้วครอบทั้ง URL, ข้อความ 403 และ output ของ remote -v
        # ไฟล์เหล่านั้นเป็น local ไม่เคยถูก commit · ถ้าวันหน้าจะเข้มกว่านี้ ทางที่ไม่ย้อนรอยเดิมคือ
        # เขียน extraheader ลง .git/config ถาวรด้วย `git config --local` (ไม่ใช่ -c ต่อคำสั่ง)
        # หรือใช้ credential helper ของ OS — ทั้งสองทางต้องทดสอบบน Windows ก่อน
        run_git_cmd("git config --unset-all http.extraheader", cwd=agent_workspace, check=False)
        logger.info("   [Config] http.extraheader cleared (or not set — OK)")

        # STEP 2: Detect Base Branch (Auto-detect logic)
        logger.info("🕵️ Detecting base branch...")
        try:
            output = run_git_cmd("git remote show origin", cwd=agent_workspace)
            match = re.search(r"HEAD branch:\s+(.*)", output)
            if match:
                base_branch = match.group(1).strip()
        except:
            pass  # ถ้าหาไม่เจอ ใช้ default ที่ส่งมา ("main")

        logger.info(f"✅ Base Branch: {base_branch}")

        # STEP 3: Config User
        run_git_cmd(f'git config user.name "{settings.CURRENT_AGENT_NAME}"', cwd=agent_workspace)
        run_git_cmd('git config user.email "ai@olympus.dev"', cwd=agent_workspace)

        # ---------------------------------------------------------
        # 🚀 OPTIMIZED GIT FLOW
        # ---------------------------------------------------------
        logger.info(f"📡 Fetching latest {base_branch} from remote...")
        run_git_cmd(f"git fetch origin {base_branch}", cwd=agent_workspace)

        # ♻️ RESUME: a prior round of this card that pushed commits is continued, not restarted.
        # The branch keeps its old name so an open PR on it keeps updating. See _resumable_branch.
        resumed = None
        if os.getenv("OLYMPUS_FRESH_START", "").strip().lower() not in ("1", "true", "yes"):
            resumed = _resumable_branch(agent_workspace, issue_key, agent_name, base_branch)
        if resumed:
            logger.info(f"♻️ Resuming {resumed} (ahead of origin/{base_branch}) instead of a fresh {feature_branch}")
            feature_branch = resumed
        else:
            feature_branch = _unused_branch_name(agent_workspace, feature_branch)
        start_point = f"origin/{feature_branch}" if resumed else f"origin/{base_branch}"

        # ถ้าอยู่บน feature branch นี้อยู่แล้ว (re-call กลางงาน) → ไม่ reset
        try:
            current_branch = run_git_cmd("git branch --show-current", cwd=agent_workspace).strip()
        except Exception:
            current_branch = ""

        # A NEW round on the branch the workspace is already on starts from what was COMMITTED,
        # not from a previous round's half-written leftovers. ONODE-29 r25 (7 Nov 2026): r24 ended
        # BLOCKED with a truncated spec in the working tree (-241 lines, uncommitted); r25 resumed
        # the same branch, "already on it, skipping reset", read the broken file, concluded six
        # tests were missing and spent the round rewriting a suite that passed at HEAD. The job id
        # tells a re-call mid-round (same job: leave everything) from a new round (stash, reset).
        marker = os.path.join(agent_workspace, ".git", "olympus_job")
        try:
            last_job = open(marker, encoding="utf-8").read().strip() if os.path.exists(marker) else ""
        except OSError:
            last_job = ""
        new_round = bool(job_id) and last_job != str(job_id)
        leftovers_note = ""
        if current_branch == feature_branch and new_round:
            dirty = str(run_git_cmd("git status --porcelain", cwd=agent_workspace, check=False) or "").rstrip()
            if dirty and not dirty.startswith("fatal"):
                stash_name = f"auto/{feature_branch}/{int(time.time())}-previous-round"
                run_git_cmd(f'git stash push -u -m "{stash_name}"', cwd=agent_workspace, check=False)
                files = [ln[3:].strip() for ln in dirty.splitlines() if ln.strip()][:8]  # "XY path": never strip the X
                leftovers_note = (f"📦 A previous round left UNCOMMITTED changes ({', '.join(files)}); they are "
                                  f"stashed as '{stash_name}' (a person can recover them: git stash list). This "
                                  f"round starts from the last commit on the branch.")
                logger.info(leftovers_note)
        if current_branch == feature_branch:
            logger.info(f"✅ Already on {feature_branch}, skipping branch reset")
        else:
            # Clear leftover state from a PRIOR run before switching, so the checkout can't abort
            # with "untracked working tree files would be overwritten" (an earlier run wrote a file
            # that later arrived on origin/main; git refused, and the agent misread it as auth).
            #
            # STASH, NEVER DISCARD. This used to `reset --hard` + `clean -fd` on the reasoning that
            # "the workspace always resets to origin/<base>, so nothing here is precious". That
            # stopped being true the moment a round could END with uncommitted work: PLRS-86 hit
            # max_steps with its models/routes/templates/tests written but not committed, the next
            # round started, and the clean destroyed all of it with no way back. A run that ends
            # badly still leaves work worth reading, and whoever starts the next run — an agent or
            # a person — should not have to remember that.
            stash_name = f"auto/{feature_branch}/{int(time.time())}"
            logger.info(f"📦 Stashing any uncommitted work as '{stash_name}' before switching "
                        f"(recover with: git stash list / git stash apply <ref>)")
            # -u includes untracked files; ignored files (.venv) stay put.
            run_git_cmd(f'git stash push -u -m "{stash_name}"', cwd=agent_workspace, check=False)
            # Anything the stash could not take (e.g. a path git considers unmergeable) is cleared
            # so the checkout below still succeeds — but the stash above already holds the content.
            run_git_cmd("git clean -fd -e .venv", cwd=agent_workspace, check=False)
            logger.info(f"🌿 Creating/Resetting {feature_branch} from {start_point}")
            run_git_cmd(f"git checkout -B {feature_branch} {start_point}", cwd=agent_workspace)
        catch_up = _catch_up_with_base(agent_workspace, base_branch) if resumed else ""
        # …and with the branch's OWN remote: what was pushed to it since this clone last looked
        # (the designer's contract revision). Without it the clone works from a stale contract and
        # its next push is a non-fast-forward.
        if resumed:
            state, text = _merge_remote_branch(agent_workspace, feature_branch)
            if state == "merged":
                catch_up = (f"🔀 Merged {text}. Read the contract again (.olympus/contracts/) before trusting "
                            f"what you knew of it last round.\n" + catch_up).strip()
            elif state == "conflict":
                catch_up = (f"⚠️ {text}. The branch was left as it was — resolve it (git_pull) BEFORE you "
                            f"write anything: a push from here would be refused.\n" + catch_up).strip()
        # ---------------------------------------------------------

        # =========================================================
        # 🆕 SYSTEM: Auto-Create Venv
        # =========================================================
        venv_path = os.path.join(agent_workspace, ".venv")
        # the stack's toolchain (core/toolchain.py): which tool-made dirs to hide from git, what
        # to run after checkout. A stack that declares its local_dirs without .venv/ (node-ts)
        # gets no virtualenv — it has nothing to put in one.
        toolchain = _setup_toolchain(issue_key, agent_workspace)
        want_venv = not (toolchain and "local_dirs" in toolchain.origin
                         and ".venv/" not in toolchain.local_dirs)
        local_dirs = list(dict.fromkeys([".venv/"] + list(toolchain.local_dirs if toolchain else [])))

        # The .venv is ours, not the repo's: a non-Python repo (SOB2, Godot) has no .gitignore
        # entry for it, so it showed up as untracked, the dirty-workspace gate demanded a commit,
        # and `git add .` would have shipped a whole virtualenv into the game. .git/info/exclude
        # ignores it locally without touching any file the repo tracks. Same for the stack's
        # other tool-made dirs (node_modules/).
        try:
            exclude = os.path.join(agent_workspace, ".git", "info", "exclude")
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            existing = open(exclude, encoding="utf-8").read() if os.path.exists(exclude) else ""
            missing = [d for d in local_dirs if d not in existing.split()]
            if missing:
                with open(exclude, "a", encoding="utf-8") as f:
                    f.write(("" if existing.endswith("\n") or not existing else "\n")
                            + "".join(d + "\n" for d in missing))
        except OSError as e:
            logger.warning(f"⚠️ could not add {local_dirs} to .git/info/exclude: {e}")

        if want_venv and not os.path.exists(venv_path):
            logger.info(f"📦 Creating virtual environment...")
            create_cmd = f'"{sys.executable}" -m venv .venv'
            result = run_command(create_cmd, cwd=agent_workspace, timeout=300)

            if "Success" in result:
                if os.name == 'nt':
                    try:
                        pip_ini_path = os.path.join(venv_path, "pip.ini")
                        with open(pip_ini_path, "w") as f:
                            f.write("[global]\nuser = false\n")
                    except:
                        pass

        # ✅ STEP 5: Auto-Install Dependencies
        req_file = os.path.join(agent_workspace, "requirements.txt")
        if os.path.exists(req_file):
            logger.info(f"📦 Installing dependencies...")
            if os.name == 'nt':
                pip_cmd = os.path.join(agent_workspace, ".venv", "Scripts", "pip.exe")
            else:
                pip_cmd = os.path.join(agent_workspace, ".venv", "bin", "pip")

            install_cmd = f'"{pip_cmd}" install --no-cache-dir -r requirements.txt'
            run_command(install_cmd, cwd=agent_workspace, timeout=600)

        # ✅ STEP 5b: the stack's own setup (npm install, …) — declared, never guessed here.
        # A failure does not stop setup (the agent may be able to fix it) but it is reported.
        setup_notes = []
        for cmd in (toolchain.setup if toolchain else []):
            logger.info(f"📦 Setup ({toolchain.stack}): {cmd}")
            out = run_command(cmd, cwd=agent_workspace, timeout=900)
            if str(out).strip().startswith("❌"):
                setup_notes.append(f"⚠️ setup `{cmd}` failed:\n{str(out)[-800:]}")

        # ==========================================
        # 🧹 PREPARE TMP DIRECTORY (Scratchpad)
        # ==========================================
        # เคลียร์เฉพาะของที่ agent ทิ้งไว้ — ห้ามแตะไฟล์ที่ repo track ไว้ใน tmp/
        # (บทเรียน SCRUM-37: rmtree ทั้งโฟลเดอร์ลบ `tmp/specs.md` ที่ SCRUM-29 commit ไว้ทุกครั้ง
        # แล้วโผล่เป็น "deleted file" ใน diff — gate 3 ปฏิเสธงานที่ถูกต้องสองรอบติดเพราะ
        # ลบไฟล์นอกขอบเขตการ์ด ทั้งที่ agent ไม่ได้เป็นคนลบ ตัว setup ของเราเองลบ)
        tmp_dir = os.path.join(agent_workspace, "tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        # git clean -fdx = ลบเฉพาะ untracked/ignored — ไฟล์ที่ track อยู่รอดเสมอ
        clean = run_command("git clean -fdx tmp", cwd=agent_workspace, timeout=60)
        if isinstance(clean, str) and clean.strip().startswith("❌"):
            # repo อ่านสถานะไม่ได้ → เก็บกวาดมือ แต่ยังต้องเว้นไฟล์ที่ track
            tracked = run_command("git ls-files tmp", cwd=agent_workspace, timeout=60)
            keep = {os.path.normcase(os.path.normpath(os.path.join(agent_workspace, p.strip())))
                    for p in str(tracked).splitlines() if p.strip()}
            for root, dirs, files in os.walk(tmp_dir, topdown=False):
                for f in files:
                    full = os.path.join(root, f)
                    if os.path.normcase(os.path.normpath(full)) not in keep:
                        try:
                            os.remove(full)
                        except OSError:
                            pass
                if root != tmp_dir and not os.listdir(root):
                    try:
                        os.rmdir(root)
                    except OSError:
                        pass

        ready = (f"✅ Workspace Ready!\n"
                 f"📂 Location: {agent_workspace}\n"
                 f"🌿 Branch: {feature_branch} (Based on {start_point})\n"
                 + (f"📦 Venv: Configured" if want_venv else
                    f"📦 Setup: {', '.join(toolchain.setup) or 'nothing declared'}"))
        if setup_notes:
            ready += "\n" + "\n".join(setup_notes)
        ready += _declared_checks_note(agent_workspace)
        if leftovers_note:
            ready += "\n" + leftovers_note
        if job_id:
            try:
                with open(marker, "w", encoding="utf-8") as f:
                    f.write(str(job_id))
            except OSError:
                pass
        if resumed:
            ready += "\n\n" + _resume_brief(agent_workspace, feature_branch, base_branch)
            if catch_up:
                ready += "\n" + catch_up
        return ready

    except Exception as e:
        logger.error(f"❌ Git Setup Error: {e}")
        return f"❌ Error: {e}"

# ==============================================================================
# 📝 OTHER GIT OPERATIONS
# ==============================================================================
def with_card_key(message: str, key: str = None) -> str:
    """The commit subject names the round's card (tool.commit_names_card, 13 Nov 2026): the KB links
    code to cards from `git blame` + the commit subject (core.commit_links), so a commit that does not
    name its card leaves its code to the AI mapper's guess. The agents wrote `ONODE-53: …` by habit;
    now a subject without THIS round's key gets `<KEY>: ` in front. No key known = unchanged."""
    from core.commit_links import subject_keys
    if key is None:
        from core.agent_context import get_issue_key
        key = get_issue_key()
    key = str(key or "").strip().upper()
    text = str(message or "")
    if not key:
        return text
    subject, _, rest = text.partition("\n")
    if key in subject_keys(subject):
        return text
    return f"{key}: {subject}" + (f"\n{rest}" if rest else "")


def git_commit(message: str) -> str:
    workspace = settings.AGENT_WORKSPACE
    message = with_card_key(message)
    try:
        status = run_git_cmd("git status --porcelain", cwd=workspace)
        if not status:
            return "⚠️ Nothing to commit."

        run_git_cmd("git add .", cwd=workspace)
        # 🛡️ The design contract is Prometheus's (he commits it through commit_and_push_paths,
        # never through here). ONODE-12: Themis gate 3 said the diff "only touched contract
        # files", Hephaestus answered by restoring the contract to origin/main's copy — which
        # deleted the schema_changes the whole round existed for — and the PR merged that way, so
        # the deploy applied nothing. A developer changing the spec he is built against is never
        # a fix; he raises it and the designer revises.
        from core.contract_store import contract_dir_rel
        cdir = contract_dir_rel()
        staged = run_git_cmd("git diff --cached --name-only", cwd=workspace, check=False)
        touched = [p for p in staged.splitlines() if p.strip().replace("\\", "/").startswith(cdir + "/")]
        if touched:
            run_git_cmd(f'git reset -q -- "{cdir}"', cwd=workspace, check=False)
            return ("❌ Commit Refused: the design contract is not yours to change — "
                    f"{', '.join(touched[:4])} belong to Prometheus (tool.contract_read_only). Undo "
                    f'your edit with `git checkout HEAD -- "{cdir}"` and build to the contract as '
                    "it is. If the contract itself is wrong, say so in task_complete — the "
                    "designer revises it.")
        # 🛡️ A visual baseline a PERSON approved is not re-drawn by the agent whose test it judges
        # (tool.visual_baseline_immutable, 5 Nov 2026): a NEW baseline may be proposed (added, for
        # the PR's reviewer), a MODIFIED one is refused — `python -m tools.visual_approve` is the
        # human's act. A test that repaints its own reference proves nothing.
        from core.visual import baseline_dirs
        bdirs = baseline_dirs(workspace)
        if bdirs:
            status_lines = run_git_cmd("git diff --cached --name-status", cwd=workspace, check=False)
            modified = [ln.split("\t", 1)[1] for ln in status_lines.splitlines()
                        if ln[:1] in ("M", "D") and "\t" in ln
                        and any(ln.split("\t", 1)[1].replace("\\", "/").startswith(b + "/") for b in bdirs)]
            if modified:
                for p in modified:
                    run_git_cmd(f'git reset -q -- "{p}"', cwd=workspace, check=False)
                    run_git_cmd(f'git checkout HEAD -- "{p}"', cwd=workspace, check=False)
                return ("❌ Commit Refused: an approved visual baseline is not yours to change — "
                        f"{', '.join(modified[:4])} (tool.visual_baseline_immutable). The picture a "
                        "person approved stays; if the screen changed on purpose, say so in "
                        "task_complete and a person accepts the new picture with "
                        "`python -m tools.visual_approve <repo> --replace <name>`. Your other changes "
                        "are still staged — commit again.")
        _mf = _message_file(message)
        try:
            _run_args(["git", "commit", "-F", _mf], cwd=workspace)
        finally:
            try:
                os.remove(_mf)
            except OSError:
                pass
        return f"✅ Committed: {message}"
    except Exception as e:
        return f"❌ Commit Failed: {e}"


def git_push(branch_name: str = None) -> str:
    """
    Push to remote.
    🤖 SMART: Auto-detects branch if None. Handles Force Push for feature branches.
    Remote URL already contains auth token (set by git_setup_workspace).
    """
    workspace = settings.AGENT_WORKSPACE

    # ✅ 1. Auto-Detect Branch
    if not branch_name:
        branch_name = _get_current_branch()
        if not branch_name:
            return "❌ Error: Could not detect current branch. Please provide branch_name."

    # 🛡️ 1.5 กัน push branch เปล่า: เคยมี agent save ไฟล์แล้วข้าม git_commit → push สำเร็จแบบหลอก
    # (branch ว่าง) → create_pr ตายด้วย "No commits between ..." วนจน max steps
    try:
        dirty = run_git_cmd("git status --porcelain", cwd=workspace).strip()
    except Exception:
        dirty = ""
    if dirty:
        return ("❌ Push Aborted: You have UNCOMMITTED changes:\n"
                f"{dirty[:400]}\n"
                "👉 Call git_commit(message) FIRST, then git_push again.")

    # 2. Safety Check
    is_protected = branch_name in ["main", "master", "production"]

    # 🛡️ 2.5 agent ห้าม push โปรเทกต์ branch ตรงๆ ทุกกรณี — งานต้องไปเป็น PR เท่านั้น
    # (เคยเกิด: workspace ค้างอยู่บน main → agent commit+push ลง main ตรง CSV เลยข้าม review,
    #  PLRS-15 2026-07-29)
    if is_protected:
        return (f"❌ Push Aborted: direct push to '{branch_name}' is NOT allowed. "
                "Your work must go through a Pull Request: switch to a feature branch "
                "(git_setup_workspace creates one), git_commit there, git_push, then create_pr.")

    # 3. Try Standard Push
    try:
        result = run_git_cmd(f"git push -u origin {branch_name}", cwd=workspace)

        if "ERROR_NON_FAST_FORWARD" in result:
            raise subprocess.CalledProcessError(1, "git push", output=result, stderr=result)

        return f"✅ Push Success: {branch_name}"

    except subprocess.CalledProcessError as e:
        # 4. Handle Non-Fast-Forward (Force Push)
        err_msg = e.stderr.lower() if e.stderr else ""
        if "non-fast-forward" in err_msg or "fetch first" in err_msg:

            if is_protected:
                return f"❌ Push Failed: Remote is ahead. Please 'git_pull' first. (Force push blocked on {branch_name})"

            # NEVER FORCED. This used to `git push -f`: nothing in Olympus rewrites a pushed branch
            # (catching up with main is a merge), so a non-fast-forward always means origin holds
            # commits this clone lacks — somebody else's. On ONODE-69 they were the designer's four
            # contract revisions, and the force push erased them (see _merge_remote_branch). Only a
            # person's explicit fresh start discards what is on origin.
            if os.getenv("OLYMPUS_FRESH_START") == "1":
                logger.warning(f"⚠️ Non-fast-forward and OLYMPUS_FRESH_START=1 — force pushing {branch_name}")
                try:
                    run_git_cmd(f"git push -f -u origin {branch_name}", cwd=workspace)
                    return f"✅ Push Success (Forced, fresh start): {branch_name} updated."
                except Exception as fe:
                    return f"❌ Force Push Failed: {fe}"
            state, text = _merge_remote_branch(workspace, branch_name)
            if state == "conflict":
                return (f"❌ Push Failed: {text}. NOTHING was pushed and nothing on origin was overwritten. "
                        f"Take them in deliberately: git_pull, resolve the conflict in those files, git_commit, "
                        f"git_push again.")
            if state == "none":
                return f"❌ Push Error: origin refused the push as non-fast-forward and no newer commit could be read from origin/{branch_name}: {e}"
            try:
                run_git_cmd(f"git push -u origin {branch_name}", cwd=workspace)
            except Exception as pe:  # noqa: BLE001
                return f"❌ Push Error after merging origin/{branch_name}: {pe}"
            logger.warning(f"🔀 push of {branch_name}: merged {text}")
            return (f"✅ Push Success: {branch_name} — after merging {text}. Those files are now in your "
                    f"workspace as origin had them: read the contract again before you finish, and run the "
                    f"project's tests once more.")

        return f"❌ Push Error: {e}"
    except Exception as e:
        return f"❌ Push Error: {e}"


def commit_and_push_paths(workspace: str, rel_paths, message: str) -> str:
    """Stage ONLY `rel_paths`, commit when anything changed, push the current branch.

    Written for Prometheus publishing a design contract into the project repo: `git_commit`
    stages everything (`git add .`), which on a clone that a prior round left dirty would ship
    whatever was lying around next to the contract. A non-fast-forward push is rebased, never
    forced — the branch is shared with Hephaestus, whose commits must survive a design revision.
    Protected branches are refused for the same reason git_push refuses them."""
    try:
        branch = run_git_cmd("git branch --show-current", cwd=workspace, check=False).strip()
        if not branch:
            return "❌ Push Aborted: workspace is not on a branch (detached HEAD)."
        if branch in ("main", "master", "production"):
            return (f"❌ Push Aborted: direct push to '{branch}' is NOT allowed — "
                    f"git_setup_workspace(<ticket>) first so the contract rides a feature branch.")
        rels = [str(p).replace("\\", "/") for p in rel_paths if str(p).strip()]
        if not rels:
            return "❌ Nothing to stage."
        run_git_cmd("git add -- " + " ".join(f'"{p}"' for p in rels), cwd=workspace)
        staged = run_git_cmd("git diff --cached --name-only", cwd=workspace, check=False).strip()
        committed = False
        if staged:
            _mf = _message_file(message)
            try:
                _run_args(["git", "commit", "-F", _mf], cwd=workspace)
            finally:
                try:
                    os.remove(_mf)
                except OSError:
                    pass
            committed = True
        try:
            run_git_cmd(f"git push -u origin {branch}", cwd=workspace, timeout=120)
        except subprocess.CalledProcessError as e:
            err = (str(e.stderr or "") + " " + str(e.output or "")).lower()
            if not any(s in err for s in ("non-fast-forward", "fetch first", "rejected")):
                raise
            logger.warning(f"⚠️ origin/{branch} moved (someone pushed) — rebasing, never forcing")
            run_git_cmd(f"git pull --rebase origin {branch}", cwd=workspace, timeout=120)
            run_git_cmd(f"git push -u origin {branch}", cwd=workspace, timeout=120)
        what = "committed and pushed" if committed else "already committed; pushed"
        return f"✅ {what} to origin/{branch}: {', '.join(rels)}"
    except Exception as e:  # noqa: BLE001
        return f"❌ Commit/Push Failed: {_redact(str(e))}"


def git_pull(branch_name: str = None) -> str:
    workspace = settings.AGENT_WORKSPACE
    try:
        if not branch_name:
            branch_name = run_git_cmd("git branch --show-current", cwd=workspace)

        # A branch git_setup_workspace just created has no counterpart on origin yet, so pulling
        # it can only fail — and the raw "couldn't find remote ref" reads like something to retry.
        # PLRS-99's Athena retried it fifteen times and hit max_steps with the CSV never written.
        # Nothing is out of date when there is nothing to be out of date with: say so and move on.
        remote_ref = ""
        try:
            remote_ref = run_git_cmd(f"git ls-remote --heads origin {branch_name}",
                                     cwd=workspace).strip()
        except Exception:
            pass  # ls-remote itself failing is not a reason to skip the pull — try it for real
        if not remote_ref:
            return (f"✅ Nothing to pull: branch '{branch_name}' does not exist on origin yet — it "
                    f"is local-only until your first push. This is NORMAL and is not an error to "
                    f"retry. Carry on with the actual work.")

        run_git_cmd(f"git pull origin {branch_name} --no-rebase", cwd=workspace)
        return f"✅ Pull Success"
    except Exception as e:
        return f"❌ Pull Error: {e}"


def create_pr(title: str, body: str = "Automated PR by Hephaestus", base_branch: str = "main",
              head_branch: str = None) -> str:
    """
    Creates a Pull Request using GitHub CLI (gh).
    Supports defining base_branch and head_branch explicitly.
    """
    workspace = settings.AGENT_WORKSPACE
    try:
        if not shutil.which("gh"):
            return "❌ Error: GitHub CLI ('gh') is not installed."

        if not head_branch:
            head_branch = run_git_cmd("git branch --show-current", cwd=workspace).strip()

        # 🛡️ Pre-check: branch ต้องมี commit เทียบ base ก่อน (กัน "No commits between" วนตาย)
        try:
            ahead = run_git_cmd(f"git log --oneline origin/{base_branch}..HEAD", cwd=workspace).strip()
        except Exception:
            ahead = "unknown"
        if ahead == "":
            try:
                dirty = run_git_cmd("git status --porcelain", cwd=workspace).strip()
            except Exception:
                dirty = ""
            hint = ("You have UNCOMMITTED changes — call git_commit(message) first, then git_push, then create_pr."
                    if dirty else
                    "Make/commit your changes first (git_commit), then git_push, then create_pr.")
            return f"❌ PR Error: Branch '{head_branch}' has NO commits ahead of {base_branch}. {hint}"

        logger.info(f"🔀 Creating PR: {head_branch} -> {base_branch}")
        _bf = _message_file(body)
        try:
            output = _run_args(["gh", "pr", "create", "--title", str(title or "").strip(), "--body-file", _bf,
                                "--head", head_branch, "--base", base_branch], cwd=workspace, timeout=90).strip()
        finally:
            try:
                os.remove(_bf)
            except OSError:
                pass

        return f"✅ PR Created: {output}"

    except subprocess.CalledProcessError as e:
        # str(CalledProcessError) ไม่มี stderr — ต้องรวมเองไม่งั้น agent เห็นแค่ "exit status 1"
        detail = f"{e.output or ''} {e.stderr or ''}".strip()
        error_msg = f"{e} {detail}".lower()
        if "already exists" in error_msg:
            return f"✅ PR already exists for this branch — nothing to create, the goal (an open PR) is met."
        if "no commits between" in error_msg:
            return (f"❌ PR Error: No commits between {base_branch} and {head_branch}. "
                    f"Call git_commit(message) first, then git_push, then create_pr.")
        return f"❌ PR Error: {e}. Details: {detail[:300]}"
    except Exception as e:
        error_msg = str(e).lower()
        if "already exists" in error_msg:
            return f"✅ PR already exists for this branch — nothing to create, the goal (an open PR) is met."
        return f"❌ PR Error: {e}"


def git_refresh_auth() -> str:
    """Re-apply current token to remote URL (use after token rotation or auth errors)."""
    workspace = settings.AGENT_WORKSPACE
    try:
        remote_url = settings.TARGET_REPO_URL
        auth_url = _get_auth_url(remote_url)
        run_git_cmd(f'git remote set-url origin "{auth_url}"', cwd=workspace)
        run_git_cmd("git config --unset-all http.extraheader", cwd=workspace, check=False)
        logger.info("   [Config] http.extraheader cleared (or not set — OK)")
        return "✅ Auth refreshed — remote URL updated with current token."
    except Exception as e:
        return f"❌ Auth refresh failed: {e}"
