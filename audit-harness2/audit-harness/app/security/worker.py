"""Read-only trusted HTTP worker, never imports project code."""

import hashlib
import json
from pathlib import Path

from app.environments.http_execution import execute_http
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.environment import EnvironmentInput
from app.security.files import write_private


async def main():
    inputs = Path("/trusted-input")
    output = Path("/trusted-output/raw.json")
    data = json.loads((inputs / "worker.json").read_text())
    suite_bytes = (inputs / "suite.json").read_bytes()
    if hashlib.sha256(suite_bytes).hexdigest() != data["binding"]["suite_digest"]:
        raise ValueError("trusted suite digest mismatch")
    payload = await execute_http(
        EnvironmentInput.model_validate(data["environment"]),
        AcceptanceTestSuite.model_validate_json(suite_bytes),
        allowed_targets=[data["environment"]["base_url"]],
        headers=data.get("headers", {}),
        expected_llm=data["llm_policy"],
        allowed_networks=data["allowed_networks"],
        timeout_seconds=data["timeout_seconds"],
        recovery_budget=data.get("recovery_budget", 0),
        request_timeout_seconds=data.get("request_timeout_seconds", 30),
    )
    write_private(
        output, {"version": 1, "binding": data["binding"], "payload": payload}, exclusive=True
    )
