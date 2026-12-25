/**
 * Job HTTP 客户端：创建任务、查询快照。
 * 流式订阅见 utils/jobStream.ts 的 readJobStream。
 */
import { StreamError } from './api';
import { authHeaders } from './auth';
import type { JobArtifact, JobSnapshot } from '../types/job';

/** 把 FastAPI 的 detail（string 或 {message}）转成 StreamError */
async function parseError(response: Response): Promise<StreamError> {
  const payload = await response.json().catch(() => ({ detail: 'Request failed' }));
  const detail = payload?.detail;
  if (typeof detail === 'string') {
    return new StreamError(detail);
  }
  // 409 冲突时常为 { message, job_id }
  if (detail && typeof detail === 'object' && typeof detail.message === 'string') {
    return new StreamError(detail.message);
  }
  return new StreamError('Request failed');
}

/** POST /api/jobs — 返回 { job_id }，随后应立刻 readJobStream */
export async function createJob(
  sessionId: string,
  artifact: JobArtifact,
  payload: Record<string, unknown>,
): Promise<{ job_id: string }> {
  const res = await fetch('/api/jobs', {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ session_id: sessionId, artifact, payload }),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

/** GET /api/jobs/:id — 非 SSE 兜底查询 */
export async function getJob(jobId: string): Promise<JobSnapshot> {
  const res = await fetch(`/api/jobs/${jobId}`, {
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

/** POST /api/jobs/:id/cancel — 显式取消（≠ 断线） */
export async function cancelJob(jobId: string): Promise<JobSnapshot> {
  const res = await fetch(`/api/jobs/${jobId}/cancel`, {
    method: 'POST',
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}
