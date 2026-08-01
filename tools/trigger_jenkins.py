"""Trigger the Olympus-PLRS-Regression Jenkins job from the command line.

    python -m tools.trigger_jenkins            # trigger + print the queued/last build
    python -m tools.trigger_jenkins --status   # just show the last build

Why this exists: the job has had a remote-trigger token since the Jenkins bootstrap, but a bare
POST returns 403 — not for permissions, for CSRF ("No valid crumb"). The working ritual is
crumb + the SAME session cookie + the job token, and it was re-derived from scratch once after
being forgotten, so now it is code instead of memory.
"""
import argparse
import json
import sys
import urllib.request
from http.cookiejar import CookieJar

BASE = "http://localhost:8080"
JOB = "Olympus-PLRS-Regression"
TRIGGER_TOKEN = "plrs-trigger-7f3a"     # job-level "Trigger builds remotely" token, not a secret
                                        # credential — it only queues this one job on localhost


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
    args = parser.parse_args()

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
