"""One semantic validation boundary for supplied, cached, and generated suites."""

import json
from urllib.parse import urlsplit

from app.api_testing.request_renderer import VARIABLE_PATTERN
from app.schemas.acceptance_test import AcceptanceTestSuite


def validate_suite(value):
    suite = (
        value
        if isinstance(value, AcceptanceTestSuite)
        else AcceptanceTestSuite.model_validate(value)
    )
    by_id = {test.id: test for test in suite.tests}
    if not suite.tests or len(by_id) != len(suite.tests) or any(not key for key in by_id):
        raise ValueError("验收套件不能为空，测试编号必须非空且唯一")
    completed, visiting, exports = set(), set(), {}

    def visit(key):
        if key in visiting:
            raise ValueError("验收套件存在循环依赖")
        if key in completed:
            return exports[key]
        if key not in by_id:
            raise ValueError(f"验收套件引用了不存在的依赖：{key}")
        visiting.add(key)
        test = by_id[key]
        variables = set()
        for parent in test.depends_on:
            variables.update(visit(parent))
        if (
            test.optional_extract or test.read_extractions or test.skip_if_missing
        ) and test.method != "GET":
            raise ValueError("可选查询数据和空数据跳过只适用于 GET 测试")
        if sum(map(len, (test.extract, test.optional_extract, test.read_extractions))) != len(
            set(test.extract) | set(test.optional_extract) | set(test.read_extractions)
        ):
            raise ValueError("同一变量不能同时声明为必需和可选提取")
        for rule in test.read_extractions.values():
            rule.parts()
        if set(test.skip_if_missing) - variables:
            raise ValueError("跳过条件必须引用依赖测试导出的变量")
        url = urlsplit(test.path)
        if not test.path.startswith("/") or test.path.startswith("//") or url.scheme or url.netloc:
            raise ValueError(f"测试路径必须为相对目标服务的 /path：{key}")
        if not 100 <= test.expected_status <= 599:
            raise ValueError(f"状态码不合法：{key}")
        if test.poll and (
            test.method != "GET"
            or not 50 <= test.poll.interval_ms
            or not 0 < test.poll.timeout_ms <= 120000
        ):
            raise ValueError(f"轮询只允许有界 GET：{key}")
        if test.response_mode == "sse" and test.expected_events == []:
            raise ValueError(f"SSE 测试需要明确事件序列：{key}")
        for target in test.use:
            if target != "path" and not target.startswith(("body.", "query.", "headers.")):
                raise ValueError(f"变量注入目标不合法：{key}")
        payload = json.dumps(
            {k: getattr(test, k) for k in ("path", "query", "headers", "body", "use")}
        )
        missing = set(VARIABLE_PATTERN.findall(payload)) - variables
        if missing:
            raise ValueError(f"测试 {key} 缺少上游变量：{', '.join(sorted(missing))}")
        visiting.remove(key)
        completed.add(key)
        names = set(test.extract) | set(test.optional_extract) | set(test.read_extractions)
        exports[key] = variables | names | {f"{key}.{name}" for name in names}
        return exports[key]

    for key in by_id:
        visit(key)
    return suite
