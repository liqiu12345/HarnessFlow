import type { Job, Section } from "./api";
export const terminal = new Set([
  "passed",
  "failed",
  "error",
  "cancelled",
  "timed_out",
  "interrupted",
]);
export const stateNames: Record<string, string> = {
  queued: "等待执行",
  running: "进行中",
  retrying: "恢复中",
  passed: "已完成",
  failed: "已完成",
  error: "执行出错",
  cancelled: "已取消",
  timed_out: "执行超时",
  interrupted: "已中断",
  skipped: "未执行",
  not_executed: "未执行",
  pending: "未开始",
};
export const scopeNames: Record<string, string> = {
  full: "全量",
  commit: "增量 · 提交范围",
  worktree: "增量 · 工作区",
  branch: "增量 · 分支比较",
};
export const stageNames: Record<string, string> = {
  dependencies: "准备依赖",
  suite: "准备验收套件",
  review: "代码审查",
  acceptance: "接口验收",
  queued: "等待 Worker",
  claimed: "任务已领取",
  workspace: "准备代码输入",
  prepare: "准备审计",
  preparing: "准备审计",
  dependency: "准备依赖",
  checks: "项目检查",
  api_acceptance: "接口验收",
  code_review: "代码审查",
  report: "整理报告",
  cleanup: "资源清理",
  finished: "执行结束",
  complete: "执行结束",
  completed: "执行结束",
};
export function stable(job: Job) {
  const execution = job.summary?.execution || {};
  return (
    terminal.has(job.status) &&
    !(
      job.summary?.analysis_narrative?.status === "pending" &&
      Date.now() - Date.parse(job.summary.analysis_narrative.started_at || "") <
        45000
    ) &&
    !execution.worker_id &&
    (!execution.execution_id ||
      ["passed", "failed"].includes(execution.cleanup?.status))
  );
}
const unfinished = new Set(["cancelled", "timed_out", "interrupted", "error"]);

const verdictColors: Record<string, string> = {
  通过: "green",
  未通过: "red",
  还不能通过: "amber",
  审计未完成: "gray",
};

/** Saved check conclusion. Model suggestions do not choose this label. */
export function savedConclusion(verdict?: string | null) {
  const color = verdict ? verdictColors[verdict] : undefined;
  return color && verdict ? { label: verdict, color } : null;
}

/** Same four labels as the detail-page conclusion. */
export function deliveryConclusion(status: string, gate?: string | null) {
  if (!gate) return null;
  if (gate === "pass") return { label: "通过", color: "green" };
  if (gate === "fail" && unfinished.has(status))
    return { label: "审计未完成", color: "gray" };
  if (gate === "fail") return { label: "未通过", color: "red" };
  return { label: "还不能通过", color: "amber" };
}

export function gateName(status?: string) {
  return (
    (
      { pass: "通过", fail: "未通过", inconclusive: "无法判断" } as Record<
        string,
        string
      >
    )[status || ""] || "尚未形成"
  );
}
export function tone(status?: string) {
  return status === "pass" || status === "verified"
    ? "green"
    : status === "fail" || status === "error"
      ? "red"
      : status === "inconclusive" || status === "skipped"
        ? "amber"
        : ["running", "retrying", "queued"].includes(status || "")
          ? "blue"
          : "gray";
}
export function date(value?: string) {
  if (!value) return "—";
  const d = new Date(
    value.endsWith("Z") || /[+-]\d\d:\d\d$/.test(value) ? value : value + "Z",
  );
  return Number.isNaN(d.getTime())
    ? value
    : d.toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });
}
export function duration(from?: string, to?: string) {
  if (!from) return "—";
  const parse = (s: string) =>
    Date.parse(s.endsWith("Z") || /[+-]\d\d:\d\d$/.test(s) ? s : s + "Z");
  const seconds = Math.max(
    0,
    Math.round(((to ? parse(to) : Date.now()) - parse(from)) / 1000),
  );
  if (!Number.isFinite(seconds)) return "—";
  return seconds < 60
    ? `${seconds} 秒`
    : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}
export function version(manifest: Section) {
  const short = (s?: string) => s?.slice(0, 8) || "未知";
  if (manifest.scope === "commit")
    return `${short(manifest.start_commit)}（含）→ ${short(manifest.head)}`;
  if (manifest.scope === "worktree")
    return `${short(manifest.head)} → 提交时工作区`;
  if (manifest.scope === "branch")
    return `${short(manifest.base_commit)} → ${short(manifest.head)}`;
  return short(manifest.head);
}
