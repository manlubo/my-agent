"""Rows of doc/planning/permissions.md: the calls a role window needed the user's approval for.

permission-relay.py logs them and answers the ones that come back; role-guard.py lets an approved call through in auto
mode, where the call comes back to no dialog. A row is found by its id: the role, the tool and what it would run.
"""
import hashlib
import json
import re

# Claude rewords these on a retry; they do not change what runs
VOLATILE = {"description", "timeout"}
VOLATILE_FOR = {"WebFetch": {"prompt"}}


def request_id(role: str, tool: str, inp: dict, cwd: str) -> str:
    kept = {k: v for k, v in inp.items() if k not in VOLATILE | VOLATILE_FOR.get(tool, set())}
    return hashlib.sha256(json.dumps([role, tool, kept, cwd], sort_keys=True).encode()).hexdigest()[:10]


def state_of(rows: list[str], rid: str) -> str | None:
    """The 상태 cell of the request's row (`승인` and **승인** count as 승인), None when there is no row."""
    for row in rows:
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))]
        if row.lstrip().startswith("|") and cells[0] == rid:
            return cells[-1].strip("`*").strip()
    return None


def set_row(path, rows: list[str], rid: str, state: str, when: str | None = None) -> None:
    """Rewrite the request's row with a new state (and time)."""
    out = []
    for row in rows:
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))]
        if row.lstrip().startswith("|") and cells[0] == rid:
            cells[1], cells[-1] = when or cells[1], state
            row = "| " + " | ".join(cells) + " |"
        out.append(row)
    path.write_text("\n".join(out) + "\n", "utf-8")
