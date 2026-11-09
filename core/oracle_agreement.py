"""contract.delivered_oracles_agree — a contract's worked examples agree with the oracle of every
delivered card that designs the same endpoint, unless this contract declares it changes that card.

ONODE-23 (6 Nov 2026, found 9 Nov): its rules_code re-stated the pass pricing ONODE-12/15 already
own — and got it wrong (car 500/month, motorcycle 100; deployed and delivered: 1500 and 600). Every
gate passed: the rules-as-code gate checks a contract's examples against ITS OWN rules_code, and
both were wrong together (two copies wrong the same way agree). Downstream, Artemis's TC-015 met
1500 on the deployed app and disputed the CSV's 500; Athena dropped the price from the row; the
spec kept a comment about a defect that no longer existed. The truth was on main all along — in
the delivered cards' oracles — and nothing asked them.

Rule: for each delivered contract with `rules_code` that shares an endpoint (method + path), run
its `expected()` on this contract's worked-example inputs. A key both outputs carry must agree.
Skipped, never guessed:
  - an example carrying a non-null input the delivered oracle never READS (this card's new
    dimension — e.g. `existing_pass`: the stored pass a replay returns is not a price computation);
  - a delivered oracle that raises, returns None or a non-dict for the input;
  - a delivered card this contract declares it changes (`modifies.cards`).
"""
from typing import Dict, List, Optional


class _Reads(dict):
    """A payload that remembers which keys the oracle asked for."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.read = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read.add(key)
        return super().__contains__(key)


def _endpoints(c) -> set:
    return {(str(e.get("method") or "").upper(), str(e.get("path") or ""))
            for e in (c or {}).get("endpoints") or [] if isinstance(e, dict) and e.get("path")}


def _oracle(c):
    code = (c or {}).get("rules_code")
    if not isinstance(code, str) or not code.strip():
        return None
    from core.rules_sandbox import first_banned
    if first_banned(code):
        return None
    ns: Dict = {}
    try:
        exec(code, ns)  # noqa: S102 — same banned-construct guard as the rules-as-code gate
    except Exception:  # noqa: BLE001
        return None
    fn = ns.get("expected")
    return fn if callable(fn) else None


def disagreements(contract: Optional[dict], delivered: Optional[Dict[str, dict]]) -> List[str]:
    """One line per worked example whose value of a key at least TWO delivered oracles agree on
    — and none computes this contract's value. One oracle is not a majority: the same key can
    mean different things on one endpoint (ONODE-29's `outcome` is the HTTP verdict, ONODE-31's
    the audit row), and the odd one out may be the delivered card (ONODE-23 against ONODE-8/12/15)."""
    c = contract if isinstance(contract, dict) else {}
    me = str(c.get("ticket") or "").upper()
    mine = _endpoints(c)
    if not mine:
        return []
    from core.amend_scope import declared
    from core.test_obligations import id_of
    changes = set(declared(c)["cards"])
    oracles = []
    for key, d in sorted((delivered or {}).items()):
        key = str(key).upper()
        if key == me or key in changes or not isinstance(d, dict) or not (_endpoints(d) & mine):
            continue
        fn = _oracle(d)
        if fn is not None:
            oracles.append((key, fn))
    if len(oracles) < 2:
        return []
    out = []
    for i, w in enumerate(c.get("worked_examples") or []):
        if not (isinstance(w, dict) and isinstance(w.get("input"), dict) and isinstance(w.get("expected"), dict)):
            continue
        votes: Dict[str, list] = {}
        for key, fn in oracles:
            payload = _Reads(w["input"])
            try:
                got = fn(payload)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(got, dict):
                continue
            if any(v is not None and k not in payload.read for k, v in w["input"].items()):
                continue                      # this card's new dimension: not theirs to judge
            for k, v in got.items():
                if k in w["expected"]:
                    votes.setdefault(k, []).append((key, v))
        wrong = []
        for k, vs in votes.items():
            mine_v = w["expected"][k]
            if any(v == mine_v for _, v in vs):
                continue
            tally: Dict[str, list] = {}
            for key, v in vs:
                tally.setdefault(repr(v), []).append(key)
            best = max(tally.values(), key=len)
            if len(best) >= 2:
                wrong.append(f"'{k}' = {mine_v!r} here, but delivered {', '.join(best)} compute "
                             f"{next(v for kk, v in vs if kk == best[0])!r}")
        if wrong:
            out.append(f"worked_examples {id_of(c, 'worked_examples', i)} {w['input']!r}: " + "; ".join(wrong[:4]))
    return out
