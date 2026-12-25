/**
 * V2 顶栏：标题、产物进度、保存/导出入口、当前用户。
 */
import { Sparkles } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import ArtifactProgressBar from '../ArtifactProgressBar';
import { V2_PAGE_CLASS } from '../../constants/v2Layout';
import type { ArtifactNode } from '../../utils/artifactProgress';
import { useOptionalAuth } from './AuthGate';

type V2AppHeaderProps = {
  artifactNodes: ArtifactNode[];
  onGoSessionList: () => void;
  onResetPage: () => void;
};

export default function V2AppHeader({
  artifactNodes,
  onGoSessionList,
  onResetPage,
}: V2AppHeaderProps) {
  const auth = useOptionalAuth();
  const navigate = useNavigate();

  return (
    <header className="z-20 flex-shrink-0 border-b border-slate-200 bg-white shadow-sm">
      <div className={`${V2_PAGE_CLASS} flex items-center justify-between gap-4 py-3`}>
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold text-slate-900">HarnessPRD</div>
            <div className="text-xs text-slate-500">AI 结构化需求工作台 · V2</div>
          </div>
        </div>
        <div className="flex items-center gap-3">
          {auth ? (
            <span className="hidden text-xs text-slate-500 sm:inline">
              {auth.user.username}
              <span className="ml-1 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] uppercase text-slate-600">
                {auth.user.role}
              </span>
            </span>
          ) : null}
          <button
            type="button"
            onClick={onGoSessionList}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            我的方案
          </button>
          <button
            type="button"
            onClick={onResetPage}
            title="清空本次任务的全部进度与内容"
            className="rounded-lg border border-red-200 bg-red-50 px-3 py-1.5 text-sm font-medium text-red-700 transition-colors hover:border-red-300 hover:bg-red-100"
          >
            结束当前任务
          </button>
          {auth ? (
            <button
              type="button"
              onClick={() => {
                auth.logout();
                navigate('/v2/login', { replace: true });
              }}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              退出
            </button>
          ) : null}
          <a href="/" className="text-sm text-slate-500 hover:text-slate-800">
            V1 对照
          </a>
        </div>
      </div>

      <div className="border-t border-slate-200/80 bg-white">
        <div className={`${V2_PAGE_CLASS} py-2`}>
          <ArtifactProgressBar nodes={artifactNodes} />
        </div>
      </div>
    </header>
  );
}
