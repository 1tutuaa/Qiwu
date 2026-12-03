// 后端请求封装：token 管理 + Result 统一处理。
//
// 后端响应结构是 Result<T> = { code, message, data }：
//   code === 'OK' 表示成功；其他 code（INVALID_REQUEST / INSUFFICIENT_BALANCE 等）
//   是业务结果而不是服务器错误——前端按 code 分支处理，绝不解析文案。


export interface ApiResult<T> {
  code: string;
  message: string;
  data: T;
}

let token: string | null = localStorage.getItem('shop_auth_token');
let currentUserId: string | number | null = null;
try { currentUserId = token ? JSON.parse(localStorage.getItem('shop_auth_user') || 'null') : null; } catch { /* 无效本地身份按未登录处理。 */ }

// 登录或退出会改变会话标识；同一会话的 JWT 续签不应中断正在接收的 SSE。
const sessionKey = 'shop_auth_session';
let session = localStorage.getItem(sessionKey);
if (token && !session) {
  session = crypto.randomUUID();
  localStorage.setItem(sessionKey, session);
}
window.addEventListener('storage', e => {
  if ((e.key === sessionKey || e.key === null) && localStorage.getItem(sessionKey) !== session) location.reload();
});
export function getToken() {
  return localStorage.getItem(sessionKey) === session ? localStorage.getItem('shop_auth_token') : null;
}
// 这里只比较服务端签发的到期时间，以免较慢的并发响应覆盖更新的令牌。
function expiresAt(value: string): number {
  try {
    const payload = value.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    return Number(JSON.parse(atob(payload)).exp) || 0;
  } catch { return 0; }
}
export function requestAuth() {
  const originalSession = session;
  const originalToken = getToken();
  function checkIdentity() {
    if (originalSession !== session || session !== localStorage.getItem(sessionKey))
      throw new BizError('IDENTITY_CHANGED', '身份已切换，请在当前身份下继续');
  }
  function receive(response: Response) {
    checkIdentity();
    const latest = getToken();
    if (!originalToken || !latest) return;
    if (response.status === 401) {
      if (latest === originalToken) logout();
      return;
    }
    const renewed = response.headers.get('X-Renewed-Token');
    if (renewed && (latest === originalToken || expiresAt(renewed) > expiresAt(latest))) {
      localStorage.setItem('shop_auth_token', renewed);
    }
  }
  return {token: originalToken, checkIdentity, receive};
}
export function getUserId() { return currentUserId; }

interface LoginSession { token: string; userId: string }

async function accountRequest(path: string, username: string, password: string) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) throw new Error('登录服务暂时不可用，请稍后重试');
  const result = await response.json();
  if (result.code !== 'OK') throw new Error(result.message);
  return result.data;
}

export async function register(username: string, password: string): Promise<void> {
  await accountRequest('/api/auth/register', username, password);
}

export async function login(username: string, password: string): Promise<string> {
  const session = await accountRequest('/api/auth/login', username, password) as LoginSession;
  token = session.token;
  beginLoginSession();
  currentUserId = String(session.userId);
  localStorage.setItem('shop_auth_token', token);
  localStorage.setItem('shop_auth_user', JSON.stringify(currentUserId));
  return token;
}

function beginLoginSession() {
  session = crypto.randomUUID();
  localStorage.setItem(sessionKey, session);
}
export function logout() {
  const previousToken = getToken();
  session = null;
  localStorage.removeItem(sessionKey);
  token = null;
  currentUserId = null;
  localStorage.removeItem('shop_auth_token');
  localStorage.removeItem('shop_auth_user');
  window.dispatchEvent(new Event('dash:logout'));
  if (previousToken) void fetch('/api/auth/logout', {
    method: 'POST', headers: { Authorization: `Bearer ${previousToken}` },
  }).catch(() => {});
}

export class BizError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

/** 发请求并返回 data；code 非 OK 时抛 BizError（带业务码） */
async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const auth = requestAuth();
  const requestToken = auth.token;
  const headers: Record<string, string> = {};
  if (requestToken) headers['Authorization'] = `Bearer ${requestToken}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const resp = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  auth.receive(resp);
  if (resp.status === 401) {
    throw new BizError('UNAUTHORIZED', '会话已过期，请重新登录');
  }
  if (!resp.ok) throw new BizError('HTTP_ERROR', '服务暂时不可用，请稍后重试');
  // 后端所有 long 都序列化为 string；仅金额转安全整数，ID 保留原始字符串。
  const result = JSON.parse(await resp.text(), (key, value) => {
    if (['amountCents', 'availableCents', 'frozenCents'].includes(key)) {
      const amount = Number(value);
      if (!Number.isSafeInteger(amount)) throw new BizError('INVALID_AMOUNT', '金额数据超出可显示范围');
      return amount;
    }
    return value;
  }) as ApiResult<T>;
  if (result.code !== 'OK') throw new BizError(result.code, result.message);
  return result.data;
}

export const api = {
  health: () => request<{ status: string }>('/api/health'),
  wallet: () => request<{ availableCents: number; frozenCents: number }>('/api/wallet'),
  ledger: () => request<{
    time: string; direction: string; amountCents: number;
    refType: string; refId: string; bizNo: string;
  }[]>('/api/wallet/ledger'),
};

/** 金额展示：分转元。 */
export function yuan(cents: number): string {
  return `¥${(cents / 100).toFixed(2)}`;
}
