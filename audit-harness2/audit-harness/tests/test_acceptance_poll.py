import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
from app.schemas.acceptance_test import (
    AcceptanceTest,
    AcceptanceTestSuite,
    JsonAssertion,
    PollWait,
)


class _App(BaseHTTPRequestHandler):
    payloads: list[dict] = []
    calls = 0

    def do_GET(self) -> None:
        index = min(_App.calls, len(_App.payloads) - 1)
        _App.calls += 1
        body = json.dumps(_App.payloads[index]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def serve():
    servers: list[ThreadingHTTPServer] = []

    def start(payloads: list[dict]) -> str:
        _App.payloads = payloads
        _App.calls = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), _App)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address
        return f"http://{host}:{port}"

    yield start
    for server in servers:
        server.shutdown()


def _read(poll: PollWait | None, assertions: list[JsonAssertion] | None = None) -> AcceptanceTest:
    return AcceptanceTest(
        id="read_job",
        name="read job",
        method="GET",
        path="/jobs/1",
        expected_status=200,
        category="chain",
        poll=poll,
        assertions=assertions or [],
    )


@pytest.mark.asyncio
async def test_poll_waits_until_completed(serve) -> None:
    base = serve(
        [
            {"status": "running", "result": None},
            {"status": "completed", "result": "alpha"},
        ]
    )
    suite = AcceptanceTestSuite(
        id="poll",
        tests=[
            _read(
                PollWait(
                    interval_ms=50,
                    timeout_ms=1000,
                    until=JsonAssertion(path="status", operator="equals", expected="completed"),
                ),
                [JsonAssertion(path="result", operator="equals", expected="alpha")],
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, base)
    assert result.failed == 0
    assert result.tests[0].passed


@pytest.mark.asyncio
async def test_poll_timeout_is_not_success(serve) -> None:
    base = serve([{"status": "running", "result": None}])
    suite = AcceptanceTestSuite(
        id="poll",
        tests=[
            _read(
                PollWait(
                    interval_ms=50,
                    timeout_ms=120,
                    until=JsonAssertion(path="status", operator="equals", expected="completed"),
                )
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, base)
    assert result.tests[0].passed is False
    assert "waiting timed out before terminal state" in result.tests[0].failures[0]
    assert "running" in result.tests[0].failures[0]


@pytest.mark.asyncio
async def test_poll_accepts_failed_with_empty_result(serve) -> None:
    base = serve([{"status": "failed", "result": None}])
    suite = AcceptanceTestSuite(
        id="poll",
        tests=[
            _read(
                PollWait(
                    interval_ms=50,
                    timeout_ms=500,
                    until=JsonAssertion(path="status", operator="equals", expected="failed"),
                ),
                [JsonAssertion(path="result", operator="equals", expected=None)],
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, base)
    assert result.tests[0].passed


@pytest.mark.asyncio
async def test_poll_rejects_result_that_differs_from_prompt(serve) -> None:
    base = serve([{"status": "completed", "result": "other-task"}])
    suite = AcceptanceTestSuite(
        id="poll",
        tests=[
            _read(
                PollWait(
                    interval_ms=50,
                    timeout_ms=500,
                    until=JsonAssertion(path="status", operator="equals", expected="completed"),
                ),
                [JsonAssertion(path="result", operator="equals", expected="alpha")],
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, base)
    assert result.tests[0].passed is False
    assert "other-task" in result.tests[0].failures[0]


@pytest.mark.asyncio
async def test_single_json_request_without_poll(serve) -> None:
    base = serve([{"title": "alpha"}])
    suite = AcceptanceTestSuite(
        id="once",
        tests=[
            AcceptanceTest(
                id="read",
                name="read",
                method="GET",
                path="/jobs/1",
                expected_status=200,
                category="chain",
                assertions=[JsonAssertion(path="title", operator="equals", expected="alpha")],
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, base)
    assert result.tests[0].passed
    assert _App.calls == 1


@pytest.mark.asyncio
async def test_poll_interval_below_minimum_is_a_bound_failure() -> None:
    suite = AcceptanceTestSuite(
        id="bound",
        tests=[
            _read(
                PollWait(
                    interval_ms=0,
                    timeout_ms=500,
                    until=JsonAssertion(path="status", operator="equals", expected="completed"),
                )
            )
        ],
    )
    result = await HttpAcceptanceRunner().run(suite, "http://127.0.0.1:9")
    assert "poll interval below the minimum" in result.tests[0].failures[0]
