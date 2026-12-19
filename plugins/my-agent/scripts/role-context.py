"""SessionStart: a role session gets its instructions plus the boundaries its rules set (see roles.py).
SubagentStart: a subagent of that session gets them too, cut to what its agent type needs (roles.sub_context).

Plugin roles run as `claude --agent my-agent:<role> -n <role>`, project roles as `claude --agent <role> -n <role>`.
The agent files have empty bodies so Claude Code keeps its default system prompt; the role text comes from here.
"""
import json
import sys

from roles import context, load, project_root, session_role, sub_context


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    project = project_root(data)
    roles = load(project)
    agent = str(data.get("agent_type") or "")
    if data.get("hook_event_name") == "SubagentStart":
        event, key = "SubagentStart", session_role(data, roles)  # the role of the session that called it
        text = sub_context(key, roles, project, agent) if key else ""
    else:
        event, text = "SessionStart", context(agent, roles, project) if agent in roles else ""
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
