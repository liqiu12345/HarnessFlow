import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TaskList } from "../src/TaskList";
import { TaskDetail } from "../src/TaskDetail";
import { api, ApiError, type Job } from "../src/api";
import { stable, version } from "../src/model";
import { usePolling } from "../src/usePolling";

function response(data: unknown, status = 200) {
  return Promise.resolve({
    ok: status < 400,
    status,
    json: async () => ({
      code: status < 400 ? 0 : status,
      data,
      msg: "本地连接失效",
    }),
  } as Response);
}
const job = {
  audit_id: "task-1",
  project_name: "Harnessprd",
  audit_mode: "change",
  source_scope: "commit",
  status: "running",
  created_at: "2026-11-10T06:32:00Z",
  updated_at: "2026-11-10T06:32:42Z",
  input_manifest: {
    scope: "commit",
    start_commit: "abcd123456",
    head: "def123456",
  },
  summary: {
    execution: {
      execution_id: "exec",
      stage: "acceptance",
      worker_id: "worker",
      cleanup: {},
    },
  },
  steps: [],
} satisfies Job;
function detailFetch(done = false) {
  return vi.fn((url: RequestInfo | URL, options?: RequestInit) => {
    const path = String(url);
    if (path.endsWith("/session"))
      return response({ csrf_token: "csrf-value" });
    if (path.endsWith("/cancel"))
      return response({ status: "running", cancel_requested: true });
    if (path.endsWith("/events"))
      return response({
        events: [
          {
            event: "phase",
            stage: "acceptance",
            timestamp: "2026-11-10T06:32:42Z",
          },
        ],
        truncated: true,
        status: done ? "passed" : "running",
      });
    if (path.endsWith("/artifacts"))
      return response({
        artifacts: done
          ? [
              {
                artifact_type: "report_markdown",
                path: "/not-a-file-read",
                metadata: {},
              },
            ]
          : [],
      });
    if (path.endsWith("/report"))
      return response({
        audit_id: "task-1",
        quality: {
          gate: {
            status: "inconclusive",
            inconclusive_reasons: ["缺少可比较基线"],
          },
        },
        api_validation: {
          executed: true,
          generated_tests: 10,
          passed_tests: 6,
          failed_tests: 0,
          skipped_tests: 4,
          results: [],
        },
        code_review: { findings: [] },
        execution: { cleanup: { status: "passed" } },
        trusted_evidence: { state: "verified" },
        report_export: {
          status: "passed",
          markdown: ".audit-harness/reports/task-1/report.md",
        },
      });
    return response(
      done
        ? {
            ...job,
            status: "passed",
            summary: {
              execution: {
                execution_id: "exec",
                worker_id: null,
                cleanup: { status: "passed" },
              },
              report_export: { status: "passed" },
            },
          }
        : job,
    );
  });
}

describe("range and lifecycle", () => {
  it("shows the inclusive start, not its comparison parent", () => {
    expect(
      version({
        scope: "commit",
        start_commit: "START123456",
        base_commit: "PARENT12345",
        head: "HEAD123456",
      }),
    ).toBe("START123（含）→ HEAD1234");
  });
  it("waits for worker release and cleanup", () => {
    expect(stable({ ...job, status: "passed" })).toBe(false);
    expect(
      stable({
        ...job,
        status: "passed",
        summary: {
          execution: { execution_id: "x", cleanup: { status: "failed" } },
        },
      }),
    ).toBe(true);
  });
  it("polls serially, stops when finished and aborts on unmount", async () => {
    vi.useFakeTimers();
    let release!: (value: number) => void;
    const load = vi.fn(
      (_signal: AbortSignal) =>
        new Promise<number>((r) => {
          release = r;
        }),
    );
    const { result, unmount } = renderHook(() =>
      usePolling("task", load, (n) => n < 2),
    );
    await act(async () => vi.advanceTimersByTime(6000));
    expect(load).toHaveBeenCalledTimes(1);
    await act(async () => release(2));
    await act(async () => vi.advanceTimersByTime(6000));
    expect(load).toHaveBeenCalledTimes(1);
    expect(result.current.data).toBe(2);
    unmount();
    expect(load.mock.calls[0][0].aborted).toBe(true);
  });
  it("ignores a late response from the previous task", async () => {
    let resolveOld!: (n: string) => void;
    const { result, rerender } = renderHook(
      ({ id }) =>
        usePolling(
          id,
          () =>
            id === "old"
              ? new Promise<string>((r) => {
                  resolveOld = r;
                })
              : Promise.resolve("new-result"),
          () => false,
        ),
      { initialProps: { id: "old" } },
    );
    rerender({ id: "new" });
    await waitFor(() => expect(result.current.data).toBe("new-result"));
    await act(async () => resolveOld("old-result"));
    expect(result.current.data).toBe("new-result");
  });
});

describe("task pages", () => {
  it("loads project filters and preserves a fixed task link", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: RequestInfo | URL) =>
        response(
          String(url).includes("/projects?")
            ? { items: [{ project_id: "p", name: "Harnessprd" }], total: 1 }
            : { items: [{ ...job, gate_status: null }], total: 1 },
        ),
      ),
    );
    render(<TaskList />);
    const link = await screen.findByRole("link", { name: "Harnessprd" });
    expect(link.getAttribute("href")).toBe("/ui/audits/task-1");
    fireEvent.change(screen.getByLabelText("项目筛选"), {
      target: { value: "p" },
    });
    await waitFor(() =>
      expect(String(vi.mocked(fetch).mock.calls.at(-1)?.[0])).toContain(
        "project_id=p",
      ),
    );
  });
  it("uses the same conclusion labels as the task detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: RequestInfo | URL) =>
        response(
          String(url).includes("/projects?")
            ? { items: [], total: 0 }
            : {
                items: [
                  {
                    ...job,
                    audit_id: "task-1",
                    status: "passed",
                    gate_status: "inconclusive",
                  },
                  {
                    ...job,
                    audit_id: "task-2",
                    status: "passed",
                    gate_status: "pass",
                  },
                  {
                    ...job,
                    audit_id: "task-3",
                    status: "failed",
                    gate_status: "fail",
                  },
                  {
                    ...job,
                    audit_id: "task-4",
                    status: "error",
                    gate_status: "fail",
                  },
                ],
                total: 4,
              },
        ),
      ),
    );
    render(<TaskList />);
    expect(await screen.findByText("还不能通过")).toBeTruthy();
    expect(screen.getByText("通过")).toBeTruthy();
    expect(screen.getByText("未通过")).toBeTruthy();
    expect(screen.getByText("审计未完成")).toBeTruthy();
    expect(screen.queryByText("无法判断")).toBeNull();
    expect(screen.queryByText("未记录结论")).toBeNull();
  });
  it("shows a saved conclusion when the gate field was never stored", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: RequestInfo | URL) =>
        String(url).endsWith("/projects?limit=100&offset=0")
          ? response({ items: [], total: 0 })
          : response({
              items: [
                {
                  ...job,
                  audit_id: "task-1",
                  status: "passed",
                  gate_status: null,
                  delivery_verdict: "还不能通过",
                },
              ],
              total: 1,
            }),
      ),
    );
    render(<TaskList />);
    expect(await screen.findByText("还不能通过")).toBeTruthy();
    expect(screen.queryByText("未记录结论")).toBeNull();
  });
  it("marks only the pinned audit in the task list", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((url: RequestInfo | URL) =>
        response(
          String(url).includes("/projects?")
            ? { items: [{ project_id: "p", name: "Harnessprd" }], total: 1 }
            : {
                items: [
                  {
                    ...job,
                    audit_id: "task-1",
                    project_id: "p",
                    baseline_audit_id: "task-1",
                    gate_status: null,
                  },
                  {
                    ...job,
                    audit_id: "task-2",
                    project_id: "p",
                    gate_status: null,
                  },
                ],
                total: 2,
              },
        ),
      ),
    );
    render(<TaskList />);
    await screen.findAllByRole("link", { name: "Harnessprd" });
    expect(screen.getAllByText("当前基线")).toHaveLength(1);
  });
  it("shows pending results without a fabricated percentage", async () => {
    vi.stubGlobal("fetch", detailFetch());
    render(<TaskDetail id="task-1" />);
    await screen.findByText("结果尚未取得");
    expect(screen.queryByText(/\d+%/)).toBeNull();
    expect(screen.getByText(/仅展示最近事件/)).toBeTruthy();
  });
  it("distinguishes completion from an inconclusive gate and exposes report", async () => {
    vi.stubGlobal("fetch", detailFetch(true));
    render(<TaskDetail id="task-1" />);
    await screen.findByText("无法判断");
    expect(screen.getAllByText("无法判断").length).toBeGreaterThan(0);
    expect(screen.getByText("4")).toBeTruthy();
    expect(
      screen
        .getByRole("button", { name: "查看完整报告" })
        .hasAttribute("disabled"),
    ).toBe(false);
    expect(screen.getByText(/自动刷新已停止/)).toBeTruthy();
  });
  it("submits cancellation once and includes CSRF", async () => {
    const fetcher = detailFetch();
    vi.stubGlobal("fetch", fetcher);
    render(<TaskDetail id="task-1" />);
    fireEvent.click(await screen.findByRole("button", { name: "取消审计" }));
    fireEvent.click(screen.getByRole("button", { name: "确认取消" }));
    await waitFor(() =>
      expect(
        fetcher.mock.calls.filter(([u]) => String(u).endsWith("/cancel"))
          .length,
      ).toBe(1),
    );
    const options = fetcher.mock.calls.find(([u]) =>
      String(u).endsWith("/cancel"),
    )![1]!;
    expect(new Headers(options.headers).get("X-CSRF-Token")).toBe("csrf-value");
  });
});

it("pins a finished full audit and marks that row as the baseline", async () => {
  const fetcher = vi.fn((url: RequestInfo | URL, options?: RequestInit) => {
    const path = String(url);
    if (path.endsWith("/session"))
      return response({ csrf_token: "csrf-value" });
    if (path.endsWith("/events"))
      return response({ events: [], truncated: false, status: "passed" });
    if (path.endsWith("/artifacts")) return response({ artifacts: [] });
    if (path.endsWith("/report"))
      return response({
        code_review: { scan_status: "success", findings: [] },
        report_export: { status: "passed" },
        execution: { cleanup: { status: "passed" } },
      });
    if (path.endsWith("/baseline")) {
      expect(options?.method).toBe("POST");
      expect(JSON.parse(String(options?.body))).toEqual({ audit_id: "task-1" });
      expect(new Headers(options?.headers).get("X-CSRF-Token")).toBe(
        "csrf-value",
      );
      return response({
        project_id: "p",
        name: "Harnessprd",
        baseline_audit_id: "task-1",
      });
    }
    if (path.includes("/projects/p"))
      return response({
        project_id: "p",
        name: "Harnessprd",
        baseline_audit_id: null,
      });
    return response({
      ...job,
      project_id: "p",
      audit_mode: "full",
      status: "passed",
      summary: {
        code_review: { scan_status: "success" },
        execution: { execution_id: "exec", cleanup: { status: "passed" } },
        report_export: { status: "passed" },
      },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  render(<TaskDetail id="task-1" />);
  fireEvent.click(await screen.findByRole("button", { name: "设为基线" }));
  expect(await screen.findByText("当前基线")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "设为基线" })).toBeNull();
  expect(screen.getByText("已设为基线。下一次审计会和这次比较。")).toBeTruthy();
});

it("signals expired sessions without automatic unauthenticated retries", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => response(null, 401)),
  );
  const expired = vi.fn();
  window.addEventListener("session-expired", expired);
  await expect(api("/api/v1/audits")).rejects.toBeInstanceOf(ApiError);
  expect(expired).toHaveBeenCalledTimes(1);
  window.removeEventListener("session-expired", expired);
});

it("shows actionable fallback and hides empty analysis/internal notices", async () => {
  const original = detailFetch(true);
  vi.stubGlobal(
    "fetch",
    async (url: RequestInfo | URL, options?: RequestInit) => {
      const result = await original(url, options);
      if (!String(url).endsWith("/report")) return result;
      const body = await result.json();
      body.data.quality.readable = {
        verdict: "还不能通过",
        decision: "supplement",
        overview: "接口部分未执行",
        limits: ["已有环境版本尚未核验，接口结果仅对应所填地址。"],
      };
      body.data.quality.analysis = {
        status: "stale",
        note: "事实已变化，旧分析已撤下；以当前检查结果为准。",
        priorities: [],
      };
      body.data.analysis = { metadata: {}, suggestions: [] };
      return response(body.data);
    },
  );
  render(<TaskDetail id="task-1" />);
  expect(await screen.findByText("下一步建议")).toBeTruthy();
  expect(
    screen.getByText(/为 4 个未执行的查询用例准备可用测试数据/),
  ).toBeTruthy();
  expect(screen.queryByText("测试充分性与增量影响")).toBeNull();
  expect(screen.queryByText("补测建议尚未应用。")).toBeNull();
  expect(
    screen.queryByText("事实已变化，旧分析已撤下；以当前检查结果为准。"),
  ).toBeNull();
  const scope = screen.getByText("验证范围与说明").closest("details")!;
  expect(scope.open).toBe(false);
});

it("keeps the AI advice area when a valid narrative exists", async () => {
  const original = detailFetch(true);
  vi.stubGlobal(
    "fetch",
    async (url: RequestInfo | URL, options?: RequestInit) => {
      const result = await original(url, options);
      if (!String(url).endsWith("/report")) return result;
      const body = await result.json();
      body.data.quality.analysis = {
        status: "completed",
        priorities: [{ action: "为详情查询准备稳定的测试数据。", sources: [] }],
      };
      return response(body.data);
    },
  );
  render(<TaskDetail id="task-1" />);
  expect(await screen.findByText("AI 建议")).toBeTruthy();
  expect(screen.getByText("为详情查询准备稳定的测试数据。")).toBeTruthy();
  expect(screen.queryByText("下一步建议")).toBeNull();
});

it.each([
  ["completed", "completed", [], "本次未生成后续建议"],
  ["skipped", "completed", [], "本次已跳过补测分析"],
  ["unavailable", "completed", [], "补测分析暂不可用"],
  [
    "completed",
    "unavailable",
    [{ behavior: "详情查询", gap: "缺少 404 断言" }],
    "待核查 · 暂未生成",
  ],
] as const)(
  "renders independent advice states (%s, %s)",
  async (review, narrative, suggestions, message) => {
    const original = detailFetch(true);
    vi.stubGlobal(
      "fetch",
      async (url: RequestInfo | URL, options?: RequestInit) => {
        const result = await original(url, options);
        if (!String(url).endsWith("/report")) return result;
        const { data } = await result.json();
        data.analysis = { status: review, suggestions };
        data.quality.analysis = { status: narrative, priorities: [] };
        return response(data);
      },
    );
    render(<TaskDetail id="task-1" />);
    expect(await screen.findByText(message)).toBeTruthy();
    expect(Boolean(screen.queryByText(/^待补测 ·/))).toBe(
      Boolean(suggestions.length),
    );
  },
);
