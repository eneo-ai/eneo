"""Keep the uv versions used in CI, hooks and images compatible with the backend."""

from __future__ import annotations

import re
import subprocess
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def uv_image_tags(dockerfile: str) -> list[str]:
    """The tag of every uv image a Dockerfile builds from or copies from; empty when it names none."""
    return [suffix.removeprefix(":") for suffix in re.findall(r"ghcr\.io/astral-sh/uv(?![\w-])(\S*)", dockerfile)]


def tag_version(tag: str) -> str | None:
    """The uv version a tag names: 0.13.7 and 0.13.7-python3.11-trixie-slim do, a bare variant does not."""
    match = re.match(r"(\d+\.\d+\.\d+)(?:[-@]|$)", tag)
    return match[1] if match else None


def dockerfiles() -> list[Path]:
    """Every tracked Dockerfile, so other checkouts under the repository are not read."""
    tracked = subprocess.run(
        ["git", "ls-files", "--", "Dockerfile*", "**/Dockerfile*"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    return [ROOT / path for path in tracked]


def pinned_uv_versions() -> list[tuple[str, str]]:
    """The uv version of every setup-uv step, uv image and pre-commit hook that names one."""
    pins = [
        (str(file.relative_to(ROOT)), named)
        for file in dockerfiles()
        for tag in uv_image_tags(file.read_text())
        if (named := tag_version(tag))
    ]
    files = [*sorted((ROOT / ".github/workflows").glob("*.yml")), ROOT / ".pre-commit-config.yaml"]
    for file in files:
        lines = file.read_text().splitlines()
        for index, line in enumerate(lines):
            if "setup-uv@" not in line and "uv-pre-commit" not in line:
                continue
            for following in lines[index + 1 :]:
                if following.lstrip().startswith("- "):
                    break
                match = re.fullmatch(r"\s*(?:version|rev):\s*\"?([\d.]+)\"?\s*", following)
                if match:
                    pins.append((str(file.relative_to(ROOT)), match[1]))
    return pins


class UvVersionTests(unittest.TestCase):
    def test_every_pinned_uv_meets_the_version_the_backend_requires(self) -> None:
        settings = tomllib.loads((ROOT / "backend/pyproject.toml").read_text())["tool"]["uv"]
        required = re.fullmatch(r">=([\d.]+)", settings.get("required-version", ""))
        self.assertIsNotNone(required, "backend/pyproject.toml sets required-version as a minimum")

        pins = pinned_uv_versions()
        self.assertGreater(len(pins), 1, pins)
        self.assertIn("backend/Dockerfile", [path for path, _ in pins])
        for path, pinned in pins:
            self.assertGreaterEqual(version(pinned), version(required[1]), f"{path} pins uv {pinned}")

    def test_a_uv_image_names_its_version(self) -> None:
        # A floating tag such as python3.11-bookworm-slim can stop following uv releases.
        for file in dockerfiles():
            for tag in uv_image_tags(file.read_text()):
                self.assertIsNotNone(tag_version(tag), f"{file.relative_to(ROOT)} builds on uv:{tag}")
        floating = "FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim AS builder"
        self.assertEqual([tag_version(tag) for tag in uv_image_tags(floating)], [None])
        self.assertEqual(uv_image_tags("COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /uvx /bin/"), ["0.13.7"])
        self.assertEqual(tag_version("0.14.0-python3.11-trixie-slim"), "0.14.0")
        self.assertEqual(tag_version("0.14.0@sha256:0123"), "0.14.0")
        untagged = "COPY --from=ghcr.io/astral-sh/uv /uv /uvx /bin/"
        self.assertEqual([tag_version(tag) for tag in uv_image_tags(untagged)], [None])


if __name__ == "__main__":
    unittest.main()
