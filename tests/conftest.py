import base64
import re
from pathlib import Path

import pytest
import requests
import urllib3
from fake_upstream import PASSWORD, USER, FakeUpstream

import app as caldav

CLIENT_USER = "reader"
CLIENT_PASSWORD = "a-long-client-password"

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"


def shipped_version(package: str) -> str:
    """The version requirements.txt pins for a package, the one the image installs."""
    found = re.search(rf"^{re.escape(package)}==(\S+)$", REQUIREMENTS.read_text(encoding="utf-8"), re.MULTILINE)
    assert found, f"{package} is not pinned in requirements.txt"
    return found.group(1)


def drift() -> list[str]:
    """The HTTP packages the tests import at another version than the image ships. The caldav client used by the end
    to end tests pulls urllib3-future, which replaces the urllib3 package in place; the URL checks in app.py must be
    tested against the urllib3 that sends the requests in production."""
    return [
        f"{module.__name__} {module.__version__} (requirements.txt pins {shipped_version(module.__name__)})"
        for module in (urllib3, requests)
        if module.__version__ != shipped_version(module.__name__)
    ]


def pytest_sessionstart(session):
    # Every run fails on drift, whichever tests it selects (just test, just privacy-check)
    if found := drift():
        raise pytest.UsageError("the tests do not run the shipped HTTP stack: " + ", ".join(found))


@pytest.fixture(scope="session")
def upstream_server():
    server = FakeUpstream()
    yield server
    server.close()


@pytest.fixture
def upstream(upstream_server):
    upstream_server.reset()
    return upstream_server


def source_config(upstream, selectors, name="work", url=None, **extra) -> caldav.SourceConfig:
    return caldav.SourceConfig(
        name=name,
        url=url or upstream.url + "/",
        username=extra.pop("username", USER),
        password=extra.pop("password", PASSWORD),
        verify_tls=True,
        allowed_hosts=tuple(extra.pop("allowed_hosts", ())),
        selectors=tuple(caldav.Selector(*s) if isinstance(s, tuple) else caldav.Selector(s) for s in selectors),
    )


@pytest.fixture
def make_client(upstream):
    """A test client of a proxy over the fake upstream, keeping the given selectors."""

    def make(selectors=("personal", "alice-shared"), timeout=5.0, sources=None, max_body=1 << 20, cache=300):
        settings = caldav.Settings(
            sources=tuple(sources or [source_config(upstream, selectors)]),
            cache_seconds=cache,
            timeout_seconds=timeout,
        )
        proxy = caldav.Proxy(settings, CLIENT_USER, CLIENT_PASSWORD)
        return caldav.create_app(proxy, max_body).test_client()

    return make


def basic(user=CLIENT_USER, password=CLIENT_PASSWORD) -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}
