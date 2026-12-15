"""The GitHub Actions workflows: every action pinned by its full commit, least privilege, GITHUB_TOKEN only, and the
release publishes for both platforms the image compose.yml names, never over a published version."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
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


def runs_just_ci(step: dict) -> bool:
    return any(re.fullmatch(r"\s*just ci(\s.*)?", line) for line in str(step.get("run", "")).splitlines())


def test_every_job_running_the_gate_checks_out_the_tags_the_changelog_check_reads():
    gated = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in load(path.name)["jobs"].items():
            steps = job.get("steps", [])
            if not any(runs_just_ci(step) for step in steps):
                continue
            gated.append(f"{path.name}:{name}")
            checkouts = [step for step in steps if "actions/checkout@" in step.get("uses", "")]
            assert checkouts, f"{path.name}: job {name} runs just ci without a checkout"
            for checkout in checkouts:
                assert (checkout.get("with") or {}).get("fetch-depth") == 0, (
                    f"{path.name}: job {name} runs just ci on a shallow checkout (needs fetch-depth: 0)"
                )
    assert "ci.yml:ci" in gated
    assert re.search(r"^ci: .*\bchangelog-check\b", JUSTFILE, re.MULTILINE)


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


# Stand-ins for curl and jq: curl logs its arguments and its standard input, one file each per call
FAKE_CURL = """#!/bin/sh
n=$(ls "$FAKE_LOG" | wc -l)
printf '%s\\n' "$@" > "$FAKE_LOG/args-$n"
cat > "$FAKE_LOG/stdin-$n"
case "$*" in
  *ghcr.io/token*) echo '{"token":"registry-token-0451"}' ;;
  *) echo 404 ;;
esac
"""
FAKE_JQ = """#!/bin/sh
sed -e 's/.*"token":"\\([^"]*\\)".*/\\1/'
"""


@pytest.mark.skipif(shutil.which("bash") is None, reason="the script is run by bash, which this host lacks")
def test_the_registry_check_never_puts_a_credential_on_a_command_line(tmp_path):
    # A command line is visible to every process of the runner; standard input is not
    bin_dir, log = tmp_path / "bin", tmp_path / "log"
    bin_dir.mkdir()
    log.mkdir()
    for name, text in (("curl", FAKE_CURL), ("jq", FAKE_JQ)):
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "GITHUB_ACTOR": "someone",
        "GITHUB_TOKEN": "github-token-0451",
    }
    script = ROOT / ".github" / "scripts" / "ghcr-tag-absent.sh"
    result = subprocess.run(
        ["bash", str(script), IMAGE, "9.9.9"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "is not published yet" in result.stdout
    args = "".join(path.read_text(encoding="utf-8") for path in sorted(log.glob("args-*")))
    stdin = "".join(path.read_text(encoding="utf-8") for path in sorted(log.glob("stdin-*")))
    assert len(list(log.glob("args-*"))) == 2
    for secret in ("github-token-0451", "registry-token-0451"):
        assert secret not in args
        assert secret not in result.stdout + result.stderr
        assert secret in stdin


def test_the_gate_lints_the_workflows():
    ci = re.search(r"^ci: (.*)$", JUSTFILE, re.MULTILINE).group(1).split()
    assert "lint-workflows" in ci
    assert re.search(r'^actionlint_image := "rhysd/actionlint:[0-9.]+@sha256:[0-9a-f]{64}"$', JUSTFILE, re.MULTILINE)
