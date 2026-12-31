import { useEffect, useRef, useState } from 'react';

export type Row = Record<string, string>;
export type Level = string[];
export type Session = { user: string | null; admin: boolean; setup: boolean };
export const product = { instType: 'SPOT', name: '现货', tdMode: 'cash' };
export const clock = (ts: string) =>
  +ts ? new Date(+ts).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
export const number = (n: number) =>
  Number.isFinite(n) ? n.toLocaleString('en-US', { maximumFractionDigits: 12 }) : '—';
export const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败');

export async function request<T>(
  path: string,
  body?: object,
  method = body ? 'POST' : 'GET',
): Promise<T> {
  const res = await fetch(path, {
    method,
    signal: AbortSignal.timeout(10000),
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (
    path !== '/api/session' &&
    ((data.code === '50111' && data.msg === 'Missing API key or session') ||
      (data.code === '50120' && data.msg === 'Sign in first'))
  )
    location.reload();
  if (!res.ok) throw Error(data.msg || data.detail || res.statusText);
  return data;
}
export async function api<T = Row>(path: string, body?: object) {
  const { code, msg, data } = await request<{ code: string; msg: string; data: T[] }>(
    '/api/v5/' + path,
    body,
  );
  const first = data?.[0] as Row | undefined;
  if (String(code) !== '0' || (first?.sCode && String(first.sCode) !== '0'))
    throw Error(first?.sMsg || msg || '请求未成功');
  return data;
}
export const periods = ['1m', '5m', '15m', '1H', '4H', '1D'];
export function useSnapshot<T>(path: string, epoch: number) {
  const [state, set] = useState<{ path: string; data?: T[]; error?: string }>({ path });
  // Coalesce bursts while a request is in flight without starving slow connections.
  const refresh = useRef<() => void>(() => {});
  useEffect(() => {
    let active = true,
      running = false,
      queued = false;
    async function load() {
      if (!path) return;
      if (running) {
        queued = true;
        return;
      }
      running = true;
      do {
        queued = false;
        try {
          const data = await api<T>(path);
          if (active) set({ path, data });
        } catch (error) {
          if (active) set({ path, error: message(error) });
        }
      } while (active && queued);
      running = false;
    }
    refresh.current = () => void load();
    return () => {
      active = false;
    };
  }, [path]);
  useEffect(() => {
    refresh.current();
  }, [path, epoch]);
  return state.path === path ? state : { path };
}

export function subscribe(
  kind: 'public' | 'private',
  id: string,
  refresh: () => void,
  status: (s: string) => void,
  swap = false,
) {
  let closed = false,
    socket: WebSocket,
    retry: number,
    heartbeat: number,
    delay = 1000;
  function connect() {
    status('连接中');
    const ws = new WebSocket(
      (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/v5/' + kind,
    );
    socket = ws;
    ws.onopen = () => {
      if (closed) return;
      const args = channels(kind, id, swap);
      ws.send(JSON.stringify({ op: 'subscribe', args }));
      refresh();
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
          if (event.event === 'error') {
            rejected = true;
            status('订阅异常');
            return;
          }
          delay = 1000;
          if (!rejected) status('实时');
          if (event.data || event.event === 'subscribe') refresh();
        } catch {
          status('消息异常');
        }
      };
    };
    ws.onclose = () => {
      window.clearInterval(heartbeat);
      if (closed) return;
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
    socket.close();
  };
}
export function useStream(kind: 'public' | 'private', id: string, swap = false) {
  const [status, set] = useState('连接中');
  const [epoch, bump] = useState(0);
  useEffect(() => {
    if (!id) return;
    let pending = 0;
    const refresh = () => {
      if (!pending)
        pending = window.setTimeout(() => {
          pending = 0;
          bump((n) => n + 1);
        }, 400);
    };
    const stop = subscribe(kind, id, refresh, set, swap);
    const fallback = window.setInterval(refresh, 15000);
    window.addEventListener('focus', refresh);
    return () => {
      stop();
      window.clearTimeout(pending);
      window.clearInterval(fallback);
      window.removeEventListener('focus', refresh);
    };
  }, [kind, id, swap]);
  return { status: id ? status : '未连接', epoch, refresh: () => bump((n) => n + 1) };
}
export function cumulative(rows: Level[]) {
  let sum = 0;
  return rows.map(([px, sz]) => ({ px, sz, total: (sum += +sz) }));
}
export function channels(kind: 'public' | 'private', id: string, swap: boolean) {
  const instType = swap ? 'SWAP' : 'SPOT';
  if (kind === 'private')
    return [
      { channel: 'orders', instType },
      { channel: 'account' },
      ...(swap ? [{ channel: 'positions', instType }] : []),
    ];
  const args = ['books', 'trades', 'tickers'].map((channel) => ({ channel, instId: id }));
  if (swap)
    args.push(
      { channel: 'mark-price', instId: id },
      { channel: 'funding-rate', instId: id },
      { channel: 'index-tickers', instId: id.replace(/-SWAP$/, '') },
    );
  return args;
}
