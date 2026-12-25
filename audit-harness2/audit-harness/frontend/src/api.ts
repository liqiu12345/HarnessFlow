export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
let csrf: string | null = null;
export async function api<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (options.method && options.method !== "GET") {
    if (!csrf)
      csrf = (await api<{ csrf_token: string }>("/api/v1/local/session"))
        .csrf_token;
    headers.set("X-CSRF-Token", csrf);
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(path, {
    ...options,
    headers,
    credentials: "same-origin",
    redirect: "error",
  });
  const body = await response.json().catch(() => null);
  if (!response.ok || (body && body.code && body.code !== 0)) {
    if (response.status === 401 || response.status === 403) {
      csrf = null;
      window.dispatchEvent(new Event("session-expired"));
    }
    throw new ApiError(
      response.status,
      response.status === 401 || response.status === 403
        ? "本地连接已失效，请从命令行重新打开工作台。"
        : body?.msg || `请求失败（HTTP ${response.status}）`,
    );
  }
  return body.data;
}
export type Page<T> = {
  items: T[];
  total: number;
  limit: number;
  offset: number;
};
export type Project = {
  project_id: string;
  name: string;
  baseline_audit_id?: string | null;
};
export type Task = {
  audit_id: string;
  project_id?: string;
  project_name?: string;
  baseline_audit_id?: string | null;
  source_scope?: string;
  audit_mode: string;
  status: string;
  gate_status?: string;
  delivery_verdict?: string | null;
  created_at: string;
  updated_at: string;
};
// Structured report sections remain extensible; concrete presentation reads only existing fields.
export type Section = Record<string, any>;
export type Job = Task & {
  summary: Section;
  steps: Section[];
  input_manifest: Section;
};
export type Report = Section & {
  audit_id: string;
  quality: Section;
  api_validation: Section;
  code_review: Section;
  execution: Section;
};
export type EventData = {
  events: Section[];
  truncated: boolean;
  status: string;
};
export type Artifact = {
  artifact_type: string;
  path: string;
  metadata: Section;
};
export type Content = { content: string; artifact_type: string; path: string };
