"""Self-check for how role-guard.py reads shell commands: python -I tests/test_shell.py

A project role `dev` may write only src. Each case is one command and the exit code the hook must give.
"""
import atexit
import json
import shutil
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts/role-guard.py"
CREATOR, DEV = "my-agent:creator", "dev"
ROOT = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, ROOT, True)  # also when an assert fails
HOOK_TEMP = ROOT / "hooktmp"
HOOK_TEMP.mkdir()
proj = ROOT / "proj"


def run(agent: str | None, tool: str, cmd: str = "", cwd: Path = proj, **inp) -> int:
    data = {"hook_event_name": "PreToolUse", "cwd": str(cwd), "session_id": "s-" + uuid.uuid4().hex,
            "agent_type": agent, "tool_name": tool, "tool_input": {"command": cmd, **inp} if cmd else inp}
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj), "TEMP": str(HOOK_TEMP), "TMP": str(HOOK_TEMP),
           "TMPDIR": str(HOOK_TEMP), "CLAUDE_CONFIG_DIR": str(ROOT / "config")}
    return subprocess.run([sys.executable, str(GUARD)], input=json.dumps(data), text=True, encoding="utf-8",
                          capture_output=True, env=env).returncode


def git(*args) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=proj, check=True,
                   capture_output=True)


(proj / "src").mkdir(parents=True)
(proj / "doc/roles").mkdir(parents=True)
(proj / "doc/roles/dev.md").write_text("---\ndescription: 개발\nwrites: [src]\npush: false\n---\n# 역할\n", "utf-8")
(proj / "README.md").write_text("x", "utf-8")
(proj / "src/a.py").write_text("x", "utf-8")
git("init", "-q")
git("add", "-A")
git("commit", "-q", "-m", "base")

allowed = [
    "echo x > src/a.py",
    # a sh for loop over paths this can read: $f is each of them
    'for f in src/*.py; do mv "$f" src/old/; done',
    'for f in src/*.py; do cp "$f" "src/old/$(basename "$f" .py).txt"; done',
    'cat README.md; for f in src/*.py; do cp "$f" "${f}.bak"; done',
    'for a in src/x src/y; do for b in 1 2; do mkdir -p "$a/$b"; done; done',
    'for f in doc/roles/*.md; do wc -l "$f" >> src/count.txt; done',
    # find -exec with a program that only reads
    'find doc -name "*.md" -exec grep -l x {} +',
    'find doc/roles -name "*.md" -exec cat {} \\;',
    "cd src && echo x > a.py",
    'git log --format="%h -> %s"',
    "git log --format=%h->%s",
    'git commit -m "doc/planning/spec 구현"',
    'git commit -m "버그 수정"',
    'python3 -c "print(2 > 1)"',
    "cp README.md src/copy.md",
    "rm -rf src/build",
    "git add src/a.py && git commit -m x",
    "cat > src/b.py <<'EOF'\nrm -rf README.md\necho x > README.md\nEOF",
    'grep -e "rm README.md" src',
    "git stash list",
    "ls 2>/dev/null && cat README.md 2>&1",
    "sed -n 1p README.md",
    "claude plugin list",
    "claude --version",
    "python3 -c \"import sys; sys.stdout.write('hi')\"",
    "python3 -c \"print(open('app.json').read())\"",
    "git restore -s HEAD src/a.py",
    "cat > src/a.md <<\\EOF\nrm README.md\nEOF",
    "cat > src/b.md <<-EOF\n\techo x > README.md\n\tEOF",
    'grep x <<< "abc"',
    "(cd src && echo x > a.py)",
    "pushd src && echo x > a.py",
    "bash -lc 'echo x > src/a.py'",
    "cd src && curl -sSLo a.json https://example.com",
    "wget -qO- https://example.com",
    'echo "it\'s # not a comment" > src/a.py',
    "echo x > src/a.py # README.md",
    "git clone . src/vendor",
]
blocked = [
    # loops: a value outside src, a variable that was set again, or one this cannot read
    'for f in doc/roles/*.md; do rm "$f"; done',
    'for f in src/a.py README.md; do rm "$f"; done',
    'for f in src/*.py; do f=README.md; rm "$f"; done',
    'for f in src/*.py; do read f; rm "$f"; done',
    "for f in src/*.py; do rm '$f'; done",
    'for f in $(ls); do rm "$f"; done',
    'for f in src/*.py; do rm "${f%.py}.md"; done',
    'for d in src doc; do cd "$d"; rm x; done',
    'for f in ..; do rm -r "src/$(basename "$f")"; done',
    'while read f; do rm "$f"; done < list.txt',
    'find doc -name "*.md" -exec sed -i s/a/b/ {} +',
    'find doc -name "*.md" -exec cat {} \\; -exec sh -c "x" \\;',
    'find doc -name "*.md" -execdir truncate -s0 {} \\;',
    "echo x > README.md # src",
    "rm README.md src/a.py",
    "cd src && echo x > ../README.md",
    "cd src; cd ..; echo x > README.md",
    "`git push`",
    "echo $(git push)",
    'bash -c "git push"',
    "ls README.md | xargs rm",
    "git add .",
    "git add README.md && git commit -m x",
    "git checkout main",
    "echo x > $HOME/a.txt",
    "echo x > $FOO/a.txt",
    "python3 - <<'EOF'\nopen('README.md', 'w').write('x')\nEOF",
    "sed -i s/a/b/ README.md",
    'claude -p "x"',
    "claude --agent my-agent:creator",
    "hc run --bg claude",
    "hc ls --table",
    "herdr-app status",
    'hc send t3 "claude --agent web -n web"',
    'python3 "C:/plugins/my-agent/scripts/panes.py" web',
    "cd $(mktemp -d) && rm -rf ../x",
    # comments, quotes and escapes read the way the shell reads them
    "# '\ngit push\n# '",
    "# don't\necho x > README.md\n# it's",
    "echo \\' ; git push ; echo \\'",
    "g\\it push",
    "c\\laude -p hi",
    # shells and prefixes
    'bash -lc "git push"',
    "sh -ec 'echo x > README.md'",
    "wsl -d Ubuntu-26.04 git push",
    "timeout 5s git push",
    "timeout -s KILL 5 git push",
    "sudo -u root git push",
    "env -C . git push",
    "ls README.md | xargs -I {} rm {}",
    'cat <<< "hi"\necho x > README.md',
    "echo $((1<<2))\necho x > README.md",
    "(cd src) && echo x > README.md",
    "cd src > README.md",
    "pushd src && popd && echo x > README.md",
    "python3.12 -c \"open('README.md','w').write('x')\"",
    # git forms
    "git add ':(top)README.md'",
    # option forms and downloads
    "cp -t. src/a.py",
    "sed -i -es/a/b/ README.md",
    "curl -sSLo README.md https://example.com",
    "wget -q https://example.com",
]
for cmd in allowed:
    assert run(DEV, "Bash", cmd) == 0, f"must pass: {cmd!r}"
for cmd in blocked:
    assert run(DEV, "Bash", cmd) == 2, f"must block: {cmd!r}"
print(f"ok  dev (writes: [src]): {len(allowed)} commands pass, {len(blocked)} blocked")

ps_allowed = ["Copy-Item -Path README.md -Destination src\\copy.md", "Remove-Item -Recurse -Force src\\build",
              "Set-Content -Path src\\a.py -Value x", "New-Item -ItemType File src\\c.py",
              "New-Item -Path src -Name c.py -ItemType File", "Set-Content -Path src\\a.py -Value 'don''t'",
              "$x = @'\n; git push\necho x > README.md\n'@", "Copy-Item README.md -Dest src\\c.md",
              'Get-ChildItem "C:\\Users\\"', "git commit -m @'\ndon't stop\n'@"]
ps_blocked = ["Set-Content README.md x", "Remove-Item -Force README.md", "Move-Item src\\a.py README2.md",
              "Get-Content src\\a.py | Out-File README.md", '[IO.File]::WriteAllText("README.md", "x")',
              "Invoke-WebRequest https://example.com -OutFile README.md", "curl https://example.com -OutFile README.md",
              'Get-ChildItem "C:\\Users\\" ; git push ; Write-Host "a"', "Copy-Item src\\a.py -Dest README2.md",
              "rm -Recurse -Force README.md", "Write-Host `\"a ; git push"]
for cmd in ps_allowed:
    assert run(DEV, "PowerShell", cmd) == 0, f"must pass: {cmd!r}"
for cmd in ps_blocked:
    assert run(DEV, "PowerShell", cmd) == 2, f"must block: {cmd!r}"
assert run(DEV, "Monitor", "echo x > README.md") == 2, "Monitor runs shell commands too"
assert run(DEV, "Monitor", "tail -f src/a.py") == 0
print(f"ok  PowerShell: {len(ps_allowed)} pass, {len(ps_blocked)} blocked; Monitor is checked")

# only the Creator opens role windows, and only through panes.py
assert run(CREATOR, "Bash", 'python3 "C:/plugins/my-agent/scripts/panes.py" web') == 0
assert run(CREATOR, "Bash", "hc run --bg claude") == 2 and run(CREATOR, "Bash", "claude --agent web") == 2
assert run(None, "Bash", "hc run --bg claude") == 0, "no role: no limit"
assert run(CREATOR, "Bash", """herdr-app do pane.split --direction right --argv '["claude"]'""") == 2
for cmd in ("hc ls --table", "hc read t3 --grep .claude", "hc --json get t3", "herdr-app status", "hc --help"):
    assert run(CREATOR, "Bash", cmd) == 0, f"looking at panes is fine: {cmd}"
# what herdr starts, types or writes is outside the hooks; text typed into a pane counts as the user's
for cmd in ("hc run --cwd C:/x -- git push", "hc send t3 'push 해'", "hc keys t3 enter", "hc exec git push",
            "hc file write README.md", "hc", "env -u HC_TERMINAL_ID hc send t1 승인"):
    assert run(CREATOR, "Bash", cmd) == 2, f"the Creator only looks through herdr: {cmd}"
assert run(DEV, "PowerShell", "hc send t1 'push 해'") == 2, "text typed into the Creator's pane would count as the user's"

# a commit carries what is staged, whoever staged it
(proj / "README.md").write_text("changed", "utf-8")
assert run(DEV, "Bash", "git commit -a -m x") == 2, "-a would commit README.md"
assert run(DEV, "Bash", "git commit -am x") == 2
assert run(DEV, "Bash", 'git commit -am"fix bug"') == 2, "-a with the message attached"
git("add", "README.md")
assert run(DEV, "Bash", "git commit -m x") == 2, "README.md staged by someone else"
(proj / "src/a.py").write_text("changed", "utf-8")
assert run(DEV, "Bash", "git commit -m x -- src/a.py") == 0, "named paths leave what someone else staged out"
(proj / "src/a.py").write_text("x", "utf-8")
assert run(None, "Bash", "git commit -m x") == 0, "no role: no limit"
git("reset", "-q")
assert run(DEV, "Bash", "git commit -m x") == 0
print("ok  dev commits only files inside src, also when another role staged one")

# plain sessions start Claude freely, role windows do not
assert run(None, "Bash", 'claude -p "x"') == 0
assert run(CREATOR, "Bash", 'claude -p "x"') == 2
print("ok  role windows start no Claude sessions")

# the approver's permission rows change only in a user turn (no transcript here: never)
(proj / "doc/planning").mkdir(parents=True, exist_ok=True)
for cmd in ("cd doc/planning && sed -i s/대기/승인/ permissions.md", "echo x >> doc/planning/permissions.md",
            "cd doc && echo x >> planning/permissions.md"):
    assert run(CREATOR, "Bash", cmd) == 2, cmd
assert run(CREATOR, "Bash", "echo x >> doc/planning/spec.md") == 0
print("ok  permission rows: every spelling of the file is caught")

# everyday mistakes are caught, everyday commands pass. shortcut: disguised forms ($'git' push, echo ... | sh,
# git aliases, Start-Process, eval) are not read: the rules stop mistakes, not a role working around them
(proj / "doc/roles/ops.md").write_text("---\ndescription: 운영\nwrites: [*]\npush: false\n---\n", "utf-8")  # no writes limit
(proj / "doc/wiki/wiki").mkdir(parents=True, exist_ok=True)
(proj / "doc/wiki/wiki/hot.md").write_text("x", "utf-8")
git("add", "doc/wiki/wiki/hot.md")
git("commit", "-q", "-m", "wiki")
(proj / "src/a.py").write_text("changed", "utf-8")  # README.md is changed too, by "someone else"
OPS = "ops"
mistakes = [
    (None, "Bash", "python3 -c \"from pathlib import Path; Path('doc/wiki/wiki/a.md').write_text('x')\""),
    (DEV, "Bash", "node -e \"require('fs').writeFileSync('README.md', 'x')\""),
    (None, "Bash", "rm -rf doc"), (None, "Bash", "mv doc doc_bak"), (None, "Bash", "rm -rf doc/*"),
    (DEV, "Bash", "npm test | tee doc/planning/out.txt"), (None, "Bash", "ls | tee doc/wiki/wiki/x.md"),
    (None, "PowerShell", "Set-Content doc\\planning\\spec.md x"), (None, "PowerShell", "Remove-Item -Recurse doc\\planning"),
    (DEV, "Bash", "wsl -e python3 /mnt/c/x/claude-obsidian.py workflow apply b"),
    (None, "Bash", "git checkout HEAD doc/wiki/wiki/hot.md"), (None, "Bash", 'git stash -m "x"'),
    (DEV, "Bash", "git checkout -- ."), (DEV, "Bash", "git restore ."), (DEV, "Bash", "git clean -fd"),
    (DEV, "Bash", "if true; then rm README.md; fi"), (OPS, "Bash", "{ git push; }"), (OPS, "Bash", "! git push"),
    (OPS, "PowerShell", "if ($true) { git push }"), (OPS, "Bash", "sudo git push"), (OPS, "Bash", "timeout 60 git push"),
    (OPS, "Bash", 'powershell -NoProfile -Command "git push"'), (OPS, "Bash", 'cmd /c "git push"'),
    (DEV, "Bash", "echo pwned >&README.md"), (DEV, "Bash", "echo x >| README.md"),
    (DEV, "Bash", "python3 - <<'EOF'\r\nopen('README.md','w').write('x')\r\nEOF"),
    (None, "Bash", "find doc/wiki -type f | xargs rm"), (DEV, "Bash", "{ claude -p hi; }"),
    (OPS, "Bash", 'out="$(git push 2>&1)"; echo "$out"'), (DEV, "Bash", 'echo "$(rm README.md)"'),
    (OPS, "Bash", 'echo "`git push`"'), (DEV, "Bash", "cd src && env -C .. rm README.md"),
    (DEV, "Bash", "env --chdir=.. rm README.md"), (DEV, "Bash", "git apply fix.patch"),
    (OPS, "Bash", 'cd doc/planning && echo "$(rm ledger.md)"'), (DEV, "Bash", "env -C src echo x > README.md"),
    (DEV, "Bash", "cd src && env -C.. rm README.md"), (DEV, "Bash", "cd src && sudo -D.. rm README.md"),
    (DEV, "Bash", "cd src && git -C.. rm doc/planning/ledger.md"), (DEV, "Bash", "cd src && wsl --cd .. rm README.md"),
    (OPS, "Bash", "cd doc/planning && cd .. && cd - && rm ledger.md"),
    (OPS, "Bash", "cd doc/planning && pushd .. && pushd && rm ledger.md"), (DEV, "Bash", "cd src && cd - && echo x > a.py"),
    (DEV, "Bash", "cd src && env -iC.. rm README.md"), (DEV, "Bash", "cd src && sudo -nD.. rm README.md"),
    (OPS, "PowerShell", '$x = "$(git push)"'), (OPS, "PowerShell", '$x = @"\n$(git push)\n"@'),
    (DEV, "PowerShell", '$x = @"\n$(Remove-Item README.md)\n"@'),
]
everyday = [
    (OPS, "Bash", "echo x > README.md"), (DEV, "Bash", 'echo "Done: $(date)"'), (DEV, "Bash", "env -C src ls"), (DEV, "Bash", "git apply --check fix.patch"),
    (DEV, "Bash", 'cd src && out="$(echo x > a.py)"'), (DEV, "Bash", "env -C src echo x > src/b.txt"),
    (DEV, "Bash", "python3 -c \"from pathlib import Path; Path('src/dev.md').write_text('x')\""),
    (DEV, "Bash", "find src -name 'dev.md' -delete"),
    (DEV, "Bash", "sed -i.before 's/a/b/' src/a.py"), (DEV, "Bash", "sed -i.save -e 's/a/b/' src/a.py"),
    (DEV, "Bash", "cd src && env -C .. echo x > a.py"), (DEV, "PowerShell", "$x = @'\n$(Remove-Item README.md)\n'@"),
    (DEV, "Bash", "xargs -I{} echo {} < src/list.txt"), (DEV, "Bash", "timeout -s KILL 10 npm test"),
    (None, "Bash", "rm *.tmp"), (None, "Bash", "cp /tmp/a.txt ."), (None, "Bash", "mv /tmp/a.txt ."),
    (None, "Bash", "chmod 755 ."), (DEV, "Bash", 'git commit src/a.py -m "fix"'),
    (DEV, "Bash", 'git commit -m "fix" -- src/a.py'), (DEV, "Bash", "git checkout HEAD src/a.py"),
    (DEV, "Bash", "git clean -fdn"), (None, "Bash", "grep -r rm doc/wiki"), (DEV, "Bash", "which rm"),
    (DEV, "Bash", "pytest -k del"), (None, "Bash", "rg mkdir doc/planning"), (DEV, "Bash", "echo rm"),
    (DEV, "Bash", "find . -name '*.py' | xargs grep -n foo"), (DEV, "Bash", "find src -name '*.pyc' | xargs rm -f"),
    (DEV, "Bash", "curl -s -o /dev/null -w '%{http_code}' https://x"), (DEV, "Bash", "wget -O /dev/null https://x"),
    (DEV, "Bash", "curl --output-dir src -O https://x/a.json"), (DEV, "Bash", "sed -i.save 's/a/b/' src/a.py"),
    (DEV, "PowerShell", "echo hi | Tee-Object -Variable v"), (DEV, "Bash", "echo x > src/100%20a.txt"),
    (DEV, "Bash", "cat > src/doc.md <<'EOF'\n  EOF\nrm -rf /\nEOF"), (DEV, "Bash", "echo ${HOME} > src/h.txt"),
    (DEV, "Bash", "f() { echo x > src/a; }; f"), (DEV, "PowerShell", "$h = @{a=1}; Write-Output $h"),
    (DEV, "Bash", "git status && cd src && echo x > a.py"), (DEV, "Bash", "mkdir -p src/out && cd src/out && echo x > a"),
    (DEV, "Bash", 'git add src/a.py && git commit -m "$(cat <<\'EOF\'\ndon\'t > README.md; rm -rf doc\nEOF\n)"'),
    (DEV, "Bash", "ls 2>&1 | head"), (DEV, "Bash", "npm test 2>&1 >/dev/null"),
]
for agent, tool, cmd in mistakes:
    assert run(agent, tool, cmd) == 2, f"must block ({agent}, {tool}): {cmd!r}"
for agent, tool, cmd in everyday:
    assert run(agent, tool, cmd) == 0, f"must pass ({agent}, {tool}): {cmd!r}"
assert run(DEV, "AskUserQuestion", questions=[]) == 2 and run(CREATOR, "AskUserQuestion", questions=[]) == 0
assert run(DEV, "Write", file_path="\\\\?\\" + str(proj / "README.md"), content="x") == 2, "\\\\?\\ prefix"
assert run(None, "Write", file_path="\\\\?\\" + str(proj / "doc/wiki/wiki/hot.md"), content="x") == 2
print(f"ok  {len(mistakes)} everyday mistakes blocked, {len(everyday)} everyday commands pass; role windows ask "
      "no questions")

# an error while checking blocks the call instead of letting it through
assert run(DEV, "Bash", "") == 0  # empty command: nothing to check
data = {"hook_event_name": "PreToolUse", "cwd": str(proj), "agent_type": DEV, "tool_name": "Bash", "tool_input": "x"}
out = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(data), text=True, encoding="utf-8",
                     capture_output=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(proj), "TEMP": str(HOOK_TEMP),
                          "CLAUDE_CONFIG_DIR": str(ROOT / "config")})
assert out.returncode == 2 and "훅 오류" in out.stderr, out
print("ok  a hook error blocks the tool call")
