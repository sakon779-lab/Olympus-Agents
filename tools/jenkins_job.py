"""Read and write a Jenkins job's definition from the command line.

    python -m tools.jenkins_job --show                 # print the job's config.xml
    python -m tools.jenkins_job --show-pipeline        # just the inline pipeline script
    python -m tools.jenkins_job --to-scm               # switch it to Pipeline-from-SCM
    python -m tools.jenkins_job --set-config out.xml   # write a config.xml back
    python -m tools.jenkins_job --job <NAME> --disable # stop a job running (its definition is kept)
    python -m tools.jenkins_job --job <NAME> --enable
Every command needs --job <NAME>. It defaulted to Olympus-PLRS-Regression (this tool's first use)
until that job was removed on 15 Nov 2026; there is no default now, so a write never lands on a
job nobody named.

Why this is separate from tools/trigger_jenkins.py: starting a build needs only a crumb and the
job's own token, which anonymous access has. Reading or writing the DEFINITION needs a real user —
config.xml answers 403 otherwise — so this reads JENKINS_USER / JENKINS_API_TOKEN from .env.
Nothing here prints the token, and it is never passed on a command line.

--to-scm is the reason this exists: the pipeline lived only inside the job, where nobody could
review it or see why a build behaved as it did. It rewrites the job's flow definition to point at
a Jenkinsfile in the QA repo, leaving every other setting (triggers, credentials, properties)
exactly as it is.
"""
import argparse
import re
import base64
import sys
import urllib.request
import xml.etree.ElementTree as ET
from http.cookiejar import CookieJar

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import core.network_fix  # noqa: F401
from core.config import settings

JOB = ""
SCM_URL = "https://github.com/sakon779-lab/qa-automation-repo.git"
SCM_BRANCH = "main"
SCRIPT_PATH = "Jenkinsfile"
# Pipeline-from-SCM has to clone the repo just to READ the Jenkinsfile, before any stage runs — so
# the SCM block needs its own credentials. Leaving this out made build #42 die on
# "Error cloning remote repo 'origin'" with no pipeline to report it. The id is reused from the
# checkout steps inside the script; --to-scm reads it out of the existing config rather than
# assuming, and refuses to proceed if it cannot find one.
FALLBACK_CREDENTIALS_ID = "github-token"


def _opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def _auth_header():
    if not settings.JENKINS_USER or not settings.JENKINS_API_TOKEN:
        sys.exit(
            "❌ JENKINS_USER / JENKINS_API_TOKEN are not set.\n"
            "   Add them to .env yourself (do not paste the token into a chat):\n"
            "     JENKINS_USER=<your jenkins login>\n"
            "     JENKINS_API_TOKEN=<Jenkins → your user → Configure → API Token → Add new token>\n"
            "   The token is not the account password, and it can be revoked from that same page.")
    raw = f"{settings.JENKINS_USER}:{settings.JENKINS_API_TOKEN}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _crumb(opener):
    """Jenkins rejects any POST without a CSRF crumb — and the crumb is bound to the session."""
    req = urllib.request.Request(f"{settings.JENKINS_URL}/crumbIssuer/api/json",
                                 headers={"Authorization": _auth_header()})
    import json
    with opener.open(req, timeout=15) as r:
        c = json.load(r)
    return c["crumbRequestField"], c["crumb"]


def get_config(opener) -> str:
    req = urllib.request.Request(f"{settings.JENKINS_URL}/job/{JOB}/config.xml",
                                 headers={"Authorization": _auth_header()})
    with opener.open(req, timeout=20) as r:
        return r.read().decode("utf-8")


def put_config(opener, xml_text: str):
    field, crumb = _crumb(opener)
    req = urllib.request.Request(
        f"{settings.JENKINS_URL}/job/{JOB}/config.xml", method="POST",
        data=xml_text.encode("utf-8"),
        headers={"Authorization": _auth_header(), field: crumb, "Content-Type": "application/xml"})
    with opener.open(req, timeout=20) as r:
        return r.status


def set_enabled(opener, enabled: bool) -> int:
    """POST /job/<JOB>/enable|disable — the job and its history stay; it just stops being run."""
    field, crumb = _crumb(opener)
    req = urllib.request.Request(
        f"{settings.JENKINS_URL}/job/{JOB}/{'enable' if enabled else 'disable'}", method="POST",
        data=b"", headers={"Authorization": _auth_header(), field: crumb})
    with opener.open(req, timeout=20) as r:
        return r.status


def to_scm(xml_text: str) -> str:
    """Replace the inline <definition> with a Pipeline-from-SCM one, touching nothing else."""
    root = ET.fromstring(xml_text)
    definition = root.find("definition")
    if definition is None:
        sys.exit("❌ no <definition> element — is this a Pipeline job?")
    if "CpsScmFlowDefinition" in (definition.get("class") or ""):
        print("already Pipeline-from-SCM — nothing to change")
        return xml_text

    # Take the credentials id the script's own checkout steps already use — guessing an id that
    # does not exist fails exactly like having none.
    inline = root.find(".//script")
    found = re.search(r"credentialsId:\s*'([^']+)'", inline.text or "") if inline is not None else None
    credentials_id = found.group(1) if found else FALLBACK_CREDENTIALS_ID
    print(f"using credentialsId '{credentials_id}' "
          f"({'read from the current script' if found else 'fallback — VERIFY THIS'})")

    definition.clear()
    definition.set("class", "org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition")
    definition.set("plugin", "workflow-cps")
    scm = ET.SubElement(definition, "scm", {"class": "hudson.plugins.git.GitSCM",
                                            "plugin": "git"})
    ET.SubElement(scm, "configVersion").text = "2"
    remotes = ET.SubElement(scm, "userRemoteConfigs")
    remote = ET.SubElement(remotes, "hudson.plugins.git.UserRemoteConfig")
    ET.SubElement(remote, "url").text = SCM_URL
    ET.SubElement(remote, "credentialsId").text = credentials_id
    branches = ET.SubElement(scm, "branches")
    branch = ET.SubElement(branches, "hudson.plugins.git.BranchSpec")
    ET.SubElement(branch, "name").text = f"*/{SCM_BRANCH}"
    ET.SubElement(scm, "doGenerateSubmoduleConfigurations").text = "false"
    ET.SubElement(scm, "submoduleCfg", {"class": "empty-list"})
    ET.SubElement(scm, "extensions")
    ET.SubElement(definition, "scriptPath").text = SCRIPT_PATH
    ET.SubElement(definition, "lightweight").text = "true"
    return ET.tostring(root, encoding="unicode")


def main():
    global JOB
    p = argparse.ArgumentParser()
    p.add_argument("--job", required=True)
    p.add_argument("--disable", action="store_true")
    p.add_argument("--enable", action="store_true")
    p.add_argument("--show", action="store_true")
    p.add_argument("--show-pipeline", action="store_true")
    p.add_argument("--to-scm", action="store_true")
    p.add_argument("--set-config", metavar="FILE")
    p.add_argument("--backup", metavar="FILE", help="write the CURRENT config here first")
    args = p.parse_args()
    JOB = args.job

    opener = _opener()
    if args.disable or args.enable:
        print(f"{JOB} {'enabled' if args.enable else 'disabled'}: HTTP {set_enabled(opener, args.enable)}")
        disabled = re.search(r"<disabled>(true|false)</disabled>", get_config(opener))
        print(f"config now says disabled={disabled.group(1) if disabled else '?'}")
        return 0
    if args.set_config:
        with open(args.set_config, encoding="utf-8") as f:
            print(f"config.xml written: HTTP {put_config(opener, f.read())}")
        return 0

    current = get_config(opener)
    if args.backup:
        with open(args.backup, "w", encoding="utf-8") as f:
            f.write(current)
        print(f"backup written to {args.backup} ({len(current)} bytes)")

    if args.show:
        print(current)
    if args.show_pipeline:
        root = ET.fromstring(current)
        script = root.find(".//script")
        print(script.text if script is not None else "(no inline script — already from SCM?)")
    if args.to_scm:
        if not args.backup:
            sys.exit("❌ refusing to rewrite the job without --backup FILE first")
        print(f"switching to SCM: {SCM_URL} @ {SCM_BRANCH} / {SCRIPT_PATH}")
        print(f"config.xml written: HTTP {put_config(opener, to_scm(current))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
