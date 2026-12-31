import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Loader2, AlertCircle } from 'lucide-react';
import { Card, CardContent } from '@/components/ui/card';
import { useAuthStore } from '../stores/authStore';
import { ticketLogin } from '../api/auth';

const PHONE_REDIRECT_RE = /^\/(?!\/)/;

function safeRedirect(raw: string | null): string {
  const path = (raw || '').trim();
  if (!path || !PHONE_REDIRECT_RE.test(path) || path.includes('\\')) return '/assistant';
  return path;
}

function extractError(err: unknown, fallback: string): string {
  const data = (err as { response?: { data?: { detail?: unknown } } })?.response?.data;
  if (!data) return fallback;
  if (typeof data.detail === 'string') return data.detail;
  if (data.detail && typeof data.detail === 'object') {
    const m = (data.detail as { message?: string }).message;
    if (m) return m;
  }
  return fallback;
}

// 一次性票据登录落地页：/sso?ticket=xxx&redirect=/assistant
// 其他系统后台签发 ticket → 浏览器带 ticket 跳到这里 → 换 JWT → 进目标页。
export default function SsoPage() {
  const navigate = useNavigate();
  const { setAuth } = useAuthStore();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [redirectNow, setRedirectNow] = useState(false);
  const startedRef = useRef(false);
  const ticketRef = useRef('');
  const redirectRef = useRef('/assistant');

  const doLogin = useCallback(async (ticket: string) => {
    setError('');
    setLoading(true);
    try {
      const res = await ticketLogin(ticket);
      if (res.ok && res.data) {
        const d = res.data;
        setAuth(d.access_token, d.refresh_token, d.user, d.user.permissions);
        setRedirectNow(true);
      } else {
        setError(res.msg || '登录失败，请重新从原系统发起跳转');
      }
    } catch (err: unknown) {
      setError(extractError(err, '登录失败，请重新从原系统发起跳转'));
    } finally {
      setLoading(false);
    }
  }, [setAuth]);

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    const params = new URLSearchParams(window.location.search);
    const ticket = (params.get('ticket') || '').trim();
    redirectRef.current = safeRedirect(params.get('redirect'));
    // 立刻把 ticket 从地址栏抹掉（不留在历史 / Referer）
    window.history.replaceState(null, '', window.location.pathname);
    ticketRef.current = ticket;
    if (!ticket) {
      // 没有票据：已登录直接进目标页，否则提示去登录
      if (useAuthStore.getState().isAuthenticated) {
        setLoading(false);
        setRedirectNow(true);
        return;
      }
      setLoading(false);
      setError('缺少登录票据，请重新从原系统发起跳转');
      return;
    }
    // 有票据就总是按票据身份登录（已登录也覆盖切换，避免显示旧账号）
    doLogin(ticket);
  }, [doLogin]);

  useEffect(() => {
    if (redirectNow) {
      navigate(redirectRef.current, { replace: true });
    }
  }, [redirectNow, navigate]);

  const redirect = redirectRef.current;
  const qIdx = redirect.indexOf('?');
  const loginState = {
    from: {
      pathname: qIdx < 0 ? redirect : redirect.slice(0, qIdx),
      search: qIdx < 0 ? '' : redirect.slice(qIdx),
    },
  };

  return (
    <div className="login-page relative flex min-h-screen items-center justify-center overflow-hidden p-4">
      <div
        aria-hidden
        className="absolute inset-0 bg-cover bg-center"
        style={{ backgroundImage: "url('/idc.jpg')" }}
      />
      <div aria-hidden className="absolute inset-0 bg-black/20" />

      <Card className="relative z-10 w-full max-w-[450px] overflow-hidden rounded-3xl border border-white/20 bg-white/10 text-white shadow-2xl backdrop-blur-xl">
        <div
          aria-hidden
          className="pointer-events-none absolute inset-0 bg-gradient-to-br from-white/20 via-white/10 to-transparent"
        />
        <CardContent className="relative flex flex-col items-center gap-4 px-10 py-10">
          <h1 className="text-2xl font-medium text-white drop-shadow-md">智能运维平台</h1>

          {loading ? (
            <div className="flex flex-col items-center gap-3 py-6">
              <Loader2 className="size-8 animate-spin text-white/80" />
              <p className="text-sm text-white/80">正在登录…</p>
            </div>
          ) : error ? (
            <div className="flex w-full flex-col items-center gap-4 py-2">
              <div className="flex items-start gap-2 text-sm text-red-200">
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <span>{error}</span>
              </div>
              <div className="flex gap-3">
                {ticketRef.current && (
                  <button
                    onClick={() => doLogin(ticketRef.current)}
                    className="rounded-lg border border-white/30 bg-white/10 px-4 py-2 text-sm text-white transition-colors hover:bg-white/20"
                  >
                    重试
                  </button>
                )}
                <Link
                  to="/login"
                  state={loginState}
                  className="rounded-lg bg-white/90 px-4 py-2 text-sm font-medium text-slate-800 transition-colors hover:bg-white"
                >
                  去登录
                </Link>
              </div>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
