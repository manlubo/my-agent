"""PermissionRequest: role windows other than the approver (Creator) never show a permission dialog.

A call that would prompt is denied and logged in doc/planning/permissions.md with an id; the window sends the id to
the approver, who asks the user and sets the row to 승인 or 거절 (role-guard lets it do so only in a turn the user
started or answered). The same call from the same role then runs once; the row becomes 사용됨, and the next such
call asks again. Edits inside the role's writes and MCP servers its
mcp lists run without asking: the role file is the approval. Plain sessions and the approver's own window
keep the normal dialog: the user is there.

PermissionDenied: in auto mode no dialog is due, so the above never runs; the classifier refuses a call and this
logs it the same way. Nothing a hook prints there reaches the model: the role's boundaries (roles.describe) tell
it to send the refused call to the approver, and role-guard lets the same call through once the row says 승인.
Self-check: python -I tests/test_permission_relay.py from the my-agent repo root.
"""
import json
import re
import sys
import time

from approvals import request_id, set_row, state_of
from roles import (CONFIG, EDIT_TOOLS, PERMISSIONS, approver, edit_target, in_area, load, mcp_allowed, project_root,
                   session_role)

SHOWN = {"command", "description", "timeout", "file_path", "notebook_path", "content", "url", "prompt"}
HEADER = """# 권한 요청

다른 역할 창이 승인을 요청한 호출. 행은 훅이 추가한다. Creator가 사용자에게 물어 답을 받은 뒤 상태를 `승인` 또는
`거절`로 바꾼다. 승인은 같은 역할의 똑같은 호출 한 번에만 쓰인다. 쓰이면 `사용됨`이 되고, 같은 호출을 다시 하면
`대기`로 돌아가 다시 묻는다.

| id | 시각 | 역할 | 요청 | 상태 |
|---|---|---|---|---|
"""


def summary(tool: str, inp: dict, note: str = "") -> str:
    if "command" in inp:
        text = f"{tool}: `{inp['command']}`"
    elif inp.get("file_path") or inp.get("notebook_path"):
        text = f"{tool}: `{inp.get('file_path') or inp.get('notebook_path')}`"
        if isinstance(inp.get("content"), str):
            text += f" ({len(inp['content'])}자)"
    elif "url" in inp:
        text = f"{tool}: {inp['url']}"
    else:
        text = f"{tool}: {json.dumps(inp, ensure_ascii=False)[:500]}"
    extra = {k: v for k, v in inp.items() if k not in SHOWN}
    if extra and any(k in inp for k in ("command", "file_path", "notebook_path", "url")):
        text += " [" + ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)[:80]}" for k, v in extra.items()) + "]"
    text += f" ({note})" if note else ""
    # one table row: every character splitlines() breaks on goes, and | is escaped; the command is shown whole
    return re.sub(r"\s*[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+\s*", " ⏎ ", text).replace("|", "\\|")


def log(path, text: str, rid: str, state: str | None, who: str, what: str) -> None:
    """A new request gets a row; one whose approval was used waits again, with the time it was asked."""
    now = time.strftime("%Y-%m-%d %H:%M")
    if state == "사용됨":
        set_row(path, text.splitlines(), rid, "대기", now)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(HEADER if not text.splitlines() else "" if text.endswith("\n") else "\n")
        f.write(f"| {rid} | {now} | {who} | {what} | 대기 |\n")


def decide(behavior: str, message: str = "") -> None:
    decision = {"behavior": behavior, **({"message": message} if message else {})}
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}},
                     ensure_ascii=False))


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
        project = project_root(data)
        roles = load(project)
        key, boss = session_role(data, roles), approver(roles)
    except Exception:  # cannot tell whose window this is: keep the normal dialog
        return 0
    if not key or not boss or key == boss:
        return 0  # the user is at this window: let the dialog show
    boss_title = roles[boss]["title"]
    try:
        tool, inp = str(data.get("tool_name") or ""), data.get("tool_input") or {}
        rid, path = request_id(key, tool, inp, str(data.get("cwd") or "")), project / PERMISSIONS
        text = path.read_text("utf-8", errors="replace") if path.is_file() else ""
        state = state_of(text.splitlines(), rid)
        if data.get("hook_event_name") == "PermissionDenied":  # auto mode refused it: the approver can show the row
            if state in (None, "사용됨"):
                log(path, text, rid, state, roles[key]["title"],
                    summary(tool, inp, f"auto 모드 거절: {data.get('reason') or '사유 없음'}"))
            return 0
        target = edit_target(data, project)
        # role-guard ran first (PreToolUse) and kept this edit inside the role's writes; the role file is the approval.
        # Claude Code's own settings and git internals always go to the user.
        # plan files and this project's memory sit under ~/.claude but are the role's own when its writes allow them
        own = target and (CONFIG / "plans" in target.parents or in_area(target, "memory", project))
        protected = target and not own and ({".claude", ".git"} & {part.lower() for part in target.parts}
                                            or target.name.lower() == ".mcp.json")  # starts MCP servers
        if tool in EDIT_TOOLS and target and not protected and (own or roles[key]["writes"] is not None
                                                                 or project in target.parents
                                                                 or in_area(target, "temp", project)):
            decide("allow")
            return 0
        if tool.startswith("mcp__") and mcp_allowed(roles[key], tool):
            decide("allow")  # the role file's mcp list is the approval, as writes is for edits
            return 0
        if state == "승인":
            set_row(path, text.splitlines(), rid, "사용됨")  # one approval, one run: a command approved once must not run unasked later
            decide("allow")
        elif state == "거절":
            decide("deny", f"사용자가 권한 요청 {rid}를 거절했습니다. 다른 방법을 찾거나 {boss_title}에게 알리세요.")
        elif state is not None and state != "사용됨":
            decide("deny", f"권한 요청 {rid}는 아직 '{state or '대기'}' 상태입니다. {boss_title}의 답을 기다린 뒤 같은 호출을 다시 하세요.")
        else:
            log(path, text, rid, state, roles[key]["title"], summary(tool, inp))
            # a subagent hands the id back: its window does the asking (and may run the call once approved)
            how = (f"다시 시도하지 말고, 결과에 '권한 요청 {rid}: <무엇을 왜 하려는지 한 줄>'을 적어 부른 창에 돌려주세요. "
                   f"부른 창이 {boss_title}에게 요청합니다." if data.get("agent_id") else
                   f"{boss_title}에게 SendMessage로 '권한 요청 {rid}: <무엇을 왜 하려는지 한 줄>'을 보내세요. "
                   "승인 답이 오면 같은 호출을 그대로 다시 하세요.")
            decide("deny", "이 호출은 사용자 승인이 필요하고, 이 창은 사용자에게 묻지 않습니다. " + how)
    except Exception as e:  # never fall back to a dialog in this window
        decide("deny", f"권한 요청을 기록하지 못했습니다({e}). {boss_title}에게 이 호출과 오류를 알리세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
