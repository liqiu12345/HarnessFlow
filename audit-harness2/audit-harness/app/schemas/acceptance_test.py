from typing import Any, Literal

from pydantic import BaseModel, Field

from app.api_testing.read_extraction import ReadExtraction


class JsonAssertion(BaseModel):
    path: str
    operator: Literal["equals", "exists", "type"]
    expected: Any | None = None


class PollWait(BaseModel):
    """Repeat one read until a JSON condition holds or the wait expires."""

    interval_ms: int
    timeout_ms: int
    until: JsonAssertion


class AcceptanceTest(BaseModel):
    id: str
    name: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str
    query: dict[str, Any] | None = None
    headers: dict[str, str] | None = None
    body: dict[str, Any] | None = None
    depends_on: list[str] = Field(default_factory=list)
    use: dict[str, str] = Field(default_factory=dict)
    expected_status: int
    response_mode: Literal["json", "sse"] = "json"
    assertions: list[JsonAssertion] = Field(default_factory=list)
    poll: PollWait | None = None
    expected_events: list[str] | None = None
    extract: dict[str, str] = Field(default_factory=dict)
    optional_extract: dict[str, str] = Field(default_factory=dict)
    read_extractions: dict[str, ReadExtraction] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    skip_if_missing: list[str] = Field(default_factory=list)
    category: Literal["happy_path", "missing_required", "invalid_type", "chain"]
    strict: bool = True


class AcceptanceTestSuite(BaseModel):
    id: str
    tests: list[AcceptanceTest]
    warnings: list[str] = Field(default_factory=list)


class AcceptanceTestResult(BaseModel):
    skipped: bool = False
    skip_reason: str | None = None
    error_code: Literal["RESPONSE_TIMEOUT", "UNKNOWN"] | None = None
    read_extraction_status: dict[str, Literal["extracted", "no_sample", "extraction_failed"]] = (
        Field(default_factory=dict, exclude_if=lambda value: not value)
    )
    dependency_status: Literal["no_sample", "extraction_failed", "upstream_failed"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    test_id: str
    name: str
    passed: bool
    status_code: int | None = None
    duration_ms: int
    failures: list[str] = Field(default_factory=list)
    sse_events: list[dict[str, Any]] = Field(default_factory=list)
    extracted: dict[str, Any] = Field(default_factory=dict)
    response_excerpt: str = ""
    response_shape: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class AcceptanceRunResult(BaseModel):
    skipped: int = 0
    total: int
    passed: int
    failed: int
    tests: list[AcceptanceTestResult]
