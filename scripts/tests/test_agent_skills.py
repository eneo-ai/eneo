"""Check the project skills as a contributor receives them from Git."""

import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCES = Path(".agents/skills")
LINKS = Path(".claude/skills")


def git_lines(*args: str) -> set[str]:
    result = subprocess.run(
        ["git", "-c", "core.excludesFile=/dev/null", *args],
        cwd=ROOT,
        check=True,
        text=True,
        capture_output=True,
    )
    return set(result.stdout.splitlines())


class ProjectSkillTests(unittest.TestCase):
    def test_both_clients_read_the_same_tracked_skill(self) -> None:
        sources = git_lines("ls-files", f"{SOURCES}/*/SKILL.md")
        self.assertTrue(sources)
        links = git_lines("ls-files", str(LINKS))
        expected = {str(LINKS / Path(source).parent.name) for source in sources}
        self.assertEqual(links, expected)

        for source in sources:
            name = Path(source).parent.name
            link = ROOT / LINKS / name
            with self.subTest(skill=name):
                self.assertTrue(
                    link.is_symlink(), f"Check Git symlink support for {link}"
                )
                self.assertFalse(link.readlink().is_absolute())
                self.assertTrue((link / "SKILL.md").samefile(ROOT / source))

    def test_only_shared_links_are_visible_under_claude(self) -> None:
        local = {
            ".claude/settings.json",
            ".claude/settings.local.json",
            ".claude/worktrees/example/notes.md",
            ".claude/skills/personal/SKILL.md",
            ".claude/skills/eneo-local.json",
            "backend/.claude/skills/eneo-testing",
        }
        links = git_lines("ls-files", str(LINKS))
        ignored = git_lines("check-ignore", "--no-index", "--", *local, *links)
        self.assertEqual(ignored, local)
