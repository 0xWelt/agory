import { expect, test } from 'vite-plus/test';
import { amendments, changeKind, draft, leg, linkedId, strategy } from './strategies';

const instrument = { instId: 'BTC-USDT-SWAP', tickSz: '0.01', lotSz: '0.01', minSz: '0.01' };
const entry = {
  ...draft(),
  buy: false,
  closing: true,
  qty: '1',
  resting: true,
  tp: { ...leg(), px: '105', trigger: '110' },
  sl: { ...leg(), trigger: '95' },
};
const context = {
  instrument,
  last: '100',
  mode: 'long_short_mode',
  positions: [{ pos: '1', posSide: 'long', mgnMode: 'isolated' }],
};

test('resting OCO sends a reducing limit without a trigger or full-close parameter', () => {
  const { order } = strategy('oco', entry, context);
  expect(order).toEqual({
    instId: instrument.instId,
    side: 'sell',
    posSide: 'long',
    tdMode: 'isolated',
    ordType: 'oco',
    sz: '1',
    tpOrdKind: 'limit',
    tpOrdPx: '105',
    slTriggerPx: '95',
    slOrdPx: '-1',
    slTriggerPxType: 'last',
    reduceOnly: true,
    cxlOnClosePos: true,
  });
  const net = {
    ...context,
    mode: 'net_mode',
    positions: [{ pos: '-1', posSide: 'net', mgnMode: 'isolated' }],
  };
  const closeShort = {
    ...entry,
    buy: true,
    tp: { ...leg(), px: '95' },
    sl: { ...leg(), market: false, px: '106', trigger: '105' },
  };
  expect(strategy('oco', closeShort, net).order).toMatchObject({
    side: 'buy',
    posSide: 'net',
    tpOrdPx: '95',
    slOrdPx: '106',
    reduceOnly: true,
  });
});

test('no unsupported product, market TP, missing SL or stale option survives', () => {
  expect(
    strategy('oco', entry, { ...context, instrument: { ...instrument, instId: 'BTC-USDT' } }).order,
  ).toBeUndefined();
  expect(strategy('conditional', entry, context).order).toBeUndefined();
  for (const d of [
    { full: true },
    { closing: false },
    { tp: { ...leg(), px: '-1' } },
    { sl: leg() },
    { qty: '0.001' },
  ])
    expect(strategy('oco', { ...entry, ...d }, context).order).toBeUndefined();
  expect(changeKind(entry).resting).toBe(false);
});

test('link extraction keeps string precision, and the linked SL editor cannot change quantity', () => {
  const id = '99999999999999999999';
  expect(linkedId({ ordId: id }, 'ordId')).toBe(id);
  expect(linkedId({ algoId: id }, 'algoId')).toBe(id);
  expect(linkedId({ algoId: {} }, 'algoId')).toBe('');
  expect(linkedId(null, 'ordId')).toBe('');
  const row = {
    instId: instrument.instId,
    ordType: 'conditional',
    algoId: '10',
    sz: '1',
    slTriggerPx: '95',
    slOrdPx: '-1',
    linkedOrd: { ordId: id },
  } as unknown as Record<string, string>;
  expect(amendments(row, { ...row, sz: '2' }, instrument)).toBeUndefined();
  expect(amendments(row, { ...row, slTriggerPx: '96' }, instrument)).toEqual({
    instId: row.instId,
    algoId: '10',
    newSlTriggerPx: '96',
  });
});
