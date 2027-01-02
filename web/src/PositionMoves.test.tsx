import { renderToStaticMarkup as render } from 'react-dom/server';
import { test, expect, afterEach, vi } from 'vite-plus/test';
import { ApiError, message } from './market';
import { activate, disconnect } from './signing';
import { PositionMoves, MoveTable } from './PositionMoves';
import {
  blank,
  lookup,
  prepare,
  reduceSide,
  sendMove,
  matches,
  type Request,
  type MoveRecord,
} from './moves';

const long = { posId: '41', pos: '2.00000001', posSide: 'long', instId: 'BTC-USDT-SWAP' };
const row = { ...blank(), id: '41', side: 'sell', sz: '2.00000001' };
const leg = { from: { posId: '41', side: 'sell', sz: '2.00000001' }, to: { tdMode: 'cross' } };
const order: Request = { fromAcct: '0', toAcct: 'user001', clientId: 'move1', legs: [leg] };
const fields = { px: '100.22', sz: '2.00000001', sCode: '0', sMsg: '', instId: long.instId };
const from = { ...fields, ...leg.from };
const to = { ...fields, ...leg.to, posSide: 'net', ccy: '', side: 'buy' };
const receipt: MoveRecord = {
  ...order,
  legs: [{ from, to }],
  blockTdId: '10000',
  state: 'filled',
  ts: '1700000000000',
};

afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});
test('rejects a move with a localized margin error', () => {
  expect(message(new ApiError('51008', 'Insufficient margin'))).toBe('可用保证金不足。');
});

test('a read-only master can search but cannot issue a move', () => {
  const page = (trade: boolean) =>
    render(<PositionMoves user="owner" trade={trade} close={vi.fn()} />);
  expect(page(false)).toContain('查询移仓');
  expect(page(false)).not.toContain('确认移仓');
  expect(page(true)).toContain('添加仓位');
  expect(page(true)).toMatch(/disabled=""[^>]*>确认移仓/);
  expect(lookup('A+a', 'clientId')).toBe('account/move-positions-history?clientId=A%2Ba');
  const html = render(<MoveTable rows={[receipt]} />);
  for (const text of [
    '主账户',
    'user001',
    'move1',
    '10000',
    '100.22',
    '2.00000001',
    '已成交',
    'BTC-USDT-SWAP',
  ])
    expect(html).toContain(text);
});
test('reduce legs use exact decimal text and cannot exceed the current position', () => {
  expect(prepare([row], [long])).toEqual([leg]);
  expect(prepare([row], [])).toBeUndefined();
  for (const bad of [
    { side: 'buy' },
    { id: '999' },
    { sz: '2.00000002' },
    { sz: '-1' },
    { sz: '0.000000001' },
  ])
    expect(prepare([{ ...row, ...bad }], [long])).toBeUndefined();
  expect(prepare([row, row])).toBeUndefined();
  const many = Array.from({ length: 30 }, (_, i) => ({ ...row, id: String(i + 1) }));
  expect(prepare(many)).toHaveLength(30);
  expect(prepare([...many, row])).toBeUndefined();
  expect(reduceSide({ ...long, posSide: 'short' })).toBe('buy');
  expect(reduceSide({ ...long, posSide: 'net', pos: '-2' })).toBe('buy');
  expect(prepare([{ ...row, tdMode: 'isolated', posSide: 'short' }])?.[0].to).toEqual({
    tdMode: 'isolated',
    posSide: 'short',
  });
});
test('reconciliation requires the same accounts, source leg, quantity, mode, prices and direction', () => {
  expect(matches(order, receipt, true)).toBe(true);
  for (const patch of [
    { clientId: 'move2' },
    { state: 'pending' },
    { toAcct: 'other' },
    { fromAcct: 'child' },
    { blockTdId: '' },
    { legs: [] },
  ])
    expect(matches(order, { ...receipt, ...patch })).toBe(false);
  for (const patch of [
    { sz: '2' },
    { px: '100' },
    { tdMode: 'isolated' },
    { side: 'sell' },
    { posSide: 'short' },
    { instId: 'X' },
  ])
    expect(matches(order, { ...receipt, legs: [{ from, to: { ...to, ...patch } }] })).toBe(false);
  const withoutCodes = {
    ...receipt,
    legs: [{ from: { ...from, sCode: '' }, to: { ...to, sCode: '' } }],
  };
  expect(matches(order, withoutCodes)).toBe(true);
  expect(matches(order, withoutCodes, true)).toBe(false);
});
test('a lost reply never resubmits or silently accepts a mismatched transfer', async () => {
  await activate({ apiKey: 'local', secretKey: 'demo', passphrase: 'fake' });
  const send = vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/session') return Response.json({ user: 'owner' });
    expect(path).toBe('/api/v5/account/move-positions');
    if (typeof init.body !== 'string') throw Error('expected JSON');
    expect(JSON.parse(init.body)).toEqual(order);
    expect(new Headers(init.headers).has('OK-ACCESS-SIGN')).toBe(true);
    throw Error('offline');
  });
  vi.stubGlobal('fetch', send);
  await expect(sendMove('owner', order)).rejects.toThrow('offline');
  expect(send).toHaveBeenCalledTimes(2);
  send
    .mockResolvedValueOnce(Response.json({ user: 'owner' }))
    .mockResolvedValueOnce(Response.json({ code: '0', data: [{ ...receipt, clientId: 'other' }] }));
  await expect(sendMove('owner', order)).rejects.toThrow('回执内容');
  expect(send).toHaveBeenCalledTimes(4);
});
