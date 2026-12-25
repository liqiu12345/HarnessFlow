/**
 * 质量门禁（quality_gate）结果类型。
 * 后端 services/quality_gate.py 产出，写入 document_versions.metadata。
 */

export type QualityGateCheck = {
  id: string; // 如 prd.section.overview
  label: string;
  passed: boolean;
  severity: 'high' | 'medium' | 'low';
  detail?: string | null;
};

export type QualityGateResult = {
  passed: boolean; // 是否全部关键检查通过
  score: number;
  checked_at: string; // ISO 时间
  doc_type: 'prd' | 'api-docs' | 'prompts';
  checks: QualityGateCheck[];
};
