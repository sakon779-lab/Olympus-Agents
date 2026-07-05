import json
import re
import ast
import sys
from typing import List, Dict, Any


def sanitize_json_input(raw_text: str) -> str:
    """Cleans LLM response to produce extractable JSON (strips markdown, fixes quotes)."""
    # 1. Markdown Cleanup
    clean_text = re.sub(r'^```json\s*', '', raw_text, flags=re.MULTILINE)
    clean_text = re.sub(r'^```\s*', '', clean_text, flags=re.MULTILINE)
    clean_text = re.sub(r'```$', '', clean_text, flags=re.MULTILINE)

    # 2. Triple Quote Fix
    def fix_triple_quotes(match):
        content = match.group(1).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        return f'"{content}"'

    clean_text = re.sub(r'"""(.*?)"""', fix_triple_quotes, clean_text, flags=re.DOTALL)
    clean_text = clean_text.strip()

    # 3. Python Dict -> JSON Auto-Fix
    try:
        py_compatible_text = clean_text.replace("true", "True").replace("false", "False").replace("null", "None")
        parsed = ast.literal_eval(py_compatible_text)
        if isinstance(parsed, (dict, list)):
            return json.dumps(parsed)
    except Exception as e:
        print(f"⚠️ [Sanitize] AST Parse Failed: {e}", file=sys.stderr)

    # 4. Fallback: Regex Fix (อาจทำลาย string ที่มี " ซ้อนอยู่ข้างใน — ใช้เฉพาะตอนจำเป็น)
    clean_text = re.sub(r"(?<=[\{\[\,\:])\s*'(?![s\w])", ' "', clean_text)
    clean_text = re.sub(r"(?<![s\w])'\s*(?=[\}\]\,\:])", '" ', clean_text)

    return clean_text


def extract_all_jsons(text: str) -> List[Dict[str, Any]]:
    """
    Robust JSON extractor — scans text for all JSON objects that contain an 'action' key.
    Falls back to ast.literal_eval for Python-style dict strings.
    """
    results = []
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        try:
            search = re.search(r"\{", text[pos:])
            if not search:
                break
            start_index = pos + search.start()
            obj, end_index = decoder.raw_decode(text, idx=start_index)
            if isinstance(obj, dict) and "action" in obj:
                results.append(obj)
            pos = end_index
        except Exception:
            pos += 1

    if not results:
        try:
            matches = re.findall(r"(\{.*?\})", text, re.DOTALL)
            for match in matches:
                try:
                    clean = match.replace("true", "True").replace("false", "False").replace("null", "None")
                    obj = ast.literal_eval(clean)
                    if isinstance(obj, dict) and "action" in obj:
                        results.append(obj)
                except Exception:
                    continue
        except Exception:
            pass

    return results
