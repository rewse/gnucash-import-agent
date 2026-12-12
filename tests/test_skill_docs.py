from __future__ import annotations

import unittest
from pathlib import Path

from skill_docs import psql_commands

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents/skills/gnucash-import/SKILL.md"


class SkillDocsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = SKILL.read_text(encoding="utf-8")

    def test_every_psql_command_sets_verified_tls_inline(self):
        commands = psql_commands(self.text)
        self.assertGreaterEqual(len(commands), 1)
        for command in commands:
            with self.subTest(command=command[:80]):
                self.assertIn("PGSSLMODE=verify-full ", command)
                self.assertIn("PGSSLROOTCERT=", command)

    def test_import_uses_repository_gnucash_skill(self):
        self.assertIn("](../gnucash/SKILL.md", self.text)
        self.assertIn(".agents/skills/gnucash/scripts/rollback_copy.py", self.text)
        self.assertNotIn("<<'PY'", self.text)

    def test_import_states_which_write_steps_apply(self):
        self.assertIn("Step 6 does not apply to imports", self.text)
        self.assertIn("replace step 7", self.text)

    def test_connection_is_not_duplicated(self):
        self.assertNotIn("truststore.pki.rds.amazonaws.com", self.text)
        self.assertNotIn("export PGHOSTADDR", self.text)

    def test_multiple_sql_files_run_separately_as_validated(self):
        self.assertNotRegex(self.text, r"(?i)outer `?BEGIN")
        self.assertIn("Execute each validated SQL file separately", self.text)
        self.assertIn("Never concatenate SQL files", self.text)


if __name__ == "__main__":
    unittest.main()
