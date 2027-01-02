import { afterEach, expect, test, vi } from 'vite-plus/test';
import { billLabel, size, payload, positive } from './orders';
import { activate, disconnect } from './signing';
import { api, cumulative, subscribe } from './market';
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
test('size rounds down to lots without losing an exact final lot', () => {
  expect(size('0.3', '0.1', '0.01', 100)).toBe('3');
  expect(size('101', '3', '0.05', 25)).toBe('8.4');
  expect(size('5', '0', '1', 100)).toBe('');
  expect(positive('1e9')).toBe(false);
});
test('spot market buys spend quote currency while sells specify base', () => {
  const buy = payload('BTC-USDT', 'buy', 'market', '10', '30');
  expect(buy).not.toHaveProperty('px');
  expect(buy).toHaveProperty('tgtCcy', 'quote_ccy');
  expect(payload('BTC-USDT', 'sell', 'market', '', '1')).toHaveProperty('tgtCcy', 'base_ccy');
  for (const kind of ['limit', 'post_only', 'ioc', 'fok'])
    expect(payload('BTC-USDT', 'buy', kind, '10', '2')).toEqual({
      instId: 'BTC-USDT',
      tdMode: 'cash',
      side: 'buy',
      ordType: kind,
      sz: '2',
      px: '10',
    });
});
test('depth accumulates best price first', () =>
  expect(
    cumulative([
      ['3', '2'],
      ['4', '5'],
    ]).map((p) => p.total),
  ).toEqual([2, 7]));
test('reports item rejection even on a successful envelope', async () => {
  await activate({ apiKey: 'stub', passphrase: 'phrase', secretKey: 'sample' });
  vi.stubGlobal('fetch', async () =>
    Response.json({ code: '0', data: [{ sCode: '51000', sMsg: 'bad price' }] }),
  );
  await expect(api('trade/order', {})).rejects.toThrow('bad price');
});
test('reconnect subscribes again and requests a fresh snapshot', () => {
  vi.useFakeTimers();
  vi.stubGlobal('window', globalThis);
  vi.stubGlobal('location', { protocol: 'https:', host: 'local' });
  const sockets: Socket[] = [];
  class Socket {
    url: string;
    constructor(url: string) {
      this.url = url;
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
  const stop = subscribe('public', 'BTC-USDT', refresh, vi.fn());
  sockets[0].onopen();
  expect(sockets[0].url).toBe('wss://local/ws/v5/public');
  sockets[0].onmessage({ data: '{"arg":{"channel":"books"},"data":[]}' });
  expect(refresh).toHaveBeenLastCalledWith('books');
  sockets[0].onmessage({ data: '{"arg":{"channel":"unknown"},"data":[]}' });
  expect(refresh).toHaveBeenLastCalledWith(undefined);
  sockets[0].onmessage({ data: '{"data":[]}' });
  expect(refresh).toHaveBeenLastCalledWith(undefined);
  sockets[0].onclose();
  vi.advanceTimersByTime(1000);
  sockets[1].onopen();
  expect(sockets[1].send).toHaveBeenCalledWith(expect.stringContaining('BTC-USDT'));
  expect(refresh).toHaveBeenCalledTimes(5);
  expect(refresh).toHaveBeenLastCalledWith();
  stop();
  expect(sockets[1].close).toHaveBeenCalled();

  vi.advanceTimersByTime(1100);
  const stops = Array.from({ length: 5 }, () => subscribe('public', 'BTC-USDT', refresh, vi.fn()));
  expect(sockets).toHaveLength(5);
  stops[3]();
  vi.advanceTimersByTime(999);
  expect(sockets).toHaveLength(5);
  vi.advanceTimersByTime(101);
  expect(sockets).toHaveLength(6);
  stops.forEach((stopSocket) => stopSocket());
});

test('account history uses v5 subtypes, independent of journal notes', () => {
  expect(billLabel('2', '1')).toBe('现货买入');
  expect(billLabel('2', '6')).toBe('平空');
  expect(billLabel('6', '160')).toBe('增加保证金');
  expect(billLabel('8', '173')).toBe('资金费支出');
  expect(billLabel('1', '11')).toBe('转入');
  expect(billLabel('8', '')).toBe('8');
  expect(['326', '327', '328', '329'].map((code) => billLabel('32', code))).toEqual([
    '移仓开多',
    '移仓开空',
    '移仓平多',
    '移仓平空',
  ]);
});
