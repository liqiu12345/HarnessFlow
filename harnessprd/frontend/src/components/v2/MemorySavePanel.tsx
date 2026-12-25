/**
 * 保存记忆到 Milvus（真写入，非模拟）。
 * remote 不可用时后端自动降级 Milvus Lite，仍走 pymilvus API。
 */
import { useEffect, useState } from 'react';
import { authHeaders } from '../../services/auth';

type Props = {
  sessionId?: string;
};

export default function MemorySavePanel({ sessionId }: Props) {
  const [text, setText] = useState('');
  const [status, setStatus] = useState('');
  const [mode, setMode] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch('/api/knowledge/memory/status', { headers: authHeaders() });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          setMode(`Milvus ${data.mode || '?'} · ${data.collection || ''}`);
        } else {
          setMode(data.error ? `不可用: ${data.error}` : '不可用');
        }
      } catch {
        setMode('状态探测失败');
      }
    })();
  }, []);

  const onSave = async () => {
    const body = text.trim();
    if (!body) {
      setStatus('请先输入记忆内容');
      return;
    }
    setBusy(true);
    setStatus('写入 Milvus…');
    try {
      const res = await fetch('/api/knowledge/memory', {
        method: 'POST',
        headers: { ...authHeaders(), 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: body,
          session_id: sessionId || undefined,
          memory_type: 'note',
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : '保存失败');
      }
      setStatus(`已保存 id=${data.id?.slice?.(0, 8) || '?'} · mode=${data.mode}`);
      setText('');
      if (data.mode) setMode(`Milvus ${data.mode} · ${data.collection || ''}`);
    } catch (err) {
      setStatus(err instanceof Error ? err.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="text-sm font-medium text-slate-800">保存记忆到 Milvus</div>
      <p className="mt-1 text-xs text-slate-500">
        写入向量记忆库，供多 Agent 工具 search_agent_memory / save_agent_memory 复用。
        {mode ? ` 当前：${mode}` : ''}
      </p>
      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        disabled={busy}
        rows={3}
        placeholder="例如：本方案优先做 JWT 隔离与 Job 可重连…"
        className="mt-3 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-700 outline-none focus:border-slate-400"
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => void onSave()}
        className="mt-2 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
      >
        {busy ? '写入中…' : '保存到 Milvus'}
      </button>
      {status ? <div className="mt-2 text-xs text-slate-600">{status}</div> : null}
    </div>
  );
}
