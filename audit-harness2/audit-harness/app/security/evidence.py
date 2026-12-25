"""Controller-owned immutable attempts; project outputs are never an evidence source."""

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from app.core.config import PROJECT_ROOT
from app.schemas.acceptance_test import AcceptanceRunResult, AcceptanceTestSuite
from app.security.files import SecurityError, inside, private_directory, read_private, write_private


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def checked_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        raise SecurityError("invalid trusted execution identifier")
    return value


class EvidenceStore:
    def __init__(self, settings):
        self.settings = settings
        self.root = Path(settings.evidence_root).absolute()
        if self.root.resolve().is_relative_to(settings.workspace_root.resolve()):
            raise SecurityError("trusted evidence must be outside task workspaces")

    def start(self, audit_id, suite, snapshot, mode):
        audit_id = checked_id(audit_id)
        suite = AcceptanceTestSuite.model_validate(suite)
        ids = [t.id for t in suite.tests]
        if not ids or len(ids) != len(set(ids)):
            raise SecurityError("trusted suite requires unique, nonempty test identities")
        attempt_id = uuid.uuid4().hex
        directory = private_directory(private_directory(self.root) / audit_id / attempt_id)
        inputs = private_directory(directory / "input")
        private_directory(directory / "output")
        value = suite.model_dump(mode="json")
        write_private(inputs / "suite.json", value, mode=0o400, exclusive=True)
        binding = {
            "audit_id": audit_id,
            "attempt_id": attempt_id,
            "environment_mode": mode,
            "code_snapshot": snapshot,
            "suite_id": suite.id,
            "suite_digest": hashlib.sha256(canonical(value)).hexdigest(),
        }
        from app.execution.context import current

        if execution := current.get():
            binding["execution_id"] = execution.execution_id
        write_private(
            directory / "manifest.json", {"binding": binding, "state": "pending"}, exclusive=True
        )
        return TrustedAttempt(self, {"audit_id": audit_id, "attempt_id": attempt_id})

    def attempt(self, reference):
        return TrustedAttempt(self, reference)

    def read(self, reference, *, audit_id=None):
        attempt = self.attempt(reference)
        if audit_id is not None and attempt.binding["audit_id"] != audit_id:
            raise SecurityError("evidence belongs to a different audit")
        manifest = attempt.manifest()
        if manifest.get("state") != "verified":
            raise SecurityError("trusted evidence has not been verified")
        data = read_private(attempt.directory / "final.json")
        if hashlib.sha256(data).hexdigest() != manifest.get("result_digest"):
            raise SecurityError("trusted evidence digest mismatch")
        envelope = json.loads(data)
        attempt.validate_envelope(envelope)
        return envelope["payload"]


class TrustedAttempt:
    def __init__(self, store, reference):
        self.store = store
        self.reference = {key: checked_id(reference[key]) for key in ("audit_id", "attempt_id")}
        self.directory = inside(
            store.root, store.root / self.reference["audit_id"] / self.reference["attempt_id"]
        )
        self.inputs = self.directory / "input"
        self.output = self.directory / "output"
        self.binding = self.manifest()["binding"]
        if any(self.binding.get(k) != v for k, v in self.reference.items()):
            raise SecurityError("trusted attempt manifest mismatch")

    def manifest(self):
        return json.loads(read_private(self.directory / "manifest.json"))

    def suite(self):
        data = read_private(self.inputs / "suite.json")
        if hashlib.sha256(data).hexdigest() != self.binding["suite_digest"]:
            raise SecurityError("trusted suite was changed")
        return AcceptanceTestSuite.model_validate_json(data)

    def validate_payload(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("environment"), dict):
            raise SecurityError("invalid trusted execution payload")
        if "facts" in payload["environment"]:
            from app.schemas.execution_facts import ExecutionFacts

            try:
                facts = ExecutionFacts.model_validate(payload["environment"]["facts"])
            except ValueError:
                raise SecurityError("invalid structured execution facts") from None
            if payload["environment"].get("api_executed") and (
                facts.service_state != "ready"
                or payload["environment"].get("readiness", {}).get("status") != "passed"
            ):
                raise SecurityError("executed suite has no confirmed readiness observation")
        result = payload.get("result")
        if result is None:
            if payload["environment"].get("api_executed"):
                raise SecurityError("executed acceptance has no result")
            return payload
        try:
            parsed = AcceptanceRunResult.model_validate(result, strict=True)
        except Exception:
            raise SecurityError("invalid acceptance result structure") from None
        ids = [t.test_id for t in parsed.tests]
        declared = {t.id: t for t in self.suite().tests}
        expected = list(declared)
        if len(ids) != len(set(ids)) or set(ids) != set(expected):
            raise SecurityError(
                "acceptance result has missing, duplicate or unknown test identities"
            )
        passed = sum(t.passed for t in parsed.tests)
        skipped = sum(t.skipped for t in parsed.tests)
        by_id = {t.test_id: t for t in parsed.tests}
        for test in parsed.tests:
            if not test.skipped:
                continue
            plan = declared[test.test_id]
            if (
                test.passed
                or test.failures
                or test.status_code is not None
                or test.extracted
                or test.error_code
                or not test.skip_reason
                or plan.method != "GET"
                or not plan.skip_if_missing
                or any(not (by_id[p].passed or by_id[p].skipped) for p in plan.depends_on)
            ):
                raise SecurityError("invalid skipped acceptance result")
        if (
            parsed.total != len(expected)
            or parsed.passed != passed
            or parsed.skipped != skipped
            or parsed.failed != len(expected) - passed - skipped
        ):
            raise SecurityError("acceptance aggregate does not match test results")
        if payload["environment"].get("api_executed") is not True:
            raise SecurityError("acceptance execution state does not match result")
        return {**payload, "result": parsed.model_dump(mode="json")}

    def validate_envelope(self, envelope):
        if envelope.get("version") != 1 or envelope.get("binding") != self.binding:
            raise SecurityError("execution evidence binding mismatch")
        self.validate_payload(envelope.get("payload"))

    def finish(self, payload):
        payload = self.validate_payload(payload)
        if self.manifest()["state"] != "pending":
            raise SecurityError("trusted attempt has already been finalized")
        envelope = {"version": 1, "binding": self.binding, "payload": payload}
        write_private(self.directory / "final.json", envelope, mode=0o400, exclusive=True)
        manifest = {
            "binding": self.binding,
            "state": "verified",
            "result_digest": hashlib.sha256(canonical(envelope)).hexdigest(),
        }
        write_private(self.directory / "manifest.json", manifest)
        # Runtime auth inputs are not retained or registered as public artifacts.
        (self.inputs / "worker.json").unlink(missing_ok=True)
        return payload

    async def run_container(
        self,
        client,
        *,
        network,
        environment,
        headers,
        llm_policy,
        timeout_seconds,
        recovery_budget=0,
    ):
        settings = self.store.settings
        self.suite()
        net = await asyncio.to_thread(client.networks.get, network)
        subnets = [item["Subnet"] for item in net.attrs["IPAM"]["Config"] if item.get("Subnet")]
        write_private(
            self.inputs / "worker.json",
            {
                "binding": self.binding,
                "environment": environment,
                "headers": headers,
                "allowed_networks": subnets,
                "llm_policy": llm_policy,
                "timeout_seconds": timeout_seconds,
                "recovery_budget": recovery_budget,
                "request_timeout_seconds": settings.acceptance_request_timeout_seconds,
            },
        )
        raw = self.output / "raw.json"
        if raw.exists() or raw.is_symlink():
            raise SecurityError("trusted result location is not empty")
        container = None
        try:
            image = await asyncio.to_thread(client.images.get, settings.compose_executor_image)
            container = await asyncio.to_thread(
                client.containers.create,
                image=image.id,
                command=[
                    "python",
                    "-I",
                    "-c",
                    "import sys;sys.path.insert(0,'/opt/audit-harness');"
                    "from app.security.worker import main;import asyncio;asyncio.run(main())",
                ],
                working_dir="/opt/audit-harness",
                user=f"{os.getuid()}:{os.getgid()}",
                network=network,
                read_only=True,
                tmpfs={"/tmp": "rw,nosuid,nodev,size=64m"},
                volumes={
                    str(PROJECT_ROOT / "app"): {"bind": "/opt/audit-harness/app", "mode": "ro"},
                    str(self.inputs): {"bind": "/trusted-input", "mode": "ro"},
                    str(self.output): {"bind": "/trusted-output", "mode": "rw"},
                },
                labels={
                    **__import__("app.execution.context", fromlist=["labels"]).labels(),
                    "audit-harness.environment": network.removesuffix("_default"),
                    "audit-harness.audit-id": self.reference["audit_id"],
                    "audit-harness.attempt-id": self.reference["attempt_id"],
                },
                mem_limit=settings.compose_max_memory,
                nano_cpus=int(settings.compose_max_cpus * 1e9),
                pids_limit=256,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                detach=True,
            )
            await asyncio.to_thread(container.start)
            result = await asyncio.wait_for(asyncio.to_thread(container.wait), timeout_seconds + 5)
            if result.get("StatusCode") != 0:
                raise SecurityError("trusted HTTP executor failed")
            envelope = json.loads(read_private(raw))
            self.validate_envelope(envelope)
            return envelope["payload"]
        finally:
            if container is not None:
                try:
                    await asyncio.to_thread(container.remove, force=True, v=True)
                except Exception:
                    # The environment owner performs a second labeled cleanup pass.
                    pass
            (self.inputs / "worker.json").unlink(missing_ok=True)
            if not raw.is_symlink():
                raw.unlink(missing_ok=True)
