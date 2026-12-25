"""Execute the existing HTTP suite against an authorized, already running service."""

import asyncio
import fcntl
import hashlib
import logging
import time

import httpx

from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
from app.api_testing.json_assertions import JsonAssertionEngine
from app.api_testing.json_tools import get_json_path
from app.environments.security import (
    EnvironmentError,
    Redactor,
    SecretLogFilter,
    TargetPolicyError,
    TargetTransport,
    credentials,
)
from app.schemas.acceptance_test import AcceptanceRunResult, AcceptanceTestResult
from app.schemas.execution_facts import ExecutionFacts, FailureCode
from app.services.recovery_actions import LiveHttpRecovery


async def execute_http(
    environment,
    suite,
    *,
    allowed_targets,
    headers,
    expected_commit=None,
    dirty=True,
    expected_llm="disabled",
    lock_root=None,
    allowed_networks=None,
    timeout_seconds=300,
    recovery_budget=0,
    request_timeout_seconds=30,
):
    """Return evidence without propagating secret-bearing response or exception text."""
    started = time.monotonic()
    overall_deadline = started + timeout_seconds
    recovery = LiveHttpRecovery(
        recovery_budget, deadline=overall_deadline, request_timeout=request_timeout_seconds
    )
    env = environment
    redactor = Redactor(headers.values())
    facts = ExecutionFacts(phase="target_validation")
    evidence = {
        "mode": env.mode,
        "provider": env.provider,
        "base_url": env.base_url,
        "executor": "audit-host",
        "preparation": "failed",
        "stage": "target_validation",
        "api_executed": False,
        "deployment": {
            "status": "unknown",
            "declared_version": env.declared_version,
            "source": "project_declaration",
        },
        "model_usage": {"declared": env.model_usage, "verified": False},
        "cleanup": {"status": "not_started", "owner": "project"},
        "resources": [],
    }
    log_filter = SecretLogFilter(redactor)
    loggers = [logging.getLogger("httpx"), *logging.getLogger().handlers]
    for logger in loggers:
        logger.addFilter(log_filter)
    result = None
    lock = None
    try:
        transport = TargetTransport(
            env.base_url, allowed_targets, headers=headers, allowed_networks=allowed_networks
        )
        try:
            transport.authorize(httpx.URL(env.base_url))
        except EnvironmentError:
            facts.observe_failure(FailureCode.POLICY_REJECTED)
            raise
        if lock_root:
            lock_root.mkdir(parents=True, exist_ok=True)
            # Serialize the entire origin, including different path prefixes/namespaces.
            key = hashlib.sha256(
                str(transport.origin(httpx.URL(env.base_url))).encode()
            ).hexdigest()
            lock = (lock_root / key).open("a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise EnvironmentError("target environment is in use") from None
        writes = [t for t in suite.tests if t.method not in {"GET"}]
        if writes and (env.data.access != "dedicated" or not env.data.namespace):
            raise EnvironmentError(
                "write tests require a dedicated test namespace and cleanup contract"
            )
        if env.data.cleanup == "suite":
            ids = {t.id for t in suite.tests}
            if not env.data.cleanup_test_ids or not set(env.data.cleanup_test_ids) <= ids:
                raise EnvironmentError("suite cleanup requires existing cleanup_test_ids")
        if expected_llm == "mock" and env.model_usage not in {"mock", "unknown"}:
            raise EnvironmentError("model usage conflicts with requested mock policy")
        evidence["stage"] = "readiness"
        async with httpx.AsyncClient(
            base_url=env.base_url.rstrip("/") + "/",
            transport=transport,
            timeout=5,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            probe = env.readiness
            deadline = min(overall_deadline, time.monotonic() + probe.timeout_seconds)
            while True:
                if time.monotonic() >= deadline:
                    extra = (
                        recovery.begin(
                            category="SERVICE_READY_ERROR",
                            pattern="readiness_http_503",
                            action="extend_readiness_wait_once",
                            phase="readiness",
                            initial_error="SERVICE_UNAVAILABLE",
                            initial_status=503,
                        )
                        if facts.error_code == FailureCode.SERVICE_UNAVAILABLE
                        else None
                    )
                    if extra is not None:
                        deadline = min(overall_deadline, time.monotonic() + 15)
                        continue
                    raise EnvironmentError("target did not satisfy readiness within the budget")
                try:
                    # The readiness window and HTTP read timeout are different
                    # limits. Exhausting the window must not erase an observed
                    # 503 by inventing a tiny per-request response timeout.
                    response = await asyncio.wait_for(
                        client.get(probe.path, timeout=5),
                        max(0.001, deadline - time.monotonic()),
                    )
                    if (
                        response.status_code in {401, 403}
                        and response.status_code != probe.expected_status
                    ):
                        facts.observe_failure(FailureCode.AUTHENTICATION_FAILED)
                        raise EnvironmentError(
                            "测试凭证无效、已过期或权限不足，请更新凭证后重试（认证准备未通过）"
                        )
                    matched = response.status_code == probe.expected_status
                    if probe.assertions and matched:
                        payload = response.json()
                        matched = all(
                            JsonAssertionEngine().matches(payload, a) for a in probe.assertions
                        )
                    if matched:
                        facts.service_state = "ready"
                        facts.error_code = None
                        break
                    facts.observe_failure(
                        FailureCode.SERVICE_UNAVAILABLE
                        if response.status_code == 503
                        else FailureCode.READINESS_MISMATCH
                    )
                    facts.service_state = "not_ready"
                except TimeoutError:
                    if facts.error_code is None:
                        facts.observe_failure(FailureCode.UNKNOWN)
                except TargetPolicyError:
                    facts.observe_failure(FailureCode.POLICY_REJECTED)
                    raise
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    facts.observe_failure(FailureCode.CONNECTION_FAILED)
                    facts.service_state = "not_ready"
                except httpx.ReadTimeout:
                    facts.observe_failure(FailureCode.RESPONSE_TIMEOUT)
                except ValueError:
                    facts.observe_failure(FailureCode.INVALID_RESPONSE)
                except httpx.HTTPError:
                    facts.observe_failure(FailureCode.UNKNOWN)
                await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))
            evidence["readiness"] = {
                "status": "passed",
                "path": probe.path,
                "status_code": response.status_code,
            }
            if env.version_probe:
                evidence["stage"] = "version"
                version = await client.get(
                    env.version_probe.path,
                    timeout=min(5, max(0.001, overall_deadline - time.monotonic())),
                )
                if version.status_code == 200:
                    found, observed = get_json_path(version.json(), env.version_probe.json_path)
                    if found and isinstance(observed, str):
                        evidence["deployment"] = {
                            "status": "reported_match"
                            if observed == expected_commit and not dirty
                            else "mismatch_or_dirty",
                            "observed_version": observed,
                            "source": "target_version_endpoint",
                            "declared_version": env.declared_version,
                        }
        evidence["preparation"] = "passed"
        evidence["stage"] = "acceptance"

        def factory(**kwargs):
            return httpx.AsyncClient(
                **kwargs,
                follow_redirects=False,
                transport=TargetTransport(
                    env.base_url,
                    allowed_targets,
                    headers=headers,
                    allowed_networks=allowed_networks,
                ),
            )

        runner = HttpAcceptanceRunner(client_factory=factory, request_recovery=recovery)
        cleanup_ids = set(env.data.cleanup_test_ids) if env.data.cleanup == "suite" else set()
        primary_tests = [t for t in suite.tests if t.id not in cleanup_ids]
        if any(cleanup_ids.intersection(t.depends_on) for t in primary_tests):
            raise EnvironmentError("business tests cannot depend on cleanup tests")
        primary = suite.model_copy(update={"tests": primary_tests})
        cleanup_budget = min(10, max(0.01, timeout_seconds * 0.1)) if cleanup_ids else 0

        def timed_out_results(tests, completed):
            return [
                completed.get(t.id)
                or AcceptanceTestResult(
                    test_id=t.id,
                    name=t.name,
                    passed=False,
                    duration_ms=0,
                    failures=["environment execution budget exhausted"],
                )
                for t in tests
            ]

        try:
            primary_result = await asyncio.wait_for(
                runner.run(primary, env.base_url),
                max(0.001, overall_deadline - time.monotonic() - cleanup_budget),
            )
            all_results = list(primary_result.tests)
        except TimeoutError:
            evidence["timed_out"] = True
            all_results = timed_out_results(primary_tests, getattr(runner, "results_by_id", {}))
        if cleanup_ids:
            cleanup_tests = [
                t.model_copy(update={"depends_on": [d for d in t.depends_on if d in cleanup_ids]})
                for t in suite.tests
                if t.id in cleanup_ids
            ]
            try:
                cleanup_result = await asyncio.wait_for(
                    runner.run(
                        suite.model_copy(update={"tests": cleanup_tests}),
                        env.base_url,
                        initial_variables=runner.variables,
                    ),
                    max(0.001, overall_deadline - time.monotonic()),
                )
                all_results.extend(cleanup_result.tests)
            except TimeoutError:
                evidence["timed_out"] = True
                all_results.extend(timed_out_results(cleanup_tests, runner.results_by_id))
        by_id = {t.test_id: t for t in all_results}
        ordered = [by_id[t.id] for t in suite.tests]
        result = AcceptanceRunResult(
            total=len(ordered),
            passed=sum(t.passed for t in ordered),
            failed=sum(not t.passed and not t.skipped for t in ordered),
            skipped=sum(t.skipped for t in ordered),
            tests=ordered,
        )
        for item in ordered:
            if item.error_code:
                facts.observe_failure(FailureCode(item.error_code))
        evidence["api_executed"] = True
        evidence["stage"] = "completed"
        if env.data.cleanup == "suite":
            by_id = {t.test_id: t for t in result.tests}
            evidence["cleanup"] = {
                "status": "passed"
                if all(by_id[i].passed for i in env.data.cleanup_test_ids)
                else "failed",
                "owner": "suite",
                "test_ids": env.data.cleanup_test_ids,
            }
        else:
            evidence["cleanup"] = {
                "status": env.data.cleanup,
                "owner": "project",
                "namespace": env.data.namespace,
                "reason": env.data.reason,
            }
    except Exception as exc:
        # Response content and third-party exceptions may include credentials or URLs.
        evidence["error"] = str(exc) if isinstance(exc, EnvironmentError) else type(exc).__name__
        if facts.error_code is None:
            facts.observe_failure(FailureCode.UNKNOWN)
    finally:
        facts.phase = evidence["stage"]
        evidence["facts"] = facts.model_dump(mode="json")
        evidence["recovery"] = recovery.summary(
            passed=bool(result is not None and result.failed == 0 and not evidence.get("timed_out"))
        )
        for logger in loggers:
            logger.removeFilter(log_filter)
        if lock is not None:
            lock.close()
    evidence["duration_ms"] = int((time.monotonic() - started) * 1000)
    return redactor.clean(
        {"environment": evidence, "result": result.model_dump(mode="json") if result else None}
    )


async def execute_existing(
    settings, environment, suite, snapshot, llm_policy, *, target_policy=None
):
    headers = credentials(
        environment.auth_refs,
        settings.environment_allowed_credentials,
        root=settings.local_access_root,
        target=environment.base_url,
    )
    allowed_targets, allowed_networks = target_policy or (
        settings.environment_allowed_targets,
        settings.environment_allowed_networks,
    )
    return await execute_http(
        environment,
        suite,
        allowed_targets=allowed_targets,
        headers=headers,
        expected_commit=snapshot.get("commit"),
        dirty=snapshot.get("dirty", True),
        expected_llm=llm_policy,
        allowed_networks=allowed_networks,
        lock_root=settings.workspace_root / ".environment-locks",
        timeout_seconds=settings.default_timeout_seconds,
    )
