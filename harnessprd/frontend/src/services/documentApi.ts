/**
 * 文档版本 HTTP 客户端（挂在 /api/session/:id/documents...）。
 * 供 useDocumentVersions / 基线确认等调用。
 */
import axios from 'axios';
import type {
  CheckpointResponse,
  DocumentSlotSummary,
  DocumentType,
  DocumentVersionDetail,
  RestoreResponse,
  UpdateVersionNoteResponse,
  VersionListResponse,
} from '../types/document';
import { loadAuth } from './auth';

const apiClient = axios.create({
  baseURL: '/api/session',
  headers: { 'Content-Type': 'application/json' },
});

apiClient.interceptors.request.use((config) => {
  const auth = loadAuth();
  if (auth?.token) {
    config.headers.Authorization = `Bearer ${auth.token}`;
  }
  return config;
});

/** 把 FastAPI detail / 状态码转成 Error.message */
function parseApiError(err: unknown, fallback: string): Error {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) {
      return new Error(detail);
    }
    if (err.response?.status === 404) {
      return new Error('方案或版本不存在');
    }
    if (err.response?.status === 400) {
      return new Error(typeof detail === 'string' ? detail : '请求无效');
    }
  }
  return new Error(fallback);
}

/** 列出该方案下 prd/api-docs/prompts 槽位摘要 */
export async function fetchDocumentSlots(sessionId: string): Promise<DocumentSlotSummary[]> {
  try {
    const res = await apiClient.get<{ items: DocumentSlotSummary[] }>(`/${sessionId}/documents`);
    return res.data.items;
  } catch (err) {
    throw parseApiError(err, '加载文档槽位失败');
  }
}

/** 某 doc_type 的版本列表 */
export async function fetchVersionList(
  sessionId: string,
  docType: DocumentType,
): Promise<VersionListResponse> {
  try {
    const res = await apiClient.get<VersionListResponse>(`/${sessionId}/documents/${docType}/versions`);
    return res.data;
  } catch (err) {
    throw parseApiError(err, '加载版本列表失败');
  }
}

/** 单版本全文 + metadata（review / quality_gate 等） */
export async function fetchVersionDetail(
  sessionId: string,
  docType: DocumentType,
  versionId: string,
): Promise<DocumentVersionDetail> {
  try {
    const res = await apiClient.get<DocumentVersionDetail>(
      `/${sessionId}/documents/${docType}/versions/${versionId}`,
    );
    return res.data;
  } catch (err) {
    throw parseApiError(err, '加载版本详情失败');
  }
}

/** 把当前编辑器内容打成新版本（checkpoint） */
export async function checkpointVersion(
  sessionId: string,
  docType: DocumentType,
  body?: { content?: string; change_note?: string },
): Promise<CheckpointResponse> {
  try {
    const res = await apiClient.post<CheckpointResponse>(
      `/${sessionId}/documents/${docType}/versions/checkpoint`,
      body ?? {},
    );
    return res.data;
  } catch (err) {
    throw parseApiError(err, '保存为新版本失败');
  }
}

/** 回滚到指定版本，返回该版 content 供编辑器替换 */
export async function restoreVersion(
  sessionId: string,
  docType: DocumentType,
  versionId: string,
): Promise<RestoreResponse> {
  try {
    const res = await apiClient.post<RestoreResponse>(
      `/${sessionId}/documents/${docType}/versions/${versionId}/restore`,
    );
    return res.data;
  } catch (err) {
    throw parseApiError(err, '恢复此版本失败');
  }
}

/** 更新某版本的 change_note 备注 */
export async function updateVersionNote(
  sessionId: string,
  docType: DocumentType,
  versionId: string,
  changeNote: string,
): Promise<UpdateVersionNoteResponse> {
  try {
    const res = await apiClient.patch<UpdateVersionNoteResponse>(
      `/${sessionId}/documents/${docType}/versions/${versionId}/note`,
      { change_note: changeNote },
    );
    return res.data;
  } catch (err) {
    throw parseApiError(err, '保存备注失败');
  }
}
