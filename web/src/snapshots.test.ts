import { afterEach, beforeEach, expect, test, vi } from 'vite-plus/test';
import { advance, api, ApiError, batchChanges, epochOf, message, snapshotReader } from './market';
import { activate, disconnect } from './signing';

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', globalThis);
});
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test('a burst refreshes affected views once and preserves unrelated versions', () => {
  let state: ReadonlyMap<string, number> = new Map();
  const apply = vi.fn((topics: Set<string>) => {
    state = advance(state, topics);
  });
  const batch = batchChanges(apply);
  for (let i = 0; i < 50; i++) batch.schedule('books');
  batch.schedule('tickers');
  vi.advanceTimersByTime(399);
  expect(apply).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  const first = epochOf(state);
  expect(apply).toHaveBeenCalledTimes(1);
  expect(first('books')).toBe(1);
  expect(first('tickers')).toBe(1);
  expect(first('trades')).toBe(0);
  expect(first('index-tickers', 'mark-price')).toBe(0);

  batch.schedule('trades');
  batch.schedule('mark-price');
  vi.advanceTimersByTime(400);
  const second = epochOf(state);
  expect(second('books')).toBe(first('books'));
  expect(second('trades')).toBe(1);
  expect(second('index-tickers', 'mark-price')).toBe(1);
  expect(first('trades')).toBe(0);
  batch.schedule('books');
  batch.stop();
  vi.advanceTimersByTime(1000);
  expect(apply).toHaveBeenCalledTimes(2);
});

test('full reconciliation survives a queued account update and reaches every reader', () => {
  let state: ReadonlyMap<string, number> = new Map();
  const batch = batchChanges((topics) => {
    state = advance(state, topics);
  });
  batch.schedule('account');
  vi.advanceTimersByTime(400);
  const before = epochOf(state);
  expect(before('account', 'orders')).toBe(1);
  expect(before('orders')).toBe(0);
  batch.schedule('positions');
  batch.schedule();
  batch.schedule('account');
  vi.advanceTimersByTime(400);
  const after = epochOf(state);
  expect(after('positions')).toBeGreaterThan(before('positions'));
  expect(after('account')).toBeGreaterThan(before('account'));
  expect(after('orders')).toBeGreaterThan(before('orders'));
  expect(after('trades')).toBeGreaterThan(before('trades'));
  batch.stop();
});

test('statistic changes share a budget within an operation only', async () => {
  const read = vi.fn().mockResolvedValue([['1', '2', '0']]);
  const base = 'rubik/stat/taker-volume-contract?instId=BTC-USDT-SWAP&period=';
  const a = snapshotReader(base + '5m', read, vi.fn());
  a.refresh();
  a.stop();
  const b = snapshotReader(base + '1H', read, vi.fn());
  const platform = snapshotReader('market/platform-24-volume', read, vi.fn());
  b.refresh();
  platform.refresh();
  await vi.advanceTimersByTimeAsync(421);
  expect(read).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(30);
  expect(read).toHaveBeenLastCalledWith(base + '1H');
  b.stop();
  platform.stop();
});

test('switching units or reopening a wallet shares the one-second valuation budget', async () => {
  const read = vi.fn().mockResolvedValue([{ totalBal: '2' }]);
  const publish = vi.fn();
  const usdt = snapshotReader('asset/asset-valuation?ccy=USDT', read, publish);
  usdt.refresh();
  usdt.stop();
  const btc = snapshotReader('asset/asset-valuation?ccy=BTC', read, publish);
  for (let i = 0; i < 10; i++) btc.refresh();
  await vi.advanceTimersByTimeAsync(1000);
  expect(read).toHaveBeenCalledTimes(1);
  expect(publish).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(100);
  expect(read).toHaveBeenCalledTimes(2);
  expect(read).toHaveBeenLastCalledWith('asset/asset-valuation?ccy=BTC');
  expect(publish).toHaveBeenCalledTimes(1);
  btc.stop();
});

test('a throttled fee snapshot recovers even without another stream message', async () => {
  const path = 'account/trade-fee?instType=SWAP';
  const rows = [{ groupId: '4' }];
  const publish = vi.fn();
  const read = vi
    .fn()
    .mockRejectedValueOnce(new ApiError('50011', 'limit'))
    .mockResolvedValue(rows);
  const reader = snapshotReader(path, read, publish);
  reader.refresh();
  await vi.advanceTimersByTimeAsync(10);
  expect(publish.mock.calls[0][0].error).toContain('自动刷新');
  for (let n = 0; n < 50; n++) reader.refresh();
  await vi.advanceTimersByTimeAsync(2000);
  expect(read).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(100);
  expect(read).toHaveBeenCalledTimes(2);
  expect(publish).toHaveBeenLastCalledWith({ path, data: rows });
  reader.stop();
});

test('concurrent updates coalesce and obsolete retries never use the next session', async () => {
  const path = 'account/config';
  const read = vi.fn().mockResolvedValueOnce([]).mockRejectedValue(new ApiError('50011', 'limit'));
  const publish = vi.fn();
  const reader = snapshotReader(path, read, publish);
  for (let n = 0; n < 12; n++) reader.refresh();
  await vi.advanceTimersByTimeAsync(449);
  expect(read).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(read).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(2100);
  expect(read).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(4199);
  expect(read).toHaveBeenCalledTimes(3);
  reader.stop();
  await vi.advanceTimersByTimeAsync(20000);
  expect(read).toHaveBeenCalledTimes(3);
});

test('old results and permanent errors cannot trigger new requests', async () => {
  const publish = vi.fn();
  const read = vi
    .fn()
    .mockResolvedValueOnce([{ pos: '1' }])
    .mockRejectedValue(new ApiError('51001', 'unknown'));
  const old = snapshotReader('account/positions', read, publish);
  old.refresh();
  old.stop();
  await vi.advanceTimersByTimeAsync(1000);
  expect(publish).not.toHaveBeenCalled();
  const current = snapshotReader('market/ticker', read, publish);
  current.refresh();
  await vi.advanceTimersByTimeAsync(30000);
  expect(publish).toHaveBeenCalledExactlyOnceWith({ path: 'market/ticker', error: 'unknown' });
  expect(read).toHaveBeenCalledTimes(2);
  current.stop();
});

test.each(['50011', '50061'])('a rejected order is never retried on %s', async (code) => {
  await activate({ apiKey: 'demo', passphrase: 'word', secretKey: 'fixture' });
  const send = vi.fn(async () => Response.json({ code, msg: 'limit', data: [] }));
  vi.stubGlobal('fetch', send);
  await expect(api('trade/order', { instId: 'BTC-USDT' })).rejects.toMatchObject({ code });
  await vi.advanceTimersByTimeAsync(30000);
  expect(send).toHaveBeenCalledTimes(1);
  expect(message(new ApiError(code, 'limit'))).toContain('上限');
});
