"""Helpers for Stop hooks that read the session transcript (JSON lines). From ~/.claude/roles/dev-report.py."""
import json
import re


def load(path: str) -> list[dict]:
    entries = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    return entries


def is_turn_start(entry: dict) -> bool:
    """A user message, or another window's message (recorded as meta), starts a turn; tool results, hook
    feedback (meta) and compaction summaries do not."""
    if entry.get("type") != "user" or entry.get("isCompactSummary"):
        return False  # a compaction summary continues the turn it happened in
    if entry.get("isMeta"):
        return "<cross-session-message" in text_of(entry)
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    blocks = [b for b in content or [] if isinstance(b, dict)]
    return any(b.get("type") == "text" for b in blocks) and not any(b.get("type") == "tool_result" for b in blocks)


def last_turn_start(entries: list[dict]) -> int:
    return max((i for i, e in enumerate(entries) if is_turn_start(e)), default=-1)


def text_of(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def tool_uses(entry: dict):
    """(name, input, id) of each tool call in an assistant entry."""
    if entry.get("type") != "assistant":
        return
    for b in (entry.get("message") or {}).get("content") or []:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            yield b.get("name"), b.get("input") or {}, b.get("id")


def succeeded(entries: list[dict]) -> set:
    """Ids of the tool calls in these entries whose result was no error."""
    return {b.get("tool_use_id") for e in entries if e.get("type") == "user"
            and isinstance((e.get("message") or {}).get("content"), list)
            for b in e["message"]["content"] if isinstance(b, dict) and b.get("type") == "tool_result"
            and not b.get("is_error")}


def wiki_recorded(entries: list[dict]) -> bool:
    """Did an obsidian-wiki save skill, or a core `workflow apply` / `transaction apply`, run without an error?"""
    done = succeeded(entries)
    return any(uid in done and (name == "Skill" and "save" in str(inp.get("skill", ""))
                                or name in ("Bash", "PowerShell")
                                and re.search(r"\b(workflow|transaction)\s+apply\b", str(inp.get("command", ""))))
               for e in entries for name, inp, uid in tool_uses(e))


def answered(entries: list[dict], tool: str) -> bool:
    """Did a call to this tool get a non-error result in these entries (e.g. the user answered AskUserQuestion)?"""
    asked = {uid for e in entries for name, _, uid in tool_uses(e) if name == tool}
    return bool(asked & succeeded(entries))
