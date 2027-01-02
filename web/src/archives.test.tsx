import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { BillArchive, MarketArchive } from './ArchivePanels';
import {
  bills,
  loadFiles,
  marketPath,
  quarters,
  issueDates,
  statement,
  resource,
  explain,
} from './archives';
import { activate, disconnect } from './signing';
import { ApiError } from './market';

const base = 'http://127.0.0.1:18000';
const spot = 'BTC-USDT';
const swap = spot + '-SWAP';
const period = { year: '2024', quarter: 'Q3', type: '1,2' };
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('quarter cutoffs are UTC while published market partitions use UTC+8', () => {
  expect(quarters(Date.parse('2021-03-31T23:59:59Z'))).toEqual([]);
  expect(quarters(Date.parse('2024-01-01T00:00:00Z'))[0]).toEqual({ year: '2023', quarter: 'Q4' });
  expect(quarters(Date.parse('2024-10-01T00:00:00Z')).at(-1)).toEqual({
    year: '2021',
    quarter: 'Q1',
  });
  expect(issueDates(Date.parse('2024-03-01T15:59:59Z'))).toEqual({
    daily: '2024-02-28',
    monthly: '2024-01',
  });
  expect(issueDates(Date.parse('2024-03-01T16:00:00Z'))).toEqual({
    daily: '2024-02-29',
    monthly: '2024-02',
  });
});

test('spot and swap paths, monthly funding and ten inclusive periods', () => {
  const sep = '2025-09-01';
  const path = marketPath(spot, '1', 'daily', sep, '2025-09-10', false);
  expect(path).toContain('begin=1756656000000');
  expect(path).toContain('instIdList=BTC-USDT');
  expect(marketPath(swap, '3', 'daily', sep, sep, false)).toBe('');
  expect(marketPath(swap, '3', 'daily', sep, sep, true)).toContain('instFamilyList=ANY');
  expect(marketPath(swap, '3', 'monthly', '2024-12', '2025-09', false)).toContain(
    'instFamilyList=BTC-USDT',
  );
  expect(marketPath(swap, '2', 'monthly', '2024-12', '2025-10', false)).toBe('');
  expect(marketPath(spot, '2', 'daily', sep, '2025-09-11', false)).toBe('');
  expect(marketPath(spot, '2', 'daily', '2025-02-29', sep, false)).toBe('');
  expect(marketPath(spot, '2', 'monthly', '2024-12', '2025-01', true)).toBe('');
  expect(render(<MarketArchive id={spot} />)).not.toContain('资金费率');
  expect(render(<MarketArchive id={swap} />)).toContain('资金费率');
  expect(render(<BillArchive />)).toContain('申请账单');
});

test('only same-origin archive resources are eligible', () => {
  const path = '/cdn/okex/traderecords/trades/daily/20250101/file.zip';
  expect(resource(base + path, base, false)).toBe(path);
  expect(resource('/download/test.zip', base, true)).toBe('/download/test.zip');
  for (const bad of [
    path,
    '//elsewhere.example/download/test.zip',
    '/api/v5/account/bills',
    '/download/../../test.zip',
    'javascript:alert(1)',
    'http://name@127.0.0.1:18000/download/test.zip',
    '/download/a.zip#user',
  ])
    expect(resource(bad, base, true)).toBe('');
});

test('an existing file resolves with one authenticated lookup while a new one does not retry', async () => {
  await activate({ apiKey: 'local', secretKey: 'simulation', passphrase: 'test' });
  vi.stubGlobal('location', { origin: base });
  const send = vi.fn(async (_path: string, _opts: RequestInit) =>
    Response.json({ code: '0', data: [{ result: 'false', ts: '11' }] }),
  );
  vi.stubGlobal('fetch', send);
  expect((await statement(period, true)).state).toBe('ongoing');
  expect(send).toHaveBeenCalledTimes(1);
  send
    .mockResolvedValueOnce(Response.json({ code: '0', data: [{ result: 'true', ts: '11' }] }))
    .mockResolvedValueOnce(
      Response.json({
        code: '0',
        data: [{ state: 'finished', fileHref: base + '/download/archive.zip', ts: '11' }],
      }),
    );
  expect((await statement(period, true)).state).toBe('finished');
  expect(send.mock.calls[1][1].body).toBe(JSON.stringify(period));
  expect(send.mock.calls[2][0]).toBe('/api/v5/' + bills + '?year=2024&quarter=Q3&type=1%2C2');
  for (const [, init] of send.mock.calls)
    expect(new Headers(init.headers).get('OK-ACCESS-KEY')).toBe('local');
  send.mockRejectedValueOnce(Error('timeout'));
  await expect(statement(period, true)).rejects.toThrow('请查询进度');
  expect(send).toHaveBeenCalledTimes(4);
  send.mockResolvedValueOnce(
    Response.json({
      code: '0',
      data: [{ state: 'finished', fileHref: 'https://elsewhere.example/download/archive.zip' }],
    }),
  );
  await expect(statement(period, false)).rejects.toThrow('有效的下载');
  expect(explain(new ApiError('51604', ''))).toContain('先申请');
});

test('the public file list is unsigned and handles empty partitions', async () => {
  const get = vi.fn(async (_path: string, _opts: RequestInit) =>
    Response.json({ code: '0', data: [{ details: [] }] }),
  );
  vi.stubGlobal('fetch', get);
  expect(await loadFiles(marketPath(spot, '1', 'monthly', '2024-03', '2024-04', false))).toEqual(
    [],
  );
  expect(new Headers(get.mock.calls[0][1].headers).has('OK-ACCESS-KEY')).toBe(false);
  get.mockResolvedValueOnce(Response.json({ code: '0', data: [{ details: [{}] }] }));
  await expect(
    loadFiles(marketPath(spot, '1', 'daily', '2024-03-01', '2024-03-01', false)),
  ).rejects.toThrow('清单不完整');
});
