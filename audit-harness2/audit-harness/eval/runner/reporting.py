"""Render a Markdown report from metrics.json and raw evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eval.runner.common import read_json, read_raw


def _rate(item: dict[str, Any] | None) -> str:
    if not item or item.get("denominator") == 0 or item.get("value") is None:
        return "N/A"
    return f"{item['numerator']}/{item['denominator']}"


def render(metrics: dict[str, Any], run_dir: Path) -> str:
    lines = [
        "# 评测报告",
        "",
        f"- 实验：{metrics.get('experiment_id')}",
        f"- 数据版本：{metrics.get('dataset_version')}",
        f"- 运行目录：`{run_dir}`",
        f"- 冒烟：{metrics.get('smoke')}",
        f"- 证据完整：{metrics.get('complete')}",
        "",
    ]
    if metrics["suite"] == "review":
        lines.append("## 分类结果")
        lines.append("")
        for group, categories in metrics["groups"].items():
            lines.append(f"### {group}")
            lines.append("")
            lines.append("| 类别 | TP | FN | FP | TN | 检出率 | 误报率 |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- |")
            for name, counts in categories.items():
                lines.append(
                    f"| {name} | {counts['tp']} | {counts['fn']} | {counts['fp']} | {counts['tn']} | "
                    f"{_rate(counts['tpr'])} | {_rate(counts['fpr'])} |"
                )
            lines.append("")
        if not metrics["groups"]:
            lines.append("没有已完成的扫描。未执行的案例不记成检出率。")
            lines.append("")
        pending = sum(1 for item in metrics["incomplete"] if item.get("status") == "needs_review")
        lines.append(f"未完成 {len(metrics['incomplete'])} 例。范围外发现 {len(metrics['out_of_scope_findings'])} 条，不计入检出率或误报率。")
        if pending:
            lines.append(f"其中 {pending} 例已调用审查模型，发现待复核，不自动计入检出率或误报率。")
        timing = metrics.get("scan_timing") or {}
        if timing.get("groups"):
            lines.append("")
            lines.append("## 扫描耗时")
            lines.append("")
            for name, item in timing["groups"].items():
                lines.append(
                    f"- {name}：墙钟 {item.get('wall_clock_ms')} 毫秒，状态 {item.get('status')}"
                )
    elif metrics["suite"] == "delivery":
        lines.extend(
            [
                "## 方案管理",
                "",
                f"- 缺陷拦截：{_rate(metrics['intercept_rate'])}",
                f"- 正确版本通过：{_rate(metrics['correct_pass_rate'])}",
                f"- 条件通过：{', '.join(metrics['conditional_pass']) or '无'}",
                f"- 未提交：{', '.join(metrics['unsubmitted']) or '无'}",
                "",
                "| 案例 | 结果 | 门禁 |",
                "| --- | --- | --- |",
            ]
        )
        for item in metrics["details"]:
            lines.append(f"| {item['case_id']} | {item['result']} | {item.get('gate', '')} |")
    elif metrics["suite"] == "baseline":
        lines.extend(
            [
                "## 连续版本",
                "",
                f"- 状态判定：{_rate(metrics['change_accuracy'])}",
                f"- 假修复：{_rate(metrics['false_fixes'])}",
                f"- 不可比暴露：{_rate(metrics['incomparable_exposed'])}",
                f"- 门禁可解释：{_rate(metrics['gate_explained'])}",
                f"- 无法判断：{_rate(metrics['inconclusive'])}",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "## 恢复",
                "",
                f"- 恢复成功：{_rate(metrics['recovery_rate'])}",
                f"- 进入分母：{', '.join(metrics['denominator_cases']) or '无'}",
                f"- 未进入分母的注入：{metrics['invalid_injections'] or '无'}",
                "",
                "## 永久错误对照",
                "",
            ]
        )
        for item in metrics["permanent_controls"]:
            lines.append(f"- {item['case_id']}：分类 {item['category']}，各组 {item['groups']}")
    lines.append("")
    lines.append("数字来自本次 raw.jsonl，评分过程没有重新调用审查器或审计服务。")
    lines.append("")
    return "\n".join(lines)


def write_report(run_dir: Path) -> None:
    metrics = read_json(run_dir / "metrics.json")
    read_raw(run_dir)
    (run_dir / "report.md").write_text(render(metrics, run_dir), encoding="utf-8")
