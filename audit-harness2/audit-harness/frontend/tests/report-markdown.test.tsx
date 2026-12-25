import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { ReportMarkdown } from "../src/ReportMarkdown";

it("renders GFM tables and status labels without changing English finding text", () => {
  render(
    <ReportMarkdown
      content={
        "# 审计报告\n\n| 字段 | 值 |\n| --- | --- |\n| Gate | `inconclusive` |\n| Scan | `success` |\n\nRead secrets from environment variables or a secret manager."
      }
    />,
  );
  expect(screen.getByRole("table")).toBeTruthy();
  expect(screen.getByText("无法判断").getAttribute("title")).toBe(
    "原始值：inconclusive",
  );
  expect(screen.getByText("成功")).toBeTruthy();
  expect(
    screen.getByText(
      "Read secrets from environment variables or a secret manager.",
    ),
  ).toBeTruthy();
});

it("folds long technical records and keeps raw HTML inert", () => {
  const { container } = render(
    <ReportMarkdown
      content={
        "```json\n" +
        JSON.stringify(
          Object.fromEntries(
            Array.from({ length: 16 }, (_, i) => ["field" + i, i]),
          ),
          null,
          2,
        ) +
        "\n```\n\n<script>window.__injected=1</script>\n\n[bad](javascript:alert(1))"
      }
    />,
  );
  expect(screen.getByText("技术记录")).toBeTruthy();
  expect(container.querySelector("details")?.open).toBe(false);
  expect(container.querySelector("script")).toBeNull();
  expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
});
