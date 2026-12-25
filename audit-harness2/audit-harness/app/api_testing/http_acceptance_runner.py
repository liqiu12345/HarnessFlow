"""HTTP API acceptance runner.

The runner executes generated API tests against the audited service. Tests can
form a dependency graph via ``depends_on``; the runner schedules ready nodes in
batches and propagates upstream failures to downstream tests.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx

from app.api_testing.json_assertions import JsonAssertionEngine, JsonExtractor
from app.api_testing.read_extraction import extract_read, response_shape
from app.api_testing.request_renderer import RequestRenderer
from app.api_testing.sse_assertions import SseAssertionEngine
from app.schemas.acceptance_test import (
    AcceptanceRunResult,
    AcceptanceTest,
    AcceptanceTestResult,
    AcceptanceTestSuite,
)
from app.schemas.execution_facts import FailureCode

MIN_POLL_INTERVAL_MS = 50
MAX_POLL_TIMEOUT_MS = 120_000


class HttpAcceptanceRunner:
    """Execute API acceptance tests with JSON/SSE assertions and data chaining."""

    def __init__(
        self,
        *,
        renderer: RequestRenderer | None = None,
        json_assertions: JsonAssertionEngine | None = None,
        json_extractor: JsonExtractor | None = None,
        sse_assertions: SseAssertionEngine | None = None,
        client_factory=None,
        request_recovery=None,
    ):
        self.request_recovery = request_recovery
        self.client_factory = client_factory or httpx.AsyncClient
        self.renderer = renderer or RequestRenderer()
        self.json_assertions = json_assertions or JsonAssertionEngine()
        self.json_extractor = json_extractor or JsonExtractor()
        self.sse_assertions = sse_assertions or SseAssertionEngine()

    async def wait_until_ready(
        self,
        base_url: str,
        timeout_seconds: int,
    ) -> None:
        """Poll the target service until it accepts HTTP requests or times out."""
        deadline = time.monotonic() + timeout_seconds
        async with httpx.AsyncClient(trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    await client.get(base_url, timeout=1)
                    return
                except httpx.HTTPError:
                    await asyncio.sleep(0.25)
        raise TimeoutError(f"service did not become ready at {base_url}")

    async def run(
        self,
        suite: AcceptanceTestSuite,
        base_url: str,
        initial_variables: dict[str, Any] | None = None,
    ) -> AcceptanceRunResult:
        """Run the test suite as a DAG instead of a purely linear list.

        Each loop iteration runs all tests whose dependencies have passed. This
        keeps independent endpoints concurrent while still preserving data-chain
        safety for flows like create -> upload -> query.
        """
        results_by_id: dict[str, AcceptanceTestResult] = {}
        self.results_by_id = results_by_id
        variables: dict[str, Any] = dict(initial_variables or {})
        self.variables = variables
        completed: set[str] = set()
        blocked: set[str] = set()
        tests_by_id = {test.id: test for test in suite.tests}
        pending = {test.id for test in suite.tests}
        async with self.client_factory(
            base_url=base_url.rstrip("/") + "/", timeout=30, trust_env=False
        ) as client:
            while pending:
                # Unknown dependencies are configuration/test-generation errors,
                # so fail them before trying to compute the next ready batch.
                self._fail_unknown_dependencies(
                    pending,
                    tests_by_id,
                    results_by_id,
                    blocked,
                )
                ready = [
                    test
                    for test_id, test in tests_by_id.items()
                    if test_id in pending
                    and all(dependency in completed for dependency in test.depends_on)
                ]
                if not ready:
                    # No runnable node means every remaining test is either
                    # blocked by a failed upstream node or participates in a cycle.
                    self._fail_blocked_or_cyclic_dependencies(
                        pending,
                        tests_by_id,
                        results_by_id,
                        blocked,
                    )
                    break
                rendered_variables = dict(variables)
                # Use a variable snapshot for the whole batch; tests in the same
                # DAG layer must not consume each other's outputs implicitly.
                batch_results = await asyncio.gather(
                    *[self._run_one(client, test, rendered_variables) for test in ready]
                )
                for test, result in zip(ready, batch_results, strict=True):
                    pending.remove(test.id)
                    results_by_id[test.id] = result
                    if result.passed or result.skipped:
                        completed.add(test.id)
                        # Store both flat and scoped names. Flat keeps old suites
                        # compatible; scoped avoids collisions in explicit chains.
                        self._store_extracted_variables(
                            test.id,
                            result.extracted,
                            variables,
                        )
                    else:
                        blocked.add(test.id)
        results = [results_by_id[test.id] for test in suite.tests]
        passed = sum(item.passed for item in results)
        skipped = sum(item.skipped for item in results)
        return AcceptanceRunResult(
            total=len(results),
            passed=passed,
            failed=len(results) - passed - skipped,
            skipped=skipped,
            tests=results,
        )

    async def _run_one(
        self,
        client: httpx.AsyncClient,
        test: AcceptanceTest,
        variables: dict[str, Any] | None = None,
    ) -> AcceptanceTestResult:
        """Render, send, assert, and extract variables for a single API test."""
        started = time.monotonic()
        failures: list[str] = []
        error_code = None
        status_code: int | None = None
        excerpt = ""
        sse_events: list[dict[str, Any]] = []
        extracted: dict[str, Any] = {}
        extraction_status = {}
        shape = []
        variables = variables or {}
        missing = [
            name for name in test.skip_if_missing if variables.get(name) in (None, "", [], {})
        ]
        if missing:
            extraction_failed = any(
                self.results_by_id[source].read_extraction_status.get(name) == "extraction_failed"
                for variable in missing
                for source, _, name in [variable.rpartition(".")]
                if source in self.results_by_id
            )
            return AcceptanceTestResult(
                test_id=test.id,
                name=test.name,
                passed=False,
                skipped=not extraction_failed,
                dependency_status="extraction_failed" if extraction_failed else "no_sample",
                failures=["上游响应有数据但未能提取所需参数。"] if extraction_failed else [],
                skip_reason=None if extraction_failed else "上游查询没有可用样本，本项未执行。",
                duration_ms=0,
            )
        try:
            rendered, render_failures = self.renderer.render(test, variables)
            failures.extend(render_failures)
            if failures:
                # Render failures usually mean a broken data dependency, so skip
                # the HTTP request and report the exact missing variable.
                duration_ms = int((time.monotonic() - started) * 1000)
                return AcceptanceTestResult(
                    test_id=test.id,
                    name=test.name,
                    passed=False,
                    status_code=None,
                    duration_ms=duration_ms,
                    failures=failures,
                )
            poll_failures: list[str] = []
            if test.poll is not None:
                response, poll_failures = await self._poll(client, test, rendered)
                failures.extend(poll_failures)
            else:
                response = await self._request(client, test, rendered)
            if response is None:
                duration_ms = int((time.monotonic() - started) * 1000)
                return AcceptanceTestResult(
                    test_id=test.id,
                    name=test.name,
                    passed=False,
                    status_code=status_code,
                    duration_ms=duration_ms,
                    failures=failures,
                )
            status_code = response.status_code
            excerpt = response.text[:2000]
            if response.status_code != test.expected_status:
                failures.append(
                    f"expected status {test.expected_status}, got {response.status_code}"
                )
            if test.response_mode == "sse":
                # Streaming endpoints are asserted by SSE event structure rather
                # than by one final JSON document.
                sse_events, sse_failures = self._assert_sse(
                    response.text,
                    test.expected_events,
                )
                failures.extend(sse_failures)
            elif test.poll is not None and (
                poll_failures or response.status_code != test.expected_status
            ):
                pass
            elif test.assertions or test.extract or test.optional_extract or test.read_extractions:
                try:
                    payload = response.json()
                except ValueError:
                    failures.append("response is not valid JSON")
                else:
                    if test.assertions:
                        failures.extend(self.json_assertions.assert_json(payload, test))
                    extracted, extract_failures = self.json_extractor.extract(
                        payload,
                        test,
                    )
                    failures.extend(extract_failures)
                    if test.optional_extract and not failures:
                        optional, _ = self.json_extractor.extract(
                            payload, test.model_copy(update={"extract": test.optional_extract})
                        )
                        extracted.update(optional)
                    if not failures:
                        for name, rule in test.read_extractions.items():
                            status, value = extract_read(payload, rule)
                            extraction_status[name] = status
                            if status == "extracted":
                                extracted[name] = value
                        if "extraction_failed" in extraction_status.values():
                            shape = response_shape(payload)
        except httpx.HTTPError as exc:
            error_code = (
                FailureCode.RESPONSE_TIMEOUT
                if isinstance(exc, httpx.ReadTimeout)
                else FailureCode.UNKNOWN
            )
            failures.append(f"request failed: {exc}")
        duration_ms = int((time.monotonic() - started) * 1000)
        return AcceptanceTestResult(
            test_id=test.id,
            name=test.name,
            passed=not failures,
            error_code=error_code,
            status_code=status_code,
            duration_ms=duration_ms,
            failures=failures,
            sse_events=sse_events,
            extracted=extracted,
            read_extraction_status=extraction_status,
            response_shape=shape,
            response_excerpt=excerpt,
        )

    async def _request(
        self,
        client: httpx.AsyncClient,
        test: AcceptanceTest,
        rendered: dict[str, Any],
    ) -> httpx.Response:
        request = self.request_recovery.request if self.request_recovery else None
        send = (lambda *a, **kw: request(client, *a, **kw)) if request else client.request
        return await send(
            test.method,
            rendered["path"],
            params=rendered["query"],
            headers=rendered["headers"],
            json=rendered["body"],
        )

    async def _poll(
        self,
        client: httpx.AsyncClient,
        test: AcceptanceTest,
        rendered: dict[str, Any],
    ) -> tuple[httpx.Response | None, list[str]]:
        """Repeat one read until its JSON condition holds or the wait expires."""
        wait = test.poll
        assert wait is not None
        bound = self._poll_bound_failure(wait.interval_ms, wait.timeout_ms)
        if bound:
            return None, [bound]
        started = time.monotonic()
        deadline = started + (wait.timeout_ms / 1000)
        last_status: Any = None
        while True:
            response = await self._request(client, test, rendered)
            if response.status_code != test.expected_status:
                return response, []
            try:
                payload = response.json()
            except ValueError:
                return response, ["response is not valid JSON"]
            if isinstance(payload, dict):
                last_status = payload.get("status", last_status)
            if self.json_assertions.matches(payload, wait.until):
                return response, []
            if time.monotonic() >= deadline:
                return response, [
                    f"waiting timed out before terminal state; last status={last_status!r}"
                ]
            remaining = deadline - time.monotonic()
            await asyncio.sleep(min(wait.interval_ms / 1000, max(remaining, 0)))

    @staticmethod
    def _poll_bound_failure(interval_ms: int, timeout_ms: int) -> str | None:
        if interval_ms < MIN_POLL_INTERVAL_MS:
            return f"poll interval below the minimum; interval_ms={interval_ms}"
        if timeout_ms <= 0 or timeout_ms > MAX_POLL_TIMEOUT_MS:
            return f"poll timeout outside the allowed range; timeout_ms={timeout_ms}"
        return None

    def _assert_sse(
        self,
        response_text: str,
        expected: list[str] | None = None,
    ) -> tuple[list[dict], list[str]]:
        """Parse and assert an SSE response body."""
        return self.sse_assertions.assert_sse(response_text, expected)

    def _fail_unknown_dependencies(
        self,
        pending: set[str],
        tests_by_id: dict[str, AcceptanceTest],
        results_by_id: dict[str, AcceptanceTestResult],
        blocked: set[str],
    ) -> None:
        """Fail tests that reference dependency ids not present in the suite."""
        known = set(tests_by_id)
        for test_id in list(pending):
            test = tests_by_id[test_id]
            missing = [item for item in test.depends_on if item not in known]
            if not missing:
                continue
            results_by_id[test_id] = AcceptanceTestResult(
                test_id=test.id,
                name=test.name,
                passed=False,
                duration_ms=0,
                failures=["missing dependency: " + ", ".join(missing)],
            )
            pending.remove(test_id)
            blocked.add(test_id)

    def _fail_blocked_or_cyclic_dependencies(
        self,
        pending: set[str],
        tests_by_id: dict[str, AcceptanceTest],
        results_by_id: dict[str, AcceptanceTestResult],
        blocked: set[str],
    ) -> None:
        """Mark remaining tests as blocked by upstream failures or graph cycles."""
        blocked_by_test = {
            test_id: [item for item in tests_by_id[test_id].depends_on if item in blocked]
            for test_id in pending
        }
        for test_id in list(pending):
            test = tests_by_id[test_id]
            blocked_dependencies = blocked_by_test[test_id]
            if blocked_dependencies:
                reason = "blocked dependency: " + ", ".join(blocked_dependencies)
            else:
                reason = "cyclic dependency detected"
            results_by_id[test.id] = AcceptanceTestResult(
                test_id=test.id,
                name=test.name,
                passed=False,
                duration_ms=0,
                failures=[reason],
                dependency_status="upstream_failed" if blocked_dependencies else None,
            )
            pending.remove(test_id)
            blocked.add(test_id)

    @staticmethod
    def _store_extracted_variables(
        test_id: str,
        extracted: dict[str, Any],
        variables: dict[str, Any],
    ) -> None:
        """Store extracted response values for downstream request rendering."""
        for name, value in extracted.items():
            variables[name] = value
            variables[f"{test_id}.{name}"] = value


async def _main() -> int:
    """CLI entrypoint used inside the sandbox container."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", type=int)
    target.add_argument("--base-url")
    parser.add_argument("--output", required=True)
    parser.add_argument("--startup-timeout", type=int, default=30)
    args = parser.parse_args()

    suite = AcceptanceTestSuite.model_validate_json(Path(args.suite).read_text(encoding="utf-8"))
    runner = HttpAcceptanceRunner()
    base_url = args.base_url or f"http://127.0.0.1:{args.port}"
    await runner.wait_until_ready(base_url, args.startup_timeout)
    result = await runner.run(suite, base_url)
    Path(args.output).write_text(
        json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False))
    return 0 if result.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
