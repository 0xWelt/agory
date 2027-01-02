import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { StrategyTicket } from './Strategy';
import { channels } from './market';
import { strategy, draft, changeKind, percentRatio, amendments, sizeUnit } from './strategies';

const instrument = { instId: 'BTC-USDT', tickSz: '0.01', lotSz: '0.001', minSz: '0.01' };
const cash = { instrument, last: '100' };
const swap = {
  ...cash,
  instrument: { ...instrument, instId: 'BTC-USDT-SWAP' },
  mark: '101',
  index: '99',
  mode: 'long_short_mode',
};
const initial = { ...draft(), qty: '1' };

test('business topics are scoped to the active pair and kept off the regular sockets', () => {
  for (const ctx of [cash, swap]) {
    const id = ctx.instrument.instId;
    const type = ctx === cash ? 'SPOT' : 'SWAP';
    expect(channels('business', id, ctx === swap)).toEqual(
      ['orders-algo', 'algo-advance'].map((channel) => ({ channel, instType: type, instId: id })),
    );
    for (const socket of ['public', 'private'] as const)
      expect(channels(socket, id, ctx === swap).some((x) => x.channel.includes('algo'))).toBe(
        false,
      );
  }
});
test('spot enters quote amount for market buys only and trigger orders omit tgtCcy', () => {
  const d = {
    ...initial,
    qty: '0.00000001',
    entry: { ...initial.entry, trigger: '102' },
    advanced: 'ioc',
  };
  expect(strategy('trigger', d, cash).order).toEqual({
    instId: instrument.instId,
    side: 'buy',
    sz: d.qty,
    ordType: 'trigger',
    tdMode: 'cash',
    triggerPx: '102',
    triggerPxType: 'last',
    orderPx: '-1',
  });
  expect(strategy('trigger', { ...d, buy: false }, cash).order).toBeUndefined();
  d.entry.market = false;
  d.entry.px = '99';
  expect(strategy('trigger', d, cash).error).toBeTruthy();
  d.qty = '0.012';
  expect(strategy('trigger', d, cash).order).toMatchObject({
    advanceOrdType: 'ioc',
    orderPx: '99',
    sz: '0.012',
  });
  d.entry.trigger = '100';
  expect(strategy('trigger', d, cash).order).toBeUndefined();
  d.entry.trigger = '101.001';
  expect(strategy('trigger', d, cash).order).toBeUndefined();
});
test('OCO excludes mismatched buy units and validates the direction for each reference', () => {
  const d = {
    ...initial,
    tp: { ...initial.tp, trigger: '98' },
    sl: { ...initial.sl, trigger: '101' },
  };
  expect(strategy('oco', d, cash).order).toMatchObject({
    tpOrdPx: '-1',
    slOrdPx: '-1',
    tpTriggerPx: '98',
    slTriggerPx: '101',
  });
  d.sl.market = false;
  d.sl.px = '102';
  expect(strategy('oco', d, cash).error).toContain('OCO');
  expect(strategy('conditional', d, cash).order).not.toHaveProperty('tpTriggerPx');
  d.sl.feed = 'mark';
  expect(strategy('oco', d, swap).error).toContain('标记价');
  d.sl.trigger = '103';
  d.tp.feed = 'index';
  expect(strategy('oco', d, swap).order).toMatchObject({
    tpTriggerPxType: 'index',
    slTriggerPxType: 'mark',
    posSide: 'long',
    tdMode: 'isolated',
  });
  expect(strategy('oco', d, { ...swap, index: '' }).error).toContain('指数价');
});
test('position size, direction and mode protect close-only tickets when switching strategies', () => {
  const d = {
    ...initial,
    buy: false,
    closing: true,
    full: true,
    mode: 'cross',
    sl: { ...initial.sl, trigger: '94', market: false },
  };
  expect(changeKind(d)).toEqual({ ...draft(), buy: false, closing: true, mode: 'cross' });
  expect(strategy('conditional', d, swap).order).toBeUndefined();
  const positions = [{ posSide: 'long', mgnMode: 'cross', pos: '1' }];
  const close = strategy('conditional', d, { ...swap, positions }).order;
  expect(close).toMatchObject({
    closeFraction: '1',
    slOrdPx: '-1',
    posSide: 'long',
    side: 'sell',
    tdMode: 'cross',
  });
  expect(close).not.toHaveProperty('sz');
  expect(close).not.toHaveProperty('reduceOnly');
  const net = { ...swap, mode: 'net_mode', positions: [{ ...positions[0], posSide: 'net' }] };
  expect(strategy('conditional', d, net).order).toMatchObject({ posSide: 'net', reduceOnly: true });
  expect(strategy('conditional', { ...d, buy: true }, net).order).toBeUndefined();
  expect(
    strategy('trigger', { ...initial, entry: { ...initial.entry, trigger: '110' } }, net).error,
  ).toContain('双向');
});
test('trailing percent conversion is exact to eight ratio digits and spread follows ticks', () => {
  for (const [raw, ratio] of [
    ['0.000001', '0.00000001'],
    ['0.0500', '0.0005'],
    ['01.20', '0.012'],
    ['5', '0.05'],
    ['50', '0.5'],
    ['99.999999', '0.99999999'],
  ])
    expect(percentRatio(raw)).toBe(ratio);
  for (const v of ['0', '-1', '100', '0.0000001', '1e1', '']) expect(percentRatio(v)).toBe('');
  const d = { ...initial, callback: '1.25', activation: '95' };
  expect(strategy('move_order_stop', d, swap).order).toMatchObject({
    callbackRatio: '0.0125',
    activePx: '95',
    posSide: 'long',
  });
  expect(strategy('move_order_stop', { ...d, percent: false }, cash).order).toMatchObject({
    callbackSpread: '1.25',
  });
  expect(
    strategy('move_order_stop', { ...d, percent: false, callback: '1.251' }, cash).order,
  ).toBeUndefined();
});
test('strategy sizes show the actual unit and amendments exclude no-ops and trailing orders', () => {
  const row = {
    algoId: '2',
    instId: instrument.instId,
    instType: 'SPOT',
    side: 'buy',
    ordType: 'trigger',
    ordPx: '-1',
    triggerPx: '101',
    triggerPxType: 'last',
    sz: '1',
  };
  expect(sizeUnit(row)).toBe('USDT');
  expect(sizeUnit({ ...row, ordPx: '100' })).toBe('BTC');
  expect(sizeUnit({ ...row, ordType: 'conditional', tgtCcy: 'base_ccy' })).toBe('BTC');
  expect(sizeUnit({ ...row, instType: 'SWAP' })).toBe('张');
  expect(amendments(row, row, instrument)).toBeUndefined();
  expect(amendments(row, { ...row, sz: '0.0001' }, instrument)).toEqual({
    instId: row.instId,
    algoId: '2',
    newSz: '0.0001',
    newOrdPx: '-1',
    newTriggerPx: '101',
    newTriggerPxType: 'last',
  });
  const stop = {
    ...row,
    ordType: 'oco',
    ordPx: '',
    tpTriggerPx: '95',
    tpOrdPx: '-1',
    slTriggerPx: '104',
    slOrdPx: '105',
  };
  expect(amendments(stop, { ...stop, slOrdPx: '106' }, instrument)).toEqual({
    instId: row.instId,
    algoId: '2',
    newSlOrdPx: '106',
  });
  expect(
    amendments({ ...row, ordType: 'move_order_stop' }, { ...row, sz: '2' }, instrument),
  ).toBeUndefined();
});
test('new tickets start disabled with the right labels for the product and mode', () => {
  const html = render(
    <StrategyTicket kind="trigger" pick={() => {}} context={cash} refresh={() => {}} />,
  );
  expect(html).toContain('请输入委托金额');
  expect(html).not.toContain('保证金模式');
  expect(html).toMatch(/<button class="submit buyAct" disabled/);
  const hedge = render(
    <StrategyTicket kind="oco" pick={() => {}} context={swap} refresh={() => {}} />,
  );
  for (const s of ['止盈参考价', '止损参考价', '双向持仓', '策略保证金模式', '张', '委托数量'])
    expect(hedge).toContain(s);
});
