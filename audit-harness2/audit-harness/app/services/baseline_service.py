"""Attach a full-scan comparison onto an audit that already has review results."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.baseline.compare import compare_scans
from app.code_review.ruleset import enabled_rules, ruleset_hash
from app.models.audit_job import AuditJob
from app.models.registered_project import RegisteredProject


class BaselineService:
    """Load prior full audits and classify the current scan."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def compare(self, job: AuditJob, review: dict[str, Any]) -> dict[str, Any] | None:
        """Compare a finished review with the project baseline."""
        if job.audit_mode not in {"full", "change"} or not job.project_id:
            return None
        project = await self.session.get(RegisteredProject, job.project_id)
        current = scan_view(job.id, job.audit_mode, review)
        previous = None
        if job.audit_mode == "full":
            previous_job = await self._previous_success(job)
            if previous_job is not None:
                previous = scan_view(
                    previous_job.id,
                    previous_job.audit_mode,
                    (previous_job.summary or {}).get("code_review") or {},
                )
        baseline_fingerprints = None
        baseline_ruleset_hash = None
        baseline_id = project.baseline_audit_id if project else None
        if baseline_id:
            baseline_job = await self.session.get(AuditJob, baseline_id)
            if baseline_job is not None:
                baseline_view = scan_view(
                    baseline_job.id,
                    baseline_job.audit_mode,
                    (baseline_job.summary or {}).get("code_review") or {},
                )
                baseline_fingerprints = set(baseline_view["findings_index"])
                baseline_ruleset_hash = baseline_view["ruleset_hash"]
        fixed = await self._previously_fixed(job)
        return compare_scans(
            current=current,
            previous=previous,
            baseline_fingerprints=baseline_fingerprints,
            previously_fixed=fixed,
            baseline_audit_id=baseline_id,
            baseline_ruleset_hash=baseline_ruleset_hash,
        )

    async def _previous_success(self, job: AuditJob) -> AuditJob | None:
        result = await self.session.execute(
            select(AuditJob)
            .where(
                AuditJob.project_id == job.project_id,
                AuditJob.audit_mode == "full",
                AuditJob.id != job.id,
            )
            .order_by(AuditJob.created_at.desc())
        )
        for candidate in result.scalars().all():
            review = (candidate.summary or {}).get("code_review") or {}
            if review.get("scan_status") == "success":
                return candidate
        return None

    async def _previously_fixed(self, job: AuditJob) -> set[str]:
        result = await self.session.execute(
            select(AuditJob).where(
                AuditJob.project_id == job.project_id,
                AuditJob.audit_mode == "full",
                AuditJob.id != job.id,
            )
        )
        fixed: set[str] = set()
        for candidate in result.scalars().all():
            comparison = ((candidate.summary or {}).get("code_review") or {}).get("comparison") or {}
            for item in comparison.get("items") or []:
                if item.get("change") == "verified_fixed" and item.get("fingerprint"):
                    fixed.add(item["fingerprint"])
        return fixed


def scan_view(audit_id: str, audit_mode: str, review: dict[str, Any]) -> dict[str, Any]:
    """Normalize a stored code review into the comparison input."""
    ruleset = review.get("ruleset") or {}
    findings = []
    for finding in review.get("findings") or []:
        findings.append(
            {
                "fingerprint": finding.get("fingerprint"),
                "rule_id": finding.get("rule_id"),
                "file": finding.get("file"),
                "severity": finding.get("severity"),
                "canonical_rule": finding.get("corresponds_to") or finding.get("rule_id"),
            }
        )
    return {
        "audit_id": audit_id,
        "audit_mode": audit_mode,
        "scan_status": review.get("scan_status"),
        "ruleset_hash": ruleset.get("hash"),
        "enabled_rules": ruleset.get("enabled_rules") or [],
        "scanned_files": review.get("scanned_files") or [],
        "excluded_files": review.get("excluded_files") or [],
        "findings": [item for item in findings if item["fingerprint"]],
        "findings_index": [item["fingerprint"] for item in findings if item["fingerprint"]],
    }


def attach_ruleset(review: dict[str, Any], *, scan_status: str, excluded_files: list[str] | None = None) -> dict[str, Any]:
    """Record the pack identity beside the findings."""
    review["scan_status"] = scan_status
    review["excluded_files"] = excluded_files or []
    review["ruleset"] = {
        "hash": ruleset_hash(),
        "enabled_rules": sorted(enabled_rules()),
    }
    return review
