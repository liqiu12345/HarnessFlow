/**
 * Generation Job 相关类型（与后端 generation_jobs / Job API 对齐）。
 */
import type { GeneratePrdStreamResult, PrdReviewResult } from './index';
import type { StreamHandlers } from '../services/api';

/** 首次生成类产物 */
export type GenerationJobArtifact = 'prd' | 'api-docs' | 'prompts';

/** 优化类产物（复用同管线） */
export type OptimizeJobArtifact = 'optimize-prd' | 'optimize-api-docs' | 'optimize-prompts';

export type JobArtifact = GenerationJobArtifact | OptimizeJobArtifact;

export type JobStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';

/** 前端步进器关心的阶段名 */
export type JobPhase = 'writing' | 'reviewing' | 'rewriting' | 'generating' | 'done';

/** GET /api/jobs/:id 快照 */
export type JobSnapshot = {
  id: string;
  session_id: string;
  artifact: JobArtifact;
  status: JobStatus;
  phase: JobPhase;
  draft_content: string;
  review?: PrdReviewResult | null;
  result?: GeneratePrdStreamResult | Record<string, unknown> | null;
  error?: string | null;
};

/** SSE type=snapshot */
export type JobSnapshotEvent = {
  type: 'snapshot';
  status: JobStatus;
  phase: JobPhase;
  artifact: JobArtifact;
  draft_content: string;
  review?: PrdReviewResult | null;
};

/** Job 流回调 = 通用 StreamHandlers + snapshot/chunk */
export type JobStreamHandlers = StreamHandlers & {
  onSnapshot?: (snap: JobSnapshotEvent) => void;
  onChunk?: (chunk: string) => void;
};
