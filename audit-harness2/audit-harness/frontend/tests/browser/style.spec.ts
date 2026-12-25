import { test, expect, type Page } from "@playwright/test";
const output = process.env.WORKBENCH_OUTPUT!;
const base = {
  project_name: "Harnessprd",
  project_id: "p",
  audit_mode: "change",
  source_scope: "commit",
  status: "passed",
  gate_status: "inconclusive",
  created_at: "2026-11-10T06:32:00Z",
  updated_at: "2026-11-10T06:33:22Z",
  summary: {
    report_export: { status: "passed" },
    execution: { execution_id: "e", cleanup: { status: "passed" } },
  },
  input_manifest: { scope: "commit", start_commit: "7a32c91", head: "9d8f2b4" },
  steps: [],
};
const markdown =
  "# Audit Harness 审计报告\n\n## 任务概览\n\n| 字段 | 值 |\n| --- | --- |\n| 审计状态 | `passed` |\n| 交付门禁 | `inconclusive` |\n| 项目 | Harnessprd |\n\n## 接口验收\n\n| 用例 | 结果 | 说明 |\n| --- | --- | --- |\n| GET /health | `passed` | HTTP 200，断言符合预期 |\n| 方案详情查询 | `skipped` | 列表为空，未取得可用 ID |\n\n> 交付结论与执行状态分别记录。\n\n### 代码问题\n\nRead secrets from environment variables or a secret manager.\n\n## 执行与清理\n\n```json\n" +
  JSON.stringify(
    Object.fromEntries(Array.from({ length: 16 }, (_, i) => ["field" + i, i])),
    null,
    2,
  ) +
  "\n```\n\n<script>window.__injected=1</script>\n\n[危险链接](javascript:alert(1))";
async function setup(page: Page) {
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let data: unknown;
    if (path === "/api/v1/projects")
      data = { items: [{ project_id: "p", name: "Harnessprd" }], total: 1 };
    else if (path === "/api/v1/audits")
      data = {
        items: [
          { ...base, audit_id: "style-a" },
          { ...base, audit_id: "style-b" },
        ],
        total: 2,
      };
    else if (path.endsWith("/events"))
      data = { events: [], truncated: false, status: "passed" };
    else if (path.endsWith("/artifacts"))
      data = {
        artifacts: [{ artifact_type: "report_markdown", path: "report.md" }],
      };
    else if (path.includes("/artifacts/"))
      data = {
        content: markdown,
        artifact_type: "report_markdown",
        path: "report.md",
      };
    else if (path.endsWith("/report"))
      data = {
        audit_id: path.split("/")[4],
        quality: {
          gate: {
            status: "inconclusive",
            blocking_reasons: ["缺少可比较的审计基线"],
          },
        },
        api_validation: {
          executed: true,
          generated_tests: 1,
          passed_tests: 1,
          failed_tests: 0,
          skipped_tests: 0,
          results: [],
        },
        environment: {
          configuration: { mode: "temporary", provider: "compose" },
        },
        code_review: { findings: [], scan_status: "success" },
        trusted_evidence: { state: "verified" },
        report_export: { status: "passed" },
        execution: { cleanup: { status: "passed" } },
      };
    else data = { ...base, audit_id: path.split("/").at(-1) };
    await route.fulfill({ json: { code: 0, data } });
  });
}

test("选择框图标保留间距，整行可点击且支持键盘链接", async ({ page }) => {
  await setup(page);
  await page.goto("/ui");
  const field = page.locator(".select-field").first();
  const box = await field.boundingBox(),
    icon = await field.locator("svg").boundingBox();
  expect(
    box && icon && box.x + box.width - icon.x - icon.width,
  ).toBeGreaterThanOrEqual(12);
  await expect(field.locator("select")).toHaveCSS("appearance", "none");
  await page.screenshot({ path: output + "/list.png", fullPage: true });
  const rows = page.locator("tbody tr");
  await expect(rows).toHaveCount(2);
  const firstCell = await rows.nth(0).locator("td").nth(4).boundingBox();
  await page.mouse.click(
    firstCell!.x + firstCell!.width / 2,
    firstCell!.y + firstCell!.height / 2,
  );
  await expect(page).toHaveURL(/\/ui\/audits\/style-a$/);
  await page.goto("/ui");
  const second = await page.locator("tbody tr").nth(1).boundingBox();
  await page.mouse.click(
    second!.x + second!.width / 2,
    second!.y + second!.height / 2,
  );
  await expect(page).toHaveURL(/\/ui\/audits\/style-b$/);
  await page.goto("/ui");
  await page
    .getByRole("link", { name: "Harnessprd", exact: true })
    .first()
    .focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/ui\/audits\/style-a$/);
});

test("主按钮悬停加深且保持白字", async ({ page }) => {
  await setup(page);
  await page.goto("/ui/audits/style-a");
  await expect(page.getByRole("button", { name: "复制编号" })).toHaveCount(0);
  const button = page.getByRole("button", {
    name: "查看完整报告",
    exact: true,
  });
  await expect(button).toHaveCSS("background-color", "rgb(53, 106, 230)");
  await button.hover();
  await expect(button).toHaveCSS("background-color", "rgb(40, 86, 200)");
  await expect(button).toHaveCSS("color", "rgb(255, 255, 255)");
  await page.screenshot({ path: output + "/button-hover.png", fullPage: true });
});

test("完整报告显示表格和状态标签，技术记录可展开且脚本不执行", async ({
  page,
}) => {
  await setup(page);
  await page.goto("/ui/audits/style-a");
  await page.getByRole("button", { name: "查看完整报告", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("table")).toHaveCount(2);
  await expect(
    dialog.locator('code.report-status[title="原始值：inconclusive"]'),
  ).toHaveText("无法判断");
  await expect(
    dialog.getByText(
      "Read secrets from environment variables or a secret manager.",
    ),
  ).toBeVisible();
  const details = dialog.locator(".report-code-block");
  await expect(details).not.toHaveAttribute("open");
  await page.screenshot({ path: output + "/report.png", fullPage: true });
  await details.locator("summary").click();
  await expect(details).toHaveAttribute("open", "");
  expect(await page.evaluate(() => (window as any).__injected)).toBeUndefined();
  await expect(dialog.locator('a[href^="javascript:"]')).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
});

test("窄窗口报告表格在弹窗内滚动", async ({ page }) => {
  await setup(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/ui/audits/style-a");
  await page.getByRole("button", { name: "查看完整报告", exact: true }).click();
  await expect(page.getByRole("dialog").getByRole("table")).toHaveCount(2);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: output + "/report-mobile.png",
    fullPage: true,
  });
});
