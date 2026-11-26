"""Trigger a project's regression job on Jenkins from the command line.

    python -m tools.trigger_jenkins                      # ONODE (Playwright): trigger + last build
    python -m tools.trigger_jenkins --job ONODE          # the same, by name
    python -m tools.trigger_jenkins --job ONODE --status # just show the last build

Why this exists: the job has had a remote-trigger token since the Jenkins bootstrap, but a bare
POST returns 403 — not for permissions, for CSRF ("No valid crumb"). The working ritual is
crumb + the SAME session cookie + the job token, and it was re-derived from scratch once after
being forgotten, so now it is code instead of memory.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

BASE = "http://localhost:8080"
# {project prefix: (job, "Trigger builds remotely" token)}. A job-level token is not a secret
# credential — it only queues that one job on localhost. A token set in the Jenkins UI for a new
# job can live in .env as JENKINS_TRIGGER_TOKEN_<PREFIX> instead of here.
JOBS = {
    "ONODE": ("Olympus-ONODE-Regression", "onode-trigger-4c1e"),   # qa repo jenkins/jobs.groovy
    # every card's k6 budgets on the perf stack, on the host node (jenkins/perf.Jenkinsfile, 21 Nov 2026)
    "ONODE-PERF": ("Olympus-ONODE-Perf", "onode-perf-trigger-7d2a"),
    # endurance + spike from the approved capacity, Sunday 00:xx (core/perf_profiles, 26 Nov 2026)
    "ONODE-PERF-WEEKLY": ("Olympus-ONODE-Perf-Weekly", "onode-perf-weekly-trigger-3b9e"),
}
# PLRS left on 15 Nov 2026 (no longer developed, QA stack shut down, job removed from jobs.groovy)
JOB, TRIGGER_TOKEN = JOBS["ONODE"]


def _opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def last_build(opener, job=None):
    with opener.open(f"{BASE}/job/{job or JOB}/lastBuild/api/json?tree=number,building,result",
                     timeout=15) as r:
        return json.load(r)


def trigger(opener, job=None, token=None):
    with opener.open(f"{BASE}/crumbIssuer/api/json", timeout=15) as r:
        crumb = json.load(r)
    # a job with parameters (SERVICE, PARALLEL_PROCESSES) answers /build with 400 "Nothing is
    # submitted" — /buildWithParameters runs it with the defaults the job declares
    last = None
    for verb in ("build", "buildWithParameters"):
        req = urllib.request.Request(
            f"{BASE}/job/{job or JOB}/{verb}?token={token or TRIGGER_TOKEN}", method="POST",
            headers={crumb["crumbRequestField"]: crumb["crumb"]})
        try:
            with opener.open(req, timeout=15) as r:
                return r.status
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 400:
                raise
    raise last


def token_for(job: str):
    """The trigger token of a job by its NAME: the known table, then JENKINS_TRIGGER_TOKEN_<PREFIX>."""
    for prefix, (name, token) in JOBS.items():
        if name == job:
            return os.getenv(f"JENKINS_TRIGGER_TOKEN_{prefix}") or token
    return None


def queue(job: str, token: str = None) -> int:
    """Queue one build of `job` — what core/ci calls for a project whose ci.kind is jenkins."""
    token = token or token_for(job)
    if not token:
        raise RuntimeError(f"{job}: no trigger token (set it in the job and in jobs.groovy / .env)")
    return trigger(_opener(), job=job, token=token)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true", help="show last build only")
    parser.add_argument("--job", default="ONODE", help=f"project prefix: {', '.join(JOBS)}")
    args = parser.parse_args()
    global JOB, TRIGGER_TOKEN
    prefix = args.job.upper()
    if prefix not in JOBS:
        print(f"unknown job '{args.job}' — known: {', '.join(JOBS)}")
        return 2
    JOB, TRIGGER_TOKEN = JOBS[prefix]
    TRIGGER_TOKEN = os.getenv(f"JENKINS_TRIGGER_TOKEN_{prefix.replace('-', '_')}") or TRIGGER_TOKEN
    if not args.status and not TRIGGER_TOKEN:
        print(f"{JOB}: no trigger token — set JENKINS_TRIGGER_TOKEN_{prefix} in .env (the job's "
              f"'Trigger builds remotely' token), or press Build in Jenkins")
        return 2

    opener = _opener()
    if not args.status:
        status = trigger(opener)
        print(f"trigger: HTTP {status} ({'queued' if status in (200, 201) else 'UNEXPECTED'})")
    try:
        info = last_build(opener)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        print(f"last build: none yet ({JOB} has never run — a queued build appears in a few seconds)")
        return 0
    state = "RUNNING" if info.get("building") else info.get("result")
    print(f"last build: #{info.get('number')} {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
