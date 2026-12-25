/**
 * HITL 人在环横幅（完整版默认开启）。
 * 收到 WS hitl_request 后展示：通过 / 按意见改 / 取消。
 */
import { useState } from 'react'; // 本地反馈输入态

/** 父组件注入的决策回调 */
type HitlBannerProps = {
  prompt: string; // 服务端提示文案
  draftPreview?: string; // 草稿预览
  busy?: boolean; // 提交中禁用按钮
  onApprove: () => void; // 通过
  onRevise: (feedback: string) => void; // 按意见改
  onCancel: () => void; // 取消任务
};

export default function HitlBanner({
  prompt,
  draftPreview,
  busy,
  onApprove,
  onRevise,
  onCancel,
}: HitlBannerProps) {
  const [feedback, setFeedback] = useState(''); // 修订意见文本

  return (
    <div className="mb-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-3 text-sm text-sky-950">
      <div className="font-medium">人在环审核（HITL）</div>
      <p className="mt-1 text-xs text-sky-800">{prompt}</p>
      {draftPreview ? (
        <pre className="mt-2 max-h-40 overflow-auto rounded border border-sky-100 bg-white p-2 text-[11px] text-slate-700 whitespace-pre-wrap">
          {draftPreview}
        </pre>
      ) : null}
      <label className="mt-3 block text-xs font-medium text-sky-900">
        修订意见（选「按意见修改」时必填更有效）
        <textarea
          className="mt-1 w-full rounded border border-sky-200 bg-white px-2 py-1.5 text-xs text-slate-800"
          rows={3}
          value={feedback}
          disabled={busy}
          onChange={(e) => setFeedback(e.target.value)}
          placeholder="例如：补齐非功能需求与验收标准"
        />
      </label>
      <div className="mt-3 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy}
          className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          onClick={onApprove}
        >
          通过
        </button>
        <button
          type="button"
          disabled={busy}
          className="rounded-md border border-sky-300 bg-white px-3 py-1.5 text-xs font-medium text-sky-900 hover:bg-sky-100 disabled:opacity-50"
          onClick={() => onRevise(feedback.trim() || '请根据审查意见修订')}
        >
          按意见修改
        </button>
        <button
          type="button"
          disabled={busy}
          className="rounded-md border border-red-200 bg-red-50 px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
          onClick={onCancel}
        >
          取消任务
        </button>
      </div>
    </div>
  );
}
