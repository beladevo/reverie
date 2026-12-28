import json
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT  # noqa: F401  puts lib/ on the path
from reverie.transcripts import condense


def user(text):
    return {"type": "user", "message": {"content": text}}


def assistant(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


class CondenseTest(unittest.TestCase):
    def condense(self, entries, max_chars=2000):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in entries))
            return condense(path, max_chars)

    def test_long_session_keeps_a_correction_from_the_middle(self):
        filler = [assistant(f"step {i} " + "x" * 200) for i in range(100)]
        digest = self.condense([user("fix the bug"), *filler[:50], assistant("I will use npm"),
                                user("no, always use pnpm"), *filler[50:]])
        self.assertLessEqual(len(digest), 2000)
        self.assertIn("USER: fix the bug", digest)
        self.assertIn("ASSISTANT: I will use npm\nUSER: no, always use pnpm", digest)
        self.assertIn("step 99", digest)
        self.assertNotIn("step 40 ", digest)

    def test_message_typed_mid_turn_is_kept(self):
        digest = self.condense([user("go"), {"type": "attachment", "attachment": {
            "type": "queued_command", "commandMode": "prompt", "prompt": "stop, not on main"}}])
        self.assertIn("USER: stop, not on main", digest)

    def test_commands_and_pastes_rank_with_typed_messages(self):
        filler = [assistant(f"step {i} " + "x" * 200) for i in range(100)]
        digest = self.condense([user("<command-name>/fix</command-name><command-args>use pnpm " + "y" * 300 + "</command-args>"),
                                user("<pasted_content id=1>log</pasted_content> why does this fail? " + "y" * 300), *filler])
        self.assertIn("use pnpm", digest)
        self.assertIn("why does this fail?", digest)

    def test_compaction_summary_is_not_the_user(self):
        self.assertEqual(self.condense([{**user("This session is being continued"), "isCompactSummary": True}]), "")

    def test_task_notifications_are_not_the_user(self):
        self.assertEqual(self.condense([user("<task-notification>done</task-notification>")]), "")


if __name__ == "__main__":
    unittest.main()
