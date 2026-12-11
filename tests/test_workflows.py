"""The GitHub Actions workflows: every action pinned by its full commit, least privilege, GITHUB_TOKEN only, and the
release publishes for both platforms the image compose.yml names, never over a published version."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
IMAGE = "ghcr.io/lunacreatoris/moonie-caldav"
JUSTFILE = (ROOT / "justfile").read_text(encoding="utf-8")


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as the boolean True
    return workflow[True]


def test_every_action_is_pinned_by_its_full_commit():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            found = re.match(r"^\s*(?:- )?uses: (\S+)(.*)$", line)
            if not found or found.group(1).startswith("./"):
                continue
            action, comment = found.groups()
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), f"{path.name}: {action} is not pinned"
            assert re.fullmatch(r" # v\d+(\.\d+)*", comment), f"{path.name}: {action} lacks its version comment"


def test_no_secret_but_the_github_token():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        assert set(re.findall(r"secrets\.(\w+)", path.read_text(encoding="utf-8"))) <= {"GITHUB_TOKEN"}


def test_ci_runs_just_ci_on_arm64_linux():
    ci = load("ci.yml")
    assert set(triggers(ci)) == {"push", "pull_request", "workflow_call"}
    assert triggers(ci)["push"] == {"branches": ["main"]}
    assert ci["permissions"] == {"contents": "read"}
    job = ci["jobs"]["ci"]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    # The workflow only installs just: every check is a recipe
    assert [step["run"] for step in job["steps"] if "run" in step] == ["just ci"]


def test_the_release_job_permissions_are_the_least_each_needs():
    release = load("release.yml")
    assert release["permissions"] == {}
    jobs = release["jobs"]
    assert all("permissions" in job for job in jobs.values())
    writes = {
        (name, scope) for name, job in jobs.items() for scope, level in job["permissions"].items() if level == "write"
    }
    assert writes == {("build", "packages"), ("publish", "packages"), ("release", "contents")}


def test_the_release_publishes_the_image_compose_names_for_both_platforms():
    release = load("release.yml")
    assert triggers(release) == {"push": {"tags": ["v*.*.*"]}}
    assert release["env"]["IMAGE"] == IMAGE
    jobs = release["jobs"]
    assert jobs["gate"]["uses"] == "./.github/workflows/ci.yml"
    assert set(jobs["build"]["needs"]) == {"gate", "preflight"}
    matrix = jobs["build"]["strategy"]["matrix"]["include"]
    assert {(entry["arch"], entry["runner"]) for entry in matrix} == {
        ("amd64", "ubuntu-24.04"),
        ("arm64", "ubuntu-24.04-arm"),
    }
    version = re.search(r'^VERSION = "([^"]+)"$', (ROOT / "app.py").read_text(encoding="utf-8"), re.MULTILINE).group(1)
    assert f":-{IMAGE}:{version}}}" in (ROOT / "compose.yml").read_text(encoding="utf-8")


def test_a_published_version_is_never_pushed_again():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    # Checked before the build, then again right before the tags are written
    assert text.count('bash .github/scripts/ghcr-tag-absent.sh "$IMAGE" "$VERSION"') == 2
    script = (ROOT / ".github" / "scripts" / "ghcr-tag-absent.sh").read_text(encoding="utf-8")
    assert "200) " in script and "404) " in script and "exit 2" in script


def test_the_gate_lints_the_workflows():
    ci = re.search(r"^ci: (.*)$", JUSTFILE, re.MULTILINE).group(1).split()
    assert "lint-workflows" in ci
    assert re.search(r'^actionlint_image := "rhysd/actionlint:[0-9.]+@sha256:[0-9a-f]{64}"$', JUSTFILE, re.MULTILINE)
