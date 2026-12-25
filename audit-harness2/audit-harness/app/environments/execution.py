"""Bridge environment lifecycle evidence into existing acceptance steps."""

import hashlib
import re
import subprocess
import time

from app.environments.compose import ComposeEnvironment
from app.environments.http_execution import execute_existing
from app.environments.security import EnvironmentError, write_private
from app.schemas.acceptance_test import AcceptanceTestSuite


def code_snapshot(workspace):
    def git(*args):
        from app.security.paths import git_environment, safe_git_args

        return subprocess.run(
            safe_git_args(*args),
            env=git_environment(),
            cwd=workspace,
            check=True,
            capture_output=True,
        ).stdout

    commit = git("rev-parse", "HEAD").decode().strip()
    from app.projects.input_policy import filter_patch, is_output

    diff = filter_patch(git("diff", "HEAD", "--binary").decode(errors="surrogateescape")).encode(
        errors="surrogateescape"
    )
    untracked = git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
    untracked = [name for name in untracked if not name or not is_output(name.decode())]
    digest = hashlib.sha256(diff)
    dirty = bool(diff)
    for name in sorted(filter(None, untracked)):
        # Execution outputs are not source inputs.
        if name in {
            b".audit-acceptance-result.json",
            b".audit-llm-call-traces.jsonl",
        } or re.fullmatch(rb"\.audit-[0-9a-f]{24}\.result\.json", name):
            continue
        path = workspace / name.decode()
        if path.is_symlink() and not path.resolve().is_relative_to(workspace.resolve()):
            raise EnvironmentError("source snapshot contains an escaping symlink")
        if path.is_file():
            digest.update(name)
            digest.update(path.read_bytes())
            dirty = True
    return {"commit": commit, "dirty": dirty, "difference_digest": digest.hexdigest()}


async def execute_environment(service, *, job, request, workspace, audit_input):
    from app.security.evidence import EvidenceStore
    from app.security.files import SecurityError

    started = time.monotonic()
    step = await service._start_step(job, "api_acceptance")
    step.command = (
        "HTTP acceptance (existing)"
        if request.environment.mode == "existing"
        else "Compose environment + HTTP acceptance"
    )
    await service.step_repo.save(step)
    store = EvidenceStore(service.settings)
    attempt = store.attempt(job.summary["trusted_evidence"]["reference"])
    suite = attempt.suite()
    snapshot = attempt.binding["code_snapshot"]
    evidence = {
        "mode": request.environment.mode,
        "provider": request.environment.provider,
        "preparation": "failed",
        "api_executed": False,
        "stage": "configuration",
    }
    reference = {"reference": attempt.reference, "state": "invalid"}
    feedback = {}
    try:
        from app.security.target_authorization import task_target_policy

        target_policy = (
            task_target_policy(service.settings, job, request.environment)
            if request.environment.mode == "existing"
            else None
        )
        previous = [s for s in job.steps if s.id != step.id and s.name.startswith("api_acceptance")]
        if request.environment.mode == "existing" and previous:
            old = previous[-1]
            old_reference = (
                (old.metadata_json or {}).get("trusted_evidence", {}).get("reference", {})
            )
            old_attempt = store.attempt(old_reference)
            old_payload = store.read(old_reference, audit_id=job.id)
            probe_env = request.environment.model_copy(deep=True)
            probe_env.data.cleanup = "retain"
            probe_env.data.cleanup_test_ids = []
            probe = await execute_existing(
                service.settings,
                probe_env,
                AcceptanceTestSuite(id="probe", tests=[]),
                snapshot,
                request.llm_policy,
                target_policy=target_policy,
            )
            current = probe["environment"]
            if not (
                old.status == "passed"
                and current.get("preparation") == "passed"
                and current.get("deployment", {}).get("status") == "reported_match"
                and current.get("deployment", {}).get("observed_version")
                == old_payload["environment"].get("deployment", {}).get("observed_version")
                and snapshot == old_attempt.binding["code_snapshot"]
                and attempt.binding["suite_digest"] == old_attempt.binding["suite_digest"]
            ):
                raise SecurityError(
                    "existing environment cannot be automatically replayed; submit a new audit"
                )
            output = old_payload
            output["environment"]["resume"] = {"revalidated": True, "reused_from": old_reference}
            attempt.finish(output)
        elif request.environment.mode == "existing":
            from app.services.acceptance_feedback import capture_feedback_material

            material = capture_feedback_material(
                service.settings, request, workspace, suite, snapshot
            )
            output = await execute_existing(
                service.settings,
                request.environment,
                suite,
                snapshot,
                request.llm_policy,
                target_policy=target_policy,
            )
            attempt.finish(output)
            if material is not None:
                from app.services.acceptance_feedback import apply_execution_feedback

                attempt, feedback = await apply_execution_feedback(
                    service.settings,
                    request,
                    workspace,
                    store,
                    attempt,
                    material,
                    target_policy=target_policy,
                )
                reference["reference"] = attempt.reference
        else:
            output = await ComposeEnvironment(service.settings).execute(
                environment=request.environment,
                suite=suite,
                workspace=workspace,
                audit_input=audit_input,
                audit_id=job.id,
                snapshot=snapshot,
                llm_policy=request.llm_policy,
                env_files=request.env_files,
                llm_adapters=[a.model_dump(mode="json") for a in request.llm_adapters],
                trusted_attempt=attempt,
            )
        verified = store.read(attempt.reference, audit_id=job.id)
        evidence.update(verified["environment"])
        evidence["code_snapshot"] = snapshot
        if feedback:
            evidence["acceptance_feedback"] = feedback
        if request.preparation_metadata.get("coverage") == "basic_readonly":
            final = verified.get("result") or {}
            if feedback.get("rerun_reference") == attempt.reference:
                from app.services.acceptance_feedback import effective_result

                initial = store.read(feedback["initial_reference"], audit_id=job.id)
                final = effective_result(initial["result"], final)
            plan = {test.id: test for test in suite.tests}
            plan.update({test.id: test for test in attempt.suite().tests})
            identity = {key: (test.method, test.path) for key, test in plan.items()}
            evidence["interface_coverage"] = {
                "compiled": len(set(identity.values())),
                "requested": len(
                    {
                        identity[row["test_id"]]
                        for row in final.get("tests", [])
                        if row["status_code"] is not None or row["error_code"]
                    }
                ),
                "passed": len(
                    {identity[row["test_id"]] for row in final.get("tests", []) if row["passed"]}
                ),
            }
        reference["state"] = "verified"
        passed = (
            bool(verified.get("result"))
            and verified["result"]["failed"] == 0
            and feedback.get("unresolved_failures", 0) == 0
            and evidence.get("cleanup", {}).get("status") != "failed"
        )
    except Exception as exc:
        evidence["error"] = (
            str(exc) if isinstance(exc, (SecurityError, EnvironmentError)) else type(exc).__name__
        )
        passed = False
    write_private(audit_input / "environment-result.json", evidence)
    step = await service._finish_step(
        step,
        {
            "exit_code": 0 if passed else 1,
            "stdout": "",
            "stderr": evidence.get("error", ""),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "metadata": {"environment": evidence, "trusted_evidence": reference},
        },
    )
    return step, {
        "enabled": False,
        "attempts": [],
        "decision": {
            "retry": False,
            "reason": "protected execution never replays external writes automatically",
        },
    }
