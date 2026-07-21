# file: core/network_fix.py
"""Network setup for outbound HTTP.

History: this module used to monkey-patch `requests.Session.request` GLOBALLY to
inject Chrome headers + control SSL on every external request. That had two problems:
  1. it forced browser *navigation* headers (sec-fetch-*, upgrade-insecure-requests)
     onto API calls that don't want them — which tripped Jira Cloud's XSRF guard on
     writes (403 XSRF check failed);
  2. it overwrote a caller's explicit `verify=` unconditionally.

Now: only the harmless IPv4 preference stays global. Browser headers live in a
SCOPED session factory — `make_session(browser=True)` — used solely by the client
that actually needs to get past a bot filter (the RunPod/Cloudflare LLM proxy).
Everything else (Jira, Grafana, localhost) uses a plain session with no spoofing.
"""
import os
import sys
import socket
import requests
import urllib3
from requests.packages.urllib3.exceptions import InsecureRequestWarning

# 1. SSL verify — opt out only when DISABLE_SSL_VERIFY=true
_SSL_VERIFY = os.getenv("DISABLE_SSL_VERIFY", "false").lower() != "true"
if not _SSL_VERIFY:
    urllib3.disable_warnings(InsecureRequestWarning)
    print("⚠️  [Network] SSL verification DISABLED (DISABLE_SSL_VERIFY=true)", file=sys.stderr)


# 2. 💉 Prefer IPv4 globally (harmless; fixes some VPN/carrier IPv6 breakage).
#    This is the only thing that stays global — it changes name resolution, not headers.
def allowed_gai_family():
    return socket.AF_INET


urllib3.util.connection.allowed_gai_family = allowed_gai_family

# 3. 🎭 Browser headers — ONLY for hosts behind a bot filter (the RunPod proxy).
#    TRIMMED on purpose: no sec-fetch-* / upgrade-insecure-requests / sec-ch-ua.
#    Those signal a top-level *browser page navigation* and make security-sensitive
#    APIs (e.g. Jira) reject state-changing requests. user-agent + accept-language is
#    all that's needed to look like a normal client to Cloudflare's UA filter.
BROWSER_HEADERS = {
    "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"),
    "accept-language": "en-US,en;q=0.9,th;q=0.8",
}


def make_session(browser: bool = False) -> requests.Session:
    """Return a configured requests.Session.

    browser=True adds the trimmed Chrome UA headers (use for the RunPod/Cloudflare
    LLM proxy). Default is a plain session — correct for Jira, Grafana, and localhost.
    SSL verification follows DISABLE_SSL_VERIFY; a caller may still override per-request.
    """
    session = requests.Session()
    session.verify = _SSL_VERIFY
    if browser:
        session.headers.update(BROWSER_HEADERS)
    return session


print(f"[Network] Ready — IPv4 preferred, scoped sessions (SSL verify={_SSL_VERIFY})", file=sys.stderr)
