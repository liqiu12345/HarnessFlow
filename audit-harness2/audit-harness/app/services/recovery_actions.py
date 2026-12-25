import time
from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.schemas.execution_facts import FailureCode, read_facts


@dataclass(frozen=True)
class RecoveryAction:
    """Allowlisted recovery action and its deterministic safety metadata."""

    name: str
    startup_timeout_extra_seconds: int = 0
    idempotent: bool = True
    low_risk: bool = True

    def startup_timeout_seconds(self, settings: Settings) -> int:
        return settings.service_startup_timeout_seconds + self.startup_timeout_extra_seconds


class RecoveryActionRegistry:
    """Registry is the hard allowlist for executable recovery actions."""

    def __init__(self):
        self._actions = {
            "rerun_acceptance_after_service_ready_wait": RecoveryAction(
                name="rerun_acceptance_after_service_ready_wait",
                startup_timeout_extra_seconds=15,
            ),
            "rerun_acceptance_with_same_inputs": RecoveryAction(
                name="rerun_acceptance_with_same_inputs",
                startup_timeout_extra_seconds=15,
            ),
            "rerun_acceptance_with_fresh_containers": RecoveryAction(
                name="rerun_acceptance_with_fresh_containers",
            ),
            "rerun_acceptance_once": RecoveryAction(
                name="rerun_acceptance_once",
            ),
            "extend_readiness_wait_once": RecoveryAction(
                name="extend_readiness_wait_once",
                startup_timeout_extra_seconds=15,
            ),
            "retry_read_only_request_once": RecoveryAction(name="retry_read_only_request_once"),
            "none": RecoveryAction(name="none"),
        }

    def get(self, name: str) -> RecoveryAction:
        return self._actions.get(name, self._actions["none"])

    def is_safe(self, name: str) -> bool:
        """Return whether an action may consume automated retry budget."""
        action = self._actions.get(name)
        return bool(action and action.name != "none" and action.idempotent and action.low_risk)


@dataclass(frozen=True)
class RecoveryEligibility:
    allowed: bool
    category: str
    error_pattern: str
    reason: str
    allowed_actions: tuple[str, ...] = ()


class RecoveryPolicy:
    """Deterministically grant retry budget; prompt text has no authority."""

    VERSION = "local-recovery-v4"
    CLASSIFICATIONS = {
        FailureCode.CONNECTION_FAILED: ("SERVICE_READY_ERROR", "connection_not_ready"),
        FailureCode.RESPONSE_TIMEOUT: ("API_TIMEOUT_ERROR", "response_timeout"),
        FailureCode.APPLICATION_EXITED: ("PROJECT_CODE_ERROR", "application_exited"),
        FailureCode.AUTHENTICATION_FAILED: ("AUTHENTICATION_ERROR", "authentication_failed"),
        FailureCode.POLICY_REJECTED: ("POLICY_ERROR", "target_rejected"),
        FailureCode.SERVICE_UNAVAILABLE: ("SERVICE_READY_ERROR", "readiness_http_503"),
        FailureCode.READINESS_MISMATCH: ("PROJECT_CODE_ERROR", "readiness_mismatch"),
        FailureCode.INVALID_RESPONSE: ("PROJECT_CODE_ERROR", "invalid_response"),
        FailureCode.UNKNOWN: ("UNKNOWN_ERROR", "unknown"),
    }
    DEFAULT_ACTIONS = {
        "DB_READY_ERROR": "rerun_acceptance_after_service_ready_wait",
        "SERVICE_READY_ERROR": "rerun_acceptance_with_same_inputs",
        "TEMP_ENV_ERROR": "rerun_acceptance_with_fresh_containers",
        "API_TIMEOUT_ERROR": "rerun_acceptance_once",
    }

    @classmethod
    def default_action(cls, category):
        return cls.DEFAULT_ACTIONS.get(category, "none")

    @staticmethod
    def live_retry_budget(settings, *, mode, provider, setup_commands, tests):
        # The controller grants this capability; project input cannot enable it.
        safe = (
            mode == "temporary"
            and provider == "legacy"
            and not setup_commands
            and bool(tests)
            and all(
                t.method == "GET"
                and t.body is None
                and t.poll is None
                and t.response_mode == "json"
                for t in tests
            )
        )
        return (
            min(
                1,
                max(0, settings.recovery_base_retry_count),
                max(0, settings.recovery_hard_max_attempts),
            )
            if safe
            else 0
        )

    def assess(self, environment, *, mode, provider, setup_commands, tests, evidence_verified):
        facts = read_facts(environment)
        category, pattern = self.CLASSIFICATIONS.get(
            facts.error_code if facts else FailureCode.UNKNOWN, ("UNKNOWN_ERROR", "unknown")
        )
        checks = {
            "verified_evidence": evidence_verified,
            "temporary_single_application": mode == "temporary" and provider == "legacy",
            "readiness_connection_failure": bool(
                facts
                and facts.phase == "readiness"
                and facts.error_code == FailureCode.CONNECTION_FAILED
                and facts.service_state == "not_ready"
            ),
            "application_still_running": bool(facts and facts.application_state == "running"),
            "suite_not_executed": not environment.get("api_executed"),
            "resources_cleaned": environment.get("cleanup", {}).get("status") == "passed",
            "no_setup_side_effects": not setup_commands,
            "read_only_suite": bool(tests) and all(t.method == "GET" for t in tests),
        }
        denied = [name for name, passed in checks.items() if not passed]
        if denied:
            return RecoveryEligibility(
                False, category, pattern, "not eligible: " + ", ".join(denied)
            )
        return RecoveryEligibility(
            True,
            category,
            pattern,
            "bounded readiness wait is permitted",
            (self.default_action(category),),
        )

    def plan(self, candidates, eligibility):
        applicable = [
            c
            for c in candidates
            if eligibility.allowed and c.get("action") in eligibility.allowed_actions
        ]
        budget = self.max_attempts(applicable)
        return self.executable_actions(applicable)[:budget], budget

    def __init__(self, settings: Settings, registry: RecoveryActionRegistry):
        self.settings = settings
        self.registry = registry

    def max_attempts(self, candidates: list[dict]) -> int:
        """Grant at most one non-stacking extra attempt for safe HIGH memory."""
        base = max(0, self.settings.recovery_base_retry_count)
        has_safe_high = any(
            candidate.get("trust_level") == "HIGH"
            and self.registry.is_safe(str(candidate.get("action", "")))
            for candidate in candidates
        )
        extra = self.settings.recovery_high_extra_retry_count if has_safe_high else 0
        return min(base + extra, self.settings.recovery_hard_max_attempts)

    def executable_actions(self, candidates: list[dict]) -> list[RecoveryAction]:
        """Filter unknown, unsafe, and duplicate actions while preserving order."""
        actions: list[RecoveryAction] = []
        seen: set[str] = set()
        for candidate in candidates:
            name = str(candidate.get("action", ""))
            if name in seen or not self.registry.is_safe(name):
                continue
            seen.add(name)
            actions.append(self.registry.get(name))
        return actions


class LiveHttpRecovery:
    """One shared retry token for a live runtime, inside the execution deadline."""

    def __init__(self, budget=0, *, deadline, request_timeout=30):
        self.budget = min(1, max(0, budget))
        self.deadline = deadline
        self.request_timeout = request_timeout
        self.attempts = []

    def begin(self, *, category, pattern, action, **detail):
        if len(self.attempts) >= self.budget or time.monotonic() >= self.deadline:
            return None
        attempt = {
            "category": category,
            "error_pattern": pattern,
            "action": action,
            "attempt": 1,
            "result": "failed",
            "initial_failed": True,
            **detail,
        }
        self.attempts.append(attempt)
        return attempt

    async def request(self, client, method, url, **kwargs):
        kwargs["timeout"] = min(self.request_timeout, max(0.001, self.deadline - time.monotonic()))
        try:
            return await client.request(method, url, **kwargs)
        except httpx.ReadTimeout:
            attempt = (
                self.begin(
                    category="API_TIMEOUT_ERROR",
                    pattern="acceptance_read_timeout",
                    action="retry_read_only_request_once",
                    phase="acceptance",
                    method=method,
                    path=str(url),
                    initial_error="RESPONSE_TIMEOUT",
                )
                if method == "GET"
                else None
            )
            if attempt is None:
                raise
            kwargs["timeout"] = min(
                self.request_timeout, max(0.001, self.deadline - time.monotonic())
            )
            try:
                response = await client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                attempt["final_error"] = type(exc).__name__
                raise
            attempt["result"] = "response_received"
            attempt["status_code"] = response.status_code
            return response

    def summary(self, *, passed):
        # A received response is not a successful recovery until assertions pass.
        attempts = [dict(a, result="passed" if passed else "failed") for a in self.attempts]
        return {
            "enabled": bool(self.budget),
            "attempts": attempts,
            "decision": {
                "retry": bool(attempts),
                "retry_budget": self.budget,
                "policy_version": RecoveryPolicy.VERSION,
                "reason": "bounded live HTTP recovery"
                if attempts
                else "no live recovery attempted",
                "category": attempts[0]["category"] if attempts else None,
                "error_pattern": attempts[0]["error_pattern"] if attempts else None,
            },
        }
