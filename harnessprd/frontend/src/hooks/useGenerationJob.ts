/**
 * Generation Job 编排 Hook（AppV2 生成/优化的核心 · 完整版）。
 *
 * - createJob + WebSocket 主路径（SSE 仅回退）
 * - 会话加载后若有 activeJobId 则自动重连
 * - HITL：收 hitl_request → HitlBanner → sendHitl
 * - 按 artifact 写回 prd/apiDocs/prompts，并驱动 viewState / 步进条
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { DocType, Message, PrdGenerationStage, PrdReviewResult } from '../types';
import type { GeneratePrdStreamResult } from '../types';
import type { JobArtifact, JobSnapshot, JobSnapshotEvent } from '../types/job';
import type { RequirementsSummary, V2ViewState } from '../services/sessionService';
import { cancelJob, createJob, getJob } from '../services/jobApi';
import { subscribeJobWs, type JobWsControl } from '../utils/jobWs';
import { readJobStream } from '../utils/jobStream';
import {
  contentArtifactFromJob,
  finalizeStepsForArtifact,
  generatingViewFor,
  isOptimizeArtifact,
  jobPhaseToSsePhase,
  optimizeArtifactFor,
  reviewViewFor,
  setContentForArtifact,
} from '../utils/jobViews';
import type { useGenerationObservability } from './useGenerationObservability';
import { getErrorMessage } from '../utils/streamErrors';

type SessionLoadState = 'idle' | 'loading' | 'ready' | 'not_found' | 'error';

type ContentSetters = {
  setPrdContent: (v: string) => void;
  setApiDocsContent: (v: string) => void;
  setPromptsContent: (v: string) => void;
};

/** AppV2 注入的会话状态与 setter，避免 Hook 直接依赖整棵组件树 */
export type UseGenerationJobOptions = {
  sessionId: string | undefined;
  sessionLoadState: SessionLoadState;
  activeJobId: string | null | undefined;
  messages: Message[];
  obs: ReturnType<typeof useGenerationObservability>;
  setContent: ContentSetters;
  setViewState: (v: V2ViewState) => void;
  setPrdReviewResult: (v: PrdReviewResult | null) => void;
  setStreamingContent: (v: string) => void;
  setError: (v: string) => void;
  setActiveJobId: (v: string | null | undefined) => void;
  setPrdGenerationStage: (v: PrdGenerationStage) => void;
  prdGenerationStageRef: React.MutableRefObject<PrdGenerationStage>;
  onInvalidateBaseline?: () => void; // PRD 再生时撤销基线
};

/** 发给后端的消息角色归一（ai → assistant） */
function messagesForPayload(messages: Message[]) {
  return messages.map((m) => ({
    role: m.role === 'ai' ? 'assistant' : m.role,
    content: m.content,
  }));
}

export function useGenerationJob(options: UseGenerationJobOptions) {
  const {
    sessionId,
    sessionLoadState,
    activeJobId,
    messages,
    obs,
    setContent,
    setViewState,
    setPrdReviewResult,
    setStreamingContent,
    setError,
    setActiveJobId,
    setPrdGenerationStage,
    prdGenerationStageRef,
    onInvalidateBaseline,
  } = options;

  const [isJobRunning, setIsJobRunning] = useState(false);
  const [isOptimizingJob, setIsOptimizingJob] = useState(false);
  // HITL 请求载荷（有值则显示 HitlBanner）
  const [hitlRequest, setHitlRequest] = useState<{
    prompt: string;
    draftPreview?: string;
  } | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const reconnectStartedRef = useRef(false);
  const subscribeInFlightRef = useRef(false);
  const wsControlRef = useRef<JobWsControl | null>(null); // 当前 Job 的 WS 控制柄

  const subscribeJob = useCallback(
    async (jobId: string, artifact: JobArtifact) => {
      if (subscribeInFlightRef.current) return;
      subscribeInFlightRef.current = true;
      setIsJobRunning(true);

      streamAbortRef.current?.abort();
      const ac = new AbortController();
      streamAbortRef.current = ac;

      let accumulated = '';
      const contentArtifact = contentArtifactFromJob(artifact);
      const isOptimize = isOptimizeArtifact(artifact);
      const isPrdGenerate = artifact === 'prd';
      const isChunkGenerate = artifact === 'api-docs' || artifact === 'prompts';

      if (!isOptimize) {
        if (isPrdGenerate) {
          obs.beginPrdGeneration();
        } else if (artifact === 'api-docs') {
          obs.beginApiDocsGeneration();
        } else {
          obs.beginPromptsGeneration();
        }
      }

      const prdHandlers = isPrdGenerate
        ? obs.createPrdHandlers({
            onPhase: (phase) => {
              if (phase === 'writer_started') {
                if (!accumulated) {
                  setPrdGenerationStage('writing');
                  setStreamingContent('');
                }
              } else if (phase === 'review_started') {
                setPrdGenerationStage('reviewing');
                setStreamingContent('');
              } else if (phase === 'rewrite_started') {
                const v1 = accumulated;
                accumulated = '';
                setPrdGenerationStage('rewriting');
                setStreamingContent('');
                if (v1) {
                  setContentForArtifact(artifact, v1, setContent);
                }
              }
            },
            onReview: (review) => setPrdReviewResult(review),
          })
        : null;

      const chunkHandlers = isChunkGenerate
        ? artifact === 'api-docs'
          ? obs.createApiDocsHandlers()
          : obs.createPromptsHandlers()
        : null;

      const syncSnapshotPhase = (phase: import('../types/job').JobPhase) => {
        if (!isPrdGenerate) return;
        const ssePhase = jobPhaseToSsePhase(phase);
        if (ssePhase) {
          prdHandlers?.onPhase?.(ssePhase);
        }
      };

      const streamHandlers = {
        onSnapshot: (snap: JobSnapshotEvent) => {
          accumulated = snap.draft_content || '';
          setContentForArtifact(contentArtifact, accumulated, setContent);
          setStreamingContent('');
          if (isPrdGenerate) {
            if (snap.phase === 'writing') setPrdGenerationStage('writing');
            if (snap.phase === 'reviewing') setPrdGenerationStage('reviewing');
            if (snap.phase === 'rewriting') setPrdGenerationStage('rewriting');
            syncSnapshotPhase(snap.phase);
          } else if (isChunkGenerate && snap.phase === 'reviewing') {
            chunkHandlers?.onPhase?.('review_started');
          }
          if (snap.review) setPrdReviewResult(snap.review);
        },
        onPhase: (phase: string) => {
          prdHandlers?.onPhase?.(phase);
          chunkHandlers?.onPhase?.(phase);
          if (isChunkGenerate && phase === 'review_started') {
            setStreamingContent('');
          }
        },
        onReview: (review: PrdReviewResult) => {
          prdHandlers?.onReview?.(review);
        },
        onChunk: (chunk: string) => {
          accumulated += chunk;
          setContentForArtifact(contentArtifact, accumulated, setContent);
          setStreamingContent(accumulated);
        },
        onRunSummary: (summary: import('../types').RunSummary) => {
          obs.handleRunSummary(summary, {
            artifact: contentArtifact,
            finalizeSteps: isOptimize
              ? undefined
              : (s) => finalizeStepsForArtifact(contentArtifact, s),
          });
        },
        onCancelled: (message: string, draft?: string) => {
          if (draft) {
            accumulated = draft;
            setContentForArtifact(contentArtifact, draft, setContent);
          }
          setHitlRequest(null);
          setError(message);
        },
        onHitlRequest: (payload: Record<string, unknown>) => {
          // 服务端等人审：弹出完整版 HITL 面板
          setHitlRequest({
            prompt: String(payload.prompt || '请审核当前草稿'),
            draftPreview:
              typeof payload.draft_preview === 'string' ? payload.draft_preview : undefined,
          });
        },
      };

      try {
        // V2 主路径：WebSocket；失败时短暂回退 SSE
        let result: unknown;
        setHitlRequest(null);
        try {
          result = await subscribeJobWs(jobId, streamHandlers, ac.signal, wsControlRef);
        } catch (wsErr) {
          if (ac.signal.aborted) throw wsErr;
          result = await readJobStream(jobId, streamHandlers, ac.signal);
        }
        setHitlRequest(null);

        if (isPrdGenerate && result && typeof result === 'object' && 'final_prd' in (result as object)) {
          const prdResult = result as GeneratePrdStreamResult;
          accumulated = prdResult.final_prd;
          setContentForArtifact(contentArtifact, accumulated, setContent);
          setPrdReviewResult(prdResult.review);
          setPrdGenerationStage('done');
          onInvalidateBaseline?.();
        } else if (result && typeof result === 'object' && 'content' in (result as object)) {
          const content = (result as { content?: string }).content || accumulated;
          accumulated = content;
          setContentForArtifact(contentArtifact, content, setContent);
        }

        setActiveJobId(null);
        setViewState(reviewViewFor(artifact));
        setStreamingContent('');
        if (isOptimize) {
          setIsOptimizingJob(false);
          if (contentArtifact === 'prd') {
            onInvalidateBaseline?.();
          }
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') {
          return;
        }
        console.error(err);
        if (isOptimize) {
          setError(getErrorMessage(err, '优化文档失败'));
          obs.stopTimer();
        } else if (artifact === 'prd') {
          const { message } = obs.captureStreamError(err, {
            kind: 'prd',
            getStageRef: () => prdGenerationStageRef.current,
          });
          setError(message);
          setPrdGenerationStage('error');
        } else {
          setError(getErrorMessage(err, '生成失败'));
          obs.clearSteps();
          obs.stopTimer();
        }
        if (accumulated) {
          setContentForArtifact(contentArtifact, accumulated, setContent);
        }
        setActiveJobId(null);
        setViewState(reviewViewFor(artifact));
        if (isOptimize) {
          setIsOptimizingJob(false);
        }
      } finally {
        subscribeInFlightRef.current = false;
        setIsJobRunning(false);
        setStreamingContent('');
        if (isOptimizeArtifact(artifact)) {
          setIsOptimizingJob(false);
        }
      }
    },
    [
      obs,
      setContent,
      setViewState,
      setPrdReviewResult,
      setStreamingContent,
      setError,
      setActiveJobId,
      setPrdGenerationStage,
      prdGenerationStageRef,
      onInvalidateBaseline,
    ],
  );

  const applyCompletedJob = useCallback(
    (job: JobSnapshot) => {
      const contentArtifact = contentArtifactFromJob(job.artifact);
      const draft = job.draft_content || '';
      setContentForArtifact(contentArtifact, draft, setContent);
      if (isOptimizeArtifact(job.artifact)) {
        setActiveJobId(null);
        setViewState(reviewViewFor(job.artifact));
        setStreamingContent('');
        setIsOptimizingJob(false);
        obs.stopTimer();
        return;
      }
      if (job.artifact === 'prd') {
        if (job.review) setPrdReviewResult(job.review);
        const result = job.result as GeneratePrdStreamResult | null;
        if (result?.final_prd) {
          setContent.setPrdContent(result.final_prd);
        }
        setPrdGenerationStage('done');
        onInvalidateBaseline?.();
      }
      setActiveJobId(null);
      setViewState(reviewViewFor(job.artifact));
      setStreamingContent('');
      obs.clearSteps();
      obs.stopTimer();
    },
    [obs, setContent, setViewState, setPrdReviewResult, setStreamingContent, setActiveJobId, setPrdGenerationStage],
  );

  const applyFailedJob = useCallback(
    (job: JobSnapshot) => {
      const contentArtifact = contentArtifactFromJob(job.artifact);
      if (job.draft_content) {
        setContentForArtifact(contentArtifact, job.draft_content, setContent);
      }
      setError(job.error || (isOptimizeArtifact(job.artifact) ? '优化已中断' : '生成已中断'));
      setActiveJobId(null);
      setViewState(reviewViewFor(job.artifact));
      if (isOptimizeArtifact(job.artifact)) {
        setIsOptimizingJob(false);
        obs.stopTimer();
        return;
      }
      obs.clearSteps();
      obs.stopTimer();
    },
    [obs, setContent, setViewState, setError, setActiveJobId],
  );

  useEffect(() => {
    reconnectStartedRef.current = false;
  }, [sessionId]);

  useEffect(() => {
    if (sessionLoadState !== 'ready' || !sessionId || !activeJobId) return;
    if (reconnectStartedRef.current || subscribeInFlightRef.current) return;

    let cancelled = false;

    void (async () => {
      try {
        const job = await getJob(activeJobId);
        if (cancelled) return;

        if (job.status === 'running') {
          reconnectStartedRef.current = true;
          if (isOptimizeArtifact(job.artifact)) {
            setIsOptimizingJob(true);
            const contentArtifact = contentArtifactFromJob(job.artifact);
            setViewState(reviewViewFor(job.artifact));
            setContentForArtifact(contentArtifact, job.draft_content || '', setContent);
            setStreamingContent('');
            await subscribeJob(activeJobId, job.artifact);
            return;
          }
          setViewState(generatingViewFor(job.artifact));
          setContentForArtifact(job.artifact, job.draft_content || '', setContent);
          setStreamingContent('');
          if (job.review) setPrdReviewResult(job.review);
          await subscribeJob(activeJobId, job.artifact);
          return;
        }

        if (job.status === 'completed') {
          applyCompletedJob(job);
          return;
        }

        if (job.status === 'failed') {
          applyFailedJob(job);
        }
      } catch (err) {
        if (!cancelled) {
          console.error(err);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    sessionLoadState,
    sessionId,
    activeJobId,
    subscribeJob,
    applyCompletedJob,
    applyFailedJob,
    setViewState,
    setContent,
    setStreamingContent,
    setPrdReviewResult,
  ]);

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort();
    };
  }, []);

  const startPrd = useCallback(
    async (summary: RequirementsSummary, targetSessionId?: string) => {
      const sid = targetSessionId ?? sessionId;
      if (!sid) return;
      reconnectStartedRef.current = true;
      setError('');
      setContent.setPrdContent('');
      setPrdReviewResult(null);
      setStreamingContent('');
      setViewState('generating-prd');
      setPrdGenerationStage('writing');

      try {
        const { job_id } = await createJob(sid, 'prd', {
          requirements_summary: summary,
          conversation_messages: messagesForPayload(messages),
        });
        setActiveJobId(job_id);
        await subscribeJob(job_id, 'prd');
      } catch (err) {
        reconnectStartedRef.current = false;
        console.error(err);
        const { message } = obs.captureStreamError(err, {
          kind: 'prd',
          getStageRef: () => prdGenerationStageRef.current,
        });
        setError(message);
        setPrdGenerationStage('error');
        setViewState('review-prd');
        obs.clearSteps();
        obs.stopTimer();
      }
    },
    [
      sessionId,
      messages,
      setError,
      setContent,
      setPrdReviewResult,
      setStreamingContent,
      setViewState,
      setPrdGenerationStage,
      setActiveJobId,
      subscribeJob,
    ],
  );

  const startApiDocs = useCallback(
    async (prd: string, targetSessionId?: string) => {
      const sid = targetSessionId ?? sessionId;
      if (!sid) return;
      reconnectStartedRef.current = true;
      setError('');
      setContent.setApiDocsContent('');
      setStreamingContent('');
      setViewState('generating-api-docs');

      try {
        const { job_id } = await createJob(sid, 'api-docs', {
          prd_content: prd,
          conversation_messages: messagesForPayload(messages),
        });
        setActiveJobId(job_id);
        await subscribeJob(job_id, 'api-docs');
      } catch (err) {
        reconnectStartedRef.current = false;
        console.error(err);
        const { message } = obs.captureStreamError(err, { fallback: '生成接口文档失败' });
        setError(message);
        setViewState('review-prd');
        obs.clearSteps();
        obs.stopTimer();
      }
    },
    [sessionId, messages, setError, setContent, setStreamingContent, setViewState, setActiveJobId, subscribeJob],
  );

  const startPrompts = useCallback(
    async (prd: string, apiDocs: string, targetSessionId?: string) => {
      const sid = targetSessionId ?? sessionId;
      if (!sid) return;
      reconnectStartedRef.current = true;
      setError('');
      setContent.setPromptsContent('');
      setStreamingContent('');
      setViewState('generating-prompts');

      try {
        const { job_id } = await createJob(sid, 'prompts', {
          prd_content: prd,
          api_docs_content: apiDocs,
          conversation_messages: messagesForPayload(messages),
        });
        setActiveJobId(job_id);
        await subscribeJob(job_id, 'prompts');
      } catch (err) {
        reconnectStartedRef.current = false;
        console.error(err);
        const { message } = obs.captureStreamError(err, { fallback: '生成提示词失败' });
        setError(message);
        setViewState(apiDocs.trim() ? 'review-api-docs' : 'review-prd');
        obs.clearSteps();
        obs.stopTimer();
      }
    },
    [sessionId, messages, setError, setContent, setStreamingContent, setViewState, setActiveJobId, subscribeJob],
  );

  const startOptimize = useCallback(
    async (docType: DocType, currentContent: string, instruction: string, context: string) => {
      if (!sessionId) return;
      const artifact = optimizeArtifactFor(docType);
      reconnectStartedRef.current = true;
      setError('');
      setIsOptimizingJob(true);
      setStreamingContent('');

      try {
        const { job_id } = await createJob(sessionId, artifact, {
          doc_type: docType,
          current_content: currentContent,
          instruction,
          context,
        });
        setActiveJobId(job_id);
        await subscribeJob(job_id, artifact);
      } catch (err) {
        reconnectStartedRef.current = false;
        console.error(err);
        setError(getErrorMessage(err, '优化文档失败'));
        setIsOptimizingJob(false);
        setActiveJobId(null);
      }
    },
    [sessionId, setError, setStreamingContent, setActiveJobId, subscribeJob],
  );

  const cancelRunningJob = useCallback(async () => {
    // 优先走 WS cancel；同时打 REST 兜底
    wsControlRef.current?.cancel();
    const jobId = activeJobId;
    if (!jobId) return;
    try {
      await cancelJob(jobId);
    } catch (err) {
      console.error(err);
      setError(getErrorMessage(err, '取消失败'));
    }
  }, [activeJobId, setError]);

  /** HITL：通过 / 修订 / 取消 */
  const respondHitl = useCallback(
    (action: 'approve' | 'revise' | 'cancel', feedback?: string) => {
      if (action === 'cancel') {
        wsControlRef.current?.sendHitl('cancel');
        void cancelRunningJob();
        setHitlRequest(null);
        return;
      }
      wsControlRef.current?.sendHitl(action, feedback || '');
      setHitlRequest(null); // 收起面板，等后续流式事件
    },
    [cancelRunningJob],
  );

  return {
    startPrd,
    startApiDocs,
    startPrompts,
    startOptimize,
    cancelRunningJob,
    respondHitl,
    hitlRequest,
    isJobRunning,
    isOptimizingJob,
  };
}
