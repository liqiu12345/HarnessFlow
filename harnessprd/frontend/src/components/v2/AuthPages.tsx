/**
 * V2 登录 / 注册最小页。演示账号：admin/admin123、member/member123。
 */
import { FormEvent, useState } from 'react';
import { Link, useNavigate, useLocation } from 'react-router-dom';
import { Sparkles } from 'lucide-react';
import { login, register, saveAuth, type AuthState } from '../../services/auth';
import { V2_PAGE_CLASS } from '../../constants/v2Layout';

type Mode = 'login' | 'register';

type AuthPagesProps = {
  mode: Mode;
  onAuthed?: (state: AuthState) => void;
};

export default function AuthPages({ mode, onAuthed }: AuthPagesProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const from = (location.state as { from?: string } | null)?.from || '/v2';

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const state = mode === 'login'
        ? await login(username.trim(), password)
        : await register(username.trim(), password);
      saveAuth(state);
      onAuthed?.(state);
      navigate(from, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : '认证失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-gradient-to-b from-slate-100 to-slate-50">
      <div className={`${V2_PAGE_CLASS} flex min-h-screen flex-col items-center justify-center py-12`}>
        <div className="mb-8 flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-slate-900 text-white">
            <Sparkles className="h-5 w-5" />
          </div>
          <div>
            <div className="text-lg font-semibold text-slate-900">HarnessPRD V2</div>
            <div className="text-sm text-slate-500">JWT 隔离的结构化需求工作台</div>
          </div>
        </div>

        <form
          onSubmit={handleSubmit}
          className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-sm"
        >
          <h1 className="text-xl font-semibold text-slate-900">
            {mode === 'login' ? '登录' : '注册'}
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            {mode === 'login'
              ? '演示：admin / admin123（管理员）或 member / member123'
              : '注册后默认为 member 角色'}
          </p>

          <label className="mt-6 block text-sm font-medium text-slate-700">
            用户名
            <input
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm outline-none focus:border-slate-500"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              required
            />
          </label>

          <label className="mt-4 block text-sm font-medium text-slate-700">
            密码
            <input
              type="password"
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm outline-none focus:border-slate-500"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              required
              minLength={6}
            />
          </label>

          {error ? (
            <div className="mt-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {error}
            </div>
          ) : null}

          <button
            type="submit"
            disabled={loading}
            className="mt-6 w-full rounded-lg bg-slate-900 px-3 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-60"
          >
            {loading ? '处理中…' : mode === 'login' ? '登录' : '注册并进入'}
          </button>

          <div className="mt-4 text-center text-sm text-slate-500">
            {mode === 'login' ? (
              <>
                没有账号？{' '}
                <Link to="/v2/register" className="font-medium text-slate-800 hover:underline">
                  注册
                </Link>
              </>
            ) : (
              <>
                已有账号？{' '}
                <Link to="/v2/login" className="font-medium text-slate-800 hover:underline">
                  登录
                </Link>
              </>
            )}
          </div>
          <div className="mt-3 text-center text-xs text-slate-400">
            <a href="/" className="hover:text-slate-600">
              打开 V1 对照（无需登录）
            </a>
          </div>
        </form>
      </div>
    </div>
  );
}
