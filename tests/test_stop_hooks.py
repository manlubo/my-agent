"""Self-check for role-context.py, wiki-reminder.py and context-warn.py: python -I tests/test_stop_hooks.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts"
CREATOR = "my-agent:creator"


def run(script: str, **data) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script)], input=json.dumps(data), text=True,
                          encoding="utf-8", capture_output=True)


def user(text: str) -> dict:
    return {"type": "user", "message": {"content": text}}


def relayed(text: str) -> dict:
    """Another window's message as Claude Code records it: a meta user entry."""
    return {"type": "user", "isMeta": True, "message": {"content": "Another Claude session sent a message:\n"
            f'<cross-session-message from="uds:x" from-name="dev" from-mode="prompting">\n{text}\n</cross-session-message>'}}


def tool(name: str, **inp) -> dict:
    uid = "t" + str(abs(hash((name, json.dumps(inp, sort_keys=True)))))
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}


def ok(call: dict, error: bool = False) -> tuple:
    """The call followed by its result."""
    uid = call["message"]["content"][0]["id"]
    return call, {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": uid,
                                                           "is_error": error, "content": "x"}]}}


def said(tokens: int) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "."}],
                                             "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens}}}


with tempfile.TemporaryDirectory() as tmp:
    def transcript(*entries) -> str:
        path = os.path.join(tmp, "t.jsonl")
        flat = [x for e in entries for x in (e if isinstance(e, tuple) else (e,))]
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(e, ensure_ascii=False) for e in flat))
        return path

    # role-context: the Creator gets roles/creator.md, others get nothing
    out = run("role-context.py", agent_type=CREATOR).stdout
    assert "역할: Creator" in json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert run("role-context.py", agent_type=None).stdout == ""
    assert run("role-context.py", agent_type="my-agent:nobody").stdout == ""
    print("ok  role-context injects the Creator role, nothing for other sessions")

    # wiki-reminder: asks once when a step finished without a wiki record
    spec = tool("Write", file_path="C:/p/doc/planning/2026-12-18-x.md", content="x")
    report = relayed("완료 보고: 커밋 abc1234")
    cases = [
        ((user("기획해줘"), spec), 2),                                           # spec written, not delegated
        ((user("기획해줘"), spec, tool("SendMessage", to="dev", message="doc/planning/2026-12-18-x.md 구현")), 0),
        ((user("기획해줘"), spec, tool("SendMessage", to="dev", message="권한 요청 abc 승인")), 2),  # no spec sent
        ((report,), 2),                                                          # report arrived
        ((user("go"), report), 2),                                               # report arrived mid-turn
        ((report, ok(tool("Skill", skill="obsidian-wiki:save"))), 0),            # recorded
        ((report, ok(tool("Skill", skill="obsidian-wiki:save"), error=True)), 2),  # the save failed
        ((report, tool("Skill", skill="obsidian-wiki:save")), 2),                # no result yet
        ((report, ok(tool("Bash", command="wsl -e python3 core.py workflow apply b --approved-plan-sha256 h"))), 0),
        ((user("질문"), tool("Read", file_path="a.md")), 0),                     # nothing finished
        ((report, user("다음 질문")), 0),                                         # old turn's report does not count
        ((relayed("명세의 docs가 doc 맞나요?"),), 0),
        ((user("go"), tool("Skill", skill="obsidian-wiki:save"), relayed("완료 보고: 커밋 b")), 2),  # a new report
        ((user("장부 정리"), tool("Edit", file_path="C:/p/doc/planning/ledger.md", old_string="a", new_string="b")), 0),
        ((), 0),                                                                 # no turn at all
    ]
    for entries, code in cases:
        got = run("wiki-reminder.py", agent_type=CREATOR, transcript_path=transcript(*entries)).returncode
        assert got == code, (entries, got)
    path = transcript(report)
    assert run("wiki-reminder.py", agent_type=CREATOR, transcript_path=path, stop_hook_active=True).returncode == 0
    assert run("wiki-reminder.py", agent_type="my-agent:dev", transcript_path=path).returncode == 0
    assert run("wiki-reminder.py", agent_type=CREATOR, transcript_path=os.path.join(tmp, "missing")).returncode == 0
    print(f"ok  wiki-reminder: {len(cases)} turn shapes, asks once, Creator only, missing transcript is silent")

    # context-warn: a message only on the turn that crosses a threshold
    def warn(*entries) -> str:
        return run("context-warn.py", transcript_path=transcript(*entries)).stdout

    assert "125k" in json.loads(warn(user("a"), said(100_000), user("b"), said(125_000)))["systemMessage"]
    assert warn(user("a"), said(125_000), user("b"), said(130_000)) == ""      # crossed earlier already
    assert warn(user("a"), said(50_000), user("b"), said(60_000)) == ""
    assert "165k" in warn(user("a"), said(150_000), user("b"), said(165_000))
    crossing = transcript(user("a"), said(100_000), user("b"), said(125_000))
    assert run("context-warn.py", transcript_path=crossing, stop_hook_active=True).stdout == "", "said once per turn"
    assert warn(said(125_000)) == "", "no turn start: nothing to compare"
    # a role window's turns all start with another window's message
    assert "125k" in warn(relayed("a"), said(100_000), relayed("b"), said(125_000)), "role windows are warned too"
    assert warn(relayed("a"), said(125_000), relayed("b"), said(130_000)) == ""
    print("ok  context-warn fires once per threshold, once per turn")
