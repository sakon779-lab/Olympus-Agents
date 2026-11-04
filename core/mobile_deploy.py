# -*- coding: utf-8 -*-
"""Hermes's mobile step: build the card's Android app against the QA stack and install it on the
emulator QA drives (Maestro).

Declared by the app in `.olympus/project.json` (a monorepo app entry, see project_manifest):

    "deploy": {"android": {"app_dir": "mobile", "package": "com.olympus.onode",
                           "avd": "olympus_pixel", "api_url": "http://10.0.2.2:8006"}}

Steps, each deterministic and each reported: an emulator is running (started headless from the
AVD when none is) → `npx expo prebuild --platform android` (Continuous Native Generation: the
native folder is generated, never committed) → `gradlew assembleRelease` with EXPO_PUBLIC_API_URL
baked in (a RELEASE build bundles the JS, so the app needs no Metro server — a debug build would
show a red "unable to load script" screen to Maestro) → `adb install -r` → the package is listed.

Machine paths come from the environment (ANDROID_HOME, JAVA_HOME, ANDROID_AVD_HOME) — what the
pilot machine was set up with on 4 Nov 2026 — never from the repo.
"""
import os
import subprocess
import time
from typing import Dict, Tuple

_KEYS = ("app_dir", "package", "avd", "api_url")


def config(manifest: dict) -> Dict:
    """The app's android deploy block, validated; {} when the app declares none."""
    dep = manifest.get("deploy") if isinstance(manifest.get("deploy"), dict) else {}
    a = dep.get("android")
    if a is None:
        return {}
    if not isinstance(a, dict):
        raise ValueError("deploy.android must be an object")
    missing = [k for k in ("app_dir", "package") if not str(a.get(k) or "").strip()]
    if missing:
        raise ValueError(f"deploy.android is missing {missing}")
    unknown = sorted(set(a) - set(_KEYS))
    if unknown:
        raise ValueError(f"deploy.android: unknown key(s) {unknown} — known: {list(_KEYS)}")
    return {"app_dir": a["app_dir"].strip("/\\"), "package": a["package"],
            "avd": a.get("avd") or os.getenv("OLYMPUS_AVD", "olympus_pixel"),
            "api_url": a.get("api_url") or "http://10.0.2.2:8006"}


def _sdk(*parts) -> str:
    return os.path.join(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or "", *parts)


def _adb(*args, timeout=60) -> Tuple[int, str]:
    exe = _sdk("platform-tools", "adb.exe" if os.name == "nt" else "adb")
    r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _running_emulator() -> str:
    _, out = _adb("devices")
    for line in out.splitlines():
        if line.startswith("emulator-") and line.rstrip().endswith("device"):
            return line.split()[0]
    return ""


def ensure_emulator(avd: str, boot_timeout_s: int = 300) -> Tuple[bool, str]:
    serial = _running_emulator()
    if not serial:
        exe = _sdk("emulator", "emulator.exe" if os.name == "nt" else "emulator")
        flags = 0x00000008 if os.name == "nt" else 0          # DETACHED_PROCESS
        subprocess.Popen([exe, "-avd", avd, "-no-window", "-no-audio", "-no-snapshot-save",
                          "-no-boot-anim"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, creationflags=flags)
    deadline = time.time() + boot_timeout_s
    while time.time() < deadline:
        serial = _running_emulator()
        if serial:
            _, booted = _adb("-s", serial, "shell", "getprop", "sys.boot_completed")
            if booted.strip() == "1":
                return True, serial
        time.sleep(5)
    return False, f"emulator '{avd}' did not boot within {boot_timeout_s}s"


def _run(cmd, cwd, env, timeout) -> Tuple[int, str]:
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", shell=isinstance(cmd, str))
    return r.returncode, ((r.stdout or "") + (r.stderr or ""))[-3000:]


def _allow_cleartext_for_qa(app: str, api_url: str) -> str:
    """A RELEASE build refuses plain http:// (Android 9+), and the QA stack is http on the host
    (10.0.2.2). ONODE-14: every call the app made failed before it left the device; no result and
    no error ever rendered, and it read as an app defect. The QA build — only it, only when its
    API is http — gets usesCleartextTraffic in the GENERATED manifest (prebuild output, never
    committed); the app's own config stays https-only for real use."""
    if not api_url.lower().startswith("http://"):
        return ""
    path = os.path.join(app, "android", "app", "src", "main", "AndroidManifest.xml")
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return ""
    if "usesCleartextTraffic" in text:
        return ""
    patched = text.replace("<application ", '<application android:usesCleartextTraffic="true" ', 1)
    if patched == text:
        return ""
    with open(path, "w", encoding="utf-8") as f:
        f.write(patched)
    return "http allowed for the QA API"


def build_and_install(workspace: str, cfg: Dict) -> Tuple[bool, str]:
    """(ok, report). Every failure names the step it happened in."""
    app = os.path.join(workspace, cfg["app_dir"])
    if not os.path.isfile(os.path.join(app, "package.json")):
        return False, f"android: no app at {cfg['app_dir']}/ (package.json missing)"
    env = dict(os.environ, EXPO_PUBLIC_API_URL=cfg["api_url"], NODE_ENV="production", CI="1")
    steps = []
    rc, out = _run("npm install --no-audit --no-fund", app, env, 900)
    if rc:
        return False, f"android: npm install failed\n{out}"
    rc, out = _run("npx expo prebuild --platform android --no-install", app, env, 900)
    if rc:
        return False, f"android: expo prebuild failed\n{out}"
    steps.append("prebuild")
    note = _allow_cleartext_for_qa(app, cfg["api_url"])
    if note:
        steps.append(note)
    gradlew = os.path.join(app, "android", "gradlew.bat" if os.name == "nt" else "gradlew")
    rc, out = _run([gradlew, "assembleRelease", "--no-daemon", "-q"], os.path.join(app, "android"),
                   env, 3000)
    apk = os.path.join(app, "android", "app", "build", "outputs", "apk", "release", "app-release.apk")
    if rc or not os.path.isfile(apk):
        return False, f"android: gradle assembleRelease failed (exit {rc})\n{out}"
    steps.append("assembleRelease")
    ok, serial = ensure_emulator(cfg["avd"])
    if not ok:
        return False, f"android: {serial}"
    rc, out = _adb("-s", serial, "install", "-r", apk, timeout=300)
    if rc or "Success" not in out:
        return False, f"android: adb install failed\n{out[-1500:]}"
    _, pkgs = _adb("-s", serial, "shell", "pm", "list", "packages", cfg["package"])
    if f"package:{cfg['package']}" not in pkgs:
        return False, f"android: {cfg['package']} is not installed after adb install"
    return True, (f"android: {cfg['package']} built ({' → '.join(steps)}) against {cfg['api_url']} "
                  f"and installed on {serial}")
