"""Check the guide's version history (wiki/guide/<language>/changelog.md) against the git tags.

The rules:

- every language holds the same sections and groups, with the same anchors, in the same order;
- an optional `## Unreleased {#unreleased}` comes first, then `## X.Y.Z - YYYY-MM-DD {#vX-Y-Z}` sections, newest
  first: versions strictly descending, dates never going up (two releases may share a day);
- inside a section, the only groups are Breaking, New and Fixed (`### <title> {#<section anchor>-breaking}`, and so
  on), each at most once, with the title of the page's language;
- every `vX.Y.Z` tag has its section, and every dated section at or above the oldest tag has its tag (older
  sections predate the tags and are exempt);
- with no tag at all, only Unreleased may be there, and the index status is `Unreleased`; otherwise the index status
  of every language is `Version <latest tag>`.

The tags come from `git tag`, or from the CHANGELOG_TAGS variable (tags separated by white space) when it is set:
the recipe reads them on the host and runs this check in the pinned Python image, which has no git.
Standard library only.
"""

import argparse
import datetime
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "wiki" / "guide"
PAGE = "changelog.md"
# The first language is the reference the others are compared with
LANGUAGES = ("en", "fr")
GROUPS = {
    "breaking": {"en": "Breaking", "fr": "Changements incompatibles"},
    "new": {"en": "New", "fr": "Nouveautés"},
    "fixed": {"en": "Fixed", "fr": "Corrections"},
}
UNRELEASED = "unreleased"
TAGS_ENV = "CHANGELOG_TAGS"

ANY_HEADING = re.compile(r"^#{1,6}(\s|$)")
HEADING = re.compile(r"^(#{1,6}) (.*?)(?: \{#([a-z0-9]+(?:-[a-z0-9]+)*)\})?$")
VERSION_TITLE = re.compile(r"(\d+)\.(\d+)\.(\d+) - (\d{4}-\d{2}-\d{2})")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
FENCE = re.compile(r"^\s*```")

Version = tuple[int, int, int]


class ChangelogError(Exception):
    """The check cannot run (no git, unreadable tags)."""


@dataclass
class Section:
    anchor: str
    version: Version | None = None
    date: datetime.date | None = None
    groups: list[str] = field(default_factory=list)


def show(version: Version) -> str:
    return ".".join(str(part) for part in version)


def body_lines(text: str) -> list[tuple[int, str]]:
    """The numbered lines after the front matter, outside code fences."""
    lines = text.split("\n")
    start = 0
    if lines and lines[0] == "---":
        start = lines.index("---", 1) + 1 if "---" in lines[1:] else len(lines)
    out, inside = [], False
    for number, line in enumerate(lines[start:], start=start + 1):
        if FENCE.match(line):
            inside = not inside
        elif not inside:
            out.append((number, line))
    return out


def front_matter(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").split("\n")
    meta: dict[str, str] = {}
    if not lines or lines[0] != "---":
        return meta
    for line in lines[1:]:
        if line == "---":
            break
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta


def parse(path: Path, language: str) -> tuple[list[Section], list[str]]:
    """The page's sections in order, and the errors found while reading it."""
    sections: list[Section] = []
    errors: list[str] = []
    name = f"{language}/{path.name}"
    for number, line in body_lines(path.read_text(encoding="utf-8")):
        if not ANY_HEADING.match(line):
            continue
        where = f"{name}:{number}"
        match = HEADING.match(line)
        if not match or not match.group(3):
            errors.append(f"{where}: heading without an explicit anchor: {line}")
            continue
        level, title, anchor = len(match.group(1)), match.group(2), match.group(3)
        if level == 2:
            sections.append(parse_section(where, title, anchor, errors))
        elif level == 3:
            if not sections:
                errors.append(f"{where}: group {title!r} outside a version section")
                continue
            parse_group(where, language, sections[-1], title, anchor, errors)
        else:
            errors.append(f"{where}: only ## sections and ### groups are allowed: {line}")
    return sections, errors


def parse_section(where: str, title: str, anchor: str, errors: list[str]) -> Section:
    if anchor == UNRELEASED:
        return Section(anchor)
    match = VERSION_TITLE.fullmatch(title)
    if not match:
        errors.append(f"{where}: a section is 'Unreleased {{#unreleased}}' or 'X.Y.Z - YYYY-MM-DD', not {title!r}")
        return Section(anchor)
    version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    expected = "v" + "-".join(str(part) for part in version)
    if anchor != expected:
        errors.append(f"{where}: section {show(version)} needs the anchor {{#{expected}}}, not {{#{anchor}}}")
    try:
        date = datetime.date.fromisoformat(match.group(4))
    except ValueError:
        errors.append(f"{where}: {match.group(4)} is not a real date")
        date = None
    return Section(anchor, version, date)


def parse_group(where: str, language: str, section: Section, title: str, anchor: str, errors: list[str]) -> None:
    kind = anchor.removeprefix(f"{section.anchor}-") if anchor.startswith(f"{section.anchor}-") else None
    if kind not in GROUPS:
        allowed = ", ".join(f"{{#{section.anchor}-{name}}}" for name in GROUPS)
        errors.append(f"{where}: group anchor {{#{anchor}}} is not one of {allowed}")
        return
    wanted = GROUPS[kind].get(language)
    if wanted is not None and title != wanted:
        errors.append(f"{where}: the {kind} group is titled {wanted!r} in {language}, not {title!r}")
    if kind in section.groups:
        errors.append(f"{where}: group {kind} appears twice in {section.anchor}")
    section.groups.append(kind)


def check_order(language: str, sections: list[Section]) -> list[str]:
    errors = []
    for position, section in enumerate(sections):
        if section.anchor == UNRELEASED and position != 0:
            errors.append(f"{language}/{PAGE}: Unreleased must be the first section")
    dated = [section for section in sections if section.version is not None]
    for newer, older in zip(dated, dated[1:], strict=False):
        if not newer.version > older.version:
            errors.append(
                f"{language}/{PAGE}: {show(newer.version)} comes before {show(older.version)}: versions go newest first"
            )
        if newer.date and older.date and newer.date < older.date:
            errors.append(
                f"{language}/{PAGE}: {show(newer.version)} is dated {newer.date}, before {show(older.version)} "
                f"({older.date}): dates go newest first"
            )
    return errors


def parse_tags(tags: list[str]) -> list[Version]:
    found = []
    for tag in tags:
        match = TAG.fullmatch(tag.strip())
        if match:
            found.append((int(match.group(1)), int(match.group(2)), int(match.group(3))))
    return sorted(set(found))


def check(guide: Path, tags: list[str], languages: tuple[str, ...] = LANGUAGES) -> list[str]:
    """Every rule broken by the guide's version history, given the repository's tags; empty when all hold."""
    errors: list[str] = []
    parsed: dict[str, list[Section]] = {}
    for language in languages:
        path = guide / language / PAGE
        if not path.is_file():
            errors.append(f"{language}/{PAGE} is missing")
            continue
        sections, found = parse(path, language)
        errors += found
        errors += check_order(language, sections)
        parsed[language] = sections

    def outline(sections: list[Section]) -> list[str]:
        return [
            anchor
            for section in sections
            for anchor in (section.anchor, *(f"{section.anchor}-{g}" for g in section.groups))
        ]

    reference = languages[0]
    for language in languages[1:]:
        if reference in parsed and language in parsed and outline(parsed[language]) != outline(parsed[reference]):
            errors.append(
                f"{language}/{PAGE} does not hold the same sections and groups as {reference}/{PAGE}: "
                f"{outline(parsed[language])} against {outline(parsed[reference])}"
            )

    sections = parsed.get(reference, [])
    dated = {section.version: section for section in sections if section.version is not None}
    versions = parse_tags(tags)
    if not versions:
        if dated:
            listed = ", ".join(show(version) for version in sorted(dated, reverse=True))
            errors.append(
                f"{reference}/{PAGE} has dated sections ({listed}) but no vX.Y.Z tag is visible: tag the release, "
                "or fetch the tags (a shallow checkout has none: `git fetch --tags`, or `fetch-depth: 0` in CI)"
            )
        wanted_status = "Unreleased"
    else:
        for version in versions:
            if version not in dated:
                errors.append(f"tag v{show(version)} has no section in {reference}/{PAGE}")
        oldest = versions[0]
        for version in sorted(dated):
            if version >= oldest and version not in versions:
                errors.append(f"section {show(version)} has no tag v{show(version)}")
        wanted_status = f"Version {show(versions[-1])}"

    for language in languages:
        index = guide / language / "index.md"
        status = front_matter(index).get("status") if index.is_file() else None
        if status != wanted_status:
            errors.append(f"{language}/index.md: status is {status!r}, expected {wanted_status!r}")
    return errors


def read_tags(root: Path = ROOT) -> list[str]:
    """The repository's tags: from CHANGELOG_TAGS when set (even empty), else from `git tag`."""
    if TAGS_ENV in os.environ:
        return os.environ[TAGS_ENV].split()
    try:
        result = subprocess.run(["git", "tag", "--list"], cwd=root, capture_output=True, text=True, check=False)
    except FileNotFoundError as error:
        raise ChangelogError(
            f"git is not installed or not on PATH: it is needed to read the tags (or set {TAGS_ENV})"
        ) from error
    if result.returncode != 0:
        raise ChangelogError(f"`git tag` failed: {result.stderr.strip() or result.returncode}")
    return result.stdout.split()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the guide's version history against the git tags.")
    parser.add_argument("--guide", type=Path, default=GUIDE, help="the guide folder holding one folder per language")
    arguments = parser.parse_args(argv)
    try:
        tags = read_tags()
    except ChangelogError as error:
        print(f"changelog-check: {error}", file=sys.stderr)
        return 2
    errors = check(arguments.guide, tags)
    for error in errors:
        print(f"changelog-check: {error}", file=sys.stderr)
    if not errors:
        print(f"changelog-check: the version history matches the tags (release tags: {len(parse_tags(tags))})")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
