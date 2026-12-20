"""Open the project's role windows as herdr panes beside the caller's: python3 panes.py [role ...]

Run by the Creator inside herdr (the Herdr app with herdr-core, `hc`): each role gets `claude --agent <role> -n <role>`
in a pane of the caller's tab. With no role named, every project role. A pane already running its role is left alone;
a pane whose shell sits idle is used before a new one is split off. Outside herdr it prints the commands for the user.
A role window the user started by hand counts as running too: its command line names the role.

A new pane is cut from the largest role pane of the tab (the first from the caller's), across its longer side, so
the windows tile into a grid rather than a row of slivers: `herdr-app do pane.split`. Without the app's window, herdr
still shows a core terminal as a pane of the tab its herdr.space and herdr.tab labels name (the app's AGENTS.md), and
places it itself. The role a pane was given is kept as the label my-agent.role. The command is typed into the pane's
shell, which stays when Claude exits: the next start finds that pane again.
Self-check: python -I tests/test_panes.py from the repo root.
"""
import json
import os
import re
import shutil
import subprocess
import sys

from roles import PREFIX, load, project_root

ROLE = "my-agent.role"
NO_WINDOW = (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError)  # herdr-app is not there to ask


def command(role: str) -> str:
    return f"claude --agent {role} -n {role}"


def idle(t: dict) -> bool:
    """Is the pane's own shell in front, with nothing running in it?"""
    return (t.get("foreground") or {}).get("pid") == t.get("pid")


def runs(t: dict, role: str) -> bool:
    """Does the pane's program run as this role (claude --agent web), whoever started it?"""
    line = " ".join((t.get("foreground") or {}).get("argv") or [])
    return re.search(rf"--agent[ =]+[\"']?{re.escape(role)}(?![\w:.-])", line) is not None


def plan(me: dict, terminals: list[dict], wanted: list[str]) -> list[tuple[str, str, str | None]]:
    """(role, what, pane address) for each wanted role. what: "running" (its pane is busy), "reuse" (an idle pane:
    the role's own from before, else one of the caller's tab that no role has taken), "new" (split one off)."""
    tab = me["labels"].get("herdr.tab")
    others = [t for t in terminals if t["address"] != me["address"] and t.get("state") == "live"]
    # a helper an agent started (it has a parent) is no pane of the user's
    free = [t for t in others if idle(t) and ROLE not in t["labels"] and t["labels"].get("herdr.tab") == tab
            and not t.get("parent")]
    out = []
    for role in wanted:
        own = next((t for t in others if runs(t, role)), None) or next((t for t in others if t["labels"].get(ROLE) == role), None)
        if own:
            out.append((role, "reuse" if idle(own) else "running", own["address"]))
        elif free:
            out.append((role, "reuse", free.pop(0)["address"]))
        else:
            out.append((role, "new", None))
    return out


def place(me: dict, held: list[dict]) -> tuple[dict, str]:
    """(pane to cut, "right" or "down") for one more role window: the largest pane a role holds in the tab, else the
    caller's, cut across its longer side. A cell is about 2.2 times as tall as it is wide."""
    target = max(held, key=lambda t: t["cols"] * t["rows"], default=me)
    return target, "right" if target["cols"] >= target["rows"] * 2.2 else "down"


def tool(name: str, *args: str) -> dict:
    """The JSON a herdr command prints: hc (the terminals) or herdr-app (the window)."""
    # herdr wraps what one terminal sends to a pane where an agent has run as a message (<hc from="t1">...</hc>),
    # and the shell left in that pane then runs the tag: what this types goes without a sender
    env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"} if args[:1] == ("send",) else None
    out = subprocess.run([shutil.which(name) or name, *args], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=30, stdin=subprocess.DEVNULL, env=env)
    if out.returncode:
        raise RuntimeError(f"{name} {args[0]}: {(out.stderr or out.stdout).strip()[:200]}")
    return json.loads(out.stdout or "{}")


def hc(*args: str) -> dict:
    return tool("hc", *args, "--json")


def pane_ids() -> dict[str, str]:
    """Terminal address -> pane id, from the app's window; empty when the window is not there to ask."""
    try:
        shown = tool("herdr-app", "ls")
    except NO_WINDOW:
        return {}
    return {t["terminal"]: t["pane"] for s in shown.get("spaces", []) for tab in s.get("tabs", [])
            for t in tab.get("terminals", []) if t.get("pane")}


def split(me: dict, held: list[dict], ids: dict[str, str], project, space: str, tab: str) -> dict:
    """A new pane with a shell in it, as the terminal it holds. The pane it was cut from now has half its size."""
    target, direction = place(me, held)
    try:
        made = tool("herdr-app", "do", "pane.split", "--pane", ids[target["address"]], "--direction", direction)
        ids[made["terminal"]] = made["pane"]
    except NO_WINDOW:
        # no window to ask: a terminal with the tab's labels still shows up there, where herdr puts it
        made = {"terminal": hc("run", "--bg", "--keep", "--no-parent", "--cwd", str(project), "--label",
                               f"herdr.space={space}", "--label", f"herdr.tab={tab}")["address"]}
    side = "cols" if direction == "right" else "rows"
    target[side] //= 2
    return {"address": made["terminal"], "cols": target["cols"], "rows": target["rows"], "labels": {}}


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    project = project_root({})
    roles = [k for k in load(project) if not k.startswith(PREFIX)]
    wanted = list(dict.fromkeys(argv)) or roles
    unknown = [r for r in wanted if r not in roles]
    if unknown or not wanted:
        print(f"역할 {', '.join(unknown) or '(없음)'}이 이 프로젝트에 없습니다. 있는 역할: {', '.join(roles) or '없음'}")
        return 1
    by_hand = "사용자에게 새 터미널에서 띄워 달라고 하세요:\n" + "\n".join("  " + command(r) for r in wanted)
    me_id = os.environ.get("HC_TERMINAL_ID")
    if not me_id or not shutil.which("hc"):
        print("herdr 안이 아니라 창을 직접 띄울 수 없습니다. " + by_hand)
        return 0
    me = hc("get", me_id)
    space, tab = me["labels"].get("herdr.space"), me["labels"].get("herdr.tab")
    if not space or not tab or "'" in str(project):  # the path goes into the pane's shell inside '...'
        print("이 창이 herdr의 pane이 아니거나 프로젝트 경로에 작은따옴표가 있어 직접 띄울 수 없습니다. " + by_hand)
        return 0
    terminals = [hc("get", t["address"]) for t in hc("ls", "--label", f"herdr.space={space}")["terminals"]]
    todo = plan(me, terminals, wanted)
    taken = {address for _, what, address in todo if what == "reuse"}
    # the panes roles hold in this tab, or are about to: the next cut comes from the largest of them
    held = [t for t in terminals if t["address"] != me["address"] and t.get("state") == "live"
            and t["labels"].get("herdr.tab") == tab and (ROLE in t["labels"] or t["address"] in taken)]
    ids, focused = {}, None
    if any(what == "new" for _, what, _ in todo):
        ids = pane_ids()
        try:
            focused = tool("herdr-app", "status")["focused_pane"] if ids else None
        except NO_WINDOW:
            focused = None
    for role, what, address in todo:
        if what == "running":
            print(f"{role}: 이미 켜져 있습니다 ({address})")
            continue
        if what == "new":
            pane = split(me, held, ids, project, space, tab)
            held.append(pane)
            address = pane["address"]
        hc("label", address, f"{ROLE}={role}")
        # shortcut: `cd '...'; cmd` is PowerShell and POSIX sh; a pane whose shell is cmd.exe needs starting by hand
        hc("send", address, f"cd '{project.as_posix()}'; {command(role)}")
        print(f"{role}: {'새 pane' if what == 'new' else '있던 pane'}에서 켰습니다 ({address})")
    if focused:  # a split takes the keyboard: give it back to the pane the user was in
        try:
            tool("herdr-app", "do", "pane.focus", "--pane", focused)
        except NO_WINDOW:
            pass
    if any(what != "running" for _, what, _ in todo):
        print("창이 뜨는 데 몇 초 걸립니다. ListAgents에 역할 이름이 보이면 SendMessage를 보내세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
