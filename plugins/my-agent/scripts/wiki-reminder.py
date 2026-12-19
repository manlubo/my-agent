"""Stop hook for the wiki's owner (the Creator): when a task step finished this turn and nothing went to the wiki, block the stop
once and ask for a wiki record. Ported from ~/.claude/roles/pm-wiki.py.

Triggers (this turn only):
- a completion report (a message from another role window starting with `완료 보고`) arrived, or
- a doc/planning file was written and nothing was delegated in the same turn (a delegated spec is recorded
  when its report comes back).
A record counts when an obsidian-wiki save skill or a core `workflow apply` / `transaction apply` ran without
an error. A delegation is a SendMessage that names a doc/planning spec.
Self-check: python -I tests/test_stop_hooks.py from the my-agent repo root.
"""
import json
import re
import sys

import transcript

from roles import load, project_root

REPORT = re.compile(r"<cross-session-message[^>]*from=[^>]*>\s*완료 보고", re.I)  # questions and permission requests are no report


def needs_record(entries: list[dict]) -> bool:
    start = transcript.last_turn_start(entries)
    if start < 0:
        return False
    report = bool(REPORT.search(transcript.text_of(entries[start])))
    planning = delegated = recorded = False
    done = transcript.succeeded(entries[start + 1:])
    for e in entries[start + 1:]:  # a report arriving mid-turn starts a turn of its own
        for name, inp, uid in transcript.tool_uses(e):
            path = str(inp.get("file_path", "")).replace("\\", "/").lower()
            command = str(inp.get("command", ""))
            if name in ("Write", "Edit", "MultiEdit") and ("/doc/planning/" in path or path.startswith("doc/planning/")) \
                    and not path.endswith(("/permissions.md", "/ledger.md")):  # bookkeeping, not a spec
                planning = True
            elif name == "SendMessage" and "doc/planning/" in str(inp.get("message", "")).replace("\\", "/"):
                delegated = True
            elif name == "Skill" and "save" in str(inp.get("skill", "")) and uid in done:
                recorded = True
            elif name in ("Bash", "PowerShell") and re.search(r"\b(workflow|transaction)\s+apply\b", command) \
                    and uid in done:
                recorded = True
    return (report or (planning and not delegated)) and not recorded


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0  # never trap the session
    if data.get("stop_hook_active"):
        return 0  # asked once already this turn
    roles = load(project_root(data))
    if "wiki" not in roles.get(str(data.get("agent_type") or ""), {}).get("owns", []):
        return 0  # only the wiki's owner (the Creator) records
    try:
        entries = transcript.load(data["transcript_path"])
    except (KeyError, OSError, TypeError):
        return 0  # no transcript: never trap the session
    if not needs_record(entries):
        return 0
    print("이번 턴에 작업 단계가 끝났는데 위키에 기록하지 않았습니다. 남길 결정과 결과를 obsidian-wiki:save로 기록하고 "
          "사용자에게 '위키에 저장: <제목>' 한 줄로 알리세요. 남길 것이 정말 없으면 '위키 기록 없음: <이유>'라고 한 줄 쓰고 끝내세요.",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
