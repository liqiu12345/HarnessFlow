"""Budgeted analysis over an immutable, explicitly selected and sanitized input view."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.projects.input_policy import is_output
from app.security.paths import IGNORED

PROTOCOL = "analysis-tools-v2"
LIMITS = dict(
    model_requests=3,
    tool_calls=6,
    tool_chars=8000,
    input_chars=32000,
    output_tokens=4000,
    seconds=60,
)
TEXT_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".md",
    ".txt",
    ".toml",
    ".json",
    ".yaml",
    ".yml",
    ".sh",
    ".sql",
    ".cfg",
    ".ini",
}


class AnalysisError(ValueError):
    pass


def readable_path(name, *, extra_suffixes=()):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or is_output(name):
        return False
    if any(
        part in IGNORED
        or part.startswith(".")
        and part != ".audit-harness"
        or part.lower() in {"secrets", "credentials", "logs", "cache", "artifacts"}
        for part in path.parts
    ):
        return False
    if path.stem.lower() in {"secret", "secrets", "credential", "credentials"}:
        return False
    return (
        path.suffix.lower() in TEXT_SUFFIXES
        or path.suffix.lower() in extra_suffixes
        or path.name in {"Dockerfile", "Makefile"}
    )


class ReadArguments(BaseModel):
    path: str
    start: int = Field(default=1, ge=1)
    end: int | None = Field(default=None, ge=1)


class Suggestion(BaseModel):
    behavior: str = Field(min_length=1, max_length=500)
    gap: str = Field(min_length=1, max_length=1000)
    sources: list[str] = Field(min_length=1, max_length=8)
    origins: list[Literal["coverage", "impact"]] = Field(default_factory=list, max_length=2)
    test: dict | None = None
    extend_test: str | None = None
    assertions: list[dict] = Field(default_factory=list, max_length=10)


class AnalysisWorkspace:
    def __init__(
        self,
        root: Path,
        *,
        suite=None,
        evidence=None,
        memory=None,
        files=None,
        task=None,
        limits=None,
        extra_suffixes=(),
    ):
        self.limits = limits or LIMITS
        self.root = root.resolve()
        self.suite = deepcopy(suite or {"tests": []})
        self.evidence = deepcopy(evidence or {})
        self.memory = deepcopy(memory or {})
        self.task = task or {"kind": "coverage"}
        self.files = dict(files) if files is not None else self._capture()
        self.files = {
            n: t for n, t in self.files.items() if readable_path(n, extra_suffixes=extra_suffixes)
        }
        self.issued: dict[str, str] = {}
        self.calls, self.used_chars = 0, 0
        self.seen: dict[str, dict] = {}
        self.trace = []

    def _capture(self):
        """Small non-Git fixture support; production always supplies a frozen file map."""
        files, size = {}, 0
        for directory, folders, names in os.walk(self.root, followlinks=False):
            folders[:] = [
                n
                for n in sorted(folders)
                if n not in IGNORED
                and not n.startswith(".")
                and not (Path(directory) / n).is_symlink()
            ]
            for name in sorted(names):
                path = Path(directory) / name
                relative = path.relative_to(self.root).as_posix()
                if not readable_path(relative) or path.is_symlink() or path.stat().st_size > 200000:
                    continue
                text = path.read_text(encoding="utf-8", errors="strict")
                size += len(text)
                if size > 2_000_000 or len(files) >= 500:
                    return files
                files[relative] = text
        return files

    def execute(self, name: str, arguments: dict) -> dict:
        self.calls += 1
        if self.calls > self.limits["tool_calls"]:
            return {"error": "tool budget exhausted"}
        try:
            if not isinstance(arguments, dict):
                raise AnalysisError("tool arguments must be an object")
            key = name + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
            if key in self.seen:
                return {**self.seen[key], "reused": True}
            handler = {
                "list_materials": self._list,
                "search_code": self._search,
                "read_source": self._read,
                "get_test_cases": self._tests,
                "get_audit_evidence": self._evidence,
                "get_project_memory": self._memory,
            }.get(name)
            if handler is None:
                raise AnalysisError("unknown tool")
            result = handler(arguments)
            self.seen[key] = result
            self.trace.append(
                {
                    "tool": name,
                    "arguments": arguments,
                    "source_id": result.get("source_id"),
                    "error": result.get("error"),
                    "returned_chars": len(json.dumps(result, ensure_ascii=False)),
                }
            )
            return result
        except (ValueError, TypeError, OSError, KeyError) as exc:
            return {"error": str(exc)[:200]}

    def _list(self, args):
        offset = max(0, int(args.get("offset", 0)))
        prefix = str(args.get("prefix") or "")
        names = sorted(n for n in self.files if n.startswith(prefix))
        return self._issue(
            "materials",
            {
                "files": names[offset : offset + 20],
                "next_offset": offset + 20 if len(names) > offset + 20 else None,
            },
        )

    def _search(self, args):
        query = str(args.get("query") or "")
        if not query or len(query) > 200:
            raise AnalysisError("query is required and limited")
        hits = []
        for name, text in sorted(self.files.items()):
            if not name.startswith(str(args.get("prefix") or "")):
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                if query in line:
                    hits.append({"path": name, "line": line_no, "text": line[:300]})
                    break
            if len(hits) == 8:
                break
        return self._issue("search", {"hits": hits})

    def _read(self, args):
        value = ReadArguments.model_validate(args)
        if value.path not in self.files:
            raise AnalysisError("path is not in the selected input")
        end = value.end or value.start + 40
        if end < value.start or end - value.start > 200:
            raise AnalysisError("read at most 201 ordered lines")
        lines = self.files[value.path].splitlines()
        excerpt = "\n".join(
            f"{i}|{lines[i - 1]}" for i in range(value.start, min(end, len(lines)) + 1)
        )
        return self._issue("source", {"path": value.path, "text": excerpt})

    def _tests(self, args):
        tests = self.suite.get("tests") or []
        if args.get("id"):
            tests = [t for t in tests if t.get("id") == args["id"]]
        offset = max(0, int(args.get("offset", 0)))
        return self._issue(
            "tests",
            {
                "tests": tests[offset : offset + 5],
                "empty": not tests,
                "next_offset": offset + 5 if len(tests) > offset + 5 else None,
            },
        )

    def _evidence(self, _args):
        return self._issue(
            "evidence", {"evidence": self.evidence} if self.evidence else {"status": "not_executed"}
        )

    def _memory(self, args):
        if self.memory.get("cross_project"):
            raise AnalysisError("cross-project memory is not available")
        records = self.memory.get("records") or []
        if args.get("id"):
            records = [r for r in records if r.get("id") == args["id"]]
        return self._issue("memory", {"records": records[:5]})

    def _issue(self, kind, payload):
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        remaining = min(
            self.limits["tool_chars"] - 120, self.limits["input_chars"] - self.used_chars - 120
        )
        if remaining < 100:
            raise AnalysisError("input budget exhausted")
        if len(raw) > remaining:
            # Keep valid JSON instead of cutting a serialized object in the transport.
            payload = {"excerpt": raw[: remaining - 100], "truncated": True}
            raw = json.dumps(payload, ensure_ascii=False)
            while len(raw) > remaining:
                payload["excerpt"] = payload["excerpt"][: len(payload["excerpt"]) // 2]
                raw = json.dumps(payload, ensure_ascii=False)
        self.used_chars += len(raw) + 120
        source = kind + "-" + hashlib.sha256(raw.encode()).hexdigest()[:12]
        self.issued[source] = raw
        return {"source_id": source, **payload}


def accept_analysis(workspace, payload):
    if not isinstance(payload, dict):
        raise AnalysisError("final output must be an object")
    suggestions, dropped, seen = [], 0, {}
    for item in payload.get("suggestions") or []:
        try:
            value = Suggestion.model_validate(item)
        except ValidationError:
            dropped += 1
            continue
        if any(s not in workspace.issued for s in value.sources) or not any(
            s.startswith("tests-") for s in value.sources
        ):
            dropped += 1
            continue
        if not value.origins:
            value.origins = ["impact" if workspace.task.get("kind") == "impact" else "coverage"]
        key = json.dumps([value.extend_test, value.test, value.assertions], sort_keys=True)
        if not value.test and not value.extend_test:
            key = (value.behavior.strip(), value.gap.strip())
        if key in seen:
            original = suggestions[seen[key]]
            original["origins"] = sorted(set(original["origins"] + value.origins))
            original["sources"] = sorted(set(original["sources"] + value.sources))
            continue
        seen[key] = len(suggestions)
        suggestions.append({**value.model_dump(), "executable": False, "gate_effect": "none"})
    return dict(
        protocol=PROTOCOL,
        status="partial" if dropped and not suggestions else "completed",
        suggestions=suggestions[:5],
        dropped_citations=dropped,
        tool_calls=workspace.calls,
        unverified=True,
        task=workspace.task,
        sources=workspace.issued,
        trace=workspace.trace,
    )


async def run_analysis(workspace, model):
    transcript = []
    started = time.monotonic()
    # Pass task context separately; the old single-shot JSON API is unchanged.
    workspace.used_chars = 4096 + len(json.dumps(workspace.task, ensure_ascii=False))
    if workspace.used_chars > LIMITS["input_chars"]:
        raise AnalysisError("initial context exceeds input budget")
    if hasattr(model, "analysis_context"):
        model.analysis_context = workspace.task
    try:
        for turn in range(LIMITS["model_requests"]):
            remaining = LIMITS["seconds"] - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError
            method = model.complete
            kwargs = (
                {"allow_tools": turn < LIMITS["model_requests"] - 1}
                if ("allow_tools" in inspect.signature(method).parameters)
                else {}
            )
            response = await asyncio.wait_for(method(transcript, **kwargs), remaining)
            if not isinstance(response, dict):
                raise AnalysisError("model response must be an object")
            transcript.append(response)
            calls = response.get("tool_calls") or []
            if calls:
                if not isinstance(calls, list) or any(not isinstance(c, dict) for c in calls):
                    raise AnalysisError("invalid tool requests")
                if turn == LIMITS["model_requests"] - 1 or workspace.calls >= LIMITS["tool_calls"]:
                    break
                results = [
                    workspace.execute(c.get("name"), c.get("arguments") or {})
                    for c in calls[: LIMITS["tool_calls"] - workspace.calls]
                ]
                if len(results) != len(calls):
                    break
                transcript.append({"tool_results": results})
                continue
            result = accept_analysis(workspace, response.get("final") or {})
            result.update(
                model_turns=turn + 1, duration_ms=int((time.monotonic() - started) * 1000)
            )
            result["usage"] = getattr(model, "analysis_usage", [])
            return result
    except TimeoutError:
        pass
    return dict(
        protocol=PROTOCOL,
        status="partial",
        reason="budget exhausted",
        suggestions=[],
        tool_calls=workspace.calls,
    )
