/**
 * V2 JWT 鉴权客户端（完整版）。
 * - localStorage 持久化 token + user
 * - 所有受保护请求经 authHeaders 注入 Bearer
 */
export type AuthUser = {
  id: string; // 用户 UUID
  username: string; // 登录名
  role: 'admin' | 'member' | string; // 角色：admin 可列用户
  created_at: string; // 创建时间 ISO
};

export type AuthState = {
  token: string; // JWT access_token
  user: AuthUser; // 当前用户资料
};

const STORAGE_KEY = 'harnessprd_auth_v2'; // 本地存储键，避免与其它应用冲突

type TokenResponse = {
  access_token: string; // 后端签发的 JWT
  token_type: string; // 固定 bearer
  user: AuthUser; // 登录/注册返回的用户
};

/** 从 localStorage 读取鉴权态；损坏则当未登录 */
export function loadAuth(): AuthState | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY); // 读原始字符串
    if (!raw) return null; // 没有登录记录
    const parsed = JSON.parse(raw) as AuthState; // 反序列化
    if (!parsed?.token || !parsed?.user?.id) return null; // 结构不完整
    return parsed;
  } catch {
    return null; // JSON 坏了当未登录
  }
}

/** 写入鉴权态 */
export function saveAuth(state: AuthState): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
}

/** 清除鉴权态（退出登录） */
export function clearAuth(): void {
  localStorage.removeItem(STORAGE_KEY);
}

/** 合并 Authorization 头；供 fetch / axios 使用 */
export function authHeaders(extra?: HeadersInit): HeadersInit {
  const auth = loadAuth(); // 当前 token
  const headers: Record<string, string> = {
    ...(extra as Record<string, string> | undefined), // 调用方附加头
  };
  if (auth?.token) {
    headers.Authorization = `Bearer ${auth.token}`; // 注入 Bearer
  }
  return headers;
}

/** 登录或注册共用的 POST */
async function postAuth(path: string, body: object): Promise<AuthState> {
  const res = await fetch(`/api/auth/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await res.json().catch(() => ({})); // 失败体也可能是 JSON
  if (!res.ok) {
    const detail = payload?.detail;
    throw new Error(typeof detail === 'string' ? detail : '认证失败');
  }
  const data = payload as TokenResponse;
  const state: AuthState = { token: data.access_token, user: data.user };
  saveAuth(state); // 立刻落盘
  return state;
}

/** 登录 */
export async function login(username: string, password: string): Promise<AuthState> {
  return postAuth('login', { username, password });
}

/** 注册（默认为 member） */
export async function register(username: string, password: string): Promise<AuthState> {
  return postAuth('register', { username, password });
}

/** 校验 token 是否仍有效；401 则清本地 */
export async function fetchMe(): Promise<AuthUser | null> {
  const auth = loadAuth();
  if (!auth?.token) return null;
  const res = await fetch('/api/auth/me', { headers: authHeaders() });
  if (res.status === 401) {
    clearAuth(); // 过期/无效
    return null;
  }
  if (!res.ok) return auth.user; // 网络抖动时先用缓存用户
  return (await res.json()) as AuthUser;
}

/** admin 列全部用户；member 后端只回自己 */
export async function listUsers(): Promise<AuthUser[]> {
  const res = await fetch('/api/auth/users', { headers: authHeaders() });
  if (!res.ok) return [];
  const data = await res.json();
  return data.items ?? [];
}
