"""Recorded nights, end to end: the real server as a process that is killed and restarted."""

import base64
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import bayesian_quiz

SLUG = "killme"
QUIZ = """\
Question: How old is Python?
Answer: 35
Unit: years
Scale: 10

Question: How many contributors?
Answer: 3100
Unit: people
Scale: 1000
"""
_AUTH = "Basic " + base64.b64encode(b"quizmaster:test-password").decode()
CLOCK = ("question_deadline", "seconds_remaining")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """`uvicorn bayesian_quiz.app:app` in a process of its own."""

    def __init__(self, nights_dir: Path) -> None:
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.nights_dir = nights_dir
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        env = dict(os.environ)
        env.update(
            QUIZMASTER_PASS="test-password",
            NIGHTS_DIR=str(self.nights_dir),
            QUIZ_KILLME=QUIZ,
            PYTHONPATH=os.pathsep.join(
                [str(Path(bayesian_quiz.__file__).parent.parent), env.get("PYTHONPATH", "")]
            ),
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "bayesian_quiz.app:app",
             "--port", str(self.port), "--log-level", "warning"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return
            except OSError:
                if self.process.poll() is not None:
                    raise RuntimeError("the server exited while starting") from None
                time.sleep(0.02)
        raise RuntimeError("the server did not start")

    def kill(self) -> None:
        """SIGKILL: no handler runs, nothing is flushed by the process."""
        self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=5)
        self.process = None

    def terminate(self) -> float:
        """SIGTERM; returns how long the process took to exit."""
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise AssertionError("the server was still running 15 s after SIGTERM") from None
        self.process = None
        return time.monotonic() - started

    def stop(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None

    # -- requests

    def request(self, method: str, path: str, form: dict | None = None, *,
                cookie: str | None = None, auth: bool = False, timeout: float = 10):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        if method == "POST" and data is None:
            data = b""
        request = urllib.request.Request(f"{self.base}{path}?{SLUG}", data=data, method=method)
        if cookie:
            request.add_header("Cookie", f"participant_id={cookie}")
        if auth:
            request.add_header("Authorization", _AUTH)
        return urllib.request.urlopen(request, timeout=timeout)

    def register(self, nickname: str) -> str:
        with self.request("POST", "/api/register", {"nickname": nickname}) as response:
            cookie = response.headers["Set-Cookie"]
        return cookie.split("participant_id=")[1].split(";")[0]

    def estimate(self, cookie: str, mu: float, sigma: float) -> int:
        with self.request("POST", "/api/estimate", {"mu": mu, "sigma": sigma},
                          cookie=cookie) as response:
            return response.status

    def control(self, action: str) -> dict:
        with self.request("POST", f"/api/{action}", auth=True) as response:
            return json.load(response)

    def night(self) -> dict:
        with self.request("GET", "/api/night", auth=True) as response:
            return json.load(response)

    def journal(self) -> Path:
        (path,) = (self.nights_dir / SLUG).glob("*.jsonl")
        return path


@pytest.fixture
def server(tmp_path):
    srv = Server(tmp_path / "nights")
    srv.start()
    yield srv
    srv.stop()


def without_clock(night: dict) -> dict:
    return {k: v for k, v in night.items() if k not in CLOCK}


def test_sigkill_mid_countdown_then_restart_then_a_clean_stop(server):
    cookies = [server.register(name) for name in ("Ada", "Bob", "Cy", "Dee", "Eve")]
    # A 200 means it is on disk already: the journal can be read behind the server's back.
    joined = [json.loads(line) for line in server.journal().read_text().splitlines()[1:]]
    assert [r["id"] for r in joined] == cookies

    server.control("start-quiz")
    for i, cookie in enumerate(cookies[:4]):
        assert server.estimate(cookie, 30.0 + i, 2.0 + i) == 200
    assert server.estimate(cookies[0], 36.5, 1.5) == 200  # Ada changes her mind
    time.sleep(0.7)  # let the clock tick

    # --- SIGKILL in the middle of the countdown
    before = server.night()
    asked = time.time()
    server.kill()
    remaining_at_death = before["question_deadline"] - time.time()
    time.sleep(0.8)  # the server is down: the clock must stand still
    server.start()
    after = server.night()
    assert without_clock(after) == without_clock(before)
    assert after["phase"] == "question_active"
    assert [p["id"] for p in after["players"]] == cookies
    assert after["players"][0]["answers"][0]["mu"] == 36.5
    assert after["players"][4]["answers"] == []
    lost = after["seconds_remaining"] - remaining_at_death
    assert -0.25 <= lost <= 1.5, (before["seconds_remaining"], asked, after["seconds_remaining"])
    assert after["question_deadline"] > before["question_deadline"] + 0.7

    # The old cookies still work, and the game goes on to the reveal.
    assert server.estimate(cookies[4], 20.0, 9.0) == 200
    server.control("advance")
    server.control("advance")
    revealed = server.night()
    assert revealed["phase"] == "reveal_answer"
    assert all(p["answers"][0]["points"] > 0 for p in revealed["players"])

    # --- SIGKILL after the reveal: the scores and the order come back
    server.kill()
    server.start()
    assert server.night() == revealed
    for _ in range(3):
        server.control("advance")
    assert server.night()["phase"] == "question_active"
    assert server.night()["current_question_index"] == 1

    # --- SIGKILL late in question 2; while it is down, pretend it had been open for 32 s
    server.kill()
    with open(server.journal(), "a") as journal:
        journal.write(json.dumps({"type": "tick", "t": time.time(), "open_for": 32.5}) + "\n")
    server.start()
    late = server.night()
    assert late["phase"] == "question_active"
    assert -2.8 < late["seconds_remaining"] <= -2.5  # in the 3 s grace period
    deadline = time.monotonic() + 4
    while server.night()["phase"] == "question_active" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.night()["phase"] == "show_distribution"  # the auto-advance still fired
    phases = [json.loads(line) for line in server.journal().read_text().splitlines()]
    phases = [r["phase"] for r in phases if r["type"] == "phase"]
    assert phases.count("show_distribution") == 2  # once per question

    # --- SIGTERM with event streams connected: a clean stop within 5 s
    streams = []
    for _ in range(3):
        stream = socket.create_connection(("127.0.0.1", server.port))
        stream.sendall(f"GET /events?{SLUG} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        assert b"200 OK" in stream.recv(4096)
        streams.append(stream)
    final = server.night()
    took = server.terminate()
    for stream in streams:
        stream.close()
    assert took < 5, f"the server took {took:.1f} s to stop"
    server.start()
    assert server.night() == final


def test_sigkill_mid_request_each_request_happened_wholly_or_not_at_all(server):
    """Players keep changing their answers and others keep joining when the server dies."""
    cookies = [server.register(f"Player {i}") for i in range(8)]
    server.control("start-quiz")
    for i, cookie in enumerate(cookies):
        assert server.estimate(cookie, 1000.0 * i, 1.0) == 200  # version 0

    acknowledged = dict.fromkeys(range(8), 0)  # the last version the server said 200 to
    joined: dict[str, str] = {}

    def keep_changing(i: int) -> None:
        try:
            for version in range(1, 500):
                server.estimate(cookies[i], 1000.0 * i + version, 1.0 + version)
                acknowledged[i] = version
        except (urllib.error.URLError, OSError):
            pass  # the server died before it answered

    def keep_joining(i: int) -> None:
        try:
            for n in range(500):
                name = f"Latecomer {i}-{n}"
                joined[name] = server.register(name)
        except (urllib.error.URLError, OSError, KeyError):
            pass

    threads = [threading.Thread(target=keep_changing, args=(i,)) for i in range(8)]
    threads += [threading.Thread(target=keep_joining, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    time.sleep(0.15)
    server.kill()
    for thread in threads:
        thread.join(timeout=10)
    assert sum(acknowledged.values()) > 8  # they were in full swing

    server.start()
    night = server.night()
    players = {p["id"]: p for p in night["players"]}
    for i, cookie in enumerate(cookies):
        (answer,) = players[cookie]["answers"]
        version = answer["sigma"] - 1.0
        assert answer["mu"] == 1000.0 * i + version  # one whole estimate, never half of two
        # What the server said yes to, it still knows; at most the one request that got
        # no answer took effect as well.
        assert version in (acknowledged[i], acknowledged[i] + 1)
    names = [p["nickname"] for p in night["players"]]
    assert len(set(names)) == len(names)
    for name, cookie in joined.items():
        assert players[cookie]["nickname"] == name
    assert len(players) - 8 - len(joined) in (0, 1, 2)  # at most one unanswered join each
    # Whatever the journal holds was written whole: every line is a record.
    lines = server.journal().read_text().splitlines()
    assert all(json.loads(line)["type"] for line in lines)
