/**
 * V2 主路径：经 WebSocket 订阅 Job 事件（完整版）。
 *
 * - 断线默认不取消任务
 * - 显式 cancel / hitl_decision 才改变服务端状态
 * - Vite 代理需开启 ws:true（见 vite.config.ts）
 */
import type { RunSummary } from '../types'; // run_summary 类型
import type { JobStreamHandlers } from '../types/job'; // 与 SSE 同构的回调
import { StreamError } from '../services/api'; // 统一错误类型
import { loadAuth } from '../services/auth'; // 取 JWT

/** 拼 WS URL：同源 + token query（浏览器 WS 不便设 Authorization 头） */
function wsUrl(jobId: string, token: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'; // 协议
  const host = window.location.host; // 含端口
  return `${proto}//${host}/api/ws/jobs/${jobId}?token=${encodeURIComponent(token)}`;
}

/** 订阅期间可向服务端发指令的控制柄 */
export type JobWsControl = {
  cancel: () => void; // 显式取消
  sendHitl: (action: string, feedback?: string) => void; // 人在环决策
  close: () => void; // 仅关连接，不取消任务
};

/**
 * 订阅 Job WS，直到 stream_end / 错误 / abort。
 * controlRef：可选，挂上 cancel/sendHitl 供 HITL 面板使用。
 */
export function subscribeJobWs(
  jobId: string,
  handlers: JobStreamHandlers & {
    onCancelled?: (message: string, draft?: string) => void; // 取消事件
    onHitlRequest?: (payload: Record<string, unknown>) => void; // 等人审
  },
  signal?: AbortSignal, // 组件卸载时 Abort → 只关订阅
  controlRef?: { current: JobWsControl | null }, // 外抛控制柄
): Promise<unknown> {
  const auth = loadAuth(); // 本地 JWT
  if (!auth?.token) {
    return Promise.reject(new StreamError('未登录')); // 无 token 直接失败
  }

  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl(jobId, auth.token)); // 建连
    let settled = false; // 防止重复 settle
    let result: unknown = null; // 最终 done 事件
    let streamError: StreamError | null = null; // 延迟抛出的错误

    /** 安全发送 JSON（仅 OPEN 态） */
    const send = (payload: object) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(payload));
      }
    };

    // 把控制柄交给外层（HitlBanner / 取消按钮）
    if (controlRef) {
      controlRef.current = {
        cancel: () => send({ type: 'cancel' }),
        sendHitl: (action: string, feedback = '') =>
          send({ type: 'hitl_decision', action, feedback }),
        close: () => {
          try {
            ws.close();
          } catch {
            /* ignore */
          }
        },
      };
    }

    /** 结束 Promise：关 WS、清 controlRef */
    const finish = () => {
      if (settled) return;
      settled = true;
      if (controlRef) controlRef.current = null;
      try {
        ws.close();
      } catch {
        /* ignore */
      }
      if (streamError) reject(streamError);
      else resolve(result);
    };

    // Abort 只关订阅，不发 cancel（断线 ≠ 取消）
    const onAbort = () => {
      finish();
    };
    signal?.addEventListener('abort', onAbort);

    ws.onmessage = (ev) => {
      let event: Record<string, unknown>;
      try {
        event = JSON.parse(String(ev.data)); // 解析服务端 JSON
      } catch {
        return; // 非 JSON 忽略
      }
      const type = String(event.type || '');
      // 心跳与 ack：不驱动业务 UI
      if (
        type === 'ping' ||
        type === 'pong' ||
        type === 'cancel_acked' ||
        type === 'hitl_acked'
      ) {
        return;
      }
      if (type === 'stream_end') {
        finish(); // 服务端宣告结束
        return;
      }
      if (type === 'error') {
        streamError = new StreamError(
          String(event.message || 'Request failed'),
          typeof event.code === 'string' ? event.code : undefined,
          typeof event.request_id === 'string' ? event.request_id : undefined,
        );
        return;
      }
      if (type === 'cancelled') {
        handlers.onCancelled?.(
          String(event.message || '任务已取消'),
          typeof event.draft_content === 'string' ? event.draft_content : undefined,
        );
        result = event;
        return;
      }
      if (type === 'hitl_request') {
        handlers.onHitlRequest?.(event); // 弹出 HitlBanner
        return;
      }
      if (type === 'snapshot') {
        handlers.onSnapshot?.(event as never); // 首包全量对齐
        return;
      }
      if (type === 'chunk' || type === 'text_delta') {
        handlers.onChunk?.(String(event.content || '')); // 增量正文
      } else if (type === 'phase') {
        handlers.onPhase?.(String(event.phase || '')); // 阶段
      } else if (type === 'agent_message' || type === 'tool_call') {
        // 多 Agent 对话 / 真实 tool_calls：记入 phase 文案，便于进度条感知
        const label =
          type === 'tool_call'
            ? `tool:${String(event.tool || '')}`
            : `agent:${String(event.agent || '')}`;
        handlers.onPhase?.(label);
      } else if (type === 'review') {
        handlers.onReview?.(event.content as never); // 评审
      } else if (type === 'run_summary') {
        const { type: _t, ...summary } = event;
        handlers.onRunSummary?.(summary as RunSummary); // 观测摘要
      } else if (type === 'done') {
        result = event; // 保留最终结果
      }
    };

    ws.onerror = () => {
      if (!settled) {
        streamError = streamError || new StreamError('WebSocket 连接失败');
        finish();
      }
    };

    ws.onclose = () => {
      signal?.removeEventListener('abort', onAbort);
      finish();
    };
  });
}
