import { test, expect, type Page } from "@playwright/test";
import fs from "node:fs";
const output = process.env.WORKBENCH_OUTPUT!;
const auditId = process.env.WORKBENCH_AUDIT_ID;
const baseJob = {
  audit_id: "design-task",
  project_id: "p",
  project_name: "Harnessprd",
  source_scope: "commit",
  audit_mode: "change",
  status: "running",
  created_at: "2026-11-10T06:32:00Z",
  updated_at: "2026-11-10T06:32:42Z",
  input_manifest: {
    scope: "commit",
    head: "9d8f2b4abcd",
    start_commit: "7a32c91abcd",
  },
  summary: {
    environment: { configuration: { mode: "temporary", provider: "compose" } },
    execution: {
      execution_id: "e",
      worker_id: "w",
      stage: "acceptance",
      started_at: "2026-11-10T06:32:00Z",
      cleanup: {},
    },
  },
  steps: [
    { name: "backend_syntax", status: "passed", duration_ms: 42 },
    { name: "api_acceptance", status: "running" },
  ],
};
const completeJob = {
  ...baseJob,
  status: "passed",
  summary: {
    ...baseJob.summary,
    report_export: { status: "passed" },
    execution: {
      ...baseJob.summary.execution,
      worker_id: null,
      stage: "report",
      cleanup: { status: "passed" },
    },
  },
};
const report = {
  environment: { configuration: { mode: "temporary", provider: "compose" } },
  audit_id: "design-task",
  status: "passed",
  quality: {
    gate: {
      status: "inconclusive",
      inconclusive_reasons: ["缺少可比较的审计基线", "有 4 项接口测试未执行"],
    },
  },
  api_validation: {
    executed: true,
    generated_tests: 10,
    passed_tests: 6,
    failed_tests: 0,
    skipped_tests: 4,
    results: [
      {
        test_id: "health",
        name: "GET /health",
        passed: true,
        status_code: 200,
      },
      {
        test_id: "sessions",
        name: "GET /api/sessions",
        passed: true,
        status_code: 200,
      },
      {
        test_id: "detail",
        name: "会话详情查询",
        passed: false,
        skipped: true,
        skip_reason: "列表为空，未取得可用 ID",
      },
    ],
  },
  code_review: {
    scan_status: "failed",
    counts: { high: 0, medium: 1, low: 1 },
    findings: [
      {
        finding_id: "f1",
        severity: "medium",
        message: "外部请求未设置超时",
        file: "backend/client.py",
        line: 48,
        source: "semgrep",
        rule_id: "http-timeout",
        suggestion: "设置有界超时",
      },
      {
        finding_id: "f2",
        severity: "low",
        message: "异常处理信息不足",
        file: "backend/main.py",
        line: 126,
        source: "deterministic",
      },
    ],
  },
  trusted_evidence: { state: "verified" },
  report_export: {
    status: "passed",
    markdown: ".audit-harness/reports/design-task/report.md",
  },
  execution: { cleanup: { status: "passed" } },
  completed_at: "2026-11-10T06:33:22Z",
};
const events = {
  events: [
    { timestamp: "2026-11-10T06:32:42Z", message: "开始接口验收" },
    { timestamp: "2026-11-10T06:32:36Z", message: "项目检查完成" },
  ],
  truncated: false,
  status: "running",
};
async function mock(page: Page, done = false) {
  await page.clock.setFixedTime(new Date("2026-11-10T06:32:42Z"));
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let data: unknown;
    if (path === "/api/v1/local/session") data = { csrf_token: "csrf" };
    else if (path.endsWith("/cancel"))
      data = { cancel_requested: true, status: "running" };
    else if (path.includes("/artifacts/"))
      data = {
        artifact_type: "report_markdown",
        path: "/registered/report.md",
        content:
          "# 审计报告\n\n<script>window.__injected=1</script>\n\n[危险链接](javascript:alert(1))\n\n结果来自本次任务。",
      };
    else if (path.endsWith("/artifacts"))
      data = {
        artifacts: [
          { artifact_type: "report_markdown", path: "report.md", metadata: {} },
          { artifact_type: "report_json", path: "report.json", metadata: {} },
        ],
      };
    else if (path.endsWith("/report")) data = report;
    else if (path.endsWith("/events")) data = events;
    else if (path === "/api/v1/projects")
      data = { items: [{ project_id: "p", name: "Harnessprd" }], total: 1 };
    else if (path === "/api/v1/audits")
      data = {
        items: [
          { ...baseJob, gate_status: null },
          {
            ...completeJob,
            audit_id: "finished-task",
            gate_status: "inconclusive",
          },
          {
            ...completeJob,
            audit_id: "passed-task",
            project_name: "sample-api",
            gate_status: "pass",
          },
        ],
        total: 3,
      };
    else data = done ? completeJob : baseJob;
    await route.fulfill({ json: { code: 0, data } });
  });
}

test("真实 CLI 任务自动打开、刷新和报告联动", async ({ page }) => {
  test.skip(!auditId, "由验收脚本提供一个真实任务");
  const invitation = fs.readFileSync(
    process.env.WORKBENCH_INVITE_FILE!,
    "utf8",
  );
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(invitation);
  await expect(page).toHaveURL(new RegExp("/ui/audits/" + auditId));
  await expect(
    page.getByRole("heading", { name: "Workbench sample" }),
  ).toBeVisible();
  await page.screenshot({ path: output + "/real-opened.png", fullPage: true });
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Workbench sample" }),
  ).toBeVisible();
  await expect(page.getByText(/自动刷新已停止/)).toBeVisible({
    timeout: 90000,
  });
  await page.screenshot({
    path: output + "/real-completed.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "查看完整报告", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "下载当前文件" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toContain("report_markdown");
  await page.getByRole("button", { name: "关闭对话框" }).click();
  await page.getByRole("link", { name: "返回任务列表" }).click();
  await expect(
    page.getByRole("link", { name: "Workbench sample" }),
  ).toBeVisible();
  await page.screenshot({ path: output + "/real-list.png", fullPage: true });
  expect(errors).toEqual([]);
});

test("任务列表的筛选与视觉布局", async ({ page }) => {
  await mock(page);
  await page.goto("/ui");
  await expect(page.getByRole("link", { name: "Harnessprd" })).toHaveCount(2);
  await page.getByLabel("项目筛选").selectOption("p");
  await expect(page).toHaveURL(/project=p/);
  await page.screenshot({ path: output + "/list.png", fullPage: true });
});

test("审计中展示真实阶段和取消确认", async ({ page }) => {
  let cancels = 0;
  await mock(page);
  page.on("request", (r) => {
    if (r.url().endsWith("/cancel")) cancels++;
  });
  await page.goto("/ui/audits/design-task");
  await expect(page.getByText("结果尚未取得")).toBeVisible();
  await page.screenshot({ path: output + "/running.png", fullPage: true });
  await page.getByRole("button", { name: "取消审计", exact: true }).click();
  await page.getByRole("button", { name: "继续审计" }).click();
  expect(cancels).toBe(0);
  await page.getByRole("button", { name: "取消审计", exact: true }).click();
  await page.getByRole("button", { name: "确认取消", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "正在取消 / 清理" }),
  ).toBeDisabled();
  expect(cancels).toBe(1);
});

test("已结束结果、报告安全渲染和无额外轮询", async ({ page }) => {
  await mock(page, true);
  let reads = 0;
  page.on("request", (r) => {
    if (r.url().endsWith("/design-task")) reads++;
  });
  await page.goto("/ui/audits/design-task");
  await expect(page.getByText("缺少可比较的审计基线")).toBeVisible();
  await page.screenshot({ path: output + "/completed.png", fullPage: true });
  const before = reads;
  await page.waitForTimeout(2200);
  expect(reads).toBe(before);
  await page.getByRole("button", { name: "查看完整报告", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  expect(await page.evaluate(() => (window as any).__injected)).toBeUndefined();
  expect(await page.locator('dialog a[href^="javascript:"]').count()).toBe(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
});

test("会话失效后停止请求并给出重新连接命令", async ({ page }) => {
  await page.route("**/api/v1/**", (r) =>
    r.fulfill({
      status: 401,
      json: { code: 401, msg: "local credential is required" },
    }),
  );
  await page.goto("/ui/audits/design-task");
  await expect(
    page.getByRole("heading", { name: "本地连接已失效" }),
  ).toBeVisible();
  await expect(
    page.getByText("audit-harness ui --audit-id design-task"),
  ).toBeVisible();
});

test("小窗口仍可阅读详情", async ({ page }) => {
  await mock(page, true);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/ui/audits/design-task");
  await expect(page.getByRole("heading", { name: "Harnessprd" })).toBeVisible();
  await page.screenshot({ path: output + "/mobile.png", fullPage: true });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});
