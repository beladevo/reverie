from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

NOISE = re.compile(r"<(system-reminder|local-command-stdout|local-command-caveat|task-notification)>.*?</\1>", re.S)
TYPED = re.compile(r"USER: (?!<(?!command-|pasted_content))")
OMITTED = "[…]"
TOOL_INPUT_KEYS = ("file_path", "command", "pattern", "path", "url", "query", "description")


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + " …"


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _tool_summary(block: dict) -> str:
    tool_input = block.get("input") or {}
    detail = next((str(tool_input[k]) for k in TOOL_INPUT_KEYS if tool_input.get(k)), "")
    return f"[tool {block.get('name', '?')}] {_clip(detail, 160)}"


def _render_entry(entry: dict) -> list[str]:
    """Each transcript line is one event. Unknown event types are skipped, so format drift degrades gracefully."""
    if entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return []
    kind = entry.get("type")
    content = (entry.get("message") or {}).get("content")
    queued = entry.get("attachment") or {}
    if queued.get("type") == "queued_command" and queued.get("commandMode") == "prompt" and not queued.get("isMeta"):
        kind, content = "user", queued.get("prompt")
    lines: list[str] = []
    if kind == "user":
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                    lines.append(f"[tool error] {_clip(_text_of(block.get('content')), 400)}")
        text = NOISE.sub("", _text_of(content)).strip()
        if text:
            lines.append(f"USER: {_clip(text, 1500)}")
    elif kind == "assistant" and isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text", "").strip():
                lines.append(f"ASSISTANT: {_clip(block['text'], 800)}")
            elif block.get("type") == "tool_use":
                lines.append(_tool_summary(block))
    return lines


def _before(entry: dict, since: Optional[float]) -> bool:
    stamp = entry.get("timestamp")
    if since is None or not isinstance(stamp, str):
        return False
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() <= since
    except ValueError:
        return False


def is_substantive(digest: str) -> bool:
    """Worth a dreamer's time: the user typed something besides a slash command (it can carry a correction even
    with no reply), or the assistant acted on what they asked."""
    lines = digest.splitlines()
    asks = [line[len("USER: "):].lstrip() for line in lines if line.startswith("USER: ")]
    acted = any(line.startswith(("ASSISTANT: ", "[tool ")) for line in lines)
    return any(not ask.startswith("/") for ask in asks) or (bool(asks) and acted)


def _is_typed(line: str) -> bool:
    return TYPED.match(line) is not None


def _fit(lines: list[str], max_chars: int) -> str:
    """Keep what the user typed, then what they were replying to and what failed, then the newest of the rest."""
    def rank(i: int) -> int:
        if _is_typed(lines[i]):
            return 0
        answered = lines[i].startswith("ASSISTANT: ") and i + 1 < len(lines) and _is_typed(lines[i + 1])
        return 1 if answered or lines[i].startswith("[tool error] ") else 2

    kept, used = [], 0
    for i in sorted(range(len(lines)), key=lambda i: (rank(i), -i)):
        cost = len(lines[i]) + len(OMITTED) + 2
        if used + cost <= max_chars:
            kept.append(i)
            used += cost
    out, previous = [], -1
    for i in sorted(kept):
        if i != previous + 1:
            out.append(OMITTED)
        out.append(lines[i])
        previous = i
    return "\n".join(out)


def _entries(transcript: Path, since: Optional[float]) -> Iterator[dict]:
    try:
        with open(transcript, errors="replace") as f:
            for raw in f:
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and not _before(entry, since):
                    yield entry
    except (FileNotFoundError, IsADirectoryError):
        return


def condense(transcript: Path, max_chars: int, since: Optional[float] = None) -> str:
    """Reduce a session transcript to what a reviewer needs: what was asked, said, tried, and what failed."""
    lines = [line for entry in _entries(transcript, since) for line in _render_entry(entry)]
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    return _fit(lines, max_chars)


def memories_read(transcript: Path, files: dict[str, list[str]], since: Optional[float] = None) -> set[str]:
    """`<store id>/<path>` of each memory the session opened with Read or a shell command, minus those it wrote:
    a file must be read before it is edited, so that read says nothing about the memory being useful."""
    opened, written = set(), set()
    for entry in _entries(transcript, since):
        content = (entry.get("message") or {}).get("content")
        if entry.get("type") != "assistant" or not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_input = block.get("input") or {}
            text = str(tool_input.get("command" if block.get("name") == "Bash" else "file_path") or "")
            named = {f"{store_id}/{rel}" for store_id, paths in files.items() if f"stores/{store_id}/tree" in text
                     for rel in paths if re.search(rf"(?<![\w-]){re.escape(rel)}(?!\w)", text)}
            if block.get("name") in ("Read", "Bash"):
                opened |= named
            elif block.get("name") in ("Write", "Edit", "MultiEdit"):
                written |= named
    return opened - written
