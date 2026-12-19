"""Self-check for plugins/my-agent/scripts/project-vault.py: python -I tests/test_project_vault.py
Creating a vault goes through WSL on Windows, so the first case takes ~15 s on a cold WSL."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts/project-vault.py"


def run(project: Path) -> str:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project)}
    out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"cwd": str(project)}),
                         capture_output=True, text=True, encoding="utf-8", env=env, timeout=180)
    assert out.returncode == 0, out.stderr
    return out.stdout


with tempfile.TemporaryDirectory() as tmp:
    # fresh project: vault created at doc/wiki and the root points at it
    fresh = Path(tmp, "fresh")
    fresh.mkdir()
    msg = run(fresh)
    assert "만들고 연결" in msg, msg
    assert (fresh / "doc/wiki/wiki").is_dir() and (fresh / "doc/wiki/.raw").is_dir()
    assert json.loads((fresh / ".claude-obsidian.json").read_text("utf-8"))["vault"] == "doc/wiki"
    assert run(fresh).strip() == "", "second run must be a silent no-op"
    print("ok  fresh project -> vault + pointer, rerun silent")

    # doc/wiki holds someone's files: never touched
    taken = Path(tmp, "taken")
    (taken / "doc/wiki").mkdir(parents=True)
    (taken / "doc/wiki/notes.md").write_text("mine", "utf-8")
    assert "건너뛰" in run(taken)
    assert sorted(p.name for p in (taken / "doc/wiki").iterdir()) == ["notes.md"]
    assert not (taken / ".claude-obsidian.json").exists()
    print("ok  non-vault doc/wiki left alone, no pointer")

    # an existing pointer is kept as the user wrote it
    custom = Path(tmp, "custom")
    custom.mkdir()
    (custom / ".claude-obsidian.json").write_text('{"keep": true}', "utf-8")
    run(custom)
    assert (custom / ".claude-obsidian.json").read_text("utf-8") == '{"keep": true}'
    print("ok  existing pointer preserved")

    # a pointer to another folder: the vault is made there, doc/wiki is not
    moved = Path(tmp, "moved")
    moved.mkdir()
    (moved / ".claude-obsidian.json").write_text('{"vault": "notes"}', "utf-8")
    assert "만들고 연결" in run(moved)
    assert (moved / "notes/wiki").is_dir() and not (moved / "doc").exists()
    assert (moved / ".claude-obsidian.json").read_text("utf-8") == '{"vault": "notes"}'
    assert run(moved).strip() == ""
    print("ok  pointer to another folder: vault made there, pointer kept")

# home is not a project: nothing created there
before = (Path.home() / "doc/wiki").exists()
run(Path.home())
assert (Path.home() / "doc/wiki").exists() == before
print("ok  home directory skipped")

# installed layout <marketplace>/<plugin>/<version>/: the newest obsidian-wiki version beside us is used
with tempfile.TemporaryDirectory() as tmp:
    mkt = Path(tmp)
    me = mkt / "my-agent/0.1.0/scripts"
    me.mkdir(parents=True)
    (me / "project-vault.py").write_bytes(HOOK.read_bytes())
    (me / "roles.py").write_bytes((HOOK.parent / "roles.py").read_bytes())
    for version in ("3.10.0", "3.9.0", "3.10.0-beta.1"):  # the same time on disk: the higher release wins
        core = mkt / f"obsidian-wiki/{version}/scripts/claude-obsidian.py"
        core.parent.mkdir(parents=True)
        core.touch()
        os.utime(core.parents[1], (1_700_000_000, 1_700_000_000))
    core = mkt / "obsidian-wiki/3.10.0/scripts/claude-obsidian.py"
    found = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]);"
                            "import importlib; print(importlib.import_module('project-vault').find_core())", str(me)],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert Path(found) == core.resolve(), found
    print("ok  installed layout finds newest obsidian-wiki core (same time: higher version)")
