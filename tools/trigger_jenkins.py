"""Trigger a project's regression job on Jenkins from the command line.

    python -m tools.trigger_jenkins                      # PLRS (Robot): trigger + last build
    python -m tools.trigger_jenkins --job ONODE          # ONODE (Playwright)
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
import urllib.request
from http.cookiejar import CookieJar

BASE = "http://localhost:8080"
# {project prefix: (job, "Trigger builds remotely" token)}. A job-level token is not a secret
# credential — it only queues that one job on localhost. A token set in the Jenkins UI for a new
# job can live in .env as JENKINS_TRIGGER_TOKEN_<PREFIX> instead of here.
JOBS = {
    "PLRS": ("Olympus-PLRS-Regression", "plrs-trigger-7f3a"),
    "ONODE": ("Olympus-ONODE-Regression", "onode-trigger-4c1e"),   # qa repo jenkins/jobs.groovy
}
JOB, TRIGGER_TOKEN = JOBS["PLRS"]


def _opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def last_build(opener):
    with opener.open(f"{BASE}/job/{JOB}/lastBuild/api/json?tree=number,building,result",
                     timeout=15) as r:
        return json.load(r)


def trigger(opener):
    with opener.open(f"{BASE}/crumbIssuer/api/json", timeout=15) as r:
        crumb = json.load(r)
    req = urllib.request.Request(
        f"{BASE}/job/{JOB}/build?token={TRIGGER_TOKEN}", method="POST",
        headers={crumb["crumbRequestField"]: crumb["crumb"]})
    with opener.open(req, timeout=15) as r:
        return r.status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true", help="show last build only")
    parser.add_argument("--job", default="PLRS", help=f"project prefix: {', '.join(JOBS)}")
    args = parser.parse_args()
    global JOB, TRIGGER_TOKEN
    prefix = args.job.upper()
    if prefix not in JOBS:
        print(f"unknown job '{args.job}' — known: {', '.join(JOBS)}")
        return 2
    JOB, TRIGGER_TOKEN = JOBS[prefix]
    TRIGGER_TOKEN = os.getenv(f"JENKINS_TRIGGER_TOKEN_{prefix}") or TRIGGER_TOKEN
    if not args.status and not TRIGGER_TOKEN:
        print(f"{JOB}: no trigger token — set JENKINS_TRIGGER_TOKEN_{prefix} in .env (the job's "
              f"'Trigger builds remotely' token), or press Build in Jenkins")
        return 2

    opener = _opener()
    if not args.status:
        status = trigger(opener)
        print(f"trigger: HTTP {status} ({'queued' if status in (200, 201) else 'UNEXPECTED'})")
    info = last_build(opener)
    state = "RUNNING" if info.get("building") else info.get("result")
    print(f"last build: #{info.get('number')} {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
