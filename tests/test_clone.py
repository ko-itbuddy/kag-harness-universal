"""`anc clone` puts a team wiki into ~/anchorwiki and onto the list, and accepts nothing for the user."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401 - settings of its own

ROOT = Path(__file__).resolve().parents[1]
_WIKI = '[kb]\nid = "0123456789abcdef0123456789abcdef"\nname = "backend"\nvisibility = "private"\n'


class CloneTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.home, self.config, self.team = self.top / "home", self.top / "config", self.top / "team-wiki"
        self.home.mkdir()
        (self.team / "kb").mkdir(parents=True)
        (self.team / "kb" / "kb.toml").write_text(_WIKI, encoding="utf-8")
        for words in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "wiki"]):
            subprocess.run(["git", *words], cwd=self.team, check=True, capture_output=True)

    def clone(self, *words: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), KAG_CONFIG_DIR=str(self.config))
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "anc.py"), "clone", *words], env=env, cwd=self.top,
                              capture_output=True, encoding="utf-8", errors="replace")

    def test_the_wiki_lies_in_the_folder_of_anchorwiki_and_is_on_the_list(self) -> None:
        done = self.clone("team-wiki")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([path.name for path in self.home.iterdir()], ["anchorwiki"])
        cloned = self.home / "anchorwiki" / "team-wiki"
        self.assertEqual((cloned / "kb" / "kb.toml").read_text(encoding="utf-8").replace("\r\n", "\n"), _WIKI)
        listed = (self.config / "knowledge-bases.toml").read_text(encoding="utf-8")
        self.assertIn("[backend]", listed)
        self.assertIn("trust = false", listed)
        self.assertFalse((self.config / "trusted-folders.txt").exists())
        again = self.clone(str(self.team))
        self.assertEqual(again.returncode, 1)
        self.assertIn("is there already", again.stderr)

    def test_an_address_that_would_run_a_program_is_refused(self) -> None:
        marker = self.top / "ran"
        done = self.clone(f"ext::sh -c touch% {marker}", "--name", "bad")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("FAIL clone", done.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse((self.home / "anchorwiki" / "bad").exists())


if __name__ == "__main__":
    unittest.main()
