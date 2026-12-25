/**
 * V2 知识库上传（完整版）。
 * 上传后立即分块索引进 RAG uploads 集合；与 skills / 交付物分集合。
 * Milvus 不可用时后端自动降级 BM25 + 本地向量。
 */
import { useState } from 'react'; // 上传状态文案
import { authHeaders } from '../../services/auth'; // Bearer 头（勿手动设 multipart Content-Type）

type Props = {
  sessionId?: string; // 可选关联当前方案
};

export default function KnowledgeUploadPanel({ sessionId }: Props) {
  const [status, setStatus] = useState(''); // 进度/结果提示
  const [busy, setBusy] = useState(false); // 防重复提交

  const onFile = async (file: File | null) => {
    if (!file) return; // 未选文件
    setBusy(true);
    setStatus('上传并索引中…');
    try {
      const form = new FormData(); // multipart 体
      form.append('file', file); // 文件字段名与后端一致
      if (sessionId) form.append('session_id', sessionId); // 可选绑定方案
      const res = await fetch('/api/knowledge/upload', {
        method: 'POST',
        headers: authHeaders(), // 只带 Authorization，让浏览器自设 boundary
        body: form,
      });
      const data = await res.json().catch(() => ({})); // 解析响应
      if (!res.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : '上传失败');
      }
      setStatus(`已索引 ${data.chunk_count ?? 0} 块（${data.collection || 'uploads'}）`);
    } catch (err) {
      setStatus(err instanceof Error ? err.message : '上传失败');
    } finally {
      setBusy(false); // 解锁
    }
  };

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="text-sm font-medium text-slate-800">知识库上传</div>
      <p className="mt-1 text-xs text-slate-500">
        上传文本后立即分块索引进 RAG（与 skills / 交付物分集合）。Milvus 默认开启，挂了自动降级 BM25。
      </p>
      <input
        type="file"
        accept=".txt,.md,.markdown,.json,.yaml,.yml"
        disabled={busy}
        className="mt-3 block w-full text-sm text-slate-600"
        onChange={(e) => void onFile(e.target.files?.[0] ?? null)}
      />
      {status ? <div className="mt-2 text-xs text-slate-600">{status}</div> : null}
    </div>
  );
}
