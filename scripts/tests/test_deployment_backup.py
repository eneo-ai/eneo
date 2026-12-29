"""Exercise the published backup commands without touching a running deployment."""

import gzip
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

CONTENT = Path(__file__).resolve().parents[2] / "frontend/apps/docs-site/src/content"


class DeploymentBackupTests(unittest.TestCase):
    def test_only_complete_dumps_are_published(self):
        for language in ("", "sv"):
            page = CONTENT / language / "guides/deployment.mdx"
            commands = [
                block
                for block in re.findall(r"```bash\n(.*?)\n```", page.read_text(), re.S)
                if "pg_dump" in block
            ]
            self.assertEqual(len(commands), 1, page)
            with self.subTest(page=page), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                docker = root / "docker"
                docker.write_text(
                    "#!/bin/sh\n"
                    'test "$*" = "compose --env-file .env --env-file release.env '
                    'exec -T db pg_dump -U postgres eneo" || exit 2\n'
                    'cat >/dev/null\n'
                    'printf "%s" "$DUMP"\n'
                    'exit "$STATUS"\n'
                )
                docker.chmod(0o700)

                def backup(dump, status):
                    return subprocess.run(
                        ["bash", "-c", commands[0]],
                        cwd=root,
                        env={
                            "PATH": f"{root}:{os.defpath}",
                            "DUMP": dump,
                            "STATUS": str(status),
                        },
                        capture_output=True,
                        text=True,
                    )

                for dump, status in [("", 1), ("partial", 1), ("", 0)]:
                    self.assertNotEqual(backup(dump, status).returncode, 0)
                    self.assertEqual(
                        [p for p in root.rglob("*") if p.is_file()], [docker]
                    )

                for content in ("first", "second"):
                    result = backup(content, 0)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.strip())
                    saved = root / result.stdout.strip()
                    self.assertEqual(
                        gzip.decompress(saved.read_bytes()), content.encode()
                    )
                self.assertEqual(len(list(root.rglob("*.sql.gz"))), 2)
