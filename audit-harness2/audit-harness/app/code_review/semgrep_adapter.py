"""Run a pinned Semgrep Community engine against the local rule pack."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.code_review.identity import finding_id
from app.code_review.models import ReviewFinding

PACK_DIR = Path(__file__).resolve().parents[2] / "rules" / "semgrep"
RULE_DIR = PACK_DIR / "security"
ENGINE_PIN = PACK_DIR / "engine.pin"
SEVERITY_MAP = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}


def _binary() -> str | None:
    isolated = Path(sys.prefix) / "semgrep-runtime" / "bin" / "semgrep"
    if isolated.is_file():
        return str(isolated)
    sibling = Path(sys.prefix) / "bin" / "semgrep"
    if sibling.is_file():
        return str(sibling)
    return shutil.which("semgrep")


def _engine_env(binary: str) -> dict[str, str]:
    # Semgrep finds its companion pysemgrep through PATH, even for an absolute launcher.
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join([str(Path(binary).absolute().parent), *os.get_exec_path(env)])
    return env


def pinned_engine() -> str:
    """Read the engine version this pack was accepted with."""
    if not ENGINE_PIN.is_file():
        return ""
    return ENGINE_PIN.read_text(encoding="utf-8").strip()


def scan_files(root: Path, files: list[Path]) -> dict[str, Any]:
    """Scan explicit files. A failed or skipped scan never means zero findings."""
    if not files:
        return _empty("partial", "扫描范围为空")
    unsupported = [path for path in files if path.suffix != ".py"]
    targets = [path for path in files if path.suffix == ".py"]
    if unsupported and not targets:
        return _empty("unsupported", "范围内没有 Semgrep 规则覆盖的 Python 文件")
    binary = _binary()
    pin = pinned_engine()
    if not binary or not pin:
        return _empty("not_executed", "本机没有可用的 Semgrep，或规则包没有锁定引擎版本")
    version = _engine_version(binary)
    if not version:
        return _empty("not_executed", "Semgrep 进程无法报告版本，请检查引擎及其运行依赖")
    if version != pin:
        return _empty(
            "not_executed",
            f"Semgrep 版本是 {version or '未知'}，规则包锁定的是 {pin}",
        )
    command = [
        binary,
        "scan",
        "--config",
        str(RULE_DIR),
        "--json",
        "--metrics=off",
        "--disable-version-check",
        "--no-git-ignore",
        "--timeout",
        "30",
        *[str(path) for path in targets],
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=root,
            env=_engine_env(binary),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _empty("failed", "Semgrep 在限定时间内没有返回")
    payload = _parse_json(completed.stdout)
    if payload is None or (completed.returncode and not payload.get("errors")):
        return _empty("failed", "Semgrep 没有返回可解析的结果")
    errors = payload.get("errors") or []
    findings, warnings = _findings(root, payload.get("results") or [])
    if unsupported:
        warnings.append(f"{len(unsupported)} 个非 Python 文件没有进入 Semgrep")
    if errors and findings:
        status = "partial"
        reason = "部分文件扫描失败"
    elif errors:
        status = "failed"
        reason = "Semgrep 报告了扫描错误"
    else:
        status = "success"
        reason = ""
    return {
        "status": status,
        "reason": reason,
        "engine": version,
        "findings": findings,
        "warnings": warnings,
        "errors": errors,
        "zero_findings_means_clean": status == "success",
    }


def _engine_version(binary: str) -> str:
    try:
        completed = subprocess.run(
            [binary, "--version", "--disable-version-check"],
            env=_engine_env(binary),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode:
        return ""
    return next(
        (
            line.strip()
            for line in completed.stdout.splitlines()
            if re.fullmatch(r"\d+\.\d+\.\d+", line.strip())
        ),
        "",
    )


def _parse_json(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    if start < 0:
        return None
    try:
        payload = json.loads(text[start:])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _findings(root: Path, results: list[Any]) -> tuple[list[ReviewFinding], list[str]]:
    findings: list[ReviewFinding] = []
    warnings: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        extra = item.get("extra") or {}
        raw_severity = str(extra.get("severity") or "")
        severity = SEVERITY_MAP.get(raw_severity)
        if severity is None:
            severity = "medium"
            warnings.append(f"无法识别的严重级别 {raw_severity or '空'}，已按中危保存原始值")
        path = Path(str(item.get("path") or ""))
        try:
            relative = str(path.resolve().relative_to(root.resolve()))
        except ValueError:
            relative = str(path)
        rule_id = _rule_id(str(item.get("check_id") or ""))
        evidence = str(extra.get("lines") or "").strip()
        metadata = extra.get("metadata") or {}
        findings.append(
            ReviewFinding(
                source="semgrep",
                rule_id=rule_id,
                severity=severity,  # type: ignore[arg-type]
                category=str(metadata.get("category") or "semgrep"),
                file=relative,
                line=int((item.get("start") or {}).get("line") or 1),
                message=str(extra.get("message") or rule_id),
                suggestion="按规则说明确认这处输入是否真的进入了危险操作。",
                evidence=evidence or None,
                finding_id=finding_id(
                    source="semgrep",
                    rule_id=rule_id,
                    file=relative,
                    evidence=evidence,
                ),
                raw_severity=raw_severity,
                corresponds_to=str(metadata.get("corresponds_to") or "") or None,
            )
        )
    return findings, warnings


def _rule_id(check_id: str) -> str:
    marker = "audit.python."
    index = check_id.find(marker)
    if index >= 0:
        return check_id[index:]
    return check_id


def _empty(status: str, reason: str) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "engine": "",
        "findings": [],
        "warnings": [reason] if reason else [],
        "errors": [],
        "zero_findings_means_clean": False,
    }
