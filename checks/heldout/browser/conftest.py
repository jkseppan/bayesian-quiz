"""Set-up for the held-out browser checks. Must set the password before the app is imported."""

import os

os.environ["QUIZMASTER_PASS"] = "test-password"  # forced: the app reads it at import time

import heldout_quiz

os.environ[f"QUIZ_{heldout_quiz.SLUG}".upper()] = heldout_quiz.TEXT

import pytest
from harness import CDN_CACHE, PROFILES, SHOTS, TIMINGS, Checks, Host, Phone, Server, set_duration
from playwright.sync_api import sync_playwright


def pytest_sessionstart(session):
    if not hasattr(session.config, "workerinput"):  # once, also under pytest-xdist
        TIMINGS.write_text("")


@pytest.fixture(scope="session")
def live_server():
    server = Server()
    yield server
    server.stop()


@pytest.fixture(scope="session")
def chromium():
    CDN_CACHE.mkdir(parents=True, exist_ok=True)
    SHOTS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield p, browser
        browser.close()


@pytest.fixture
def host(live_server):
    """A fresh game with a 90-second timer (tests of the timer itself set their own)."""
    set_duration(90)
    return Host(live_server.url)


@pytest.fixture(params=list(PROFILES))
def profile(request):
    return request.param


@pytest.fixture
def open_phone(chromium, host):
    p, browser = chromium
    phones = []

    def _open(name, nickname="Nelly"):
        phone = Phone(p, browser, host, name, nickname)
        phones.append(phone)
        return phone

    yield _open
    for phone in phones:
        phone.context.close()


@pytest.fixture
def phone(open_phone, profile):
    """One registered player in the lobby, its SSE stream open."""
    return open_phone(profile)


@pytest.fixture
def checks(request):
    return Checks()
