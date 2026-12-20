"""Stop hook for every session: say so (never block) when the context crosses a size threshold.
Ported from ~/.claude/roles/context-warn.py.

Role windows stay open for long and re-read their whole context every turn, so a fresh context is cheaper past
this point. The user is told only on the turn that crosses each threshold, so it does not repeat every turn.

A role window inside herdr clears itself instead: past the first threshold, on a turn that sent its completion
report and left no subagent running, /clear is typed into its own terminal once the turn is over. Its name stays
and the SessionStart hook gives it its rules again. The window the user talks to is never cleared: the approver
(the Creator) is told when clearing is safe instead, on a turn that put its decisions in the wiki. Its work in
progress is in the ledger and the wiki, and it reads both when it starts.
Self-check: python -I tests/test_stop_hooks.py from the my-agent repo root.
"""
import json
import os
import shutil
import subprocess
import sys
import time

import transcript

THRESHOLDS = (120_000, 160_000)


def context_size(entry: dict):
    if entry.get("type") != "assistant" or entry.get("isSidechain"):
        return None
    u = (entry.get("message") or {}).get("usage")
    if not u:
        return None
    return u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)


def crossed(entries: list[dict]):
    """(threshold or None, size) of the last turn: the threshold it crossed, and the context size it ended at."""
    start = transcript.last_turn_start(entries)
    if start < 0:
        return None
    before = [s for s in map(context_size, entries[:start]) if s is not None]
    now = [s for s in map(context_size, entries[start + 1:]) if s is not None]
    if not now:
        return None
    prev, cur = (before[-1] if before else 0), now[-1]
    hits = [t for t in THRESHOLDS if prev < t <= cur]
    return (hits[-1] if hits else None), cur


def reported(entries: list[dict]) -> bool:
    """Did the last turn send a completion report that went out?"""
    turn = entries[transcript.last_turn_start(entries) + 1:]
    sent = transcript.succeeded(turn)
    return any(name == "SendMessage" and uid in sent and str(inp.get("message") or "").lstrip().startswith("완료 보고")
               for e in turn for name, inp, uid in transcript.tool_uses(e))


def window(data: dict) -> tuple[str, str]:
    """(kind, herdr terminal). kind: "role" for a role window, "approver" for the window the user talks to as the
    approver, "" for a session with no role. The terminal is '' outside herdr."""
    from roles import approver, load, project_root  # runs git: only once the size is worth it
    roles = load(project_root(data))
    key = str(data.get("agent_type") or "")
    kind = "" if key not in roles else "approver" if key == approver(roles) else "role"
    terminal = os.environ.get("HC_TERMINAL_ID") or ""
    return kind, terminal if terminal and shutil.which("hc") else ""


def clear_later(terminal: str, path: str, start: int) -> None:
    """Start the process that types /clear once this turn is over; it outlives the hook."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([sys.executable, __file__, "--clear", terminal, path, str(start)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                     start_new_session=os.name != "nt")


def clear(terminal: str, path: str, start: int, wait: float = 1.0) -> bool:
    """Type /clear into the terminal once its turn is over. Not when another message started a turn meanwhile:
    that turn decides again when it ends."""
    os.environ.pop("HC_TERMINAL_ID", None)  # herdr wraps what a terminal sends to another as a message, not a command
    from panes import hc
    time.sleep(2 * wait)  # the hook that started this is still inside the turn
    for _ in range(60):
        if (hc("get", terminal).get("status") or {}).get("state") != "working":
            break
        time.sleep(wait)
    else:
        return False  # another Stop hook kept the turn going for long: a later turn decides
    if transcript.last_turn_start(transcript.load(path)) != start:
        return False
    hc("send", terminal, "/clear")
    time.sleep(3 * wait)
    # a message that landed between the check and the clear went with the old conversation, and its sender was told
    # it arrived: give it to the new conversation
    late = [transcript.text_of(e) for e in transcript.load(path)[start + 1:]
            if e.get("isMeta") and "<cross-session-message" in transcript.text_of(e)]
    if late:
        hc("send", terminal, "/clear 직전에 도착해 함께 지워진 메시지입니다. 이미 처리했는지 커밋과 장부로 확인하고, 안 했으면 "
           "처리하세요. 답은 메시지의 from 주소로 보냅니다: " + " / ".join(" ".join(m.split()) for m in late))
    return True


def main(argv: list[str]) -> int:
    if argv[:1] == ["--clear"]:
        clear(argv[1], argv[2], int(argv[3]))
        return 0
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if data.get("stop_hook_active"):
        return 0  # another Stop hook kept the turn going: this turn was already checked
    try:
        entries = transcript.load(data["transcript_path"])
    except (KeyError, OSError, TypeError):
        return 0  # no transcript: stay silent
    threshold, size = crossed(entries) or (None, 0)
    msg = ""
    if size >= THRESHOLDS[0]:
        kind, terminal = window(data)
        busy = bool(data.get("background_tasks"))  # a running subagent reports into this context
        big = f"컨텍스트가 약 {size // 1000}k 토큰이에요. 턴마다 이만큼 다시 읽어서 비용이 커요. "
        terminal = terminal if kind == "role" else ""
        if terminal and reported(entries) and not busy:
            clear_later(terminal, data["transcript_path"], transcript.last_turn_start(entries))
            msg = (f"컨텍스트가 약 {size // 1000}k 토큰이라, 완료 보고를 보낸 이 창을 /clear 합니다. "
                   "역할과 이름은 그대로예요. 진행 상황은 doc/planning/ledger.md와 위키에 남아 있어요.")
        elif kind == "approver" and not busy and transcript.wiki_recorded(
                entries[transcript.last_turn_start(entries) + 1:]):
            # said at every such turn, not once: each is a point where nothing lives only in the conversation
            msg = big + ("방금 위키에 기록했으니 지금 /clear 해도 됩니다. 진행 중인 일은 doc/planning/ledger.md에, 결정은 "
                         "위키에 있어서 새 대화가 거기서 이어집니다.")
        elif threshold and terminal:
            msg = big + "완료 보고를 보낸 턴이 끝나면 이 창이 스스로 /clear 합니다."
        elif threshold and kind == "approver":
            msg = big + "위키 기록이 끝나는 턴에 /clear 해도 되는 시점을 알려 드릴게요."
        elif threshold:
            msg = big + "지금 작업이 끝나면 이 창을 닫고 새로 띄우세요. 진행 상황은 doc/planning/ledger.md와 위키에 남아 있어요."
    if msg:
        print(json.dumps({"systemMessage": msg}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
