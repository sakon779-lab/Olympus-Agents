# file: core/network_fix.py
import os
import sys
import socket
import requests.sessions
import urllib3
from requests.packages.urllib3.exceptions import InsecureRequestWarning

# 1. ปิด Warning SSL (จะ suppress เฉพาะเมื่อ DISABLE_SSL_VERIFY=true)
_SSL_VERIFY = os.getenv("DISABLE_SSL_VERIFY", "false").lower() != "true"

if not _SSL_VERIFY:
    urllib3.disable_warnings(InsecureRequestWarning)
    print("⚠️  [Network] SSL verification DISABLED (DISABLE_SSL_VERIFY=true)", file=sys.stderr)


# 2. 💉 บังคับใช้ IPv4 (แก้เรื่องเน็ตบางค่าย/VPN)
def allowed_gai_family():
    return socket.AF_INET


urllib3.util.connection.allowed_gai_family = allowed_gai_family

# 3. 🎭 หน้ากาก Chrome (สำหรับ Jira / external APIs ที่บล็อก bot)
FAKE_HEADERS = {
    'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    'accept-language': 'en-US,en;q=0.9,th;q=0.8',
    'cache-control': 'max-age=0',
    'priority': 'u=0, i',
    'sec-ch-ua': '"Google Chrome";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'none',
    'sec-fetch-user': '?1',
    'upgrade-insecure-requests': '1',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36'
}

# 4. 💉 Monkey Patch: ใส่ Chrome headers เฉพาะ external requests, SSL verify ควบคุมผ่าน env var
_original_request = requests.sessions.Session.request

_INTERNAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")


def _is_external(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        return host not in _INTERNAL_HOSTS
    except Exception:
        return True


def patched_request(self, method, url, *args, **kwargs):
    if _is_external(url):
        kwargs.setdefault('headers', {})
        kwargs['headers'].update(FAKE_HEADERS)
    # SSL verify: default True ยกเว้นตั้ง DISABLE_SSL_VERIFY=true ใน .env
    kwargs['verify'] = _SSL_VERIFY
    return _original_request(self, method, url, *args, **kwargs)


requests.sessions.Session.request = patched_request

print(f"[Network] Patch applied — IPv4 only, Chrome headers, SSL verify={_SSL_VERIFY}", file=sys.stderr)
