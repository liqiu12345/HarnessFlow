/**
 * 文档版本 API 的 TypeScript 类型（与 backend/api/documents.py 对齐）。
 */
import type { PrdReviewResult, RunSummary } from './index';
import type { QualityGateResult } from './qualityGate';

export type DocumentType = 'prd' | 'api-docs' | 'prompts';

/** 会话下某个 doc_type 槽位摘要 */
export type DocumentSlotSummary = {
  doc_type: DocumentType;
  document_id: string | null;
  current_version_id: string | null;
  current_version_no: number | null;
  updated_at: string | null;
};

/** 版本来源：生成/优化/自动保存/打点/回滚/导入 */
export type DocumentVersionSourceKind =
  | 'generate'
  | 'optimize'
  | 'auto_save'
  | 'checkpoint'
  | 'restore'
  | 'import';

export type DocumentVersionListItem = {
  id: string;
  version_no: number;
  source_kind: DocumentVersionSourceKind;
  created_at: string;
  content_preview: string;
  is_current: boolean;
  change_note?: string | null;
  restored_from_version_no?: number | null;
};

/** 下游文档派生自哪一版 PRD/API（metadata.derived_from） */
export type DerivedFrom = {
  prd_version_id?: string;
  prd_version_no?: number;
  api_docs_version_id?: string;
  api_docs_version_no?: number;
  api_docs_skipped?: boolean;
};

export type DocumentVersionDetail = {
  id: string;
  version_no: number;
  source_kind: string;
  content: string;
  source_job_id: string | null;
  parent_version_id: string | null;
  metadata: {
    run_summary?: RunSummary;
    review?: PrdReviewResult;
    quality_gate?: QualityGateResult;
    derived_from?: DerivedFrom;
    change_note?: string;
    restored_from_version_id?: string;
    restored_from_version_no?: number;
  };
  created_at: string;
  is_current: boolean;
};

export type VersionListResponse = {
  doc_type: DocumentType;
  document_id: string | null;
  current_version_id: string | null;
  current_version_no?: number | null;
  versions: DocumentVersionListItem[];
};

export type UpdateVersionNoteResponse = {
  version_id: string;
  version_no: number;
  change_note?: string | null;
};

export type CheckpointResponse = {
  version_id: string;
  version_no: number;
  document_id: string;
};

export type RestoreResponse = {
  version_id: string;
  version_no: number;
  document_id: string;
  content: string;
};
