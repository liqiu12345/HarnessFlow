"""Generic read dependencies; no domain-specific identifiers or creation workflows."""

import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api_testing.read_extraction import ItemSelector, ReadExtraction
from app.api_testing.request_renderer import VARIABLE_PATTERN
from app.api_testing.suite_validator import validate_suite
from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
from app.projects.onboarding import digest
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.api_schema import ApiSchemaDocument
from app.utils.id_generator import generate_id


class ReadBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    variable: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    json_path: str = Field(min_length=1, max_length=255)
    response_evidence: list[str] = Field(default_factory=list, max_length=10)
    selector: ItemSelector | None = None
    value_type: Literal["string", "integer"] | None = None
    target_field: str = "path"
    template: str = Field(min_length=1, max_length=500)


async def build_basic_suite(schema: ApiSchemaDocument, bindings: list[ReadBinding]):
    tests = {}
    generator = SchemaAcceptanceTestGenerator()
    for endpoint in schema.endpoints:
        key = endpoint.method + " " + endpoint.path
        if endpoint.method != "GET" or endpoint.response_mode != "json":
            schema.warnings.append("本次不测 " + key + "：基础验收不执行写入或流式生成。")
            continue
        # Use the existing structural assertion generator, without its write-chain
        # heuristics, example-body synthesis or implicit identifier extraction.
        generated = await generator.generate(
            ApiSchemaDocument(
                endpoints=[
                    endpoint.model_copy(
                        update={
                            "follow_reads": [],
                            "validation_error_status": None,
                            "request_example": None,
                            "request_fields": [],
                        }
                    )
                ]
            )
        )
        tests[key] = generated.tests[0].model_copy(update={"extract": {}})
    groups = defaultdict(list)
    for binding in bindings:
        groups[binding.target].append(binding)
    invalid = {}
    for key, group in groups.items():
        if key not in tests:
            continue
        target = tests[key]
        symbols, templates = {}, defaultdict(set)
        # Compile all inputs of a request together. A template may consume two
        # or more independently acquired variables; bindings are declarations,
        # not a sequence of replacements of the entire request path.
        for binding in group:
            if binding.source not in tests:
                invalid[key] = "没有可用的只读数据来源"
                break
            if binding.target_field != "path" and not binding.target_field.startswith("query."):
                invalid[key] = "参数目标超出基础查询范围"
                break
            rule = ReadExtraction(
                json_path=binding.json_path,
                selector=binding.selector,
                value_type=binding.value_type,
            )
            try:
                rule.parts()
            except ValueError:
                invalid[key] = "提取方式暂不支持"
                break
            source = tests[binding.source]
            export = "value_" + digest(rule.model_dump())[:12]
            variable = source.id + "." + export
            if binding.variable in symbols and symbols[binding.variable] != variable:
                invalid[key] = "同名参数存在不同来源，需要确认"
                break
            symbols[binding.variable] = variable
            source.read_extractions[export] = rule
            templates[binding.target_field].add(binding.template)
        if key in invalid:
            continue
        for field, alternatives in templates.items():
            # Canonicalize brace spelling only for explicitly declared symbols.
            normalized = {
                re.sub(
                    r"(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)\}(?!\})",
                    lambda m, table=symbols: "{{" + m[1] + "}}" if m[1] in table else m[0],
                    text,
                )
                for text in alternatives
            }
            if len(normalized) != 1:
                invalid[key] = "同一参数位置给出了互相冲突的请求模板"
                break
            template = normalized.pop()
            names = set(VARIABLE_PATTERN.findall(template))
            if not names or not names <= symbols.keys():
                invalid[key] = "请求参数还没有明确的数据来源"
                break
            if field == "path" and (not template.startswith("/") or template.startswith("//")):
                invalid[key] = "请求模板不在目标服务内"
                break
            if field == "path" and VARIABLE_PATTERN.sub("{}", template) != re.sub(
                r"\{[^{}]+\}", "{}", target.path
            ):
                invalid[key] = "请求模板与已核实的路由不一致"
                break
            target.use[field] = VARIABLE_PATTERN.sub(
                lambda m, table=symbols: "{{" + table[m[1]] + "}}", template
            )
            target.skip_if_missing.extend(symbols[name] for name in names)
        if key not in invalid:
            target.depends_on = sorted({tests[b.source].id for b in group})
            target.skip_if_missing = sorted(set(target.skip_if_missing))
            target.category = "chain"
    for key, reason in invalid.items():
        del tests[key]
        schema.warnings.append("本次不测 " + key + "：" + reason + "。")
    # Remove unresolved parameters and their downstream consumers, without
    # guessing names, numeric identifiers, enum values or business-specific fixes.
    while True:
        ids = {test.id for test in tests.values()}
        removed = [
            key
            for key, test in tests.items()
            if (
                re.search(r"(?<!\{)\{[^{}]+\}(?!\})", test.use.get("path", test.path))
                or not set(test.depends_on) <= ids
            )
        ]
        if not removed:
            break
        for key in removed:
            del tests[key]
            schema.warnings.append("本次不测 " + key + "：无法从只读结果确定请求参数。")
    # Topological compilation leaves only executable dependency components.
    remaining, ready = dict(tests), set()
    while remaining:
        layer = [key for key, test in remaining.items() if set(test.depends_on) <= ready]
        if not layer:
            for key in remaining:
                tests.pop(key)
                schema.warnings.append("本次不测 " + key + "：查询依赖存在循环或不可执行来源。")
            break
        for key in layer:
            ready.add(remaining.pop(key).id)
    if not tests:
        raise ValueError("暂时没有可执行的基础查询接口；请提供接口说明或补充项目说明后再试。")
    schema.endpoints = [e for e in schema.endpoints if e.method + " " + e.path in tests]
    return validate_suite(
        AcceptanceTestSuite(id=generate_id(), tests=list(tests.values()), warnings=schema.warnings)
    )
