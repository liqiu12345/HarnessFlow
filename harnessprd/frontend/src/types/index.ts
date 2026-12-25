/**
 * 前端核心领域类型（消息、视图状态、评审、运行摘要等）。
 * 更细分的类型见同目录 job/document/structuredForm/readiness 等。
 */

/** 对话消息；assistant 可挂 clarification_meta */
export interface Message {
  role: 'system' | 'user' | 'human' | 'assistant' | 'ai';
  content: string;
  clarification_meta?: ClarificationMeta;
}

/** 澄清协议：未决问题 + 是否可点「生成 PRD」 */
export interface ClarificationMeta {
  open_questions: string[];
  ready_to_generate: boolean;
}

/** V2 主界面状态机（与 session.viewState 持久化） */
export type ViewState =
  | 'form'
  | 'chatting'
  | 'generating-prd'
  | 'review-prd'
  | 'generating-api-docs'
  | 'review-api-docs'
  | 'generating-prompts'
  | 'review-prompts'
  | 'done';

/** 文档种类（URL/API 里常用连字符） */
export type DocType = 'prd' | 'api-docs' | 'prompts';

/** 文档审核页操作按钮描述 */
export interface DocAction {
  label: string;
  variant: 'primary' | 'secondary' | 'ghost' | 'link';
  onClick: () => void;
  disabled?: boolean;
}

/** 旧版问卷配置项（FormStep /questions 接口） */
export interface QuestionConfig {
  id: string;
  label: string;
  question: string;
  description: string;
  type: 'text' | 'textarea' | 'select' | 'radio';
  placeholder?: string;
  options?: string[];
  required: boolean;
  advanced: boolean;
}

export interface QuestionsConfig {
  base_questions: QuestionConfig[];
  advanced_questions: QuestionConfig[];
}

/** 非流式对话接口的历史响应形状 */
export interface ConversationResponse {
  conversation_id: string;
  messages: Message[];
  questions_config?: QuestionsConfig;
  response?: string;
  current_state: string;
  can_generate_prd?: boolean;
}

export interface PRDResponse {
  prd: string;
  status: string;
}

/** 评审单条问题 */
export interface ReviewIssue {
  severity: 'high' | 'medium' | 'low';
  section: string;
  problem: string;
  suggestion: string;
}

/** Writer/Reviewer 管线产出的评审结果 */
export interface PrdReviewResult {
  passed: boolean;
  summary: string;
  issues: ReviewIssue[];
}

/** 生成步进器阶段（与 Job phase 大致对应） */
export type PrdGenerationStage =
  | 'idle'
  | 'writing'
  | 'reviewing'
  | 'rewriting'
  | 'done'
  | 'error';

export interface GeneratePrdStreamResult {
  final_prd: string;
  review: PrdReviewResult | null;
  revision_applied: boolean;
}

/** /api/config/current 脱敏后的配置 */
export interface ConfigResponse {
  default_llm_provider: string;
  default_llm_model: string;
  anthropic_base_url: string;
  openai_base_url: string;
  has_anthropic_key: boolean;
  has_openai_key: boolean;
}

export interface LLMProvider {
  id: string;
  name: string;
  models: string[];
}

/** run_summary 中单步 LLM 调用 */
export type RunStepSummary = {
  step: string;
  input_tokens?: number;
  output_tokens?: number;
  duration_ms?: number;
};

/** 本次生成注入了哪些 skill 文件 */
export type InjectedSkillMeta = {
  skill_id: string;
  version: string;
  artifacts: string[];
};

/** SSE 末尾 run_summary 事件 */
export type RunSummary = {
  request_id: string;
  run_type: string;
  total_duration_ms: number;
  total_input_tokens: number;
  total_output_tokens: number;
  llm_call_count: number;
  revision_applied?: boolean;
  steps?: RunStepSummary[];
  injected_skills?: InjectedSkillMeta[];
  budget?: {
    estimated_input_tokens: number;
    budget_tokens: number;
    ratio: number;
    level: string;
  };
};

/** Token 预算占用展示 */
export type ContextUsage = {
  estimated_input_tokens: number;
  budget_tokens: number;
  ratio: number;
  level: 'ok' | 'warn' | 'exceed';
};

/** 澄清阶段单轮 context 统计（前端按 SSE 累积） */
export type ClarificationRoundUsage = {
  round: number;
  label: string;
  usage: ContextUsage;
  durationMs?: number;
  outputTokens?: number;
};
