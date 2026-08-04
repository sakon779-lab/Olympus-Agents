"""Answer "how much did this card cost?" from agent_token_usage — deterministic, no LLM.

Apollo could already reach jira_knowledge, the test tables and the status history, but NOT
agent_token_usage: the analyst's SQLDatabase was built with an explicit include_tables list that
the effort table was never added to. So the one number the pilot is actually judged on — what a
card cost to build — was visible on a Grafana dashboard and unanswerable in conversation.

Why a hand-written report rather than letting the SQL analyst loose on the table: these are four
fixed aggregations. Generating them costs a model call, can silently mis-join, and gives a
different answer to the same question on different days. The numbers are the point here, so they
are computed the same way every time.

Attribution is reported, never assumed. A call is tagged with an issue key by
core.agent_context.tag_run_from_task, which only fires for runs whose task text names a ticket —
so tool calls, syncs, ad-hoc queries and anything run before tagging existed carry no key. Every
report states how much of the window is attributed, because a per-card total that quietly omits a
third of the spend is worse than no number at all.
"""
from sqlalchemy import create_engine, text

from core.config import settings

_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        _engine = create_engine(settings.DATABASE_URI)
    return _engine


def _fmt(n) -> str:
    return f"{int(n or 0):,}"


def _coverage_line(conn, project: str = None) -> str:
    where, params = "", {}
    if project:
        where = "WHERE issue_key LIKE :p OR issue_key IS NULL"
        params = {"p": f"{project}-%"}
    row = conn.execute(text(f"""
        SELECT count(*) AS calls,
               count(*) FILTER (WHERE issue_key IS NOT NULL) AS tagged,
               coalesce(sum(input_tokens + output_tokens), 0) AS tok,
               coalesce(sum(input_tokens + output_tokens)
                        FILTER (WHERE issue_key IS NOT NULL), 0) AS tok_tagged
        FROM agent_token_usage {where}"""), params).one()
    calls, tagged, tok, tok_tagged = row
    if not calls:
        return "no usage rows recorded"
    pct = 100.0 * tok_tagged / tok if tok else 0.0
    return (f"attribution: {tagged:,}/{calls:,} calls carry an issue key "
            f"({pct:.0f}% of tokens). Untagged calls are tool/sync/ad-hoc work and runs from "
            f"before tagging existed — they are real spend that no card is charged for.")


def effort_for_issue(issue_key: str) -> str:
    """Per-agent token + wall-clock breakdown for one ticket."""
    key = (issue_key or "").strip().upper()
    if not key:
        return "❌ issue_key is required"
    with _get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT agent,
                   count(*) AS calls,
                   sum(input_tokens) AS inp,
                   sum(coalesce(cached_input_tokens, 0)) AS cached,
                   sum(output_tokens) AS outp,
                   sum(coalesce(total_duration_s, 0)) AS secs
            FROM agent_token_usage
            WHERE issue_key = :k
            GROUP BY agent ORDER BY sum(input_tokens + output_tokens) DESC"""),
                            {"k": key}).fetchall()
        if not rows:
            return (f"No usage recorded for {key}. Either no agent run was tagged with it "
                    f"(the work may have been done before run tagging, or by a tool call), "
                    f"or the key does not exist.")

        lines = [f"📊 Token usage for {key}", "",
                 f"{'agent':<12}{'calls':>7}{'input':>12}{'cached':>12}{'output':>10}{'minutes':>10}",
                 "-" * 63]
        t_calls = t_in = t_cached = t_out = 0
        t_secs = 0.0
        for agent, calls, inp, cached, outp, secs in rows:
            lines.append(f"{(agent or '-'):<12}{calls:>7}{_fmt(inp):>12}{_fmt(cached):>12}"
                         f"{_fmt(outp):>10}{(secs or 0) / 60:>10.1f}")
            t_calls += calls
            t_in += inp or 0
            t_cached += cached or 0
            t_out += outp or 0
            t_secs += secs or 0
        lines.append("-" * 63)
        lines.append(f"{'TOTAL':<12}{t_calls:>7}{_fmt(t_in):>12}{_fmt(t_cached):>12}"
                     f"{_fmt(t_out):>10}{t_secs / 60:>10.1f}")
        lines.append("")
        lines.append(f"total tokens: {_fmt(t_in + t_out)} "
                     f"({_fmt(t_in)} in / {_fmt(t_out)} out; {_fmt(t_cached)} of the input was "
                     f"a cache hit)")
        return "\n".join(lines)


def effort_for_project(project: str, top: int = 15) -> str:
    """Project total plus the heaviest cards and the per-agent split."""
    proj = (project or "").strip().upper()
    if not proj:
        return "❌ project is required (e.g. PLRS)"
    like = f"{proj}-%"
    with _get_engine().connect() as conn:
        total = conn.execute(text("""
            SELECT count(*) AS calls, count(DISTINCT issue_key) AS cards,
                   coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0),
                   coalesce(sum(coalesce(cached_input_tokens, 0)), 0),
                   coalesce(sum(coalesce(total_duration_s, 0)), 0)
            FROM agent_token_usage WHERE issue_key LIKE :l"""), {"l": like}).one()
        calls, cards, inp, outp, cached, secs = total
        if not calls:
            return f"No tagged usage for project {proj}."

        lines = [f"📊 Token usage — project {proj}", "",
                 f"cards with recorded usage : {cards}",
                 f"calls                     : {calls:,}",
                 f"input tokens              : {_fmt(inp)}  ({_fmt(cached)} cache hits)",
                 f"output tokens             : {_fmt(outp)}",
                 f"total tokens              : {_fmt(inp + outp)}",
                 f"model wall-clock          : {secs / 3600:.1f} hours", ""]

        lines.append(f"per agent:")
        lines.append(f"  {'agent':<12}{'calls':>7}{'total tokens':>15}{'share':>8}")
        for agent, c, tok in conn.execute(text("""
                SELECT agent, count(*), sum(input_tokens + output_tokens) AS tok
                FROM agent_token_usage WHERE issue_key LIKE :l
                GROUP BY agent ORDER BY tok DESC"""), {"l": like}):
            share = 100.0 * (tok or 0) / (inp + outp) if (inp + outp) else 0
            lines.append(f"  {(agent or '-'):<12}{c:>7}{_fmt(tok):>15}{share:>7.0f}%")

        lines.append("")
        lines.append(f"heaviest {top} cards:")
        lines.append(f"  {'card':<12}{'calls':>7}{'total tokens':>15}")
        for key, c, tok in conn.execute(text("""
                SELECT issue_key, count(*), sum(input_tokens + output_tokens) AS tok
                FROM agent_token_usage WHERE issue_key LIKE :l
                GROUP BY issue_key ORDER BY tok DESC LIMIT :n"""), {"l": like, "n": top}):
            lines.append(f"  {key:<12}{c:>7}{_fmt(tok):>15}")

        lines.append("")
        lines.append(_coverage_line(conn, proj))
        return "\n".join(lines)


def report_agent_effort(question: str = "") -> str:
    """Route a plain-language question to the right report.

    A ticket key anywhere in the text wins; otherwise a project prefix; otherwise everything.
    """
    import re

    text_q = (question or "").upper()
    m = re.search(r"\b([A-Z][A-Z0-9]*)-(\d+)\b", text_q)
    if m:
        return effort_for_issue(m.group(0))

    m = re.search(r"\b(PLRS|SCRUM)\b", text_q)
    if m:
        return effort_for_project(m.group(1))

    with _get_engine().connect() as conn:
        lines = ["📊 Token usage — all projects", "",
                 f"  {'project':<10}{'cards':>7}{'calls':>8}{'total tokens':>15}"]
        for proj, cards, calls, tok in conn.execute(text("""
                SELECT split_part(issue_key, '-', 1) AS proj, count(DISTINCT issue_key),
                       count(*), sum(input_tokens + output_tokens) AS tok
                FROM agent_token_usage WHERE issue_key IS NOT NULL
                GROUP BY 1 ORDER BY tok DESC""")):
            lines.append(f"  {proj:<10}{cards:>7}{calls:>8}{_fmt(tok):>15}")
        lines.append("")
        lines.append(_coverage_line(conn))
        lines.append("")
        lines.append("Ask again with a card (\"PLRS-99\") or a project (\"PLRS\") for the breakdown.")
        return "\n".join(lines)
