import { createHmac } from 'node:crypto';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { activate, disconnect, loginFrame } from './signing';
import { api, request, subscribe } from './market';

const demo = { apiKey: 'demo', secretKey: 'simulated', passphrase: 'phrase' };
const proof = (message: string) =>
  createHmac('sha256', demo.secretKey).update(message).digest('base64');
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test('REST signs exact encoded bytes without management cookies', async () => {
  await activate(demo);
  const send = vi.fn(async (_path: string, _options: RequestInit) =>
    Response.json({ code: '0', data: [] }),
  );
  vi.stubGlobal('fetch', send);
  await api('account/balance?ccy=BTC%2CUSDT');
  await api('trade/order', { instId: 'BTC-USDT', sz: '1' });
  for (const [path, options] of send.mock.calls) {
    const headers = new Headers(options.headers);
    const ts = headers.get('OK-ACCESS-TIMESTAMP')!;
    expect(new Date(ts).toISOString()).toBe(ts);
    expect(headers.get('OK-ACCESS-KEY')).toBe(demo.apiKey);
    expect(headers.get('OK-ACCESS-PASSPHRASE')).toBe(demo.passphrase);
    expect(headers.get('OK-ACCESS-SIGN')).toBe(
      proof(ts + options.method + path + (typeof options.body === 'string' ? options.body : '')),
    );
    expect(options.credentials).toBe('omit');
    expect(options.redirect).toBe('error');
  }
  expect(send.mock.calls[1][1].body).toBe('{"instId":"BTC-USDT","sz":"1"}');
  await api('market/ticker?instId=BTC-USDT');
  await request('/api/keys');
  for (const [, options] of send.mock.calls.slice(2))
    expect(new Headers(options.headers).has('OK-ACCESS-KEY')).toBe(false);
  expect(send.mock.calls[3][1].credentials).toBe('same-origin');
  disconnect();
  await expect(api('trade/order', {})).rejects.toThrow('重新连接');
  await expect(loginFrame()).rejects.toThrow('重新连接');
  expect(send).toHaveBeenCalledTimes(4);
});

test('every private socket signs in and waits for success before subscribing', async () => {
  await activate(demo);
  vi.stubGlobal('window', globalThis);
  const reload = vi.fn();
  vi.stubGlobal('location', { protocol: 'https:', host: 'local', reload });
  const sockets: Socket[] = [];
  class Socket {
    readyState = 1;
    constructor() {
      sockets.push(this);
    }
    send = vi.fn();
    close = vi.fn();
    onopen = vi.fn();
    onclose = vi.fn();
    onmessage = vi.fn();
  }
  vi.stubGlobal('WebSocket', Socket);
  const refresh = vi.fn();
  const status = vi.fn();
  const stop = subscribe('private', 'alice', refresh, status);
  try {
    for (let i = 0; i < 2; i++) {
      const socket = sockets[i];
      socket.onopen();
      await vi.waitFor(() => expect(socket.send).toHaveBeenCalledTimes(1));
      const login = JSON.parse(socket.send.mock.calls[0][0]);
      expect(login.op).toBe('login');
      const { timestamp, sign, apiKey, passphrase } = login.args[0];
      expect(timestamp).toMatch(/^\d{10}$/);
      expect(sign).toBe(proof(timestamp + 'GET/users/self/verify'));
      expect([apiKey, passphrase]).toEqual(['demo', 'phrase']);
      socket.onmessage({ data: 'pong' });
      expect(socket.send).toHaveBeenCalledTimes(1);
      socket.onmessage({ data: '{"event":"login","code":"0"}' });
      expect(JSON.parse(socket.send.mock.calls[1][0]).op).toBe('subscribe');
      socket.onmessage({ data: '{"event":"subscribe"}' });
      socket.onmessage({
        data: '{"event":"channel-conn-count-error","channel":"orders","connCount":"30"}',
      });
      socket.onmessage({
        data: '{"event":"channel-conn-count","channel":"account","connCount":"1"}',
      });
      socket.onmessage({ data: '{"data":[]}' });
      expect(status).toHaveBeenLastCalledWith('连接数已达上限');
      if (!i) {
        vi.useFakeTimers();
        socket.onclose({ code: 4004 });
        expect(reload).not.toHaveBeenCalled();
        vi.advanceTimersByTime(1000);
        vi.useRealTimers();
      } else {
        vi.useFakeTimers();
        socket.onclose({ code: 4007 });
        expect(reload).toHaveBeenCalledTimes(1);
        await expect(loginFrame()).rejects.toThrow('重新连接');
        vi.advanceTimersByTime(15000);
        expect(sockets).toHaveLength(2);
      }
    }
  } finally {
    stop();
  }
});
