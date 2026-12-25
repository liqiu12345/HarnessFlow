import { useEffect, useState } from "react";
import { api, type Page, type Project, type Task } from "./api";
import { date, deliveryConclusion, savedConclusion, scopeNames, terminal } from "./model";
import { Badge, ErrorNotice, Message, State } from "./components";
import { usePolling } from "./usePolling";
import { ChevronDownIcon } from "./icons";
export function TaskList() {
  const params = new URLSearchParams(location.search);
  const [project, setProject] = useState(params.get("project") || "");
  const [status, setStatus] = useState(params.get("status") || "");
  const [page, setPage] = useState(
    Math.max(0, Number(params.get("page")) || 0),
  );
  const [projects, setProjects] = useState<Project[]>([]),
    [projectError, setProjectError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const items: Project[] = [];
        let offset = 0;
        for (;;) {
          const result = await api<Page<Project>>(
            `/api/v1/projects?limit=100&offset=${offset}`,
            { signal: controller.signal },
          );
          items.push(...result.items);
          offset += result.items.length;
          if (!result.items.length || offset >= result.total) break;
        }
        if (!controller.signal.aborted) setProjects(items);
      } catch (e) {
        if (!controller.signal.aborted)
          setProjectError(e instanceof Error ? e.message : "项目筛选暂不可用");
      }
    })();
    return () => controller.abort();
  }, []);
  const query = new URLSearchParams({ limit: "20", offset: String(page * 20) });
  if (project) query.set("project_id", project);
  if (status) query.set("status", status);
  const tasks = usePolling(
    query.toString(),
    (signal) => api<Page<Task>>(`/api/v1/audits?${query}`, { signal }),
    (data) => data.items.some((t) => !terminal.has(t.status)),
  );
  useEffect(() => {
    const q = new URLSearchParams();
    if (project) q.set("project", project);
    if (status) q.set("status", status);
    if (page) q.set("page", String(page));
    history.replaceState(null, "", `/ui${q.size ? "?" + q : ""}`);
  }, [project, status, page]);
  const rows = tasks.data?.items || [];
  return (
    <>
      <div className="page-title">
        <div>
          <h1>审计任务</h1>
          <p>查看项目审计的执行过程与结果</p>
        </div>
      </div>
      <div className="toolbar">
        <div className="filters">
          <label className="sr-only" htmlFor="project">
            项目筛选
          </label>
          <div className="select-field">
            <select
              id="project"
              value={project}
              onChange={(e) => {
                setProject(e.target.value);
                setPage(0);
              }}
            >
              <option value="">全部项目</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
            <ChevronDownIcon />
          </div>
          <label className="sr-only" htmlFor="status">
            状态筛选
          </label>
          <div className="select-field">
            <select
              id="status"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setPage(0);
              }}
            >
              <option value="">全部状态</option>
              {Object.entries({
                queued: "等待执行",
                running: "进行中",
                retrying: "恢复中",
                passed: "已完成（检查通过）",
                failed: "已完成（检查未通过）",
                error: "执行出错",
                cancelled: "已取消",
                timed_out: "执行超时",
                interrupted: "已中断",
              }).map(([v, n]) => (
                <option key={v} value={v}>
                  {n}
                </option>
              ))}
            </select>
            <ChevronDownIcon />
          </div>
        </div>
        <div className="toolbar-right">
          <span className="muted">共 {tasks.data?.total ?? "—"} 条任务</span>
          <button onClick={tasks.refresh}>↻&nbsp; 刷新</button>
        </div>
      </div>
      <ErrorNotice
        error={tasks.error || projectError}
        retry={() => {
          if (projectError) location.reload();
          else tasks.refresh();
        }}
      />
      <section className="panel table-panel">
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>项目 / 任务</th>
                <th>审计范围</th>
                <th>执行状态</th>
                <th>交付结论</th>
                <th>创建时间</th>
                <th>
                  <span className="sr-only">查看</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((t) => {
                const conclusion =
                  savedConclusion(t.delivery_verdict) ||
                  deliveryConclusion(t.status, t.gate_status);
                return (
                <tr key={t.audit_id} className="task-row">
                  <td>
                    <a
                      className="project-link"
                      href={`/ui/audits/${encodeURIComponent(t.audit_id)}`}
                    >
                      {t.project_name || "历史项目"}
                    </a>
                    <div className="mono muted small baseline-line">
                      {t.audit_id.slice(0, 8)}
                      {t.baseline_audit_id === t.audit_id && (
                        <Badge color="blue">当前基线</Badge>
                      )}
                    </div>
                  </td>
                  <td>
                    {scopeNames[t.source_scope || ""] ||
                      (t.audit_mode === "full"
                        ? "全量"
                        : "增量 · 范围信息不完整")}
                  </td>
                  <td>
                    <State status={t.status} />
                  </td>
                  <td>
                    {conclusion ? (
                      <Badge color={conclusion.color}>{conclusion.label}</Badge>
                    ) : terminal.has(t.status) ? (
                      <span className="muted">未记录结论</span>
                    ) : (
                      <span className="muted">尚未形成</span>
                    )}
                  </td>
                  <td>{date(t.created_at)}</td>
                  <td>
                    <a
                      className="row-arrow"
                      href={`/ui/audits/${encodeURIComponent(t.audit_id)}`}
                      aria-label={`查看任务 ${t.audit_id}`}
                    >
                      ›
                    </a>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {!rows.length && (
          <Message>
            {tasks.loading
              ? "正在加载任务…"
              : tasks.error
                ? "任务暂不可用"
                : project || status
                  ? "没有匹配的任务"
                  : "还没有审计任务，在项目目录运行 audit-harness run 开始。"}
          </Message>
        )}
        <div className="pagination">
          <span className="muted">每页 20 条</span>
          <button
            aria-label="上一页"
            disabled={!page}
            onClick={() => setPage((p) => p - 1)}
          >
            ‹
          </button>
          <span className="current-page">{page + 1}</span>
          <button
            aria-label="下一页"
            disabled={!tasks.data || (page + 1) * 20 >= tasks.data.total}
            onClick={() => setPage((p) => p + 1)}
          >
            ›
          </button>
        </div>
      </section>
      <p className="footnote">
        在项目目录运行 <code>audit-harness run</code> 发起审计
      </p>
    </>
  );
}
