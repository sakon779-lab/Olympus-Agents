# -*- coding: utf-8 -*-
"""Media attachments (image / audio / video) reach the KB as searchable text + an Asset pointer.

The KB stores text and a pointer, never the file (bge-m3 vectors are text vectors). Every heavy
tool is stubbed here: no whisper, no ffmpeg, no VLM, no Jira, no DB.

  1. kind routing by MIME; unknown kinds skipped
  2. audio → timestamped transcript, split into MEDIA_CHUNK_S windows, each Reference `#t=`
  3. video → one timeline of transcript + keyframe descriptions (keyframes capped, the VLM sees
     every frame with its timestamp); the frame prompt is not the UI-contract prompt
  4. the Asset record goes to BOTH copies (graph + table) with sha256 id, model, text
  5. the cache: same file + same model = no second extraction; a different model re-extracts
  6. fail-open: whisper crash / empty extraction / VLM "" → a warning that names the file, the
     other attachments still land; the image path keeps its old chunk shape byte for byte
  7. the Jira loader: audio/video only, caps name their env (MEDIA_MAX_MB / MEDIA_MAX_PER_TICKET)

Run: python evals/test_media_ingest.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


import core.media_ingest as mi  # noqa: E402
import core.vlm_client as vlm  # noqa: E402

settings.MEDIA_CHUNK_S = 60
settings.MEDIA_KEYFRAME_S = 10
settings.MEDIA_MAX_KEYFRAMES = 3
settings.WHISPER_MODEL = "medium"
settings.VLM_MODEL = "deepseek-flash"

SEGS = [{"start": 1.0, "end": 4.5, "text": "The pass costs 4500 baht."},
        {"start": 70.0, "end": 75.0, "text": "Confirm is disabled until the plate is entered."}]
stored, prompts, cache = [], [], {}
orig = (mi.transcribe, mi.keyframes, mi.probe_duration, mi.cached_text, mi.store_asset, vlm.describe_image)
mi.transcribe = lambda path: list(SEGS)
mi.keyframes = lambda path, every_s, cap: [(i * every_s, b"png%d" % i) for i in range(cap + 5)][:cap]
mi.probe_duration = lambda path: 130.0
mi.cached_text = lambda aid, model: cache.get((aid, model))
mi.store_asset = lambda rec: stored.append(rec)


def fake_vlm(data, prompt=vlm.UI_CONTRACT_PROMPT):
    prompts.append(prompt)
    return f"- screen shows \"Buy pass\" ({data[:6]!r})"


vlm.describe_image = fake_vlm
try:
    print("== 1. kind routing ==")
    check("mime → kind", (mi.kind_of("image/png"), mi.kind_of("audio/mpeg"), mi.kind_of("video/mp4"),
                          mi.kind_of("application/pdf")) == ("image", "audio", "video", None))

    print("\n== 2. audio → timestamped transcript in MEDIA_CHUNK_S windows ==")
    chunks, warns = mi.media_chunks("ONODE-9", [{"filename": "call.mp3", "content": b"mp3bytes", "mime": "audio/mpeg",
                                                  "attachment_url": "https://jira/att/1"}])
    check("no warnings; one chunk per 60 s window that has lines (0–60, 60–120)",
          warns == [] and [c[0] for c in chunks] == ["audio call.mp3 00:00–01:00", "audio call.mp3 01:00–02:00"], (chunks, warns))
    check("a line carries its [mm:ss–mm:ss] stamp and the text verbatim",
          "[00:01–00:04] The pass costs 4500 baht." in chunks[0][1], chunks[0][1])
    check("each chunk's Reference points at the moment, not the file",
          chunks[0][1].endswith("#t=0") and chunks[1][1].endswith("#t=60"), [c[1][-30:] for c in chunks])
    check("the Asset record: sha256 id, both-copies writer called once, whisper model, full text",
          len(stored) == 1 and stored[0]["id"] == mi.sha256(b"mp3bytes") and stored[0]["kind"] == "audio"
          and stored[0]["model"] == "whisper:medium" and "4500" in stored[0]["text"] and stored[0]["duration_s"] == 130.0
          and stored[0]["issue_key"] == "ONODE-9", stored)

    print("\n== 3. video → one timeline of speech + keyframes ==")
    stored.clear()
    prompts.clear()
    chunks, warns = mi.media_chunks("ONODE-9", [{"filename": "demo.mp4", "content": b"mp4bytes", "mime": "video/mp4",
                                                  "attachment_url": "https://jira/att/2"}])
    text = "\n".join(c[1] for c in chunks)
    check("keyframes are capped at MEDIA_MAX_KEYFRAMES and each gets the FRAME prompt with its timestamp",
          len(prompts) == 3 and all("frame, at 0" in p for p in prompts) and "at 00:43" in prompts[1]
          and not any(p == vlm.UI_CONTRACT_PROMPT for p in prompts), prompts)
    check("the keyframe interval widens so a long video stays under the cap (130 s / 3 → ~43 s)",
          "[00:43] 🖼️ frame" in text, text)
    check("speech and frames interleave in time order",
          text.index("[00:00] 🖼️") < text.index("[00:01–00:04] 🗣️") < text.index("[00:43] 🖼️") < text.index("[01:10–01:15] 🗣️"), text)
    check("the model names both tools", stored and stored[0]["model"] == "whisper:medium + vlm:deepseek-flash", stored)
    multi = "[00:00] 🖼️ frame:\n- bullet one\n- bullet two\n[01:10–01:15] 🗣️ later"
    parts = mi._split("video", "d.mp4", multi, "u")
    check("a frame's continuation lines stay with its timestamp (no 'no-timestamp' chunk)",
          [p[0] for p in parts] == ["video d.mp4 00:00–01:00", "video d.mp4 01:00–02:00"] and "- bullet two" in parts[0][1], parts)

    print("\n== 4/5. the cache: same file + same model = no second extraction ==")
    cache[(mi.sha256(b"mp3bytes"), "whisper:medium")] = "[00:01–00:04] cached transcript"
    calls = []
    mi.transcribe = lambda path: calls.append(path) or list(SEGS)
    chunks, warns = mi.media_chunks("ONODE-9", [{"filename": "call.mp3", "content": b"mp3bytes", "mime": "audio/mpeg",
                                                  "attachment_url": "https://jira/att/1"}])
    check("cached text is reused, whisper not called, chunk built from the cached text",
          calls == [] and "cached transcript" in chunks[0][1], (calls, chunks))
    settings.WHISPER_MODEL = "large-v3"
    chunks, warns = mi.media_chunks("ONODE-9", [{"filename": "call.mp3", "content": b"mp3bytes", "mime": "audio/mpeg",
                                                  "attachment_url": "https://jira/att/1"}])
    check("a different model is a different extraction", len(calls) == 1, calls)
    settings.WHISPER_MODEL = "medium"

    print("\n== 6. fail-open ==")
    stored.clear()
    mi.transcribe = lambda path: (_ for _ in ()).throw(RuntimeError("cuda OOM"))
    chunks, warns = mi.media_chunks("ONODE-9", [
        {"filename": "bad.wav", "content": b"x", "mime": "audio/wav", "attachment_url": "u1"},
        {"filename": "ok.png", "content": b"pngbytes", "mime": "image/png", "attachment_url": "u2"},
        {"filename": "doc.pdf", "content": b"pdf", "mime": "application/pdf", "attachment_url": "u3"}])
    check("a whisper crash warns by file name and the image still lands; the pdf is ignored",
          len(warns) == 1 and "bad.wav" in warns[0] and [c[0] for c in chunks] == ["image ok.png"], (warns, chunks))
    check("the image chunk keeps the old shape (UI CONTRACT … สกัดด้วย VLM … 🔗 Reference)",
          chunks[0][1].startswith('UI CONTRACT จากรูปแนบ "ok.png" (สกัดด้วย VLM):') and chunks[0][1].endswith("🔗 Reference: u2"), chunks[0][1])
    check("...and the image gets an Asset too (vlm model)", stored and stored[0]["kind"] == "image" and stored[0]["model"] == "vlm:deepseek-flash", stored)
    mi.transcribe = lambda path: []
    chunks, warns = mi.media_chunks("ONODE-9", [{"filename": "silent.wav", "content": b"x", "mime": "audio/wav", "attachment_url": "u"}])
    check("nothing extracted = a warning, no chunk, no Asset", chunks == [] and len(warns) == 1 and len(stored) == 1, (chunks, warns))

    print("\n== 7. the Jira loader: audio/video only, caps name their env ==")
    import core.tools.jira_ops as jo
    ATT = [{"id": 1, "filename": "a.mp4", "mimeType": "video/mp4", "size": 5 * 2**20, "content": "https://jira/c/1"},
           {"id": 2, "filename": "m.png", "mimeType": "image/png", "size": 1000, "content": "https://jira/c/2"},
           {"id": 3, "filename": "big.mov", "mimeType": "video/quicktime", "size": 999 * 2**20, "content": "https://jira/c/3"},
           {"id": 4, "filename": "b.wav", "mimeType": "audio/wav", "size": 1000, "content": "https://jira/c/4"},
           {"id": 5, "filename": "c.wav", "mimeType": "audio/wav", "size": 1000, "content": "https://jira/c/5"},
           {"id": 6, "filename": "d.wav", "mimeType": "audio/wav", "size": 1000, "content": "https://jira/c/6"}]
    orig_api, orig_get = jo._jira_api, jo.requests.get
    jo._jira_api = lambda m, url, payload=None: (200, {"fields": {"attachment": ATT}})

    class R:
        content = b"bytes"

        def raise_for_status(self):
            pass

    jo.requests.get = lambda url, auth=None, timeout=0: R()
    try:
        settings.MEDIA_MAX_PER_TICKET = 3
        out, warns = jo.get_issue_media_attachments("ONODE-9")
        check("images are not media here; the 4th media file is dropped with the env named",
              [o["filename"] for o in out] == ["a.mp4", "b.wav"] and any("MEDIA_MAX_PER_TICKET" in w for w in warns), ([o["filename"] for o in out], warns))
        check("an oversized file is skipped with the env named", any("big.mov" in w and "MEDIA_MAX_MB" in w for w in warns), warns)
        check("each carries mime + attachment url", out[0]["mime"] == "video/mp4" and out[0]["attachment_url"].endswith("/attachment/content/1"), out[0])
    finally:
        jo._jira_api, jo.requests.get = orig_api, orig_get
finally:
    mi.transcribe, mi.keyframes, mi.probe_duration, mi.cached_text, mi.store_asset, vlm.describe_image = orig

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
