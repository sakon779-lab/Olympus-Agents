"""Which version is a project's database at — and take it somewhere else (core/migrations).

For a project that declares `"migrations"` in its `.olympus/project.json`. The changelog is read
from a clone of the project repo (Apollo's by default: origin/main as last fetched; `--workspace`
names another checkout), the database from `SCHEMA_DB_<PREFIX>` (`--db` names another one).

    python -m tools.db_version ONODE                      # where the QA database is, what it still lacks
    python -m tools.db_version ONODE --update             # bring it up to the changelog
    python -m tools.db_version ONODE --rollback ONODE-60 --preview    # the SQL a rollback would run
    python -m tools.db_version ONODE --rollback ONODE-60  # take the database back to that card
    python -m tools.db_version ONODE --build ONODE-58 --db postgresql://u:p@localhost:5555/old
                                                          # an (empty) database at an OLDER version
    python -m tools.db_version ONODE-70 --write --workspace <checkout>   # (re)write a card's file from its contract
    python -m tools.db_version --build-image              # the tool's image with the Postgres driver

`--rollback` DROPs what later cards added — the data in it goes too. It is a person's command:
no agent and no chain step calls it.
"""
import argparse
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()      # ✅/❌ and "…" on a cp874/cp1252 console (evals/test_cli_utf8)


def build_image(image: str) -> int:
    """`liquibase:5.0` ships no JDBC driver; one `lpm add` bakes Postgres's in."""
    d = tempfile.mkdtemp(prefix="olympus_liquibase_")
    with open(os.path.join(d, "Dockerfile"), "w", encoding="utf-8", newline="\n") as f:
        f.write("FROM liquibase:5.0\nRUN lpm add postgresql --global\n")
    print(f"building {image} (FROM liquibase:5.0 + the PostgreSQL JDBC driver)…")
    return subprocess.run(["docker", "build", "-q", "-t", image, d]).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("key", nargs="?", help="a card key or a project prefix (ONODE-60, ONODE)")
    ap.add_argument("--workspace", help="a checkout of the project repo (default: Apollo's clone)")
    ap.add_argument("--db", help="postgresql://user:pass@host:port/db (default: SCHEMA_DB_<PREFIX>)")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--rollback", metavar="TAG")
    ap.add_argument("--preview", action="store_true", help="with --rollback: show the SQL, run nothing")
    ap.add_argument("--build", metavar="TAG", help="bring --db (an empty database) up to TAG")
    ap.add_argument("--write", action="store_true", help="write the card's changeset file from its contract")
    ap.add_argument("--build-image", action="store_true")
    a = ap.parse_args()

    from core import migrations as mg
    if a.build_image:
        return build_image(os.getenv("MIGRATIONS_IMAGE") or mg.DEFAULT_IMAGE)
    if not a.key:
        ap.error("a card key or a project prefix is needed")
    key = a.key.strip().upper()
    card = key if "-" in key else f"{key}-1"

    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Apollo"
    try:
        cfg = mg.declared(card)
    except ValueError as e:
        print(f"❌ {e}")
        return 2
    if not cfg:
        print(f"ℹ️ {key.split('-')[0]} declares no \"migrations\" in .olympus/project.json — its schema is not versioned "
              f"(contracts' schema_changes are executed directly at deploy).")
        return 0
    ws = a.workspace or settings.workspace_for("Apollo", card)
    if not os.path.isdir(ws):
        print(f"❌ no checkout at {ws} — name one with --workspace")
        return 2
    uri = a.db or mg.db_uri(card)

    if a.write:
        from core.contract_store import contract_from_git
        contract = contract_from_git(key)
        if not contract:
            print(f"❌ no design contract for {key}")
            return 2
        problems = mg.rollback_problems(contract)
        if problems:
            print("❌ the contract cannot be versioned:\n" + "\n".join(f"  - {p}" for p in problems))
            return 1
        written = mg.write_card(ws, key, contract, cfg)
        print(f"✅ {key}: wrote {written}" if written else f"ℹ️ {key}: nothing to write (no schema_changes, or the files are current)")
        return 0
    if not uri:
        print(f"❌ no database: set SCHEMA_DB_{key.split('-')[0]} or pass --db")
        return 2
    if a.build:
        if not a.db:
            print("❌ --build needs --db: it is for a database you made for the purpose, never the QA one by default")
            return 2
        ok, rep = mg.build_at(card, ws, a.build, uri, cfg)
    elif a.rollback:
        ok, rep = mg.rollback_to(card, ws, a.rollback, uri, cfg, preview=a.preview)
    elif a.update:
        ok, rep = mg.update(card, ws, uri, cfg)
    else:
        at = mg.current_tag(card, ws, uri, cfg)
        ok, rep = mg.pending(card, ws, uri, cfg)
        rep = f"database at: {at or '(no tag in its ledger — never migrated by the tool)'}\n{rep}"
    print(("✅ " if ok else "❌ ") + rep)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
