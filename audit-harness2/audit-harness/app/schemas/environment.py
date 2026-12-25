"""Environment connection contracts; secrets are references, never values."""

import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.acceptance_test import JsonAssertion


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = "/health"
    expected_status: int = Field(default=200, ge=100, le=599)
    assertions: list[JsonAssertion] = Field(default_factory=list)
    timeout_seconds: float = Field(default=30, gt=0, le=120)


class VersionProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    json_path: str = "commit"


class DataContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access: Literal["read_only", "dedicated"] = "read_only"
    namespace: str | None = Field(default=None, min_length=1, max_length=100)
    cleanup: Literal["manual", "retain", "suite"] = "manual"
    reason: str = Field(default="Read-only acceptance", min_length=1, max_length=500)
    # Suite cleanup reuses regular extraction/requests with explicit dependency edges.
    cleanup_test_ids: list[str] = Field(default_factory=list)


class ExternalDependency(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    host: str = Field(pattern=r"^[a-zA-Z0-9.-]+$")
    port: int = Field(ge=1024, le=65535)


class ComposeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str | None = None
    content: dict[str, Any] | None = None
    target_service: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    port: int = Field(ge=1, le=65535)
    init_services: list[str] = Field(default_factory=list)
    external_dependencies: list[ExternalDependency] = Field(default_factory=list, max_length=8)
    credential_refs: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def source(self):
        if (self.file is None) == (self.content is None):
            raise ValueError("compose requires exactly one of file or content")
        if self.content:
            for service in (self.content.get("services") or {}).values():
                values = service.get("environment") or {}
                if isinstance(values, list):
                    values = dict(x.split("=", 1) for x in values if "=" in x)
                for name, value in values.items():
                    if re.search(r"password|secret|token|api.?key|auth", name, re.I) and value:
                        if not re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", str(value)):
                            raise ValueError(
                                "sensitive Compose values must use credential references"
                            )
        return self


class EnvironmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["temporary", "existing"] = "temporary"
    provider: Literal["legacy", "compose"] = "legacy"
    base_url: str | None = None
    readiness: Probe | None = None
    auth_refs: dict[str, str] = Field(default_factory=dict)
    auth_mode: Literal["none", "headers"] | None = None
    version_probe: VersionProbe | None = None
    declared_version: str | None = None
    model_usage: Literal["unknown", "mock", "disabled", "real"] = "unknown"
    data: DataContract = Field(default_factory=DataContract)
    compose: ComposeInput | None = None

    @model_validator(mode="after")
    def shape(self):
        for header in self.auth_refs:
            if header.lower() not in {"authorization", "cookie"} and not header.lower().startswith(
                "x-"
            ):
                raise ValueError(
                    "only authorization, cookie and X-* credential headers are supported"
                )
        if self.mode == "existing":
            if not self.base_url or not self.readiness:
                raise ValueError("existing environment requires base_url and readiness")
            url = urlsplit(self.base_url)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError(
                    "base_url must be an HTTP(S) URL without credentials/query/fragment"
                )
            if self.compose or self.provider != "legacy":
                raise ValueError("existing environment cannot have a compose provider")
        elif self.provider == "compose":
            if not self.compose or not self.readiness:
                raise ValueError("compose environment requires compose and readiness")
            if self.base_url:
                raise ValueError("compose target address is assigned by Audit")
        elif self.compose or self.base_url or self.auth_refs or self.version_probe:
            raise ValueError("legacy environment does not accept connection fields")
        return self
