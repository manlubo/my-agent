"""Self-check for plugins/my-agent/scripts/panes.py (role windows as herdr panes): python -I tests/test_panes.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts"
sys.path.insert(0, str(SCRIPTS))
from panes import place, plan  # noqa: E402


def term(address: str, tab: str = "tab1", busy: bool = False, role: str | None = None, **more) -> dict:
    """A core terminal as `hc get` shows it: the shell is in front when nothing runs in the pane."""
    labels = {"herdr.space": "sp1", "herdr.tab": tab, **({"my-agent.role": role} if role else {})}
    return {"address": address, "state": "live", "pid": 10, "foreground": {"pid": 99 if busy else 10}, "labels": labels,
            "parent": None, **more}


import panes  # noqa: E402

# a pane where Claude ran before gets a send from a terminal wrapped as a message: what the launcher types has no sender
seen, real, os.environ["HC_TERMINAL_ID"] = [], panes.subprocess.run, "t1"
panes.subprocess.run = lambda cmd, **kw: seen.append(kw.get("env")) or subprocess.CompletedProcess(cmd, 0, "{}", "")
panes.hc("send", "t2", "claude --agent web -n web")
panes.hc("get", "t2")
panes.subprocess.run = real
del os.environ["HC_TERMINAL_ID"]
assert seen[0] is not None and "HC_TERMINAL_ID" not in seen[0] and seen[1] is None, seen

me = term("t1", busy=True)
assert plan(me, [me], ["web", "qa"]) == [("web", "new", None), ("qa", "new", None)], "no other pane: split one off each"
assert plan(me, [me, term("t2"), term("t3", busy=True)], ["web", "qa"]) == [("web", "reuse", "t2"), ("qa", "new", None)], \
    "an idle pane of the tab is used first, a busy one never"
assert plan(me, [me, term("t2", role="web", busy=True), term("t3")], ["web", "qa"]) == \
    [("web", "running", "t2"), ("qa", "reuse", "t3")], "a role already running is left alone"
assert plan(me, [me, term("t2", role="web")], ["web", "qa"]) == [("web", "reuse", "t2"), ("qa", "new", None)], \
    "a role's own pane is its again after Claude exits, and nobody else's"
assert plan(me, [me, term("t2", tab="tab2"), term("t3", parent="t1"), term("t4", state="finished")], ["web"]) == \
    [("web", "new", None)], "another tab's pane, an agent's helper and a finished terminal are not taken"
assert plan(me, [me, term("t2", tab="tab2", role="web", busy=True)], ["web"]) == [("web", "running", "t2")], \
    "a role moved to another tab still counts as running"
by_hand = term("t2", busy=True, foreground={"pid": 99, "argv": ["cmd.exe", "/c", "C:\\x\\claude.cmd --agent web -n web"]})
assert plan(me, [me, by_hand, term("t3")], ["web", "web-admin"]) == [("web", "running", "t2"), ("web-admin", "reuse", "t3")], \
    "a role window the user started by hand is running too; a longer name is another role"
print("ok  plan: running roles left alone, idle panes of the tab reused, the rest split off")

# where the next pane is cut: the caller's first, then the largest role pane, across its longer side. Sizes after
# each cut are what panes.split leaves: half on the side that was cut
creator, cuts, held = {"address": "t1", "cols": 283, "rows": 70}, [], []
for n in range(4):
    target, direction = place(creator, held)
    cuts.append((target["address"], direction))
    target["cols" if direction == "right" else "rows"] //= 2
    held.append({"address": f"r{n + 1}", "cols": target["cols"], "rows": target["rows"]})
assert cuts == [("t1", "right"), ("r1", "down"), ("r1", "right"), ("r2", "right")], cuts
assert creator["cols"] == 141 and all((p["cols"], p["rows"]) == (70, 35) for p in held), "Creator keeps the left half; four roles make a 2x2 grid"
print("ok  place: the first cut is beside the Creator, later ones tile the role panes into a grid")

with tempfile.TemporaryDirectory() as tmp:
    proj = Path(tmp, "proj")
    (proj / "doc/roles").mkdir(parents=True)
    (proj / "doc/roles/web.md").write_text("---\ndescription: 웹\nwrites: [src]\n---\n# 역할: web\n", "utf-8")
    plain = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}  # the tests may run inside herdr
    env = {**plain, "CLAUDE_PROJECT_DIR": str(proj), "CLAUDE_CONFIG_DIR": str(Path(tmp, "config"))}

    def run(script: str, *args: str, stdin: str = "", **more) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPTS / script), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", cwd=proj, env={**env, **more})

    out = run("panes.py")
    assert out.returncode == 0 and "claude --agent web -n web" in out.stdout and "herdr 안이 아니라" in out.stdout, out
    out = run("panes.py", "nobody")
    assert out.returncode == 1 and "nobody" in out.stdout and "web" in out.stdout, out
    print("ok  outside herdr the commands are printed for the user; an unknown role is refused")

    def told(agent: str, **more) -> str:
        data = {"hook_event_name": "SessionStart", "cwd": str(proj), "agent_type": agent}
        return json.loads(run("role-context.py", stdin=json.dumps(data), **more).stdout)["hookSpecificOutput"]["additionalContext"]

    assert "panes.py" not in told("my-agent:creator") and "사용자가 `claude --agent <이름> -n <이름>`" in told("my-agent:creator")
    inside = told("my-agent:creator", HC_TERMINAL_ID="t1")
    assert 'scripts/panes.py" <이름>`으로 직접 띄운다' in inside and "그 명령이 안 되면 사용자가" in inside, inside
    assert "panes.py" not in told("web", HC_TERMINAL_ID="t1"), "only the Creator is told how to open windows"
    print("ok  the Creator is told the launcher only inside herdr")
