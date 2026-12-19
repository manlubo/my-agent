"""SessionStart: a role session gets its instructions plus the boundaries its rules set (see roles.py).

Plugin roles run as `claude --agent my-agent:<role> -n <role>`, project roles as `claude --agent <role> -n <role>`.
The agent files have empty bodies so Claude Code keeps its default system prompt; the role text comes from here.
"""
import json
import sys

from roles import context, load, project_root


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    project = project_root(data)
    roles = load(project)
    key = str(data.get("agent_type") or "")
    if key in roles:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": context(key, roles, project)}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
