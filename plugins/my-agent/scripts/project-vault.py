"""SessionStart: make sure <project>/doc/wiki is an obsidian-wiki vault and the project root points at it.

Self-check: python -I tests/test_project_vault.py from the my-agent repo root.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from roles import project_root, vault_of

PLUGIN = Path(__file__).resolve().parents[1]
POINTER = {"schema": "claude-obsidian.workspace.v1", "vault": "doc/wiki"}


def find_core() -> Path:
    # shortcut: relies on obsidian-wiki sitting beside this plugin (repo: plugins/<name>, cache:
    # <marketplace>/<name>/<version>, newest version dir wins); read installed_plugins.json if that layout changes
    dev = PLUGIN.parent / "obsidian-wiki/scripts/claude-obsidian.py"
    if dev.is_file():
        return dev
    def version(name: str) -> tuple:  # 3.10.0 > 3.9.0; 3.1.0 > 3.1.0-beta.1
        core, pre, tag = name.partition("-")
        return [int(x) if x.isdigit() else -1 for x in core.split(".")], not pre, tag
    cached = sorted(PLUGIN.parent.parent.glob("obsidian-wiki/*/scripts/claude-obsidian.py"),  # same time: higher version
                    key=lambda p: (p.parents[1].stat().st_mtime, version(p.parents[1].name)))
    if not cached:
        raise RuntimeError("obsidian-wiki 플러그인을 찾지 못했습니다")
    return cached[-1]


def wsl_path(p: Path) -> str:
    # shortcut: assumes the default /mnt/<drive> automount; switch to `wslpath -a` if automount root is customised
    p = p.resolve()
    if len(p.drive) != 2 or p.drive[1] != ":":
        raise RuntimeError(f"WSL로 넘길 수 없는 경로입니다: {p}")
    return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}"


def run_core(core: Path, args: list) -> dict:
    if os.name == "nt":  # native Windows refuses vault writes (UNSUPPORTED_PLATFORM); WSL does them
        cmd = ["wsl.exe", "-e", "python3", wsl_path(core), *(wsl_path(a) if isinstance(a, Path) else a for a in args)]
    else:
        cmd = [sys.executable, str(core), *map(str, args)]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                         env={**os.environ, "WSL_UTF8": "1"})  # wsl.exe's own messages are UTF-16 otherwise
    try:
        result = json.loads(out.stdout)
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict) or result.get("ok") is False or result.get("error"):
        raise RuntimeError((out.stdout + out.stderr).strip()[:300] or f"exit {out.returncode}")
    return result


def is_vault(v: Path) -> bool:
    return (v / "wiki").is_dir() and ((v / ".obsidian").is_dir() or (v / ".raw").is_dir())


def ensure_vault(root: Path) -> str | None:
    """Returns a message for the user when something was done or skipped, else None."""
    pointer = root / ".claude-obsidian.json"
    vault = vault_of(root)  # an existing pointer is the user's choice; without one, doc/wiki
    made = False
    if not is_vault(vault):
        if vault.is_file() or vault.is_dir() and any(vault.iterdir()):
            return f"{vault}에 볼트가 아닌 파일이 있어 자동 생성을 건너뛰었습니다."
        core = find_core()
        vault.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = ["init", vault, "--generated-at", stamp, "--operation-id", "my-agent-init"]
        plan = run_core(core, base)
        if not plan.get("approved_plan_sha256"):
            raise RuntimeError(f"init 계획을 받지 못했습니다: {json.dumps(plan, ensure_ascii=False)[:200]}")
        run_core(core, [*base, "--approved-plan-sha256", plan["approved_plan_sha256"], "--apply"])
        if not is_vault(vault):
            raise RuntimeError("init 뒤에도 볼트 구조가 없습니다")
        made = True
    if not pointer.exists():
        pointer.write_text(json.dumps(POINTER, indent=2) + "\n", encoding="utf-8")
        made = True
    return f"프로젝트 볼트를 만들고 연결했습니다: {vault}" if made else None


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        data = {}
    root = project_root(data)
    if root == Path.home().resolve():  # no project open: never create ~/doc/wiki
        return 0
    try:
        note = ensure_vault(root)
    except Exception as exc:  # never block the session; tell the user instead
        note = f"프로젝트 볼트 자동 생성 실패: {exc}"
    if note:
        print(json.dumps({"systemMessage": note}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
