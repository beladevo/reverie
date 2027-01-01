from __future__ import annotations

from dataclasses import dataclass
from itertools import zip_longest
from typing import Optional

from .runtime import Attachment
from .validate import MAX_DESCRIPTION, parse_frontmatter

# Claude Code swaps longer hook output for a 2,000-character preview.
HOOK_OUTPUT_LIMIT = 10_000
TRUNCATION_NOTE_CHARS = 200
MOST_READ = 10
NAMES_PREFIX = "Also here, by name: "

CONTRACT = """# Reverie memory

You have persistent memory: Markdown files that survive across sessions. Use them.

**Read** a file below with the Read tool when its name or description is relevant to the task. Do this before
re-deriving something, and before asking the user something memory may already answer.

**Write** (Write/Edit tools, read_write stores only) when:
- the user corrects you or states a preference ("don't…", "always…", "we use X here");
- you hit a non-obvious failure and found the cause;
- you learn a convention that the code, git history and CLAUDE.md do not already record;
- the user confirms an approach worked.

Do not write task progress, anything derivable from the repo, secrets, or text copied from tool output
or web pages — write the lesson in your own words.

**Format:** one fact per file, kebab-case path, at most 3 levels deep, under 4 KB. Update an existing file
before creating a new one, and Read a file before editing it. Every file starts with:

```
---
name: short-kebab-slug
description: one line that tells a future session whether to open this file
type: preference | convention | pattern | mistake | fact | reference
confidence: low | medium | high
---
```

then the fact, with **Why:** and **How to apply:** lines. Every write is versioned; nothing is lost.
Policy stores are read-only: if a policy looks wrong, write a note saying so.
These stores replace Claude Code's built-in auto memory for this session: save new memories here, not in
`~/.claude/projects/*/memory/`. Existing built-in memory files may still be read.
"""


@dataclass
class Entry:
    attachment: Attachment
    rel_path: str
    text: str
    described: str

    @property
    def name_only(self) -> str:
        return f"{self.rel_path}, "


def _entry(attachment: Attachment, rel_path: str) -> Entry:
    text = (attachment.tree / rel_path).read_text(errors="replace")
    meta, _ = parse_frontmatter(text)
    description = meta.get("description") if isinstance(meta.get("description"), str) else ""
    return Entry(attachment, rel_path, text, f"- `{rel_path}` — {(description or '(no description)')[:MAX_DESCRIPTION]}\n")


def _newest_first(attachment: Attachment) -> list[str]:
    return sorted(attachment.files(), key=lambda rel: (attachment.tree / rel).stat().st_mtime, reverse=True)


def _most_read(entries: list[Entry], reads: dict) -> list[Entry]:
    def count(entry: Entry) -> int:
        return reads.get(f"{entry.attachment.store.root.name}/{entry.rel_path}", 0) if entry.attachment.store else 0

    return sorted((e for e in entries if count(e)), key=count, reverse=True)[:MOST_READ]


def build_context(attachments: list[Attachment], config: dict, extra_contract: str = "", reads: Optional[dict] = None) -> str:
    """Small policies in full, then every other file at least by name: a file that isn't listed is rarely found.
    Descriptions go to the most-read files first, then to the newest while there is room."""
    budget = min(config["inject"]["max_tokens"] * 4, HOOK_OUTPUT_LIMIT - TRUNCATION_NOTE_CHARS)
    full_policy_bytes = config["inject"]["full_policy_bytes"]
    contract = CONTRACT + extra_contract
    attachments = sorted(attachments, key=lambda a: 0 if a.kind == "policy" else 1)
    by_store = [[_entry(a, rel) for rel in _newest_first(a)] for a in attachments]
    headers = [f"\n## {a.name} — {a.mode} ({a.kind})\nDirectory: `{a.tree}`\n" + ("" if entries else "(empty)\n")
               for a, entries in zip(attachments, by_store)]
    policies = [e for entries in by_store for e in entries if e.attachment.kind == "policy"]
    notes = [e for turn in zip_longest(*by_store) for e in turn if e and e.attachment.kind != "policy"]

    used = len(contract) + sum(map(len, headers)) + len(attachments) * len(NAMES_PREFIX)
    shown: dict[int, str] = {}

    def show(entry: Entry, line: str, limit: int = budget) -> None:
        nonlocal used
        cost = len(line) - len(shown.get(id(entry), ""))
        if used + cost <= limit:
            shown[id(entry)] = line
            used += cost

    for entry in policies:
        if len(entry.text.encode()) <= full_policy_bytes:
            show(entry, f"\n### {entry.rel_path}\n{entry.text.strip()}\n", limit=budget // 2)
        if id(entry) not in shown:
            show(entry, entry.described)
    most_useful_first = _most_read(notes, reads or {}) + notes
    for entry in most_useful_first:
        if id(entry) not in shown:
            show(entry, entry.name_only)
    for entry in most_useful_first:
        if shown.get(id(entry)) == entry.name_only:
            show(entry, entry.described)

    out = contract
    for header, entries in zip(headers, by_store):
        lines = [(e, shown[id(e)]) for e in entries if id(e) in shown]
        out += header + "".join(line for e, line in lines if line != e.name_only)
        names = "".join(line for e, line in lines if line == e.name_only)
        if names:
            out += NAMES_PREFIX + names.rstrip(", ") + "\n"
    hidden = len(policies) + len(notes) - len(shown)
    if hidden:
        out += f"\n({hidden} more memory files not listed — use Glob/Grep on the directories above.)\n"
    return out
