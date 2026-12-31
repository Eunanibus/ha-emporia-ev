"""Tests for scripts/release_notes.py, which turns CHANGELOG.md into release notes.

Home Assistant shows the body of the GitHub release when it offers an update,
so these notes are what a user reads before deciding to upgrade.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).parent.parent.parent

_spec = importlib.util.spec_from_file_location(
    "release_notes", REPO_ROOT / "scripts" / "release_notes.py"
)
assert _spec is not None and _spec.loader is not None
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)

CHANGELOG = """\
# Changelog

Intro text.

## 0.3.0

### 🐛 Bug fixes

- Fixed the switch.
- Fixed the slider,
  which spans two lines.

### ⭐ Features

- Added a sensor.

## 0.2.1

### 🐛 Bug fixes

- Fixed sign-in.

## 0.2.0

### ⭐ Features

- Added Google sign-in.

### 🐛 Bug fixes

## 0.1.9

### ⭐ Features

### 🐛 Bug fixes

## 0.1.8

### 🔧 Changed

- Something else.

## 0.1.7

### 🐛 Bug fixes

Fixed a thing, written as a paragraph.
"""


def test_lists_features_then_bug_fixes() -> None:
    """Both lists are published, features first, each under its own heading."""
    notes = release_notes.build_release_notes(CHANGELOG, "0.3.0")

    assert notes == (
        "### ⭐ Features\n"
        "\n"
        "- Added a sensor.\n"
        "\n"
        "### 🐛 Bug fixes\n"
        "\n"
        "- Fixed the switch.\n"
        "- Fixed the slider,\n"
        "  which spans two lines.\n"
    )


def test_notes_stop_at_the_next_version() -> None:
    """A version's notes hold only its own changes, not the older ones below it."""
    notes = release_notes.build_release_notes(CHANGELOG, "0.2.1")

    assert notes == "### 🐛 Bug fixes\n\n- Fixed sign-in.\n"


def test_heading_with_no_items_is_left_out() -> None:
    """A release with features and no fixes shows no empty Bug fixes heading."""
    notes = release_notes.build_release_notes(CHANGELOG, "0.2.0")

    assert notes == "### ⭐ Features\n\n- Added Google sign-in.\n"


def test_full_changelog_link_follows_the_lists() -> None:
    """The commit comparison link is kept, after the written notes."""
    notes = release_notes.build_release_notes(
        CHANGELOG, "0.2.1", repo="Eunanibus/ha-emporia-ev", previous_tag="v0.2.0"
    )

    assert notes == (
        "### 🐛 Bug fixes\n"
        "\n"
        "- Fixed sign-in.\n"
        "\n"
        "**Full Changelog**: https://github.com/Eunanibus/ha-emporia-ev/compare/v0.2.0...v0.2.1\n"
    )


def test_no_link_without_a_previous_tag() -> None:
    """The first release has nothing to compare against."""
    notes = release_notes.build_release_notes(
        CHANGELOG, "0.2.1", repo="Eunanibus/ha-emporia-ev", previous_tag=""
    )

    assert "Full Changelog" not in notes


def test_version_missing_from_changelog_is_an_error() -> None:
    with pytest.raises(release_notes.ChangelogError, match=r"no '## 9\.9\.9' heading"):
        release_notes.build_release_notes(CHANGELOG, "9.9.9")


def test_version_with_no_items_is_an_error() -> None:
    """Headings alone are not notes: the release would say nothing to users."""
    with pytest.raises(release_notes.ChangelogError, match="lists no features or bug fixes"):
        release_notes.build_release_notes(CHANGELOG, "0.1.9")


def test_unknown_heading_is_an_error() -> None:
    """Only the two agreed headings are published, so a third would be dropped silently."""
    with pytest.raises(release_notes.ChangelogError, match="Changed"):
        release_notes.build_release_notes(CHANGELOG, "0.1.8")


def test_text_that_is_not_a_list_item_is_an_error() -> None:
    with pytest.raises(release_notes.ChangelogError, match="not a list item"):
        release_notes.build_release_notes(CHANGELOG, "0.1.7")


def test_cli_prints_notes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "CHANGELOG.md"
    path.write_text(CHANGELOG, encoding="utf-8")

    code = release_notes.main(
        ["0.2.1", "--changelog", str(path), "--repo", "o/r", "--previous-tag", "v0.2.0"]
    )

    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("### 🐛 Bug fixes\n\n- Fixed sign-in.\n")
    assert out.endswith("compare/v0.2.0...v0.2.1\n")


def test_cli_fails_when_the_version_has_no_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Release workflow relies on a non-zero exit to stop a release without notes."""
    path = tmp_path / "CHANGELOG.md"
    path.write_text(CHANGELOG, encoding="utf-8")

    code = release_notes.main(["9.9.9", "--changelog", str(path)])

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "9.9.9" in captured.err


def test_every_version_in_the_repository_changelog_has_valid_notes() -> None:
    """A malformed entry fails here on push, not later when the release is cut."""
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## (\d+\.\d+\.\d+)$", changelog, flags=re.MULTILINE)

    assert versions, "CHANGELOG.md has no version headings"
    for version in versions:
        assert release_notes.build_release_notes(changelog, version)


def test_changelog_covers_the_version_in_the_manifest() -> None:
    """The installed version always has notes users can read."""
    manifest = (REPO_ROOT / "custom_components" / "emporia_ev" / "manifest.json").read_text()
    version = re.search(r'"version": "([^"]+)"', manifest)
    assert version is not None
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert release_notes.build_release_notes(changelog, version.group(1))
