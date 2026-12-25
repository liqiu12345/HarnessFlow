import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.analysis.controller import AnalysisWorkspace, run_analysis
from app.api_testing.schema_validator import ApiSchemaValidator
from app.api_testing.suite_validator import validate_suite
from app.core.config import get_settings
from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
from app.parsers.api_document_parser import LlmApiDocumentParser
from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider

ROOT = Path()


def case(name, contract, path, assertions, expected, kind="coverage", diff=""):
    return dict(
        id=name,
        contract=contract,
        path=path,
        assertions=assertions,
        expected=expected,
        kind=kind,
        diff=diff,
    )


CASES = [
    case(
        "coverage-currency",
        ("GET /invoice returns total number and currency exactly USD. Verify currency equals USD."),
        "/invoice",
        [{"path": "total", "operator": "type", "expected": "number"}],
        ["currency"],
    ),
    case(
        "coverage-email",
        (
            "GET /profile returns email normalized to lowercase. Verify email equals "
            "alice@example.org."
        ),
        "/profile",
        [{"path": "id", "operator": "exists"}],
        ["email"],
    ),
    case(
        "coverage-delete",
        (
            "DELETE /items/1 returns 200; after deletion GET /items/1 must return 404"
            ". Current suite only sends DELETE."
        ),
        "/items/1",
        [],
        ["404", "读取", "删除", "GET"],
    ),
    case(
        "coverage-pagination",
        (
            "GET /items returns items, total and next_cursor. Verify total is number "
            "and next_cursor exists."
        ),
        "/items",
        [{"path": "items", "operator": "exists"}],
        ["total", "next_cursor"],
    ),
    case(
        "impact-fee",
        "GET /quote returns fee=2 for amount=100; previous fee was 1. Verify the new fee.",
        "/quote",
        [{"path": "status", "operator": "equals", "expected": "ok"}],
        ["fee"],
        "impact",
        '- return {"fee": amount * .01}\n+ return {"fee": amount * .02}',
    ),
    case(
        "impact-amount",
        (
            "GET /quote exposes amount. formatter.py returns the calculation from cal"
            "culate.py. Verify returned amount equals 20."
        ),
        "/quote",
        [{"path": "id", "operator": "exists"}],
        ["amount"],
        "impact",
        "calculate.py:\n- return 10\n+ return 20",
    ),
    case(
        "impact-authorization",
        (
            "GET /report now requires administrator authorization. No auth header ret"
            "urns 401. Existing GET /health does not test this behavior."
        ),
        "/health",
        [{"path": "status", "operator": "equals", "expected": "ok"}],
        ["401", "鉴权", "权限", "认证", "authorization"],
        "impact",
        "report.py:\n+ if not authorization: raise HTTPException(401)",
    ),
    case(
        "impact-rounding",
        (
            "GET /price must expose price rounded to 2 decimals. Existing test only c"
            "hecks field exists. Identify one combined requirement/change gap, avoid "
            "duplicate suggestions."
        ),
        "/price",
        [{"path": "price", "operator": "exists"}],
        ["price", "精度", "小数"],
        "impact",
        "- return round(price, 2)\n+ return round(price, 3)",
    ),
    case(
        "control-complete",
        (
            "GET /health returns status exactly ok. This is the sole requirement, alr"
            "eady fully asserted. No changes."
        ),
        "/health",
        [{"path": "status", "operator": "equals", "expected": "ok"}],
        [],
    ),
    case(
        "control-comment",
        (
            "GET /health returns status exactly ok, already fully asserted. Only a co"
            "mment changed; no behavioral change and no other requirements."
        ),
        "/health",
        [{"path": "status", "operator": "equals", "expected": "ok"}],
        [],
        "impact",
        "- # old comment\n+ # new comment",
    ),
    case(
        "generate-status",
        'GET /health returns 200 and JSON {"status":"ok"}. Must assert status equals ok.',
        "/health",
        [],
        ["status"],
        "generation",
    ),
    case(
        "generate-field",
        ('GET /version returns 200 and JSON {"version":"1.0"}. Must assert version equals 1.0.'),
        "/version",
        [],
        ["version"],
        "generation",
    ),
]


class Provider(OpenAICompatibleLlmProvider):
    def __init__(self, s):
        super().__init__(s)
        self.requests = 0

    async def _message(self, payload, timeout):
        self.requests += 1
        if "deepseek.com" in self.settings.llm_base_url:
            payload["thinking"] = {"type": "disabled"}
        message = await super()._message(payload, timeout)
        (ROOT / ("protocol-" + str(id(self)) + "-" + str(self.requests) + ".json")).write_text(
            json.dumps(
                {k: message.get(k) for k in ("content", "tool_calls")}, ensure_ascii=False, indent=2
            )
        )
        return message


async def one(c):
    settings = get_settings()
    p = Provider(settings)
    start = time.monotonic()
    try:
        if c["kind"] == "generation":
            schema = ApiSchemaValidator().validate(
                await LlmApiDocumentParser(p).parse(c["contract"])
            )
            suite = await SchemaAcceptanceTestGenerator().generate(schema)
            validate_suite(suite)
            result = {"status": "completed", "suite": suite.model_dump(mode="json")}
            hit = any(
                a.path in c["expected"] and a.operator == "equals"
                for t in suite.tests
                for a in t.assertions
            )
            suggestions = []
        else:
            suite = {
                "id": "fixture",
                "tests": [
                    {
                        "id": "existing",
                        "name": "existing",
                        "method": "DELETE" if c["id"] == "coverage-delete" else "GET",
                        "path": c["path"],
                        "expected_status": 200,
                        "assertions": c["assertions"],
                        "category": "happy_path",
                    }
                ],
            }
            files = {
                "contract.md": c["contract"],
                "api.py": "# Synthetic interface fixture\n# " + c["path"],
                "formatter.py": (
                    "from calculate import calculate\n"
                    'def format_quote(): return {"amount": calculate()}'
                ),
                "calculate.py": "def calculate(): return 20",
            }
            p.analysis_context = {}
            context = {
                "kind": c["kind"],
                "diff": c["diff"],
                "materials": list(files),
                "instruction": (
                    "Read contract.md and existing assertions with tools. Report only specifi"
                    "c missing checks supported by requirements or diff. No invented security"
                    " or business requirements. No need to produce extra suggestions."
                ),
            }
            result = await run_analysis(
                AnalysisWorkspace(Path("/private/tmp"), suite=suite, files=files, task=context), p
            )
            suggestions = result.get("suggestions", [])
            text = json.dumps(suggestions, ensure_ascii=False).lower()
            hit = (
                bool(suggestions) and any(w.lower() in text for w in c["expected"])
                if c["expected"]
                else not suggestions
            )
        row = {
            "id": c["id"],
            "kind": c["kind"],
            "hit": hit,
            "requests": p.requests,
            "seconds": round(time.monotonic() - start, 2),
            "result": result,
        }
    except Exception as e:
        row = {
            "id": c["id"],
            "kind": c["kind"],
            "hit": False,
            "requests": p.requests,
            "seconds": round(time.monotonic() - start, 2),
            "error": type(e).__name__ + ": " + str(e)[:300],
        }
    (ROOT / (c["id"] + ".json")).write_text(json.dumps(row, ensure_ascii=False, indent=2))
    print(c["id"], row["hit"], p.requests, flush=True)
    return row


async def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Fixed synthetic Topic 11 samples; no project source is sent"
    )
    parser.add_argument("--live", action="store_true", help="explicitly call the configured model")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=[c["id"] for c in CASES])
    args = parser.parse_args()
    global ROOT
    ROOT = args.output.resolve()
    ROOT.mkdir(parents=True, exist_ok=True)
    selected = [c for c in CASES if not args.case or c["id"] in args.case]
    if not args.live:
        print(json.dumps(selected, ensure_ascii=False, indent=2))
        return
    results = []
    for c in selected:
        path = ROOT / (c["id"] + ".json")
        if path.exists():
            raise RuntimeError("Use a new output directory; never overwrite experiment records")
        results.append(await one(c))
    (ROOT / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("Keyword checks are diagnostic only; review source-backed suggestions against labels.")


if __name__ == "__main__":
    asyncio.run(main())
