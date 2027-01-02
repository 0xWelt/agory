import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { StrategyTicket } from './Strategy';
import { amendments, draft, strategy } from './strategies';
import { chaseSummary, chaseValues, spawnId } from './chase';
import type { Row } from './market';

const instrument = { instId: 'BTC-USDT-SWAP', tickSz: '0.01', lotSz: '0.001', minSz: '0.01' };
const context = { instrument, last: '100', mark: '101', index: '99', mode: 'long_short_mode' };
const spot = { instrument: { ...instrument, instId: 'BTC-USDT' }, last: '100' };
const order = { ...draft(), qty: '0.1' };
const offset = { ...order, chasePercent: true, chaseVal: '0.015625', maxChaseVal: '1.5' };
const chase = {
  chaseType: 'ratio',
  chaseVal: '0.00015625',
  maxChaseType: 'distance',
  maxChaseVal: '1.5',
};

test('chase is perpetual-only and tracks same-side best by default', () => {
  const props = { pick: () => {}, refresh: () => {} };
  expect(render(<StrategyTicket {...props} kind="trigger" context={spot} />)).not.toContain(
    '追逐限价',
  );
  const html = render(<StrategyTicket {...props} kind="chase" context={context} />);
  for (const label of ['跟随最优价', '追价间距单位', '最大追价', '买入开多 · 追逐限价'])
    expect(html).toContain(label);
  expect(strategy('chase', order, spot).order).toBeUndefined();
  expect(strategy('chase', order, context).order).toEqual({
    instId: instrument.instId,
    ordType: 'chase',
    side: 'buy',
    posSide: 'long',
    tdMode: 'isolated',
    sz: '0.1',
    chaseType: 'distance',
    chaseVal: '0',
  });
  const short = {
    ...context,
    mode: 'net_mode',
    positions: [{ mgnMode: 'isolated', posSide: 'net', pos: '-1' }],
  };
  expect(strategy('chase', { ...offset, closing: true }, short).order).toMatchObject({
    ...chase,
    posSide: 'net',
    reduceOnly: true,
  });
  expect(strategy('chase', { ...offset, closing: true }, context).order).toBeUndefined();
  expect(amendments({ ordType: 'chase' }, { sz: '2' }, instrument)).toBeUndefined();
});
test('distance and maximum units are independent and ratios never silently round', () => {
  expect(strategy('chase', offset, context).order).toMatchObject(chase);
  expect(strategy('chase', { ...offset, chaseVal: '0.0000001' }, context).order).toBeUndefined();
  expect(strategy('chase', { ...offset, chaseVal: '-0.01' }, context).order).toBeUndefined();
  expect(strategy('chase', { ...offset, maxChaseVal: '0' }, context).order).toBeUndefined();
  expect(
    strategy('chase', { ...offset, chasePercent: false, maxChasePercent: true }, context).order,
  ).toMatchObject({
    chaseType: 'distance',
    chaseVal: '0.015625',
    maxChaseType: 'ratio',
    maxChaseVal: '0.015',
  });
  expect(chaseSummary({ ordType: 'chase', instId: instrument.instId, ...chase })).toContain(
    '0.015625%',
  );
});
test('a trigger supplies only a nested chase and keeps the selected feed', () => {
  const ready = {
    ...offset,
    advanced: 'chase',
    entry: { ...order.entry, market: false, trigger: '103', px: '777', feed: 'index' as const },
  };
  const req = strategy('trigger', ready, context).order;
  expect(req).toEqual({
    instId: instrument.instId,
    tdMode: 'isolated',
    side: 'buy',
    sz: '0.1',
    posSide: 'long',
    ordType: 'trigger',
    triggerPx: '103',
    triggerPxType: 'index',
    advanceOrdType: 'chase',
    advChaseParams: [chase],
  });
  expect(strategy('trigger', ready, spot).order).toBeUndefined();
  expect(
    strategy('trigger', { ...ready, entry: { ...ready.entry, market: true } }, context).order,
  ).not.toHaveProperty('advChaseParams');
});
test('pending trigger edits cannot switch mode or silently erase limits', () => {
  const row: Row = JSON.parse(
    JSON.stringify({
      algoId: '73',
      instId: instrument.instId,
      ordType: 'trigger',
      advanceOrdType: 'chase',
      advChaseParams: [chase],
      subAlgoIdList: ['88'],
      sz: '0.1',
      triggerPx: '103',
      triggerPxType: 'index',
    }),
  );
  const values = chaseValues(row);
  expect(spawnId(row)).toBe('88');
  expect(amendments(row, values, instrument)).toBeUndefined();
  expect(amendments(row, { ...values, chaseVal: '0' }, instrument)).toBeUndefined();
  expect(amendments(row, { ...values, maxChaseVal: '' }, instrument)).toBeUndefined();
  expect(amendments(row, { ...values, chaseVal: '0.25', maxChaseVal: '2' }, instrument)).toEqual({
    instId: instrument.instId,
    algoId: '73',
    newTriggerPx: '103',
    newTriggerPxType: 'index',
    advChaseParams: [{ newChaseVal: '0.0025', newMaxChaseVal: '2' }],
  });
  expect(amendments(row, { ...values, triggerPx: '102' }, instrument)).toEqual({
    instId: instrument.instId,
    algoId: '73',
    newTriggerPx: '102',
    newTriggerPxType: 'index',
  });
});
