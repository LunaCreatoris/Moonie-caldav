"""Check the guide's version history (wiki/guide/<language>/changelog.md) against the git tags.

The rules:

- the languages are the guide's folders holding an index.md, and each one has its changelog.md;
- the page opens with a front matter of one-line `key: value` entries (title, description and order only), and its
  title is the one of its language;
- no h1 and no raw HTML outside code;
- every language holds the same sections (anchor and date) and the same groups, in the same order;
- an optional `## Unreleased {#unreleased}` comes first, titled in the page's language, then
  `## X.Y.Z - YYYY-MM-DD {#vX-Y-Z}` sections, newest first: versions strictly descending, dates never going up (two
  releases may share a day);
- inside a section, the only groups are Breaking, New and Fixed (`### <title> {#<section anchor>-breaking}`, and so
  on), each at most once, in that order, with the title of the page's language; every section has at least one;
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
INDEX = "index.md"
# The language the others are compared with, when the guide has it (else the first one found)
REFERENCE = "en"
# The titles each language gives the page, the Unreleased section and the groups
TITLES = {
    "en": {"page": "Changelog", "unreleased": "Unreleased", "breaking": "Breaking", "new": "New", "fixed": "Fixed"},
    "fr": {
        "page": "Journal des versions",
        "unreleased": "Pas encore publié",
        "breaking": "Changements incompatibles",
        "new": "Nouveautés",
        "fixed": "Corrections",
    },
}
# The groups a section may hold, in the order they come
GROUPS = ("breaking", "new", "fixed")
FRONT_MATTER_KEYS = ("title", "description", "order")
UNRELEASED = "unreleased"
TAGS_ENV = "CHANGELOG_TAGS"

ANY_HEADING = re.compile(r"^#{1,6}(\s|$)")
HEADING = re.compile(r"^(#{1,6}) (.*?)(?: \{#([a-z0-9]+(?:-[a-z0-9]+)*)\})?$")
VERSION_TITLE = re.compile(r"(\d+)\.(\d+)\.(\d+) - (\d{4}-\d{2}-\d{2})")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# A code fence opens with ``` or ~~~ and closes with the same marker
FENCE = re.compile(r"^\s*(```|~~~)")
FRONT_MATTER_ENTRY = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*): (\S.*)")
CODE_SPAN = re.compile(r"(`+).*?\1")
HTML_TAG = re.compile(r"<[A-Za-z/]")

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
    out, fence = [], None
    for number, line in enumerate(lines[start:], start=start + 1):
        match = FENCE.match(line)
        if match and fence is None:
            fence = match.group(1)
        elif match and match.group(1) == fence:
            fence = None
        elif fence is None:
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


def check_front_matter(text: str, name: str, language: str) -> list[str]:
    """The page's front matter: present, one-line entries, known keys only, the language's title."""
    lines = text.split("\n")
    if lines[0] != "---":
        return [f"{name}: no front matter: the first line must be ---"]
    if "---" not in lines[1:]:
        return [f"{name}: the front matter is not closed by a --- line"]
    errors, meta = [], {}
    for number, line in enumerate(lines[1 : lines.index("---", 1)], start=2):
        match = FRONT_MATTER_ENTRY.fullmatch(line)
        if not match:
            errors.append(f"{name}:{number}: front matter line is not a one-line 'key: value': {line!r}")
        elif match.group(1) not in FRONT_MATTER_KEYS:
            known = ", ".join(FRONT_MATTER_KEYS)
            errors.append(f"{name}:{number}: unknown front matter key {match.group(1)!r} (known: {known})")
        else:
            meta[match.group(1)] = match.group(2)
    wanted = TITLES[language]["page"]
    if meta.get("title") != wanted:
        errors.append(f"{name}: the title is {wanted!r} in {language}, not {meta.get('title')!r}")
    return errors


def parse(path: Path, language: str) -> tuple[list[Section], list[str]]:
    """The page's sections in order, and the errors found while reading it."""
    name = f"{language}/{path.name}"
    if language not in TITLES:
        return [], [f"{name}: no titles known for {language}: add them to TITLES in tools/changelog_check.py"]
    text = path.read_text(encoding="utf-8")
    sections: list[Section] = []
    errors = check_front_matter(text, name, language)
    for number, line in body_lines(text):
        where = f"{name}:{number}"
        if HTML_TAG.search(CODE_SPAN.sub("", line)):
            errors.append(f"{where}: raw HTML is not allowed outside code: {line}")
        if not ANY_HEADING.match(line):
            continue
        if line.startswith("# ") or line == "#":
            errors.append(f"{where}: no h1 on the page (the title comes from the front matter): {line}")
            continue
        match = HEADING.match(line)
        if not match or not match.group(3):
            errors.append(f"{where}: heading without an explicit anchor: {line}")
            continue
        level, title, anchor = len(match.group(1)), match.group(2), match.group(3)
        if level == 2:
            sections.append(parse_section(where, language, title, anchor, errors))
        elif level == 3:
            if not sections:
                errors.append(f"{where}: group {title!r} outside a version section")
                continue
            parse_group(where, language, sections[-1], title, anchor, errors)
        else:
            errors.append(f"{where}: only ## sections and ### groups are allowed: {line}")
    for section in sections:
        if not section.groups:
            errors.append(f"{name}: section {section.anchor} has no group (Breaking, New or Fixed)")
    return sections, errors


def parse_section(where: str, language: str, title: str, anchor: str, errors: list[str]) -> Section:
    if anchor == UNRELEASED:
        wanted = TITLES[language]["unreleased"]
        if title != wanted:
            errors.append(f"{where}: the unreleased section is titled {wanted!r} in {language}, not {title!r}")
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
    wanted = TITLES[language][kind]
    if title != wanted:
        errors.append(f"{where}: the {kind} group is titled {wanted!r} in {language}, not {title!r}")
    if kind in section.groups:
        errors.append(f"{where}: group {kind} appears twice in {section.anchor}")
    elif any(GROUPS.index(seen) > GROUPS.index(kind) for seen in section.groups):
        errors.append(f"{where}: group {kind} is out of order in {section.anchor}: groups go breaking, new, fixed")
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


def discover_languages(guide: Path) -> list[str]:
    """The guide's language folders (those holding an index.md), the reference first."""
    found = (
        sorted(folder.name for folder in guide.iterdir() if folder.is_dir() and (folder / INDEX).is_file())
        if guide.is_dir()
        else []
    )
    if REFERENCE in found:
        found.remove(REFERENCE)
        found.insert(0, REFERENCE)
    return found


def outline(sections: list[Section]) -> list[str]:
    """What two languages must share: each section's anchor and date, and its groups in order."""
    return [
        f"{section.anchor} ({section.date or 'no date'}): {', '.join(section.groups) or 'no group'}"
        for section in sections
    ]


def check(guide: Path, tags: list[str]) -> list[str]:
    """Every rule broken by the guide's version history, given the repository's tags; empty when all hold."""
    languages = discover_languages(guide)
    if not languages:
        return [f"no language folder holding an {INDEX} in {guide}"]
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
        index = guide / language / INDEX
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
