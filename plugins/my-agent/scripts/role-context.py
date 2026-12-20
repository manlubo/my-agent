"""SessionStart: a role session gets its instructions plus the boundaries its rules set (see roles.py).
SubagentStart: a subagent of that session gets them too, cut to what its agent type needs (roles.sub_context).

UserPromptSubmit: a role session with no name yet is named after its role, so `claude --agent creator` needs no
`-n creator`. The name is the address other windows message. A title set at SessionStart shows on screen but is
no address, so the naming waits for the first prompt; a window that must be reachable before anyone types into it
(a role window) still starts with `-n <role>`.

The agent files have empty bodies so Claude Code keeps its default system prompt; the role text comes from here.
"""
import json
import sys

from roles import context, load, project_root, session_model, session_role, sub_context


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    agent = str(data.get("agent_type") or "")
    naming = data.get("hook_event_name") == "UserPromptSubmit"
    if naming and data.get("session_title"):
        return 0  # named already: by -n, by /rename, or by this hook on the first prompt
    project = project_root(data)
    roles = load(project)
    if naming:
        if agent in roles:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                     "sessionTitle": agent.split(":")[-1]}}, ensure_ascii=False))
        return 0
    if data.get("hook_event_name") == "SubagentStart":
        event, key = "SubagentStart", session_role(data, roles)  # the role of the session that called it
        text = sub_context(key, roles, project, agent) if key else ""
    else:
        event, text = "SessionStart", ""
        if agent in roles:  # the model comes at startup, not after /clear
            text = context(agent, roles, project, session_model(project, agent, str(data.get("model") or "")))
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
