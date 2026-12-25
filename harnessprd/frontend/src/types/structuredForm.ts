/**
 * 结构化需求表单的数据与校验错误类型。
 * 与 utils/structuredFormTransform、后端摘要 JSON 字段对应。
 */

/** MVP 功能表的一行 */
export type MvpFeatureRow = {
  name: string;
  description: string;
  user_value: string;
};

/** UI 页面表的一行 */
export type UiPageRow = {
  name: string;
  modules: string;
  notes: string;
};

/** 表单完整字段（提交前 validateStructuredForm） */
export type StructuredFormData = {
  product_name: string;
  product_goal: string;
  target_users: string;
  platform: string;
  mvp_features: MvpFeatureRow[];
  v2_features: string;
  ui_pages: UiPageRow[];
  interaction_notes: string;
  design_theme: string;
  responsive: string;
  auth: string;
  database: string;
  frontend: string;
  backend: string;
  deployment: string;
  llm_usage: string;
  security_requirements: string;
  performance_requirements: string;
  usability_requirements: string;
  in_scope: string;
  out_of_scope: string;
};

/** 字段级错误文案；mvp/ui 可挂整表错误 */
export type StructuredFormErrors = Partial<Record<keyof StructuredFormData, string>> & {
  mvp_features?: string;
  ui_pages?: string;
};
