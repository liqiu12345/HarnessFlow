"""One interpretation of current, verified service observations for all providers."""

from app.schemas.execution_facts import read_facts


def verified_service_state(report):
    evidence = report.get("trusted_evidence") or {}
    reference = evidence.get("reference") or {}
    execution = report.get("execution") or {}
    if (
        evidence.get("state") != "verified"
        or reference.get("audit_id") != report.get("audit_id")
        or not reference.get("attempt_id")
        or report.get("status") in {"cancelled", "timed_out", "interrupted", "error"}
        or execution.get("cancel_requested")
    ):
        return None
    environment = report.get("environment") or {}
    facts = read_facts(environment)
    if facts is None or facts.service_state == "unknown":
        return None
    if facts.service_state == "ready":
        # Readiness is an observed event, not a self-declared preparation flag.
        return True if environment.get("readiness", {}).get("status") == "passed" else None
    return False
