"""Stop hook for every session: warn the user (never block) when the context crosses a size threshold.
Ported from ~/.claude/roles/context-warn.py.

Role windows stay open for long and re-read their whole context every turn, so a fresh window is cheaper past
this point. Warns only on the turn that crosses each threshold, so it does not repeat every turn.
Self-check: python -I tests/test_stop_hooks.py from the my-agent repo root.
"""
import json
import sys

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
    """(threshold, size) crossed this turn, or None."""
    start = transcript.last_turn_start(entries)
    if start < 0:
        return None
    before = [s for s in map(context_size, entries[:start]) if s is not None]
    now = [s for s in map(context_size, entries[start + 1:]) if s is not None]
    if not now:
        return None
    prev, cur = (before[-1] if before else 0), now[-1]
    hits = [t for t in THRESHOLDS if prev < t <= cur]
    return (hits[-1], cur) if hits else None


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")  # Windows defaults to the ANSI code page; hook JSON is UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if data.get("stop_hook_active"):
        return 0  # another Stop hook kept the turn going: this turn was already checked
    try:
        hit = crossed(transcript.load(data["transcript_path"]))
    except (KeyError, OSError, TypeError):
        return 0  # no transcript: stay silent
    if hit:
        msg = (f"컨텍스트가 약 {hit[1] // 1000}k 토큰이에요. 턴마다 이만큼 다시 읽어서 비용이 커요. "
               "지금 작업이 끝나면 이 창을 닫고 새로 띄우세요. 진행 상황은 doc/planning/ledger.md와 위키에 남아 있어요.")
        print(json.dumps({"systemMessage": msg}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
