# -*- coding: utf-8 -*-
"""What a test SUITE file is, for every stack — one definition (11 Nov 2026).

Four places had their own pattern for "is this a test file": the retired-cases drift check, the
KB coverage check (through it), Artemis's post-green KB sync, and the tests-must-pass guard. All
four knew `.robot` and `.spec/.test.{ts,js}`; none knew a Maestro flow, which is ONE FILE PER
CASE in a folder named for the card — `tests/<svc>/<KEY>/<CaseID>.yaml` (react-native/maestro
stack, 4 Nov 2026). So ONODE-14's 11 delivered flows read as a "deleted suite" every KB sync
round, never reached the graph as TestScripts, and writing a flow after a green run did not
re-arm the tests-must-pass gate. A stack added later is added HERE, once.
"""
import re

ROBOT = re.compile(r"\.robot$", re.I)
SPEC = re.compile(r"\.(?:spec|test)\.[cm]?[jt]sx?$", re.I)
# a Maestro flow: <KEY>/<CaseID>.yaml — a subflow or config yaml under tests/ is not a suite file
FLOW = re.compile(r"(?:^|/)([A-Z][A-Z0-9]+-\d+)/(TC-\d+)\.ya?ml$", re.I)


def _norm(path) -> str:
    return str(path or "").replace("\\", "/")


def flow_case(path):
    """(KEY, CaseID) for a Maestro flow path, else None. Needs the PATH, not a basename."""
    m = FLOW.search(_norm(path))
    return (m.group(1).upper(), m.group(2).upper()) if m else None


def is_suite_file(path) -> bool:
    """A suite file of any supported stack — writing one invalidates the last green run."""
    p = _norm(path)
    return bool(ROBOT.search(p) or SPEC.search(p) or flow_case(p))


_OWN = re.compile(r"(?:^|/)([A-Z][A-Z0-9]+-\d+)(?:\.(?:spec|test)\.[cm]?[jt]sx?|\.robot)$", re.I)


def suite_card(path):
    """The card KEY a suite file is named for (`<KEY>.spec.ts`, `<KEY>.robot`, a flow under
    `<KEY>/`), else None — `health.spec.ts` or `harness.spec.ts` belong to no card."""
    p = _norm(path)
    fc = flow_case(p)
    if fc:
        return fc[0]
    m = _OWN.search(p)
    return m.group(1).upper() if m else None
