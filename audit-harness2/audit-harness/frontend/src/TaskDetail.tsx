import { useEffect, useRef, useState, type ReactNode } from "react";
import { ReportMarkdown } from "./ReportMarkdown";
import {
  api,
  type Artifact,
  type Content,
  type EventData,
  type Job,
  type Report,
  type Section,
} from "./api";
import { Badge, ErrorNotice, Message, Panel, State } from "./components";
import {
  date,
  duration,
  gateName,
  scopeNames,
  stable,
  stageNames,
  stateNames,
  terminal,
  version,
} from "./model";
import { usePolling } from "./usePolling";

type Detail = {
  job: Job;
  events: EventData;
  eventError: string;
  report: Report | null;
  artifacts: Artifact[];
  reportError: string;
  final: boolean;
};
function Modal({
  title,
  children,
  onClose,
  className = "",
}: {
  title: string;
  className?: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={`dialog native-dialog ${className}`}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      <div className="dialog-header">
        <h2>{title}</h2>
        <button onClick={onClose} aria-label="关闭对话框">
          关闭
        </button>
      </div>
      <div className="dialog-content">{children}</div>
    </dialog>
  );
}
function saveContent(content: string, type: string, id: string) {
  const ext = type.endsWith("json")
    ? "json"
    : type.endsWith("markdown")
      ? "md"
      : "txt";
  const url = URL.createObjectURL(
    new Blob([content], {
      type:
        ext === "json"
          ? "application/json;charset=utf-8"
          : "text/plain;charset=utf-8",
    }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = `${id}-${type}.${ext}`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function ArtifactViewer({
  id,
  type,
  onClose,
}: {
  id: string;
  type: string;
  onClose: () => void;
}) {
  const [content, setContent] = useState<Content | null>(null),
    [error, setError] = useState("");
  useEffect(() => {
    const c = new AbortController();
    void api<Content>(
      `/api/v1/audits/${id}/artifacts/${encodeURIComponent(type)}`,
      { signal: c.signal },
    )
      .then(setContent)
      .catch((e) => {
        if (!c.signal.aborted)
          setError(e instanceof Error ? e.message : "产物无法读取");
      });
    return () => c.abort();
  }, [id, type]);
  return (
    <Modal
      className={type.endsWith("markdown") ? "report-dialog" : ""}
      title={type === "report_markdown" ? "完整审计报告" : "查看产物 · " + type}
      onClose={onClose}
    >
      {error ? (
        <Message>{error}</Message>
      ) : !content ? (
        <Message>正在读取本次产物…</Message>
      ) : (
        <>
          <div className="panel-actions">
            <button onClick={() => saveContent(content.content, type, id)}>
              下载当前文件
            </button>
            <span className="muted small">来自本次任务的已登记产物</span>
          </div>
          {type.endsWith("markdown") ? (
            <ReportMarkdown content={content.content} />
          ) : (
            <pre className="raw-content">{content.content}</pre>
          )}
        </>
      )}
    </Modal>
  );
}
type TestRequest = {
  id: string;
  method: string;
  path: string;
  use?: Record<string, string>;
};

function TestRows({
  results,
  requests,
}: {
  results: Section[];
  requests: Map<string, TestRequest>;
}) {
  return (
    <div className="table-scroll">
      <table className="mini-table">
        <thead>
          <tr>
            <th>接口 / 用例</th>
            <th>结果</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {results.map((r, i) => {
            const request = requests.get(r.test_id);
            return (
              <tr key={r.test_id || i}>
                <td>
                  {r.name || r.test_id || "验收用例"}
                  {request && (
                    <div className="test-request muted small">
                      <code>
                        {request.method} {request.use?.path || request.path}
                      </code>
                    </div>
                  )}
                </td>
                <td>
                  <Badge
                    color={r.skipped ? "amber" : r.passed ? "green" : "red"}
                  >
                    {r.skipped ? "未执行" : r.passed ? "通过" : "失败"}
                  </Badge>
                </td>
                <td>
                  {r.skip_reason ||
                    (r.failures?.length
                      ? r.failures
                          .map((x: unknown) =>
                            typeof x === "string" ? x : JSON.stringify(x),
                          )
                          .join("；")
                      : r.status_code
                        ? `HTTP ${r.status_code}，响应断言${r.passed ? "符合预期" : "未通过"}`
                        : "详情见执行记录")}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
function Findings({ findings }: { findings: Section[] }) {
  return (
    <>
      {findings.map((f, i) => (
        <div className="issue" key={f.finding_id || i}>
          <Badge
            color={
              f.severity === "high"
                ? "red"
                : f.severity === "medium"
                  ? "amber"
                  : "gray"
            }
          >
            {{ high: "高危", medium: "中危", low: "低危" }[
              f.severity as "high" | "medium" | "low"
            ] ||
              f.severity ||
              "未知"}
          </Badge>
          <div className="issue-main">
            <strong>{f.message || "代码问题"}</strong>
            <p className="mono">
              {f.file || "位置未知"}
              {f.line ? ":" + f.line : ""}
            </p>
            <details>
              <summary className="small">查看依据与建议</summary>
              <p>{f.suggestion || "暂无补充建议"}</p>
              {f.evidence && <pre className="raw-content">{f.evidence}</pre>}
              <p>
                来源：{f.source || "未记录"} · {f.rule_id || "规则未记录"}
              </p>
            </details>
          </div>
        </div>
      ))}
    </>
  );
}
function Events({ events, error }: { events: EventData; error: string }) {
  const names: Record<string, string> = {
    execution_started: "开始执行",
    stage_changed: "阶段更新",
    execution_finished: "执行结束",
    cleanup_finished: "清理结束",
    recovery_attempt: "恢复尝试",
    cancel_requested: "收到取消请求",
  };
  return (
    <>
      {error && <p className="red-text small">执行记录暂不可用：{error}</p>}
      {!events.events.length ? (
        <p className="muted small">暂无执行事件记录</p>
      ) : (
        <ol className="events">
          {Array.from(
            new Map(events.events.map((e) => [JSON.stringify(e), e])).values(),
          )
            .slice()
            .reverse()
            .map((event, i) => (
              <li className="event" key={JSON.stringify(event) + i}>
                <i />
                <time className="mono muted">
                  {date(event.at || event.timestamp || event.time)}
                </time>
                <div className="event-body">
                  <span>
                    {event.message ||
                      names[event.event] ||
                      stageNames[event.stage] ||
                      event.event ||
                      event.type ||
                      "执行记录"}
                  </span>
                  <details>
                    <summary className="small muted">记录详情</summary>
                    <pre className="event-json">
                      {JSON.stringify(event, null, 2)}
                    </pre>
                  </details>
                </div>
              </li>
            ))}
        </ol>
      )}
      {events.truncated && (
        <p className="footnote">
          仅展示最近事件，更早内容请查看已登记的执行记录。
        </p>
      )}
    </>
  );
}
function Count({ value, tone }: { value: number; tone: string }) {
  return <strong className={tone ? tone + "-text" : ""}>{value}</strong>;
}

function ConclusionCounts({ readable }: { readable: Section }) {
  const counts = readable.counts;
  if (!counts) {
    return readable.overview ? (
      <p className="conclusion-line">{readable.overview}</p>
    ) : null;
  }
  return (
    <p className="conclusion-line">
      {counts.api_executed ? (
        <>
          接口 <Count value={counts.api_total} tone="" /> 项：通过{" "}
          <Count value={counts.passed} tone="green" />
          ，未执行 <Count value={counts.skipped} tone="amber" />
          ，失败 <Count value={counts.failed} tone="red" />。
        </>
      ) : (
        "接口验收尚未执行。"
      )}
      {counts.scan === "success" ? (
        <>
          代码审查已完成：阻断级{" "}
          <Count value={counts.high} tone={counts.high ? "red" : "green"} />
          ，中危 <Count value={counts.medium} tone="amber" />
          ，低危 <Count value={counts.low} tone="" />。
        </>
      ) : counts.scan ? (
        "代码审查未完成。"
      ) : (
        "本次没有代码审查结果。"
      )}
      {readable.runtime || ""}
    </p>
  );
}

function AdviceGroup({
  title,
  items,
  note,
  open = false,
}: {
  title: string;
  items: { title: string; description?: string; evidence: string[] }[];
  note?: string;
  open?: boolean;
}) {
  return (
    <details className="advice-group" open={open}>
      <summary>
        {title} · {items.length} 项
      </summary>
      {note && <p className="advice-note">{note}</p>}
      <ol>
        {items.map((item, index) => (
          <li key={index}>
            <span className="suggestion-index" aria-hidden="true">
              {index + 1}
            </span>
            <div>
              <p>{item.title}</p>
              {item.description && (
                <p className="advice-description">{item.description}</p>
              )}
              {item.evidence.length > 0 && (
                <details className="advice-evidence">
                  <summary>查看建议依据</summary>
                  {item.evidence.map((text, i) => (
                    <p key={i}>{text}</p>
                  ))}
                </details>
              )}
            </div>
          </li>
        ))}
      </ol>
    </details>
  );
}

export function TaskDetail({ id }: { id: string }) {
  const cache = useRef<{
    marker: string;
    report: Report | null;
    artifacts: Artifact[];
  }>({ marker: "", report: null, artifacts: [] });
  const [view, setView] = useState<string | null>(null),
    [showTests, setShowTests] = useState(false),
    [showFindings, setShowFindings] = useState(false);
  const [cancelConfirm, setCancelConfirm] = useState(false),
    [cancelling, setCancelling] = useState(false),
    [cancelAccepted, setCancelAccepted] = useState(false),
    [actionError, setActionError] = useState(""),
    [copyNote, setCopyNote] = useState(""),
    [baselineId, setBaselineId] = useState<string | null>(null),
    [baselineBusy, setBaselineBusy] = useState(false);
  const detail = usePolling(
    id,
    async (signal) => {
      const [statusResult, eventResult] = await Promise.allSettled([
        api<Job>(`/api/v1/audits/${id}`, { signal }),
        api<EventData>(`/api/v1/audits/${id}/events`, { signal }),
      ]);
      if (statusResult.status === "rejected") throw statusResult.reason;
      const job = statusResult.value;
      let final = stable(job);
      const marker = final
        ? "final"
        : terminal.has(job.status)
          ? "finishing"
          : job.summary?.api_validation?.executed
            ? "results"
            : "";
      let reportError = "";
      if (marker && cache.current.marker !== marker) {
        const [report, artifacts] = await Promise.allSettled([
          api<Report>(`/api/v1/audits/${id}/report`, { signal }),
          api<{ artifacts: Artifact[] }>(`/api/v1/audits/${id}/artifacts`, {
            signal,
          }),
        ]);
        if (report.status === "fulfilled") cache.current.report = report.value;
        else reportError = "报告暂不可用，请稍后重新获取。";
        if (artifacts.status === "fulfilled")
          cache.current.artifacts = artifacts.value.artifacts;
        else reportError += " 产物列表暂不可用。";
        cache.current.marker = marker;
      }
      return {
        job,
        final,
        report: cache.current.report,
        artifacts: cache.current.artifacts,
        reportError,
        events:
          eventResult.status === "fulfilled"
            ? eventResult.value
            : { events: [], truncated: false, status: job.status },
        eventError: eventResult.status === "rejected" ? "无法读取最近事件" : "",
      } satisfies Detail;
    },
    (data) => !data.final,
  );
  const projectId = detail.data?.job.project_id;
  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    void api<{ baseline_audit_id?: string | null }>(
      `/api/v1/projects/${projectId}`,
      { signal: controller.signal },
    )
      .then((project) => {
        if (!controller.signal.aborted)
          setBaselineId(project.baseline_audit_id || null);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [projectId]);
  const [requests, setRequests] = useState(new Map<string, TestRequest>());
  const hasSuite = detail.data?.artifacts.some(
    (artifact) => artifact.artifact_type === "acceptance_suite_json",
  );
  useEffect(() => {
    if (!hasSuite) return;
    const controller = new AbortController();
    void api<Content>(`/api/v1/audits/${id}/artifacts/acceptance_suite_json`, {
      signal: controller.signal,
    })
      .then(({ content }) => {
        const { tests } = JSON.parse(content) as { tests: TestRequest[] };
        if (!controller.signal.aborted)
          setRequests(new Map(tests.map((test) => [test.id, test])));
      })
      .catch(() => {});
    return () => controller.abort();
  }, [id, hasSuite]);
  function refresh() {
    cache.current.marker = "";
    detail.refresh();
  }
  const data = detail.data;
  async function cancel() {
    if (cancelling || cancelAccepted) return;
    setCancelling(true);
    setActionError("");
    try {
      await api(`/api/v1/audits/${id}/cancel`, { method: "POST", body: "{}" });
      setCancelAccepted(true);
      setCancelConfirm(false);
      refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "取消请求失败");
      setCancelConfirm(false);
    } finally {
      setCancelling(false);
    }
  }
  if (!data)
    return (
      <>
        <a className="breadcrumb" href="/ui">
          ‹ 返回任务列表
        </a>
        <ErrorNotice error={detail.error} retry={refresh} />
        {!detail.error && <Message>正在读取任务…</Message>}
      </>
    );
  const { job, report, final } = data;
  const summary = report || job.summary || {};
  const execution = job.summary?.execution || {};
  const manifest = job.input_manifest || report?.input_manifest || {};
  const gate = summary.quality?.gate || {};
  const readable = summary.quality?.readable || {};
  const analysis = summary.quality?.analysis || {};
  const verdictLabel =
    readable.verdict ||
    (readable.decision === "supplement"
      ? "还不能通过"
      : readable.decision === "incomplete"
        ? "审计未完成"
        : readable.decision === "fail"
          ? "未通过"
          : readable.decision === "pass"
            ? "通过"
            : gateName(gate.status));
  const validAiAdvice =
    analysis.status === "completed"
      ? (analysis.priorities || []).filter(
          (item: Section) =>
            typeof item.action === "string" && item.action.trim(),
        )
      : [];
  const fallbackAdvice: Section[] = [];
  const apiResult = summary.api_validation || {};
  if (apiResult.skipped_tests > 0)
    fallbackAdvice.push({
      action: `为 ${apiResult.skipped_tests} 个未执行的查询用例准备可用测试数据，再重新运行审计。具体用例可在接口验收中查看。`,
    });
  if (apiResult.failed_tests > 0)
    fallbackAdvice.push({
      action: `查看 ${apiResult.failed_tests} 个失败用例的响应与断言，修复对应问题后重新验收。`,
    });
  if (gate.blocking_count > 0)
    fallbackAdvice.push({
      action: "优先处理代码问题中未放行的阻断项，再重新审计。",
    });
  const reviewStatus = report?.analysis?.status;
  const supplementSuggestions: Section[] = report?.analysis?.suggestions || [];

  const results: Section[] = apiResult.executed ? apiResult.results || [] : [];
  const review = summary.code_review || {},
    findings: Section[] = review.findings || [];
  const env = summary.environment?.configuration || summary.environment || {};
  const environment =
    env.mode === "existing"
      ? "已有测试环境"
      : env.provider === "compose"
        ? "Compose 临时环境"
        : env.mode === "temporary"
          ? "单应用临时环境"
          : "未记录";
  const stage =
    stageNames[execution.stage] || execution.stage || "等待阶段记录";
  const artifactTypes = new Set(data.artifacts.map((a) => a.artifact_type));
  const artifactNames: Record<string, string> = {
    report_markdown: "report.md",
    report_json: "report.json",
    acceptance_suite_json: "验收套件",
    execution_events_jsonl: "执行记录",
    acceptance_result_json: "接口结果",
    code_review_result_json: "代码问题",
    environment_result_json: "环境记录",
  };
  const cleanup = execution.cleanup?.status;
  const error = summary.error;
  const canSetBaseline =
    Boolean(job.project_id) &&
    job.audit_mode === "full" &&
    (job.status === "passed" || job.status === "failed") &&
    review.scan_status === "success";
  const isBaseline = baselineId === id;
  async function pinBaseline() {
    if (!job.project_id) return;
    setBaselineBusy(true);
    setActionError("");
    try {
      const project = await api<{ baseline_audit_id?: string | null }>(
        `/api/v1/projects/${job.project_id}/baseline`,
        { method: "POST", body: JSON.stringify({ audit_id: id }) },
      );
      setBaselineId(project.baseline_audit_id || id);
      setCopyNote("已设为基线。下一次审计会和这次比较。");
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "设置基线失败");
    } finally {
      setBaselineBusy(false);
    }
  }
  return (
    <div className="detail-page">
      <a className="breadcrumb" href="/ui">
        ‹ 返回任务列表
      </a>
      <div className="page-title">
        <div>
          <div className="title-line">
            <h1>{job.project_name || "审计任务"}</h1>
            <State status={job.status} />
          </div>
          <p>
            任务 <span className="mono">{id.slice(0, 8)}</span> · 创建于{" "}
            {date(job.created_at)}
          </p>
        </div>
        <div className="actions">
          {!terminal.has(job.status) ? (
            <button
              className="danger"
              disabled={
                cancelling || cancelAccepted || execution.cancel_requested
              }
              onClick={() => setCancelConfirm(true)}
            >
              {cancelAccepted || execution.cancel_requested
                ? "正在取消 / 清理"
                : "取消审计"}
            </button>
          ) : (
            <>
              {isBaseline ? (
                <Badge color="blue">当前基线</Badge>
              ) : (
                canSetBaseline && (
                  <button
                    disabled={baselineBusy}
                    onClick={() => void pinBaseline()}
                  >
                    {baselineBusy ? "正在设置" : "设为基线"}
                  </button>
                )
              )}
              <button
                className="primary"
                disabled={!artifactTypes.has("report_markdown")}
                onClick={() => setView("report_markdown")}
              >
                查看完整报告
              </button>
            </>
          )}
        </div>
      </div>
      {copyNote && (
        <p className="small muted" role="status">
          {copyNote}
        </p>
      )}
      <div className="refresh-line">
        {final
          ? "结果已更新，自动刷新已停止"
          : cancelAccepted || execution.cancel_requested
            ? "取消请求已提交，等待执行停止和清理"
            : "每 2 秒自动更新"}
        {detail.updatedAt &&
          " · 最近 " +
            detail.updatedAt.toLocaleTimeString("zh-CN", {
              hour12: false,
            })}{" "}
        <button className="text-button" onClick={refresh}>
          刷新
        </button>
      </div>
      {terminal.has(job.status) && (
        <section
          className={`conclusion ${readable.decision || gate.status || ""}`}
        >
          <div className="conclusion-head">
            <h2>总体结论</h2>
            <span
              className={`status-pill ${readable.decision || gate.status || ""}`}
            >
              {verdictLabel}
            </span>
          </div>
          <ConclusionCounts readable={readable} />
          {readable.reason && (
            <p className="conclusion-reason">{readable.reason}</p>
          )}
          {error && (
            <p className="error-detail red-text">
              执行错误：{error.message || error.type}
            </p>
          )}
          {!validAiAdvice.length && fallbackAdvice.length > 0 && (
            <div className="suggestions">
              <h3>下一步建议</h3>
              <ol>
                {fallbackAdvice.map((item, index) => (
                  <li key={item.action}>
                    <span className="suggestion-index">{index + 1}</span>
                    {item.action}
                  </li>
                ))}
              </ol>
            </div>
          )}
          {(readable.limits || []).length > 0 && (
            <details className="verification-notes">
              <summary>验证范围与说明</summary>
              <ul>
                {readable.limits.map((item: string) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
      {report && (
        <section className="panel ai-advice">
          <h2>AI 建议</h2>
          {validAiAdvice.length > 0 && (
            <AdviceGroup
              title="待核查"
              open
              items={validAiAdvice.map((item: Section) => ({
                title: item.action,
                evidence: (item.sources || []).map(
                  (id: string) =>
                    (analysis.sources || []).find(
                      (source: Section) => source.id === id,
                    )?.text || id,
                ),
              }))}
            />
          )}
          {analysis.status !== "completed" && (
            <p className="muted">
              待核查 ·{" "}
              {analysis.status === "pending" || !final
                ? "等待生成"
                : "暂未生成"}
            </p>
          )}
          {supplementSuggestions.length > 0 && (
            <AdviceGroup
              title="待补测"
              note={
                report.analysis?.applied
                  ? "已应用可执行提案"
                  : "尚未纳入本次套件"
              }
              items={supplementSuggestions.map((item) => ({
                title: item.behavior,
                description: item.gap,
                evidence: (item.sources || []).map(
                  (id: string) => report.analysis?.sources?.[id] || id,
                ),
              }))}
            />
          )}
          {reviewStatus === "skipped" && (
            <p className="muted">本次已跳过补测分析</p>
          )}
          {reviewStatus === "partial" && (
            <p className="muted">补测分析未完整完成</p>
          )}
          {!supplementSuggestions.length &&
            !["completed", "partial", "skipped"].includes(reviewStatus) && (
              <p className="muted">
                {reviewStatus ? "补测分析暂不可用" : "本次没有补测分析记录"}
              </p>
            )}
          {analysis.status === "completed" &&
            reviewStatus === "completed" &&
            !validAiAdvice.length &&
            !supplementSuggestions.length && (
              <p className="muted">本次未生成后续建议</p>
            )}
        </section>
      )}
      <ErrorNotice
        error={detail.error || actionError || data.reportError}
        retry={refresh}
      />
      <dl className="panel meta">
        <div className="meta-item">
          <dt>审计范围</dt>
          <dd>
            {scopeNames[job.source_scope || ""] ||
              (job.audit_mode === "full" ? "全量" : "增量 · 范围信息不完整")}
          </dd>
        </div>
        <div className="meta-item">
          <dt>代码版本</dt>
          <dd className="mono small">{version(manifest)}</dd>
        </div>
        <div className="meta-item">
          <dt>运行环境</dt>
          <dd>{environment}</dd>
        </div>
        <div className="meta-item">
          <dt>{terminal.has(job.status) ? "执行耗时" : "已耗时"}</dt>
          <dd>
            {duration(
              execution.started_at || job.created_at,
              terminal.has(job.status)
                ? report?.completed_at || job.updated_at
                : undefined,
            )}
          </dd>
        </div>
      </dl>
      {!terminal.has(job.status) && (
        <div className="detail-grid">
          <Panel title="执行过程">
            <div className="phase">
              当前阶段：{stage}
              <span className="muted">仅展示后端已保存的状态</span>
            </div>
            {job.steps.length ? (
              <ol className="steps">
                {job.steps.map((step, i) => (
                  <li className="step" key={step.step_id || i}>
                    <span
                      className={`step-icon ${step.status === "passed" ? "done" : step.status === "running" ? "active" : ""}`}
                    >
                      {step.status === "passed" ? "✓" : ""}
                    </span>
                    <div className="step-content">
                      <strong>
                        {(
                          {
                            api_acceptance: "接口验收",
                            code_review: "代码审查",
                          } as Record<string, string>
                        )[step.name] || step.name}
                      </strong>
                      <p className="small muted">
                        {step.duration_ms != null
                          ? `耗时 ${(step.duration_ms / 1000).toFixed(1)} 秒`
                          : "等待执行记录"}
                      </p>
                    </div>
                    <State status={step.status} />
                  </li>
                ))}
              </ol>
            ) : (
              <div className="pending-results muted">
                任务正在{stage}，暂无独立检查步骤记录。
              </div>
            )}
          </Panel>
          <Panel
            title="执行记录"
            aside={<span className="muted small">最近事件</span>}
            className="event-panel"
          >
            <Events events={data.events} error={data.eventError} />
            <p className="footnote">仅展示后端已记录的事件</p>
          </Panel>
        </div>
      )}
      {(terminal.has(job.status) || apiResult.executed) && (
        <div className="detail-grid">
          <Panel
            title="接口验收"
            aside={
              <span className="muted small">
                {apiResult.generated_tests != null
                  ? `共 ${apiResult.generated_tests} 项`
                  : "尚未取得套件数量"}
              </span>
            }
          >
            {apiResult.executed ? (
              <>
                <div className="stats">
                  <span>
                    <strong className="green-text">
                      {apiResult.passed_tests ?? 0}
                    </strong>
                    通过
                  </span>
                  <span>
                    <strong className="red-text">
                      {apiResult.failed_tests ?? 0}
                    </strong>
                    失败
                  </span>
                  <span>
                    <strong className="amber-text">
                      {apiResult.skipped_tests ?? 0}
                    </strong>
                    未执行
                  </span>
                </div>
                {results.length ? (
                  <TestRows results={results.slice(0, 3)} requests={requests} />
                ) : (
                  <p className="muted">没有逐项结果记录。</p>
                )}
                {results.length > 3 && (
                  <button
                    className="text-button"
                    onClick={() => setShowTests(true)}
                  >
                    查看全部 {results.length} 项 ›
                  </button>
                )}
              </>
            ) : (
              <p className="muted">
                未取得有效接口验收结果，不能据此判断接口通过或失败。
              </p>
            )}
          </Panel>
          <Panel
            title="代码问题"
            aside={
              <span className="muted small">
                {findings.length
                  ? `已记录 ${findings.length} 项`
                  : "暂无问题记录"}
              </span>
            }
          >
            <p className="muted small">
              高危{" "}
              {review.counts?.high ??
                findings.filter((f) => f.severity === "high").length}{" "}
              · 中危{" "}
              {review.counts?.medium ??
                findings.filter((f) => f.severity === "medium").length}{" "}
              · 低危{" "}
              {review.counts?.low ??
                findings.filter((f) => f.severity === "low").length}
            </p>
            {findings.length ? (
              <Findings findings={findings.slice(0, 2)} />
            ) : (
              <p className="pending-results muted">
                {review.scan_status === "success"
                  ? "本次扫描未记录代码问题。"
                  : "尚未取得完整扫描结果。"}
              </p>
            )}
            {review.scan_status && review.scan_status !== "success" && (
              <p className="small muted">扫描未完整完成，以上为已有结果。</p>
            )}
            {findings.length > 2 && (
              <button
                className="text-button"
                onClick={() => setShowFindings(true)}
              >
                查看全部问题 ›
              </button>
            )}
          </Panel>
        </div>
      )}
      {terminal.has(job.status) && (
        <details className="panel collapsed">
          <summary>
            <div>
              <h2>执行与清理</h2>
              <span className="muted small">执行记录、恢复尝试与资源回收</span>
            </div>
            <Badge
              color={
                cleanup === "passed"
                  ? "green"
                  : cleanup === "failed"
                    ? "red"
                    : "gray"
              }
            >
              {cleanup === "passed"
                ? "清理完成"
                : cleanup === "failed"
                  ? "清理失败"
                  : "清理状态待确认"}
              ⌄
            </Badge>
          </summary>
          <div className="collapsed-body">
            <Events events={data.events} error={data.eventError} />
            <h3>检查步骤</h3>
            {job.steps.length ? (
              job.steps.map((step, i) => (
                <div className="step" key={i}>
                  <span className="step-content">{step.name}</span>
                  <State status={step.status} />
                </div>
              ))
            ) : (
              <p className="muted">没有步骤记录</p>
            )}
            <h3>恢复与清理记录</h3>
            <pre className="raw-content">
              {JSON.stringify(
                {
                  recovery: summary.recovery || {},
                  cleanup: execution.cleanup || {},
                },
                null,
                2,
              )}
            </pre>
          </div>
        </details>
      )}
      {!terminal.has(job.status) && !apiResult.executed && (
        <Panel title="结果与证据" aside={<Badge>尚未完整</Badge>}>
          <div className="result-columns">
            <div>
              <h3>交付结论</h3>
              <span className="muted">尚未形成</span>
            </div>
            <div>
              <h3>接口验收</h3>
              <span className="muted">结果尚未取得</span>
            </div>
            <div>
              <h3>详细报告</h3>
              <div className="actions">
                <span className="muted">尚未生成</span>
                <button disabled>查看报告</button>
              </div>
            </div>
          </div>
          <p className="footnote">
            审计结束并完成清理后，此处自动展示最终结论和报告。
          </p>
        </Panel>
      )}
      {(terminal.has(job.status) || data.artifacts.length > 0) && (
        <Panel
          title="报告与证据"
          aside={
            <div className="panel-actions">
              <button
                disabled={!artifactTypes.has("report_markdown")}
                onClick={() => setView("report_markdown")}
              >
                查看 / 下载 Markdown
              </button>
              <button
                disabled={!artifactTypes.has("report_json")}
                onClick={() => setView("report_json")}
              >
                查看 / 下载 JSON
              </button>
            </div>
          }
        >
          <p className="muted small artifact-subtitle">
            查看本次已保存的报告及相关产物
          </p>
          <div className="report-links">
            {data.artifacts.map((a) => (
              <button
                key={a.artifact_type}
                className="link-button"
                onClick={() => setView(a.artifact_type)}
              >
                ▧&nbsp; {artifactNames[a.artifact_type] || a.artifact_type}
              </button>
            ))}
            {!data.artifacts.length && (
              <span className="muted">
                报告或允许查看的产物尚未生成，可稍后刷新。
              </span>
            )}
          </div>
          {summary.report_export?.markdown && (
            <p className="mono small muted">{summary.report_export.markdown}</p>
          )}
          {summary.report_export?.status === "failed" && (
            <p className="red-text small">
              项目内副本保存失败：{summary.report_export.reason}
              。仍可通过已登记产物查看原报告。
            </p>
          )}
        </Panel>
      )}
      <p className="footer-note">
        {terminal.has(job.status)
          ? "结论来自本次执行记录与质量门禁。"
          : "关闭页面不会停止审计；需要停止时，请使用“取消审计”。"}
      </p>
      {view && (
        <ArtifactViewer id={id} type={view} onClose={() => setView(null)} />
      )}
      {showTests && (
        <Modal title="接口验收结果" onClose={() => setShowTests(false)}>
          <TestRows results={results} requests={requests} />
        </Modal>
      )}
      {showFindings && (
        <Modal title="代码问题与依据" onClose={() => setShowFindings(false)}>
          <Findings findings={findings} />
        </Modal>
      )}
      {cancelConfirm && (
        <Modal
          title="取消本次审计？"
          onClose={() => {
            if (!cancelling) setCancelConfirm(false);
          }}
        >
          <p>
            工具会请求停止执行并回收本次临时资源。完成清理前，任务仍会显示正在停止。
          </p>
          <div className="confirm-actions">
            <button
              disabled={cancelling}
              onClick={() => setCancelConfirm(false)}
            >
              继续审计
            </button>
            <button
              className="danger"
              disabled={cancelling}
              onClick={() => void cancel()}
            >
              {cancelling ? "正在提交…" : "确认取消"}
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
