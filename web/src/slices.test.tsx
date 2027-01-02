import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { StrategyTicket } from './Strategy';
import { strategy, amendments, draft, quoteSize, sizeUnit } from './strategies';
import { sliceStatus, sliceSummary, activation } from './slices';
import type { Row } from './market';

const cash = {
  instrument: { instId: 'BTC-USDT', tickSz: '0.01', lotSz: '0.000001', minSz: '0.000001' },
  last: '99',
};
const swap = {
  instrument: { instId: 'BTC-USDT-SWAP', tickSz: '0.01', lotSz: '0.01', minSz: '0.01' },
  last: '100',
  mode: 'long_short_mode',
};
const net = { ...swap, mode: 'net_mode' };
const twap = {
  ...draft(),
  qty: '0.2',
  piece: '0.04',
  limit: '105',
  seconds: '5',
  variance: '0.01',
};
const ice = { ...draft(), qty: '0.2', piece: '0.04', visible: '3', pace: 'conservative' };
const rsi = { ...ice, launch: 'rsi', threshold: '35', rule: 'below', bar: '1D' };
const trigger = {
  triggerAction: 'start',
  triggerStrategy: 'rsi',
  triggerCond: 'below',
  timeframe: '1D',
  thold: '35',
  timePeriod: '14',
};
test('spot TWAP uses base quantity, one offset field and integer seconds', () => {
  expect(quoteSize(twap, 'twap', false)).toBe(false);
  expect(strategy('twap', twap, cash).order).toEqual({
    instId: 'BTC-USDT',
    ordType: 'twap',
    side: 'buy',
    tdMode: 'cash',
    sz: '0.2',
    pxVar: '0.0001',
    szLimit: '0.04',
    pxLimit: '105',
    timeInterval: '5',
  });
  const spread = strategy(
    'twap',
    { ...twap, relative: false, variance: '0', limit: '' },
    cash,
  ).order;
  expect(spread).toMatchObject({ pxLimit: '0', pxSpread: '0' });
  expect(spread).not.toHaveProperty('pxVar');
  expect(strategy('twap', { ...twap, variance: '1' }, cash).order?.pxVar).toBe('0.01');
  for (const change of [
    { variance: '1.01' },
    { variance: '0.0099' },
    { variance: '0.1234567' },
    { seconds: '1.1' },
    { seconds: '0' },
    { qty: twap.piece },
    { limit: '10.001' },
    { piece: '1' },
  ])
    expect(strategy('twap', { ...twap, ...change }, cash).order).toBeUndefined();
});
test('iceberg switches activation strategies without leaking irrelevant settings', () => {
  expect(quoteSize(ice, 'smart_iceberg', false)).toBe(false);
  const place = (d = ice) => strategy('smart_iceberg', d, cash).order;
  expect(place()).toEqual({
    instId: 'BTC-USDT',
    ordType: 'smart_iceberg',
    side: 'buy',
    tdMode: 'cash',
    sz: '0.2',
    szLimit: '0.04',
    lmtOrderNumber: '3',
    aggressiveness: 'conservative',
    triggerParams: [],
  });
  expect(place({ ...rsi, startPrice: '80' })?.triggerParams).toEqual([trigger]);
  expect(place({ ...rsi, launch: 'price', startPrice: '101.5', limit: '100' })).toMatchObject({
    pxLimit: '100',
    triggerParams: [{ triggerAction: 'start', triggerStrategy: 'price', triggerPx: '101.5' }],
  });
  for (const change of [
    { threshold: '1.1' },
    { threshold: '0' },
    { threshold: '101' },
    { bar: '1m' },
    { rule: 'higher' },
    { visible: '6' },
    { pace: 'other' },
    { piece: '0.0002' },
    { piece: '0.21' },
    { limit: '0' },
    { launch: 'price', startPrice: '99.001' },
  ])
    expect(place({ ...rsi, ...change })).toBeUndefined();
});
test('slices respect side and size without sending a net reduce flag', () => {
  for (const [kind, d] of [
    ['twap', twap],
    ['smart_iceberg', ice],
  ] as const) {
    const close = { ...d, closing: true, buy: false };
    expect(strategy(kind, close, net).order).toBeUndefined();
    expect(
      strategy(kind, close, {
        ...swap,
        positions: [{ mgnMode: 'isolated', posSide: 'long', pos: '1' }],
      }).order,
    ).toMatchObject({ posSide: 'long', side: 'sell' });
    expect(strategy(kind, d, net).order).not.toHaveProperty('reduceOnly');
    expect(strategy(kind, { ...d, piece: '0.005' }, swap).order).toBeUndefined();
    expect(amendments({ ordType: kind }, { sz: '0.25' }, swap.instrument)).toBeUndefined();
    const html = render(
      <StrategyTicket kind={kind} pick={() => {}} context={net} refresh={() => {}} />,
    );
    expect(html).toContain('总数量');
    expect(html).toContain('按买卖方向调整净仓');
    expect(html).not.toContain('平仓');
    expect(html).toContain('策略限价');
  }
});
test('completed or paused slices show aggregate execution independently from the latest child', () => {
  const row: Row = JSON.parse(
    JSON.stringify({ ...strategy('smart_iceberg', rsi, cash).order, instType: 'SPOT' }),
  );
  expect(activation(row)).toBe('RSI(14) 1D 低于 35');
  expect(sliceSummary(row, sizeUnit(row))).toContain('排队 3 档 · 最少 0.04 BTC');
  expect(sliceStatus(row)).toBe('等待触发');
  expect(sliceStatus({ ...row, ordId: '23' })).toBe('执行中');
  expect(sliceStatus({ ...row, state: 'pause' })).toContain('暂停');
  expect(sliceStatus({ ...row, state: 'effective' })).toEqual('已完成');
  expect(
    sliceSummary(
      { instId: 'BTC-USDT', ordType: 'twap', pxVar: '0.0001', timeInterval: '3', szLimit: '2' },
      'BTC',
    ),
  ).toBe('间隔 3 秒 · 平均 2 BTC · 偏移 0.01%');
});
