/**
 * V2 路由鉴权门：未登录跳转 /v2/login；已登录注入用户到子树。
 */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import {
  clearAuth,
  fetchMe,
  loadAuth,
  type AuthState,
  type AuthUser,
} from '../../services/auth';
import { SessionLoadingPage } from './SessionLoadErrorPage';

type AuthContextValue = {
  user: AuthUser;
  token: string;
  logout: () => void;
  refresh: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthGate');
  }
  return ctx;
}

export function useOptionalAuth(): AuthContextValue | null {
  return useContext(AuthContext);
}

export default function AuthGate({ children }: { children: ReactNode }) {
  const location = useLocation();
  const [boot, setBoot] = useState<'loading' | 'ok' | 'guest'>('loading');
  const [auth, setAuth] = useState<AuthState | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const local = loadAuth();
      if (!local) {
        if (!cancelled) {
          setAuth(null);
          setBoot('guest');
        }
        return;
      }
      const me = await fetchMe();
      if (cancelled) return;
      if (!me) {
        clearAuth();
        setAuth(null);
        setBoot('guest');
        return;
      }
      setAuth({ token: local.token, user: me });
      setBoot('ok');
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const value = useMemo<AuthContextValue | null>(() => {
    if (!auth) return null;
    return {
      user: auth.user,
      token: auth.token,
      logout: () => {
        clearAuth();
        setAuth(null);
        setBoot('guest');
      },
      refresh: async () => {
        const me = await fetchMe();
        const local = loadAuth();
        if (me && local) {
          setAuth({ token: local.token, user: me });
          setBoot('ok');
        }
      },
    };
  }, [auth]);

  if (boot === 'loading') {
    return <SessionLoadingPage />;
  }

  if (boot === 'guest' || !value) {
    return <Navigate to="/v2/login" replace state={{ from: location.pathname }} />;
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
