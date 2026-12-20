"""Role definitions shared by the hooks.

Plugin roles: plugins/my-agent/roles/<name>.md, run as `claude --agent my-agent:<name> -n <name>`.
Project roles: <project>/doc/roles/<name>.md, run as `claude --agent <name> -n <name>` (-n names the window: other
windows send it messages by that name). The hooks write the launch file
.claude/agents/<name>.md from it: Claude Code asks before every Claude edit under .claude/, hooks it does not ask.

A role file starts with its rules, then the instructions its session gets:
    ---
    description: 한 줄 설명       # project roles: shown for the agent
    model: sonnet                # project roles, optional
    writes: [src, tests, temp]   # the only places it may write; [*] for no limit; left out, nowhere (check() says so)
    owns: [src]                  # places only this role may write
    push: false                  # may run git push (commits are checked against the ledger)
    mcp: [playwright]            # the only MCP servers it may use, named as /mcp shows them; leave out for none,
    ---                          # [*] for all. Skills are not rules: the body says which to use and when
Areas: a folder relative to the project root, or wiki (the vault), memory (Claude memory), temp.
A project role also keeps doc/roles/<name>/evals.md (its test cases, made by the recruit skill); check() holds the
body to the sections, words and length the skill asks for.

Check a project's roles: python3 roles.py check <project>
What a role's session is told (its body and boundaries): python3 roles.py context <project> <role>
"""
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
PREFIX = "my-agent:"
KEYS = {"writes", "owns", "push", "mcp", "description", "model"}
PROJECT_ROLES = Path("doc") / "roles"
PERMISSIONS = Path("doc") / "planning" / "permissions.md"
GENERATED = "# my-agent 자동 생성"
SPECIAL = {"wiki": "위키", "memory": "Claude 메모리", "temp": "임시 폴더"}
TEMP = Path(tempfile.gettempdir()).resolve()
CONFIG = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").resolve()
SESSIONS = CONFIG / "my-agent-sessions"  # session id -> the role it started as (not in temp: cleanup would free subagents)
NAME = re.compile(r"[a-z][a-z0-9-]*")
MODEL = re.compile(r"[\w.\[\]-]+")
SECTIONS = ("하지 않을 일", "애매할 때", "완료 기준")  # a project role's body must have these
VAGUE = re.compile(r"적절(?:히|한|하게)|최대한|전문가(?:답게|처럼|다운)|고품질|퀄리티|알아서|\d+\s*년\s*차")
MAX_BODY, MIN_EVALS = 150, 5
# subagents that only look things up and report: they are told nothing of the role (its tokens buy nothing there)
ABOVE_SONNET = re.compile(r"opus|fable|mythos", re.I)  # session models whose pieces of work pay to run on sonnet
QUIET = {"Explore", "Plan", "claude-code-guide", "statusline-setup", "web-fetch", "role-sim", "role-grader"}
EDIT_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}


def project_root(data: dict) -> Path:
    """The git top level of where Claude was started (not the home folder), else that folder itself."""
    base = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()).resolve()
    try:
        out = subprocess.run(["git", "-C", str(base), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=10)
        top = Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        top = None
    return top if top and top != Path.home().resolve() else base


def edit_target(data: dict, project: Path) -> Path | None:
    tool, args = data.get("tool_name", ""), data.get("tool_input") or {}
    path = args.get(EDIT_TOOLS[tool]) if tool in EDIT_TOOLS else None
    if not isinstance(path, str) or not path:
        return None
    return (Path(data.get("cwd") or project) / plain_path(path)).resolve()


def plain_path(path: str) -> str:
    """Without the \\\\?\\ or \\\\.\\ prefix a Windows path may carry, so it compares with the plain form."""
    return re.sub(r"^(?:\\\\|//)[?.][\\/]", "", path)


def _scalar(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value


def fenced(text: str) -> bool:
    """Does the text start with a --- ... --- rules block?"""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    return text.startswith("---") and text.find("\n---", 3) >= 0


def split_frontmatter(text: str) -> tuple[dict, str]:
    """`key: value`, `key: [a, b]` and `key: true/false` between --- fences; the rest is the body. Quotes around a
    value are dropped, ` #` starts a comment, a leading BOM is ignored. Any other form (a `- item` list) leaves the
    key without a usable value, which check() reports."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    end = text.find("\n---", 3) if text.startswith("---") else -1
    if end < 0:
        return {}, text
    meta = {}
    for raw in text[3:end].splitlines():
        key, sep, value = raw.partition(":")
        key, value = key.strip(), _uncomment(value).strip()
        if not sep or not key or " " in key or key.startswith(("#", "-")):
            continue
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [_scalar(v) for v in value.strip("[]").split(",") if v.strip()]
        else:
            meta[key] = value == "true" if value in ("true", "false") else _scalar(value)
    return meta, text[end + 4:].lstrip("\n")


def _uncomment(value: str) -> str:
    """The value without a ` #` comment; a # inside quotes stays (description: "a: b # c"). A quote opens only where
    a value or list item starts, so Creator's in plain text does not."""
    quote = None
    for i, c in enumerate(value):
        if quote:
            quote = None if c == quote else quote
        elif c in "\"'" and value[:i].rstrip()[-1:] in ("", "[", ","):
            quote = c
        elif c == "#" and (i == 0 or value[i - 1].isspace()):
            return value[:i]
    return value


def _role(path: Path) -> dict:
    text = path.read_text("utf-8", errors="replace")
    rules, body = split_frontmatter(text)
    writes, owns, mcp = rules.get("writes"), rules.get("owns"), rules.get("mcp")
    # a missing or malformed rule limits rather than frees: no rules block, no writes, or writes that is not a list,
    # means nowhere (check() reports each); only [*] means no limit, as for mcp
    ok = fenced(text) and isinstance(writes, list)
    return {"title": path.stem.capitalize(), "rules": rules,
            "writes": None if ok and "*" in writes else writes if ok else [],
            "owns": owns if isinstance(owns, list) else [], "push": rules.get("push") is True,
            "mcp": mcp if isinstance(mcp, list) else [], "body": body,
            "path": path}


def mcp_allowed(role: dict, tool: str) -> bool:
    """May the role call this MCP tool (mcp__<server>__<tool>)? Server names are turned into the tool-name form the
    way Claude Code does it (plugin:a-b:docs -> plugin_a-b_docs, claude.ai X -> claude_ai_X)."""
    return "*" in role["mcp"] or any(
        tool.lower().startswith("mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", name).lower() + "__") for name in role["mcp"])


def load(project: Path) -> dict[str, dict]:
    """Roles by the agent_type their sessions carry."""
    roles = {PREFIX + p.stem: _role(p) for p in sorted((PLUGIN / "roles").glob("*.md"))}
    for p in sorted((project / PROJECT_ROLES).glob("*.md")):
        # a project role may not shadow a plugin role; a name that cannot be launched is no role (check() says so)
        if p.is_file() and NAME.fullmatch(p.stem) and PREFIX + p.stem not in roles:
            roles.setdefault(p.stem, _role(p))
    return roles


def remember_session(session: str, key: str) -> None:
    """SessionStart of a role session: its subagents look the role up here. Markers older than 30 days go."""
    if not re.fullmatch(r"[\w-]+", session):
        return
    SESSIONS.mkdir(parents=True, exist_ok=True)
    (SESSIONS / session).write_text(key, "utf-8")
    for old in SESSIONS.iterdir():
        try:
            if old.stat().st_mtime < time.time() - 30 * 86400:
                old.unlink()
        except OSError:  # another session removed it first
            pass


def session_model(project: Path, key: str, model: str) -> str:
    """The model a role's window runs on. SessionStart is told it at startup but not after /clear, so the last one
    seen for this role in this project is kept."""
    # shortcut: one note per role and project; two windows of one role on different models share the last started
    note = SESSIONS / re.sub(r"[^\w-]", "_", f"model-{project_key(project)}-{key}")[-200:]
    try:
        if not model:
            return note.read_text("utf-8").strip()
        SESSIONS.mkdir(parents=True, exist_ok=True)
        note.write_text(model, "utf-8")
    except OSError:
        pass
    return model


def session_role(data: dict, roles: dict) -> str | None:
    """The main thread's agent_type; a subagent (own agent_type, parent's session_id) inherits its session's role."""
    if data.get("agent_id"):
        session = str(data.get("session_id") or "")
        try:
            key = (SESSIONS / session).read_text("utf-8").strip() if re.fullmatch(r"[\w-]+", session) else ""
        except OSError:
            key = ""
    else:
        key = str(data.get("agent_type") or "")
    return key if key in roles else None


def approver(roles: dict) -> str | None:
    """The role that takes other windows' permission requests to the user: the owner of the permissions file."""
    return next((k for k, r in roles.items() if PERMISSIONS.parent.as_posix() in r["owns"]), None)


def vault_of(project: Path) -> Path:
    try:
        rel = json.loads((project / ".claude-obsidian.json").read_text("utf-8")).get("vault")
    except (OSError, ValueError, AttributeError):
        rel = None
    return (project / (rel if isinstance(rel, str) and rel else "doc/wiki")).resolve()


def area_root(area: str, project: Path) -> Path:
    if area == "wiki":
        return vault_of(project)
    if area == "temp":
        return TEMP
    if area == "memory":
        return memory_root(project)
    return (project / area).resolve()


@functools.lru_cache(maxsize=None)
def memory_root(project: Path) -> Path:
    """This project's own memory: ~/.claude/projects/<key>/memory (the folder Claude Code made, else its name)."""
    key = project_key(project)
    found = [d for d in (CONFIG / "projects").glob("*") if project_key(d.name) == key and d.is_dir()]
    return ((found[0] if found else CONFIG / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project))) / "memory").resolve()


def project_key(path) -> str:
    """How Claude Code names a project's folder under ~/.claude/projects (C:\\x\\my-app -> C--x-my-app), compared
    loosely."""
    return re.sub(r"[^a-z0-9]", "-", str(path).lower())


def in_area(target: Path, area: str, project: Path) -> bool:
    root = area_root(area, project)
    return target == root or root in target.parents


def label(area: str) -> str:
    return SPECIAL.get(area, area)


def describe(key: str, roles: dict[str, dict], git: bool = True, sub: bool = False, launcher: str = "",
             model: str = "") -> str:
    """The rules of one role, as the session is told them. git: the project is a git repository. sub: as a
    subagent of that session is told them: the same limits, none of the window's dealings with other windows.
    launcher: the command that opens role windows, when the approver can run it (inside herdr). model: the
    model the session started on, when the hook was told."""
    me = roles[key]
    lines = ["## 경계 (훅이 강제한다)"]
    if me["writes"] is None:
        lines.append("- 쓰기 제한 없음(아래 다른 역할 소유 폴더는 제외)")
    elif not me["writes"]:
        lines.append("- 쓸 수 있는 곳: 없음(읽기 전용 역할). 바꿀 것은 담당 역할에 맡긴다.")
    else:
        lines.append(f"- 쓸 수 있는 곳: {', '.join(map(label, me['writes']))}. 그 밖의 파일은 담당 역할에 맡긴다.")
    if git and me["writes"] != [] and not sub:
        # named paths: what another role staged stays out, so nobody waits for the other's commit
        lines.append("- 커밋: `git commit -m \"<메시지>\" -- <자기 파일>`로 자기 파일만 커밋한다(새 파일은 먼저 "
                     "`git add <파일>`). 다른 역할이 올려 둔 파일은 이 커밋에 섞이지 않는다. `git add .`, `git add -A`, "
                     "`git commit -a`, 경로 없이 남의 파일이 섞인 커밋은 훅이 막는다.")
    if "*" in me["mcp"]:
        lines.append("- MCP: 모두 쓸 수 있다")
    else:
        lines.append(f"- 쓸 수 있는 MCP: {', '.join(me['mcp'])}. 다른 MCP는 훅이 막는다." if me["mcp"] else
                     "- MCP: 쓸 수 없다. 필요하면 역할 파일에 추가해 달라고 요청한다.")
    if me["owns"]:
        lines.append(f"- 이 역할만 쓰는 곳: {', '.join(map(label, me['owns']))}")
    others = [f"{label(a)}({r['title']})" for k, r in roles.items() if k != key for a in r["owns"]]
    if others:
        lines.append(f"- 다른 역할 소유, 읽기만 가능: {', '.join(others)}")
    pushers = [r["title"] for r in roles.values() if r["push"]]
    boss = approver(roles)
    if git and not sub:
        lines.append("- push: 가능. 장부에 보고됨·배포됨인 커밋만 나간다."
                     + (" 사용자가 시작했거나 답한 턴에서만 한다." if key == boss else "") if me["push"]
                     else f"- push: 불가. {', '.join(pushers) or '아무도'}가 한다.")
    if boss and boss != key and not sub:
        lines.append(f"- 일 받기: {roles[boss]['title']}가 SendMessage로 일을 준다. 사용자에게 직접 묻지 않고, 확인·결정이 필요하면 "
                     f"{roles[boss]['title']}에게 보낸다. 받는 이 이름은 `{boss.split(':')[-1]}`이다. 명세의 `애매할 때 기본값`에 "
                     "있는 것은 묻지 않고 그대로 따른다. 명세에 없는 것도 되돌릴 수 있으면 하나를 골라 진행하고 완료 보고의 가정한 "
                     "것에 적는다. 범위가 바뀌거나 되돌리기 어려운 것만 묻는다.")
        lines.append(f"- 완료 보고: 일이 끝나면 {roles[boss]['title']}에게 SendMessage로 `완료 보고: <한 일>, "
                     + ("" if me["writes"] == [] else "커밋 <해시>, " if git else "바꾼 파일, ")
                     + "확인한 것, 확인 못 한 것, 가정한 것`을 보낸다. 확인한 것에는 명세의 완료 확인 방법을 돌린 결과를 "
                     "넣는다. 질문은 이 머리말 없이 보낸다.")
        lines.append(f"- 권한: 이 창은 사용자에게 승인을 묻지 않는다. 승인이 필요한 호출은 훅이 거절하며 요청 id를 준다. "
                     f"{roles[boss]['title']}에게 SendMessage로 `권한 요청 <id>: <한 줄 요약>`을 보내고, 승인 답이 오면 같은 호출을 그대로 "
                     "다시 한다. 승인은 그 호출 한 번에만 쓰인다. auto 모드가 id 없이 막은 호출도 훅이 같은 파일에 적어 둔다. "
                     f"다시 시도하거나 다른 명령으로 돌려서 하지 말고, {roles[boss]['title']}에게 `권한 요청: <막힌 호출 그대로>`를 "
                     "보낸 뒤 승인 답이 오면 같은 호출을 그대로 다시 한다.")
        # shortcut: role-to-role messages are not checked (a hook cannot tell who the recipient is); they approve nothing
        lines.append(f"- 다른 역할 창: 질문은 SendMessage로 직접 해도 된다. 일을 넘기거나 승인을 구하는 것은 {roles[boss]['title']}를 거친다.")
        # numbers, not "when useful": a subagent costs a fresh context, so it pays only for wide reading or parallel work
        lines.append("- 서브에이전트: 훅이 이 역할의 지시와 경계를 서브에이전트에게 준다(찾아보기만 하는 Explore·Plan 제외). 프롬프트에는 "
                     "조각의 목표, 대상 파일, 끝난 상태만 쓴다. 고칠 파일이 3개 이하이거나 이미 읽은 파일만 고치는 일은 직접 한다. "
                     "읽을 곳이 넓고 결론만 필요하면 Explore에 맡긴다. 서로 다른 파일을 고치는 독립 조각이 2개 이상이면 "
                     "general-purpose에 나눠 한 메시지에서 동시에 부른다(차례로 부르면 직접 하는 것보다 느리다). 서브에이전트가 "
                     "돌려준 권한 요청 id는 위와 같이 보낸다."
                     + (" 커밋은 결과를 받아 이 창이 한다." if git and me["writes"] != [] else "")
                     # a piece has a narrow goal and a stated end: sonnet does it cheaper and faster. Not below the
                     # window's own model, and never the verifier: a weaker judge misses what the maker missed.
                     # shortcut: the model at session start; after /model the line is stale until the next start
                     + (" 이 창은 sonnet보다 높은 모델로 돌고 있다. general-purpose에 맡기는 조각은 Agent의 `model`을 "
                        "`sonnet`으로 지정해 부른다. 검증(`my-agent:verifier`)에는 지정하지 않는다."
                        if ABOVE_SONNET.search(model) else ""))
        if me["writes"] != []:
            lines.append("- 검증: 바꾼 파일이 3개 이상이거나 완료 기준에 명령으로 확인되지 않는 항목이 있으면, 완료 보고 전에 "
                         "`my-agent:verifier`에 명세 경로와 바꾼 파일 목록만 주고 맡긴다. 그 판정을 완료 보고의 확인한 것, "
                         "확인 못 한 것에 옮긴다. 그 밖에는 완료 전 확인 명령을 직접 돌린다.")
    if sub:
        lines.append(f"- 서브에이전트: 너는 {me['title']} 창이 부른 서브에이전트다. "
                     + ("프롬프트로 받은 일만 한다." if key == boss else
                        "위 지시 가운데 프롬프트로 받은 조각에 해당하는 것만 따르고, 나머지 절차는 부른 창이 한다."))
        lines.append(("- 커밋과 push를 하지 않는다. " if git else "- ") + "사용자나 다른 창에 묻지 않는다(SendMessage 포함). 지시가 다른 "
                     "창에 넘기라고 하는 경우와 승인이 필요해 막힌 호출은, 다시 시도하지 말고 결과에 적어 부른 창에 돌려준다.")
        lines.append("- 결과: 한 일, 바꾼 파일, 확인한 것, 확인 못 한 것, 가정한 것.")
    if key == boss and not sub:  # every role, also those that own nothing, so work can be given out
        team = [f"{k}({r['rules'].get('description') or '설명 없음'})" for k, r in roles.items()
                if k != key and not k.startswith(PREFIX)]
        # -n: the window answers to its role name, so SendMessage needs no guessing
        how = (f"창이 없으면 `{launcher} <이름>`으로 직접 띄운다(herdr의 이 탭에서 쉬고 있는 pane을 쓰고, 없으면 "
               "pane을 나눈다. 이름을 빼면 모든 역할). 그 명령이 안 되면 사용자가" if launcher else "사용자가")
        lines.append(f"- 역할 창: {', '.join(team)}. {how} `claude --agent <이름> -n <이름>`으로 띄운다. SendMessage의 "
                     "받는 이는 그 이름이다." if team else
                     "- 역할 창: 아직 없다. 필요하면 `my-agent:recruit`로 만든다.")
    return "\n".join(lines)


def check(project: Path) -> list[str]:
    """Problems in the plugin's and the project's role files."""
    errors, owned = [], []
    roles = load(project)
    for r in roles.values():
        where, rules = r["path"], r["rules"]
        try:
            if not fenced(where.read_bytes().decode("utf-8")):
                errors.append(f"{where}: 맨 위에 ---로 감싼 규칙 블록이 없어 아무 데도 쓸 수 없습니다")
        except UnicodeDecodeError:
            errors.append(f"{where}: UTF-8로 저장하세요")
        if set(rules) - KEYS:
            errors.append(f"{where}: 모르는 규칙 {sorted(set(rules) - KEYS)} (쓸 수 있는 것: {', '.join(sorted(KEYS))})")
        for field in ("writes", "owns", "mcp"):
            if field in rules and not isinstance(rules[field], list):
                errors.append(f"{where}: {field}는 [a, b] 형태의 목록이어야 합니다")
        if "writes" not in rules and fenced(where.read_text("utf-8", errors="replace")):
            errors.append(f"{where}: writes가 없어 아무 데도 쓸 수 없습니다. 쓸 곳을 [a, b]로 적으세요. 제한 없이는 writes: [*], "
                          "읽기 전용은 writes: []")
        if "push" in rules and not isinstance(rules["push"], bool):
            errors.append(f"{where}: push는 true나 false여야 합니다")
        for area in (r["writes"] or []) + r["owns"]:
            if area not in SPECIAL and (Path(area).is_absolute() or ".." in Path(area).parts or ":" in area):
                errors.append(f"{where}: '{area}'는 프로젝트 안 상대 경로나 wiki, memory, temp여야 합니다")
        for area in r["owns"]:
            root = area_root(area, project)
            if r["writes"] is not None and not any(in_area(root, w, project) for w in r["writes"]):
                errors.append(f"{where}: owns의 '{area}'가 writes 안에 없습니다")
            for other_root, other_area, other in owned:
                if root == other_root or other_root in root.parents or root in other_root.parents:
                    errors.append(f"{where}: owns의 '{area}'가 {other}의 '{other_area}'와 겹칩니다")
            owned.append((root, area, r["title"]))
    for path in sorted(p for p in (project / PROJECT_ROLES).glob("*.md") if p.is_file()):
        name, agent = path.stem, project / ".claude" / "agents" / f"{path.stem}.md"
        rules = split_frontmatter(path.read_text("utf-8", errors="replace"))[0]
        if not NAME.fullmatch(name):
            errors.append(f"{path}: 이름은 영문 소문자로 시작하고 소문자·숫자·하이픈만 씁니다")
        if PREFIX + name in roles:
            errors.append(f"{path}: 플러그인 역할 '{name}'과 이름이 겹칩니다")
        if not rules.get("description"):
            errors.append(f"{path}: description이 없습니다")
        if "model" in rules and not (isinstance(rules["model"], str) and MODEL.fullmatch(rules["model"])):
            errors.append(f"{path}: model 값이 올바르지 않습니다")
        errors += quality(project, path)
        if agent.is_file() and GENERATED not in agent.read_text("utf-8", errors="replace"):
            errors.append(f"{agent}: 직접 만든 에이전트 파일이 있어 덮어쓰지 않았습니다. 이름을 바꾸거나 그 파일을 옮기세요")
    return errors


def quality(project: Path, path: Path) -> list[str]:
    """What the recruit skill asks of a project role: required sections, no vague words, a short body, test cases."""
    errors, body = [], split_frontmatter(path.read_text("utf-8", errors="replace"))[1]
    for section in SECTIONS:
        if not re.search(rf"^##\s*{section}\s*$", body, re.M):
            errors.append(f"{path}: 본문에 '## {section}' 섹션이 없습니다")
    # quoted bad examples and code blocks may use the words
    plain = re.sub(r"`[^`\n]*`|^>.*$", "", re.sub(r"^```.*?^```", "", body, flags=re.M | re.S), flags=re.M)
    vague = sorted(set(VAGUE.findall(plain)))
    if vague:
        errors.append(f"{path}: 모호한 표현 {vague}을 조건·숫자·예시로 바꾸세요")
    if body.count("\n") > MAX_BODY:
        errors.append(f"{path}: 본문이 {body.count(chr(10))}줄입니다. {MAX_BODY}줄 이하로 줄이고 근거·긴 예시는 "
                      f"{PROJECT_ROLES.as_posix()}/{path.stem}/notes.md로 옮기세요")
    evals = path.parent / path.stem / "evals.md"
    cases = re.split(r"^## ", evals.read_text("utf-8", errors="replace"), flags=re.M)[1:] if evals.is_file() else []
    if len(cases) < MIN_EVALS:
        errors.append(f"{evals}: 평가 케이스가 {len(cases)}개입니다. '## '로 시작하는 케이스를 {MIN_EVALS}개 이상 쓰세요")
    unmarked = [c.partition("\n")[0].strip() for c in cases if not re.search(r"^- 결과:[ \t]*\S", c, re.M)]
    if unmarked:
        errors.append(f"{evals}: '- 결과:' 줄이 없는 케이스 {unmarked[:5]}")
    return errors


def launch_files(project: Path) -> list[Path]:
    """The .claude/agents files the hooks keep for project roles: one per role file, and any they wrote before."""
    agents = project / ".claude" / "agents"
    found = {agents / f"{p.stem}.md" for p in (project / PROJECT_ROLES).glob("*.md") if p.is_file()}
    if agents.is_dir():
        found |= {f for f in agents.glob("*.md") if f.is_file() and GENERATED in f.read_text("utf-8", errors="replace")}
    return sorted(f.resolve() for f in found)


def context(key: str, roles: dict, project: Path, model: str = "") -> str:
    """What a role's session is told when it starts: its body, then the boundaries its rules set."""
    # inside herdr the approver opens the role windows itself, as panes beside its own (panes.py)
    launcher = f'python3 "{(PLUGIN / "scripts" / "panes.py").as_posix()}"' if os.environ.get("HC_TERMINAL_ID") else ""
    return roles[key]["body"].rstrip() + "\n\n" + describe(key, roles, (project / ".git").exists(), launcher=launcher,
                                                            model=model)


def sub_context(key: str, roles: dict, project: Path, agent: str) -> str:
    """What a subagent of a role's session is told when it starts, by its agent type: nothing for those that only
    look things up, the role's 완료 기준 for the verifier, else the role's body and the limits that hold for it."""
    kind, me = agent.split(":")[-1], roles[key]
    if kind in QUIET:
        return ""
    if agent == PREFIX + "verifier":  # this plugin's: another plugin's verifier is a worker like any other
        found = re.search(r"^##[ \t]*완료 기준[ \t]*\n(.*?)(?=^## |\Z)", me["body"], re.M | re.S)
        return f"## {me['title']} 역할의 완료 기준\n{found.group(1).strip()}" if found and found.group(1).strip() else ""
    limits = describe(key, roles, (project / ".git").exists(), sub=True)
    # the approver's body is about talking with the user and handing work out: nothing in it is a subagent's to do
    return limits if key == approver(roles) else me["body"].rstrip() + "\n\n" + limits


def agent_text(name: str, rules: dict) -> str:
    lines = ["---", f"name: {name}", "description: " + json.dumps(str(rules.get("description") or name), ensure_ascii=False)]
    if isinstance(rules.get("model"), str) and MODEL.fullmatch(rules["model"]):
        lines.append(f"model: {rules['model']}")
    return "\n".join([*lines, f"{GENERATED} (원본 {PROJECT_ROLES.as_posix()}/{name}.md). 직접 고치지 않는다", "---", ""])


def sync_agents(project: Path) -> None:
    """Keep .claude/agents/<name>.md in step with doc/roles. Touches only files it wrote itself."""
    agents = project / ".claude" / "agents"
    wanted = {p.stem: agent_text(p.stem, split_frontmatter(p.read_text("utf-8", errors="replace"))[0])
              for p in sorted((project / PROJECT_ROLES).glob("*.md"))
              if p.is_file() and NAME.fullmatch(p.stem) and not (PLUGIN / "roles" / p.name).exists()}
    for name, text in wanted.items():
        f = agents / f"{name}.md"
        old = f.read_text("utf-8", errors="replace") if f.is_file() else None
        if old != text and (old is None or GENERATED in old):  # someone's own agent file: check() reports it
            agents.mkdir(parents=True, exist_ok=True)
            f.write_text(text, "utf-8")
    for f in sorted(agents.glob("*.md")) if agents.is_dir() else []:
        if f.is_file() and f.stem not in wanted and GENERATED in f.read_text("utf-8", errors="replace"):
            f.unlink()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 4 and sys.argv[1] == "context":
        found_roles = load(Path(sys.argv[2]).resolve())
        if sys.argv[3] not in found_roles:
            sys.exit(f"역할 '{sys.argv[3]}'이 없습니다. 있는 역할: {', '.join(found_roles)}")
        print(context(sys.argv[3], found_roles, Path(sys.argv[2]).resolve()))
        sys.exit(0)
    if len(sys.argv) != 3 or sys.argv[1] != "check":
        sys.exit("usage: python3 roles.py check <project> | python3 roles.py context <project> <role>")
    found = check(Path(sys.argv[2]).resolve())
    print("\n".join(found) if found else f"ok  역할 {len(load(Path(sys.argv[2]).resolve()))}개, 문제 없음")
    sys.exit(1 if found else 0)
