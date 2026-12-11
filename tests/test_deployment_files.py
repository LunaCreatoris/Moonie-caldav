"""The files a reader deploys with (compose.yml, .env.example, Dockerfile, justfile, README) agree with each other
and with app.py."""

import re
from pathlib import Path

import app as caldav

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
COMPOSE = (ROOT / "compose.yml").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
JUSTFILE = (ROOT / "justfile").read_text(encoding="utf-8")
GITIGNORE = (ROOT / ".gitignore").read_text(encoding="utf-8")
DOCKERIGNORE = (ROOT / ".dockerignore").read_text(encoding="utf-8")
APP = (ROOT / "app.py").read_text(encoding="utf-8")

# Set by compose.yml itself: the files' paths inside the container, and the port the published one maps to
SET_BY_COMPOSE = {"MOONIE_CALDAV_CONFIG", "MOONIE_CALDAV_PASSWORD_FILE", "MOONIE_HTTP_PORT"}
REQUIRED = {"MOONIE_CALDAV_USER"}
# ${NAME}, ${NAME:-default} or ${NAME:?message}, as Compose interpolates them
VARIABLE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?::([-?])([^}]*))?\}")


def readme_settings() -> set[str]:
    return set(re.findall(r"^\| `(MOONIE_[A-Z_]+)` \|", README, re.MULTILINE))


def compose_environment() -> dict[str, str]:
    return dict(re.findall(r"^      (MOONIE_[A-Z_]+): (.*)$", COMPOSE, re.MULTILINE))


def compose_lines() -> str:
    return "\n".join(line for line in COMPOSE.splitlines() if not line.lstrip().startswith("#"))


def interpolate(text: str, env: dict[str, str]) -> str:
    """Compose's interpolation: an empty value counts as unset for `:-` and `:?`."""

    def value(match: re.Match) -> str:
        name, kind, rest = match.groups()
        if env.get(name):
            return env[name]
        if kind == "?":
            raise KeyError(f"{name}: {rest}")
        assert kind == "-", f"{name} has no default: plain docker compose would warn and use an empty value"
        return rest

    return VARIABLE.sub(value, text)


def test_the_readme_documents_every_setting_the_app_reads():
    read = set(re.findall(r'os\.environ\.get\("(MOONIE_[A-Z_]+)"', APP))
    assert read == readme_settings()


def test_compose_passes_every_documented_setting():
    environment = compose_environment()
    for name in sorted(readme_settings() - SET_BY_COMPOSE):
        assert name in environment, f"{name} is documented but compose.yml does not pass it"
        assert environment[name].startswith("${" + name + ":"), f"{name} is not read from .env"
    assert environment["MOONIE_CALDAV_CONFIG"] == caldav.DEFAULT_CONFIG
    assert environment["MOONIE_CALDAV_PASSWORD_FILE"] == caldav.DEFAULT_PASSWORD_FILE


def test_compose_pulls_the_published_image_or_builds_the_checkout():
    # The image the release workflow publishes for this version, still renamed by MOONIE_CALDAV_IMAGE
    assert re.search(
        r"^    image: \$\{MOONIE_CALDAV_IMAGE:-ghcr\.io/lunacreatoris/moonie-caldav:"
        + re.escape(caldav.VERSION)
        + r"\}$",
        COMPOSE,
        re.MULTILINE,
    )
    # Pulled when missing, else built from the checkout: `docker compose build` still works
    assert re.search(r"^    build: \.$", COMPOSE, re.MULTILINE)
    assert re.search(r"^    pull_policy: missing$", COMPOSE, re.MULTILINE)


def test_the_example_keeps_the_published_image():
    # A name in .env.example would replace compose.yml's default image in every .env copied from it
    assert re.search(r"^MOONIE_CALDAV_IMAGE=$", ENV_EXAMPLE, re.MULTILINE)


def test_compose_runs_with_only_the_required_settings_and_no_just():
    rendered = interpolate(compose_lines(), {name: "x" for name in REQUIRED})
    assert "${" not in rendered
    assert "- ./config.yaml:/config/config.yaml:ro" in rendered
    assert "- ./secrets:/run/secrets:ro" in rendered
    # Published on the loopback only unless the reader says otherwise
    assert "- 127.0.0.1:8080:8080" in rendered
    for name in sorted(REQUIRED):
        try:
            interpolate(compose_lines(), {other: "x" for other in REQUIRED - {name}})
        except KeyError as error:
            assert name in str(error)
        else:
            raise AssertionError(f"{name} is not required by compose.yml")


def test_the_host_paths_take_absolute_paths():
    env = {name: "x" for name in REQUIRED}
    env |= {"MOONIE_CALDAV_CONFIG_FILE": "/srv/c/config.yaml", "MOONIE_CALDAV_SECRETS_DIR": "/srv/c/secrets"}
    rendered = interpolate(compose_lines(), env)
    assert "- /srv/c/config.yaml:/config/config.yaml:ro" in rendered
    assert "- /srv/c/secrets:/run/secrets:ro" in rendered


def test_compose_hardens_the_container():
    for line in ("read_only: true", "cap_drop: [ALL]", 'security_opt: ["no-new-privileges:true"]'):
        assert f"\n    {line}\n" in COMPOSE, line


def test_compose_gives_a_small_tmpfs_on_the_read_only_root():
    assert "\n    tmpfs:\n      - /tmp:size=16m\n" in COMPOSE


def test_sources_take_a_password_file_only():
    for text in (README, (ROOT / "config.example.yaml").read_text(encoding="utf-8"), APP):
        assert "password_env" not in text


def test_lock_runs_in_the_pinned_python_image():
    recipe = JUSTFILE.split("\nlock:\n", 1)[1].split("\n\n", 1)[0]
    assert recipe.lstrip().startswith("{{in_python}}")
    assert re.search(r"pip install -q uv==\d+\.\d+\.\d+ ", recipe)
    assert "needs uv on the host" not in JUSTFILE + README


def test_every_compose_variable_is_in_the_example():
    used = {match.group(1) for match in VARIABLE.finditer(compose_lines())}
    listed = set(re.findall(r"^(MOONIE_[A-Z_]+)=", ENV_EXAMPLE, re.MULTILINE))
    assert used <= listed, sorted(used - listed)


def test_the_required_settings_are_empty_in_the_example():
    for name in sorted(REQUIRED):
        assert re.search(rf"^{name}=$", ENV_EXAMPLE, re.MULTILINE), f"{name} must be empty in .env.example"


def test_the_justfile_sets_no_compose_variable():
    assert "MOONIE_" not in JUSTFILE


def test_git_keeps_the_local_state_out():
    lines = set(GITIGNORE.splitlines())
    assert {".env", "secrets/", "config.yaml"} <= lines


def test_the_image_holds_only_the_app():
    assert DOCKERIGNORE.split() == ["*", "!app.py", "!requirements.txt"]
    assert "USER 10001" in DOCKERFILE


def test_the_dockerfile_and_justfile_pin_the_same_python():
    pinned = re.search(r"^FROM (python:\S+@sha256:[0-9a-f]{64})$", DOCKERFILE, re.MULTILINE).group(1)
    assert f'python_image := "{pinned}"' in JUSTFILE


def test_the_health_check_follows_the_configured_port():
    healthcheck = DOCKERFILE.split("HEALTHCHECK", 1)[1].split("\nCMD", 1)[0]
    assert "MOONIE_HTTP_PORT" in healthcheck and "/health" in healthcheck


def test_the_justfile_quotes_the_checkout_path():
    assert JUSTFILE.count("justfile_directory()") == JUSTFILE.count("quote(justfile_directory())")


def test_the_privacy_check_explains_a_missing_word_list():
    assert 'env_var("PRIVATE_WORDS_FILE")' not in JUSTFILE
    assert 'env_var_or_default("PRIVATE_WORDS_FILE"' in JUSTFILE


def test_every_recipe_has_a_comment():
    lines = JUSTFILE.splitlines()
    for number, line in enumerate(lines):
        if re.match(r"^[a-z][a-z-]*:", line):
            assert lines[number - 1].startswith("# "), line


def test_the_readme_links_the_guide():
    assert "(wiki/guide/en/index.md)" in README


def test_the_versions_agree():
    index = (ROOT / "wiki" / "guide" / "en" / "index.md").read_text(encoding="utf-8")
    assert f"status: Version {caldav.VERSION}\n" in index


def test_the_tests_run_the_urllib3_and_requests_the_image_ships():
    from conftest import drift

    assert drift() == []


def test_every_recipe_that_installs_uses_the_shared_install_step():
    installs = [line for line in JUSTFILE.splitlines() if "-r requirements" in line]
    assert len(installs) == 1 and installs[0].startswith("install :=")
    for recipe in ("test", "privacy-check", "lint", "format"):
        body = JUSTFILE.split(f"\n{recipe}:\n", 1)[1].split("\n\n", 1)[0]
        assert '"{{install}} && ' in body, recipe
