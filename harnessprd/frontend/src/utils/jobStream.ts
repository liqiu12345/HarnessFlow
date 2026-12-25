/**
 * 解析 Job SSE 流，按事件类型回调 handlers。
 * 约定与后端 api/jobs.py + conversation SSE 一致：data: JSON / data: [DONE]
 */
import type { RunSummary } from '../types';
import type { JobStreamHandlers } from '../types/job';
import { StreamError } from '../services/api';
import { authHeaders } from '../services/auth';

export async function readJobStream(
  jobId: string,
  handlers: JobStreamHandlers,
  signal?: AbortSignal, // 组件卸载或用户取消时 Abort
): Promise<unknown> {
  const response = await fetch(`/api/jobs/${jobId}/stream`, {
    signal,
    headers: authHeaders(),
  });

  if (!response.ok) {
    const err = await response.json().catch(() => ({ detail: 'Request failed' }));
    throw new StreamError(typeof err.detail === 'string' ? err.detail : 'Request failed');
  }

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = ''; // 粘包：不完整行留到下一轮
  let result: unknown = null; // 最后一个 done 事件
  let streamError: StreamError | null = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() ?? ''; // 最后一段可能半行

    for (const line of lines) {
      if (!line.startsWith('data: ')) continue;
      const data = line.slice(6).trim();
      if (data === '[DONE]') break; // 流正式结束标记

      const event = JSON.parse(data);
      if (event.type === 'error') {
        // 先记下，读完再抛，避免截断后续 run_summary
        streamError = new StreamError(
          event.message || 'Request failed',
          event.code,
          event.request_id,
        );
        continue;
      }
      if (event.type === 'snapshot') {
        handlers.onSnapshot?.(event); // 对齐草稿与 phase
        continue;
      }
      if (event.type === 'chunk' || event.type === 'text_delta') {
        handlers.onChunk?.(event.content); // 流式正文
      } else if (event.type === 'phase') {
        handlers.onPhase?.(event.phase); // writer_started 等
      } else if (event.type === 'review') {
        handlers.onReview?.(event.content);
      } else if (event.type === 'run_summary') {
        const { type: _type, ...summary } = event;
        handlers.onRunSummary?.(summary as RunSummary);
      } else if (event.type === 'done') {
        result = event;
      }
    }
  }

  if (streamError) throw streamError;
  return result;
}
