# Moonie CalDAV: every recipe runs in the pinned Python image, the same on macOS, Linux and Windows.

python_image := "python:3.13.18-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90"
image := "moonie-caldav:local"
# Dev requirements, then the shipped HTTP stack put back over urllib3-future (see tests/restore_shipped_http.py)
install := "pip install -q -r requirements-dev.txt && python tests/restore_shipped_http.py && pip install -q --force-reinstall --no-deps -r requirements.txt"
in_python := "docker run --rm -v " + quote(justfile_directory()) + ":/src -w /src -e PIP_ROOT_USER_ACTION=ignore -e PIP_DISABLE_PIP_VERSION_CHECK=1 " + python_image + " sh -c"
# The linter of the GitHub Actions workflows, pinned by tag and digest; its image ships ShellCheck too
actionlint_image := "rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667"

# List the recipes
default:
    @just --list

# Run the tests
test:
    {{in_python}} "{{install}} && pytest"

# Scan the repository files for your private words (PRIVATE_WORDS_FILE: your own list, kept outside the repo)
privacy-check:
    {{ if env_var_or_default("PRIVATE_WORDS_FILE", "") == "" { error("set PRIVATE_WORDS_FILE to your word list, kept outside the repository") } else { "" } }}docker run --rm -v {{quote(justfile_directory())}}:/src -v {{quote(join(invocation_directory(), env_var_or_default("PRIVATE_WORDS_FILE", "")))}}:/run/private-words:ro -e PRIVATE_WORDS_FILE=/run/private-words -e PIP_ROOT_USER_ACTION=ignore -e PIP_DISABLE_PIP_VERSION_CHECK=1 -w /src {{python_image}} sh -c "{{install}} && pytest -rs tests/test_no_deployment_details.py"

# Lint and check the formatting
lint:
    {{in_python}} "{{install}} && ruff check . && ruff format --check ."

# Format the code
format:
    {{in_python}} "{{install}} && ruff format . && ruff check --fix ."

# Lint the GitHub Actions workflows (actionlint) and their scripts (ShellCheck)
lint-workflows:
    docker run --rm -v {{quote(justfile_directory())}}:/repo:ro -w /repo {{actionlint_image}}
    docker run --rm -v {{quote(justfile_directory())}}:/repo:ro -w /repo --entrypoint sh {{actionlint_image}} -c "shellcheck .github/scripts/*.sh"

# Check the guide's version history against the git tags (tags read on the host, check run in the Python image)
changelog-check:
    @git --version > /dev/null 2>&1 || { echo "changelog-check: git is needed to read the tags" >&2; exit 1; }
    docker run --rm -v {{quote(justfile_directory())}}:/src -w /src -e CHANGELOG_TAGS="$(git tag --list)" {{python_image}} python tools/changelog_check.py

# The merge gate, the same on a workstation and on GitHub Actions: lint, the workflows, the version history, then every test
ci: lint lint-workflows changelog-check test

# Build the image
build:
    docker build -t {{image}} .

# List every calendar of every source in config.yaml, to choose which ones to keep (uses .env and secrets/)
calendars:
    docker compose run --rm --no-deps moonie python app.py calendars

# Run the stack from compose.yml with .env (compose builds the image from this checkout)
run:
    docker compose up -d

# Follow the proxy's log
logs:
    docker compose logs -f moonie

# Stop the stack
stop:
    docker compose down

# Re-pin requirements*.txt to the latest versions, in the pinned Python image
lock:
    {{in_python}} "pip install -q uv==0.11.16 && uv pip compile --quiet --python-version 3.13 --no-annotate --no-header --upgrade requirements.in -o requirements.txt && uv pip compile --quiet --python-version 3.13 --no-annotate --no-header --upgrade requirements-dev.in -o requirements-dev.txt"
