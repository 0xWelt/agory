import { useEffect, useReducer, useRef, useState } from 'react';
import { authHeaders, disconnect, loginFrame } from './signing';

export type Row = Record<string, string>;
export type Level = string[];
export type Session = { user: string | null; admin: boolean; setup: boolean };
export const product = { instType: 'SPOT', name: '现货', tdMode: 'cash' };
export const clock = (ts: string) =>
  +ts ? new Date(+ts).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
export const number = (n: number) =>
  Number.isFinite(n) ? n.toLocaleString('en-US', { maximumFractionDigits: 12 }) : '—';
const errors = new Map<string, string>([
  ['Insufficient margin', '可用保证金不足。'],
  ['Insufficient available margin', '可用保证金不足。'],
  ['Suspend the swap market first', '请先暂停对应的永续合约。'],
  ['Resume the spot market first', '请先恢复对应的现货交易对。'],
  ['Cancel orders and close positions first', '请先撤销该品种的挂单并平仓。'],
  ['Invalid pair or minimum size', '交易对或最小数量无效。'],
  ['Notional exceeds settlement precision', '价格步长与数量步长的乘积不能超过 8 位小数。'],
  ['Instrument already exists', '该交易品种已存在。'],
  ['Invalid or existing username', '用户名无效或已存在。'],
  ['Parameter ip error', 'IP 地址或网段格式有误，请检查后重试。'],
  ['Each API key can bind up to 20 IP addresses', '每把密钥最多可绑定 20 个地址或网段。'],
  ['Each account can create up to 50 API keys', '密钥数量已达 50 把上限，请先撤销不用的密钥。'],
  ['Account already exists', '该账户名称已被使用。'],
  ['Invalid standard sub-account', '子账户名称应为 6 至 20 位字母或数字，至少含一个字母。'],
  ['Parameter label error', '备注格式有误，请检查后再试。'],
  ['Invalid credentials', '用户名或密码错误。'],
  ['Cancel active orders first', '请先撤销该账户的挂单。'],
  ['Close positions first', '请先平掉该账户的仓位。'],
  [
    'Close positions and cancel orders before changing mode',
    '切换持仓模式前，请先撤销挂单并平仓。',
  ],
  ['Order exceeds the position limit at this leverage', '委托超过当前杠杆的仓位上限。'],
  ['Leverage exceeds the maximum at this position size', '杠杆超过当前持仓档位上限。'],
  ['Cancel active orders before changing leverage', '调整杠杆前，请先撤销挂单。'],
  ['Cancel pending orders and strategies before switching modes', '请先撤销委托和策略。'],
  ['Close incompatible positions before switching modes', '请先平掉永续仓位。'],
  ['Cancel pending spot orders before switching fee currency', '请先撤销现货委托和策略。'],
  ['Unsupported fee currency for this account mode', '请切换到现货模式后调整手续费。'],
  ['Insufficient balance for the spot fee in quote currency', '余额不足以支付计价币手续费。'],
  ['Insufficient balance', '可用余额不足。'],
  ['Insufficient cross collateral', '全仓可用保证金不足。'],
  ['Cannot release collateral', '当前无法释放这部分保证金，请检查标记价格与仓位风险。'],
  ['A fresh spot index is required to increase exposure', '指数待更新，暂时无法增加仓位。'],
  ['Missing fresh cross mark', '全仓标记价格待更新。'],
  ['Budget too small or book empty', '金额不足或暂无可用对手单。'],
  ['Cancel closing orders first', '请先撤销该仓位的平仓委托。'],
  ['Insufficient unreserved position', '可平数量不足。'],
  ['Cancel competing orders before reversal', '反向开仓前，请先撤销该仓位的其他委托。'],
  ['New size is below executed size', '新总数量不能小于已成交数量。'],
  ['Market suspended', '该品种已暂停交易。'],
]);
export class ApiError extends Error {
  code: string;
  constructor(code: string, detail: string) {
    super(detail);
    this.code = code;
  }
}

export function message(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === '51196') return '预挂单期间只接受限价委托。';
    if (error.code === '51185') return '委托金额超过该品种的单笔上限，请核对数量和价格。';
    if (error.code === '54012') return '该合约深度不足，目前只能挂单、撤单或追加保证金。';
    if (error.code === '54044') return '该交易对已关闭价格改善，请刷新盘口。';
    if (error.code === '54046') return '该账户暂时无法使用价格改善流动性。';
    if (error.code === '51006') return '委托价格超出当前限价，请核对最新边界。';
    if (error.code === '50016') return '委托参数不兼容，请核对成交设置。';
    if (error.code === '51506') return '该委托类型不支持改单。';
    if (error.code === '50110') return '当前来源与密钥绑定的 IP 不符。';
    if (error.code === '50105' || error.code === '50113') return '本地密钥或签名口令不匹配。';
    if (error.code === '59500') return '需要使用主账户密钥。';
    if (error.code === '59508') return '子账户已冻结。';
    if (error.code === '59510') return '未找到该子账户。';
    if (error.code === '58102') return '划转过于频繁，请稍后再试。';
    if (error.code === '70060') return '请选择同一组内的两个不同账户。';
    if (error.code === '70061') return '请检查来源仓位的方向和可移张数。';
    if (error.code === '70062') return '转出账户已用完近 24 小时移仓额度。';
    if (error.code === '70064') return '来源仓位不存在，请核对持仓编号。';
    if (error.code === '70065') return '缺少移仓价格。请检查最近 60 分钟的标记价。';
    if (error.code === '70066') return '现货模式账户无法移仓。';
    if (error.code === '58116') return '可划转资金不足，请刷新余额。';
    if (error.code === '58121') return '全仓风险或标记价格限制了本次划转。';
    if (error.code === '50011') return '请求达到频率上限，请稍后再试。';
    if (error.code === '50061') return '账户下单和改单频率已达上限，请稍后再试。';
  }
  return error instanceof Error ? errors.get(error.message) || error.message : '请求失败';
}

export async function request<T>(
  path: string,
  body?: object,
  method = body ? 'POST' : 'GET',
): Promise<T> {
  const wire = path.startsWith('/api/v5/');
  const secure = /^\/api\/v5\/(account|trade|asset|users)\//.test(path);
  const raw = JSON.stringify(body);
  const headers = new Headers(body ? { 'Content-Type': 'application/json' } : undefined);
  if (method === 'POST' && path === '/api/v5/account/demo-adjust-balance')
    headers.set('x-simulated-trading', '1');
  if (secure) {
    const auth = await authHeaders(method, path, raw ?? '');
    for (const [name, value] of Object.entries(auth)) headers.set(name, value);
  }
  const res = await fetch(path, {
    method,
    headers,
    body: raw,
    signal: AbortSignal.timeout(10000),
    credentials: wire ? 'omit' : 'same-origin',
    redirect: 'error',
  });
  const data = await res.json();
  if (
    (secure && data.code === '50119') ||
    (!wire && path !== '/api/session' && data.code === '50111')
  )
    location.reload();
  if (!res.ok) {
    if (wire && data.code && res.status < 500)
      throw new ApiError(String(data.code), data.msg || res.statusText);
    throw Error(data.msg || data.detail || res.statusText);
  }
  return data;
}
export async function api<T = Row>(path: string, body?: object) {
  const { code, msg, data } = await request<{ code: string; msg: string; data: T[] }>(
    '/api/v5/' + path,
    body,
  );
  const first = data?.[0] as Row | undefined;
  // The switch precheck uses sCode to report blockers in a successful GET result.
  const precheck = !body && path.split('?')[0] === 'account/set-account-switch-precheck';
  if (String(code) !== '0' || (!precheck && first?.sCode && String(first.sCode) !== '0'))
    throw new ApiError(String(first?.sCode || code), first?.sMsg || msg || '请求未成功');
  return data;
}
export const periods = ['1m', '5m', '15m', '1H', '4H', '1D'];
type Snapshot<T> = { path: string; data?: T[]; error?: string };

// Share the next read time across filters and remounts. Never share account data.
const slowReads = new Map<string, number>();

// Only background reads use this queue. A write or an explicit order
// reconciliation always goes directly through api() exactly once.
export function snapshotReader<T>(
  path: string,
  fetchRows: (path: string) => Promise<T[]>,
  publish: (value: Snapshot<T>) => void,
) {
  const operation = path.split('?')[0];
  const shared =
    operation === 'asset/asset-valuation' ||
    operation === 'account/move-positions-history' ||
    operation === 'market/platform-24-volume' ||
    operation.startsWith('rubik/stat/');
  const gap =
    shared || operation === 'asset/bills-history'
      ? operation.startsWith('rubik/stat/')
        ? 450
        : 1100
      : [
            'account/config',
            'account/trade-fee',
            'account/adjust-leverage-info',
            'account/bills-archive',
            'account/subaccount/balances',
            'asset/subaccount/balances',
          ].includes(operation)
        ? 450
        : 225;
  let active = true,
    running = false,
    queued = false;
  let timer: number | undefined,
    next = 0,
    backoff = 2100;
  function refresh() {
    if (!active || !path || timer !== undefined) return;
    if (running) {
      queued = true;
      return;
    }
    const delay =
      (shared ? Math.max(slowReads.get(operation) || 0, next) : next) - performance.now();
    if (delay > 0) {
      timer = window.setTimeout(() => {
        timer = undefined;
        refresh();
      }, Math.ceil(delay));
      return;
    }
    void load();
  }
  async function load() {
    running = true;
    next = performance.now() + gap;
    if (shared) slowReads.set(operation, next);
    try {
      const data = await fetchRows(path);
      backoff = 2100;
      if (active) publish({ path, data });
    } catch (error) {
      if (!active) return;
      if (error instanceof ApiError && error.code === '50011') {
        next = performance.now() + backoff;
        backoff = Math.min(15000, backoff * 2);
        queued = true;
        publish({ path, error: '查询达到频率上限，稍后自动刷新。' });
      } else publish({ path, error: message(error) });
    } finally {
      running = false;
      if (queued) {
        queued = false;
        refresh();
      }
    }
  }
  return {
    refresh,
    stop: () => {
      active = false;
      window.clearTimeout(timer);
    },
  };
}

export function useSnapshot<T>(
  path: string,
  epoch: number,
  fetchRows: (path: string) => Promise<T[]> = api,
) {
  const [state, set] = useState<Snapshot<T>>({ path });
  const refresh = useRef<() => void>(() => {});
  useEffect(() => {
    const reader = snapshotReader(path, fetchRows, set);
    refresh.current = reader.refresh;
    return reader.stop;
  }, [path, fetchRows]);
  useEffect(() => {
    refresh.current();
  }, [path, epoch, fetchRows]);
  return state.path === path ? state : { path };
}

// Switching products can recreate both public and private sockets at once.
const openings: number[] = [];
function connectionDelay() {
  const now = performance.now();
  while (openings.length && now - openings[0] >= 1025) openings.shift();
  if (openings.length >= 3) return Math.ceil(1025 - (now - openings[0]));
  openings.push(now);
  return 0;
}

export function subscribe(
  kind: 'public' | 'private' | 'business',
  id: string,
  refresh: (channel?: string) => void,
  status: (s: string) => void,
  swap = false,
  depth: Depth = 'books',
) {
  let closed = false,
    socket: WebSocket | undefined,
    retry: number,
    heartbeat: number,
    delay = 1000;
  function connect() {
    if (closed) return;
    status('连接中');
    const wait = connectionDelay();
    if (wait) {
      retry = window.setTimeout(connect, wait);
      return;
    }
    const ws = new WebSocket(
      (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/v5/' + kind,
    );
    socket = ws;
    ws.onopen = () => {
      if (closed) return;
      const args = channels(kind, id, swap, depth);
      let ready = kind === 'public';
      function join() {
        ws.send(JSON.stringify({ op: 'subscribe', args }));
        refresh();
      }
      let seen = Date.now();
      heartbeat = window.setInterval(() => {
        if (Date.now() - seen > 45000) ws.close();
        else if (ws.readyState === 1) ws.send('ping');
      }, 20000);
      let rejected = false;
      ws.onmessage = ({ data }) => {
        if (closed) return;
        seen = Date.now();
        if (data === 'pong') return;
        try {
          const event = JSON.parse(data);
          if (event.event === 'channel-conn-count-error') {
            rejected = true;
            status('连接数已达上限');
            return;
          }
          if (event.event === 'channel-conn-count') return;
          if (event.event === 'error') {
            if (kind !== 'public' && event.code === '60032') location.reload();
            rejected = true;
            status('订阅异常');
            return;
          }
          if (!ready) {
            if (event.event === 'login' && event.code === '0') {
              ready = true;
              join();
            } else status('认证异常');
            return;
          }
          delay = 1000;
          if (!rejected) status('实时');
          if (event.event === 'subscribe') refresh();
          else if (event.data) {
            // Missing or unknown metadata falls back to a full reconciliation.
            refresh(args.find((arg) => arg.channel === event.arg?.channel)?.channel);
          }
        } catch {
          status('消息异常');
        }
      };
      if (ready) join();
      else
        void loginFrame()
          .then((frame) => {
            if (!closed && socket === ws && ws.readyState === 1) ws.send(JSON.stringify(frame));
          })
          .catch(() => {
            if (!closed && socket === ws) {
              status('认证异常');
              ws.close();
            }
          });
    };
    ws.onclose = (event) => {
      window.clearInterval(heartbeat);
      if (closed) return;
      if (kind !== 'public' && event.code === 4007) {
        disconnect();
        location.reload();
        return;
      }
      status('重连中');
      retry = window.setTimeout(connect, delay);
      delay = Math.min(delay * 2, 15000);
    };
  }
  connect();
  return () => {
    closed = true;
    window.clearTimeout(retry);
    window.clearInterval(heartbeat);
    socket?.close();
  };
}
export function openingPhase(m: Row, ts?: string) {
  const end = Number(m.contTdSwTime);
  if (m.openType !== 'pre_quote' || !Number.isSafeInteger(end) || end <= 0)
    return { stage: 'live', wait: 0 };
  const now = Number(ts);
  if (!Number.isSafeInteger(now) || now <= 0) return { stage: 'checking', wait: 0 };
  if (now < end) return { stage: 'collect', wait: end - now };
  const remaining = end + 300000 - now;
  return remaining > 0 ? { stage: 'guard', wait: remaining } : { stage: 'live', wait: 0 };
}

export function availableMarkets(data: Row[] | undefined, swap: boolean) {
  return (data || [])
    .filter((m) => !m.state || m.state === 'live' || (swap && m.state === 'post_only'))
    .sort((a, b) => a.instId.localeCompare(b.instId));
}

export type Depth = 'books' | 'books-rpi';
export function depthChannel(m: Row): Depth {
  // A zero spacing is still a configured market. Blank fields mean disabled.
  return m.rpiMinLevel || m.rpiMinPxBand ? 'books-rpi' : 'books';
}
type Channel =
  | Depth
  | 'trades'
  | 'tickers'
  | 'price-limit'
  | 'mark-price'
  | 'index-tickers'
  | 'funding-rate'
  | 'open-interest'
  | 'instruments'
  | 'orders'
  | 'orders-algo'
  | 'algo-advance'
  | 'positions'
  | 'account';
export type Epoch = (...channels: Channel[]) => number;

type Versions = ReadonlyMap<string, number>;

// Retain every channel in a burst. Reconnecting, refocusing and periodic checks
// still invalidate every reader when a narrow refresh is already queued.
export function batchChanges(publish: (channels: Set<string>) => void) {
  let dirty = new Set<string>();
  let timer: number | undefined;
  function schedule(channel = '*') {
    dirty.add(channel);
    if (timer !== undefined) return;
    timer = window.setTimeout(() => {
      timer = undefined;
      const batch = dirty;
      dirty = new Set();
      publish(batch);
    }, 400);
  }
  return { schedule, stop: () => window.clearTimeout(timer) };
}

export function advance(current: Versions, changed: Set<string>): Versions {
  const next = new Map(current);
  for (const channel of changed) next.set(channel, (next.get(channel) ?? 0) + 1);
  return next;
}

export function epochOf(current: Versions): Epoch {
  return (...channels) =>
    channels.reduce((n, channel) => n + (current.get(channel) ?? 0), current.get('*') ?? 0);
}

export function useStream(
  kind: 'public' | 'private' | 'business',
  id: string,
  swap = false,
  depth: Depth = 'books',
) {
  const [status, set] = useState('连接中');
  const [versions, bump] = useReducer(advance, new Map<string, number>());
  useEffect(() => {
    if (!id) return;
    const batch = batchChanges(bump);
    const full = () => batch.schedule();
    const stop = subscribe(kind, id, batch.schedule, set, swap, depth);
    const fallback = window.setInterval(full, 15000);
    window.addEventListener('focus', full);
    return () => {
      stop();
      batch.stop();
      window.clearInterval(fallback);
      window.removeEventListener('focus', full);
    };
  }, [kind, id, swap, depth]);
  return {
    status: id ? status : '未连接',
    epoch: epochOf(versions),
    refresh: () => bump(new Set(['*'])),
  };
}
export function cumulative(rows: Level[]) {
  let sum = 0;
  return rows.map(([px, sz]) => ({ px, sz, total: (sum += +sz) }));
}
export function channels(
  kind: 'public' | 'private' | 'business',
  id: string,
  swap: boolean,
  depth: Depth = 'books',
) {
  const instType = swap ? 'SWAP' : 'SPOT';
  if (kind === 'business')
    return [
      { channel: 'orders-algo', instType, instId: id },
      { channel: 'algo-advance', instType, instId: id },
    ];
  if (kind === 'private')
    return [
      { channel: 'orders', instType },
      { channel: 'account' },
      ...(swap ? [{ channel: 'positions', instType }] : []),
    ];
  const args = [depth, 'trades', 'tickers', 'price-limit'].map((channel) => ({
    channel,
    instId: id,
  }));
  if (swap)
    args.push(
      { channel: 'mark-price', instId: id },
      { channel: 'funding-rate', instId: id },
      { channel: 'open-interest', instId: id },
      { channel: 'index-tickers', instId: id.replace(/-SWAP$/, '') },
    );
  return [...args, { channel: 'instruments', instType }];
}
