"""Execution observations, independent of diagnostic text and recovery permissions."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict


class FailureCode(StrEnum):
    CONNECTION_FAILED = "CONNECTION_FAILED"
    RESPONSE_TIMEOUT = "RESPONSE_TIMEOUT"
    APPLICATION_EXITED = "APPLICATION_EXITED"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    POLICY_REJECTED = "POLICY_REJECTED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    READINESS_MISMATCH = "READINESS_MISMATCH"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    UNKNOWN = "UNKNOWN"


class ExecutionFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    phase: str
    service_state: Literal["unknown", "not_ready", "ready", "exited"] = "unknown"
    application_state: Literal["unknown", "running", "exited"] = "unknown"
    error_code: FailureCode | None = None

    def observe_failure(self, code: FailureCode):
        # A later refused connection cannot erase evidence of a response/timeout.
        if (
            self.error_code in {None, FailureCode.CONNECTION_FAILED}
            or code != FailureCode.CONNECTION_FAILED
        ):
            self.error_code = code


def read_facts(environment):
    value = environment.get("facts")
    if not isinstance(value, dict):
        return None
    try:
        return ExecutionFacts.model_validate(value)
    except ValueError:
        return None
