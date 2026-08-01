"""Split a ticket or a design contract into retrievable sections.

Everything in the KB used to become exactly ONE chunk: `sync_unstructured_to_graph` wrote
`{issue_key}_chunk_1` holding the entire raw text. For a short ticket that is fine. For a design
contract — summary, business_rules, error_contract, edge_cases, worked_examples, rules_code,
setup/teardown SQL — a single embedding is the average of a dozen unrelated topics, which is close
to no signal at all: asking "where is the soft-lock TTL defined" matches every contract equally.

Design contracts were worse off still. `publish_design_contract` never passed a vector, so all 21
`*-DESIGN` tickets had no chunk at all and were invisible to semantic search; the only way in was
an exact key lookup. Both problems have the same fix, and it belongs here rather than in either
caller, because a ticket and a contract are read the same way downstream.

A section keeps its label, so a hit can say WHERE it came from ("PLRS-12-DESIGN :: error_contract")
instead of pointing at the whole document.
"""
import json
import re
from typing import Any, Dict, List, Tuple

# Sections worth their own embedding. Order is the reading order of the contract; anything not
# listed (files_to_touch, out_of_scope, ticket) is either a pointer or already covered by summary.
_CONTRACT_SECTIONS = ("summary", "endpoints", "request", "success", "error_contract",
                      "business_rules", "edge_cases", "worked_examples", "rules_code",
                      "schema_changes", "setup", "teardown", "out_of_scope")

# `== Context (BRD 4.1) ==`, `== Rules ==`, `== Acceptance criteria ==` — the house style for
# ticket descriptions in this project.
_TICKET_HEADER = re.compile(r"^\s*={2,}\s*(.+?)\s*={2,}\s*$", re.MULTILINE)

MIN_CHUNK_CHARS = 30          # below this a section carries no retrievable meaning
MAX_CHUNK_CHARS = 4000        # keep one embedding from swallowing a whole contract


def _slug(header: str) -> str:
    """A readable label from a section heading, in any script.

    An ASCII-only slug turned "⚠️ อ่านก่อน ข้อ 2: overlap เป็น clock face" into
    "2_overlap_clock_face", dropping the half of the heading that said what the section was about.
    Python's `\\w` is no better here: Thai tone and vowel marks are combining marks (category Mn),
    which `\\w` excludes, so "อ่านก่อน" came out as "อ_านก_อน". Keep letters, digits and marks;
    collapse punctuation, symbols and spacing into single underscores.
    """
    import unicodedata
    out = []
    for ch in (header or "").strip().lower():
        if ch.isalnum():
            out.append(ch)
        elif unicodedata.category(ch).startswith("M") and out and out[-1].isalnum():
            # a combining mark belongs to the letter before it — but an emoji's variation
            # selector (⚠️) has no base letter here and would otherwise lead the label
            out.append(ch)
        else:
            out.append("_")
    return re.sub(r"_+", "_", "".join(out)).strip("_")


def _render(value: Any) -> str:
    """Flatten a contract section to text an embedding model can read."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(f"- {item.strip()}")
            else:
                parts.append("- " + json.dumps(item, ensure_ascii=False))
        return "\n".join(parts)
    return json.dumps(value, indent=2, ensure_ascii=False)


def _split_long(label: str, text: str) -> List[Tuple[str, str]]:
    """Break an over-long section on line boundaries so no chunk exceeds MAX_CHUNK_CHARS."""
    if len(text) <= MAX_CHUNK_CHARS:
        return [(label, text)]
    out, buf, part = [], [], 1
    for line in text.splitlines(keepends=True):
        if buf and sum(len(b) for b in buf) + len(line) > MAX_CHUNK_CHARS:
            out.append((f"{label}#{part}", "".join(buf).strip()))
            buf, part = [], part + 1
        buf.append(line)
    if buf:
        out.append((f"{label}#{part}", "".join(buf).strip()))
    return out


def contract_sections(contract: Dict[str, Any]) -> List[Tuple[str, str]]:
    """[(label, text), …] for a design contract — one entry per meaningful section."""
    if not isinstance(contract, dict):
        return []
    chunks: List[Tuple[str, str]] = []
    ticket = contract.get("ticket") or ""
    for key in _CONTRACT_SECTIONS:
        if key not in contract:
            continue
        body = _render(contract[key])
        if len(body) < MIN_CHUNK_CHARS:
            continue
        # Prefix the ticket and section so the embedding carries its own identity — a bare list of
        # error strings is otherwise indistinguishable between two cards.
        text = f"{ticket} — {key.replace('_', ' ')}\n{body}"
        chunks.extend(_split_long(key, text))
    return chunks


def ticket_sections(raw_text: str) -> List[Tuple[str, str]]:
    """[(label, text), …] for a Jira description written in this project's `== Section ==` style.

    Falls back to a single 'full' chunk when the text has no headers, so a plain description
    behaves exactly as it did before.
    """
    text = (raw_text or "").strip()
    if not text:
        return []

    matches = list(_TICKET_HEADER.finditer(text))
    if not matches:
        return _split_long("full", text)

    chunks: List[Tuple[str, str]] = []
    preamble = text[:matches[0].start()].strip()
    if len(preamble) >= MIN_CHUNK_CHARS:
        chunks.extend(_split_long("intro", preamble))

    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()
        if len(body) < MIN_CHUNK_CHARS:
            continue
        label = _slug(match.group(1)) or f"section_{i}"
        chunks.extend(_split_long(label, f"{match.group(1)}\n{body}"))
    return chunks or _split_long("full", text)
