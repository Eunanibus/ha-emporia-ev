"""Build the GitHub release notes for one version from CHANGELOG.md.

Home Assistant shows the body of the GitHub release when it offers an update,
so the notes are written for users in CHANGELOG.md and published from there by
the Release workflow. A version's section holds a ``### ⭐ Features`` list, a
``### 🐛 Bug fixes`` list, or both. A list with no items is left out, and a
version with no items at all is an error, which stops the release.

Usage:
    python scripts/release_notes.py 0.1.6 --repo owner/name --previous-tag v0.1.5
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

# Published in this order, whatever order CHANGELOG.md lists them in.
SECTIONS = ("⭐ Features", "🐛 Bug fixes")


class ChangelogError(Exception):
    """CHANGELOG.md has no usable notes for the requested version."""


def build_release_notes(
    changelog: str,
    version: str,
    *,
    repo: str | None = None,
    previous_tag: str | None = None,
) -> str:
    """Return the release notes for ``version`` as Markdown.

    ``repo`` (``owner/name``) and ``previous_tag`` add a link comparing the two
    tags after the lists. Either one missing leaves the link out.
    """
    heading = f"## {version}"
    lines = changelog.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.rstrip() == heading)
    except StopIteration:
        raise ChangelogError(f"CHANGELOG.md has no '{heading}' heading") from None

    items: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        if not line.strip():
            continue
        if line.startswith("### "):
            title = line[4:].strip()
            if title not in SECTIONS:
                allowed = " and ".join(f"'### {name}'" for name in SECTIONS)
                raise ChangelogError(
                    f"'{heading}' has the heading '### {title}'; only {allowed} are published"
                )
            if title in items:
                raise ChangelogError(f"'{heading}' has the heading '### {title}' twice")
            current = items[title] = []
            continue
        continues_item = line[0].isspace() and bool(current)
        if current is None or not (line.startswith("- ") or continues_item):
            raise ChangelogError(
                f"'{heading}' has a line that is not a list item under a heading: {line.strip()!r}"
            )
        current.append(line.rstrip())

    parts = [f"### {name}\n\n" + "\n".join(items[name]) for name in SECTIONS if items.get(name)]
    if not parts:
        raise ChangelogError(f"'{heading}' lists no features or bug fixes")
    if repo and previous_tag:
        parts.append(
            f"**Full Changelog**: https://github.com/{repo}/compare/{previous_tag}...v{version}"
        )
    return "\n\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="version to publish, e.g. 0.1.6 (no leading 'v')")
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--repo", help="GitHub repository as owner/name")
    parser.add_argument("--previous-tag", help="tag of the release before this one")
    args = parser.parse_args(argv)

    try:
        notes = build_release_notes(
            args.changelog.read_text(encoding="utf-8"),
            args.version,
            repo=args.repo,
            previous_tag=args.previous_tag,
        )
    except (ChangelogError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
