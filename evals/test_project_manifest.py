"""ด่าน .olympus/project.json — repo ประกาศปลายทาง deploy ของตัวเอง

รันเปล่าๆ ไม่ใช้ LLM ไม่แตะ docker:  python evals/test_project_manifest.py
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.getcwd())

_fail = []


def check(name, ok):
    print(f"  {'PASS' if ok else 'FAIL'} {name}")
    if not ok:
        _fail.append(name)


def write_manifest(root, data):
    d = os.path.join(root, ".olympus")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "project.json"), "w", encoding="utf-8") as f:
        if isinstance(data, str):
            f.write(data)
        else:
            json.dump(data, f)


from core.tools.project_manifest import deploy_overrides, load_manifest, describe  # noqa: E402

print("== อ่าน manifest ==")
tmp = tempfile.mkdtemp()
try:
    check("ไม่มีไฟล์ = {} ไม่ใช่ error (รีโปที่ไม่ประกาศต้องทำงานเหมือนเดิม)",
          load_manifest(tmp) == {} and deploy_overrides(tmp) == {})

    write_manifest(tmp, {"deploy": {"project": "sob2_qa", "compose": "docker-compose.qa.yml",
                                    "url": "http://localhost:8005/", "health_path": "/health"}})
    d = deploy_overrides(tmp)
    check("อ่านคีย์ที่ประกาศได้ครบ", d.get("project") == "sob2_qa" and d.get("compose") == "docker-compose.qa.yml")
    check("url ถูกตัด / ท้ายให้ (ผู้เรียกเอาไปต่อ path ได้เลย)", d.get("url") == "http://localhost:8005")
    check("คีย์ที่ไม่ได้ประกาศจะไม่โผล่ — แยก 'ไม่พูดถึง' ออกจาก 'ประกาศเป็นค่าว่าง'",
          "mock_url" not in d)

    write_manifest(tmp, {"deploy": {"mock_url": ""}})
    check("ประกาศเป็นค่าว่างจริง ต้องเห็นว่าประกาศ", deploy_overrides(tmp) == {"mock_url": ""})

    write_manifest(tmp, {"deploy": {"project": 123, "url": ["nope"]}})
    check("ค่าที่ไม่ใช่ string ถูกมองข้าม ไม่ทำให้ทั้งไฟล์พัง", deploy_overrides(tmp) == {})

    write_manifest(tmp, {"gates": [{"name": "x", "run": "true"}]})
    check("ไฟล์ที่ไม่มีส่วน deploy = {} ไม่ใช่ error", deploy_overrides(tmp) == {})

    print("\n== ไฟล์เสียต้องดัง ไม่ใช่เงียบแล้วใช้ค่าเดิม ==")
    write_manifest(tmp, "{ not json ")
    try:
        load_manifest(tmp)
        check("JSON เสีย -> ValueError", False)
    except ValueError:
        check("JSON เสีย -> ValueError", True)

    write_manifest(tmp, [1, 2, 3])
    try:
        load_manifest(tmp)
        check("top level ไม่ใช่ object -> ValueError", False)
    except ValueError:
        check("top level ไม่ใช่ object -> ValueError", True)

    check("describe บอกตรงๆ เมื่อไฟล์เสีย", describe(tmp).startswith("❌"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== Hermes ใช้ลำดับ env > manifest > ตารางเดิม ==")
from agents.hermes.agent import _deploy_config  # noqa: E402

tmp2 = tempfile.mkdtemp()
saved = {k: os.environ.get(k) for k in
         ("HERMES_ZZQA_QA_URL", "HERMES_ZZQA_QA_PROJECT", "HERMES_PLRS_QA_URL")}
try:
    base = _deploy_config("PLRS-1", workspace=tmp2)
    check("รีโปไม่มี manifest -> ค่าจากตารางเดิมทุกประการ",
          base["project"] == "plrs_qa" and base["url"] == "http://localhost:8003")

    write_manifest(tmp2, {"deploy": {"project": "zz_qa", "url": "http://localhost:9999",
                                     "compose": "compose.qa.yml", "health_path": "/up"}})
    m = _deploy_config("ZZQA-1", workspace=tmp2)
    check("manifest ชนะตาราง hardcode", m["project"] == "zz_qa" and m["url"] == "http://localhost:9999")
    check("manifest ตั้ง compose และ health_path ได้ด้วย",
          m["compose"] == "compose.qa.yml" and m["health_path"] == "/up")

    os.environ["HERMES_ZZQA_QA_URL"] = "http://localhost:7777"
    check("env ชนะ manifest", _deploy_config("ZZQA-1", workspace=tmp2)["url"] == "http://localhost:7777")

    empty = tempfile.mkdtemp()
    try:
        _deploy_config("ZZNEW-1", workspace=empty)
        check("project ที่ไม่ประกาศ deploy -> ปฏิเสธ ไม่ใช้ payment_qa เงียบๆ (ONODE, 2 พ.ย.)", False)
    except RuntimeError as e:
        check("project ที่ไม่ประกาศ deploy -> ปฏิเสธ ไม่ใช้ payment_qa เงียบๆ (ONODE, 2 พ.ย.)",
              "declares no QA deploy target" in str(e))
    finally:
        shutil.rmtree(empty, ignore_errors=True)
    check("SCRUM ยังได้ payment_qa จากตารางเดิม",
          _deploy_config("SCRUM-1", workspace=tempfile.gettempdir())["project"] == "payment_qa")

    write_manifest(tmp2, "{ broken")
    try:
        _deploy_config("ZZQA-1", workspace=tmp2)
        check("manifest เสีย -> Hermes ต้องดัง ไม่ deploy ไปที่เดิมเงียบๆ", False)
    except RuntimeError:
        check("manifest เสีย -> Hermes ต้องดัง ไม่ deploy ไปที่เดิมเงียบๆ", True)
finally:
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(tmp2, ignore_errors=True)

print()
if _fail:
    print(f"❌ {len(_fail)} ข้อไม่ผ่าน: {_fail}")
    sys.exit(1)
print("✅ all checks passed")
