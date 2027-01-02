import { renderToStaticMarkup as render } from 'react-dom/server';
import { test, expect } from 'vite-plus/test';
import { ProtectionForm, ProtectionSummary, EditProtection } from './Attached';
import { attach, protection, protectionChanges } from './protection';

const instrument = { instId: 'BTC-USDT-SWAP', tickSz: '0.01', lotSz: '0.01', minSz: '0.01' };
const entry = { instrument, qty: '0.3', buy: true, price: '100' };
const spot = { ...entry, instrument: { ...instrument, instId: 'BTC-USDT' } };
const limit = { tpOrdKind: 'limit', tpOrdPx: '105' };

test('ordinary perpetual entry can pair a resting limit with a conditional stop', () => {
  const p = protection();
  p.mode = 'stops';
  p.resting = true;
  expect(attach(p, entry).error).toContain('步长');
  p.tp.px = '105';
  p.tp.trigger = '300';
  p.tp.feed = 'index';
  expect(attach(p, entry).attachAlgoOrds).toEqual([limit]);
  expect(attach(p, spot).error).toContain('永续');
  p.sl.trigger = '96';
  p.sl.feed = 'mark';
  expect(attach(p, entry).attachAlgoOrds).toEqual([
    { ...limit, slTriggerPx: '96', slOrdPx: '-1', slTriggerPxType: 'mark' },
  ]);
  p.dynamic = true;
  expect(attach(p, entry).error).toContain('固定');
});

test('all resting targets share one kind, exact quantities and distinct normalized prices', () => {
  const p = protection();
  p.mode = 'split';
  p.resting = true;
  p.sl.trigger = '96';
  p.breakEven = true;
  p.levels = [
    { trigger: '105', size: '0.1' },
    { trigger: '106', size: '0.2' },
  ];
  expect(attach(p, entry).attachAlgoOrds).toEqual([
    { ...limit, sz: '0.1' },
    { ...limit, tpOrdPx: '106', sz: '0.2' },
    { slTriggerPx: '96', slOrdPx: '-1', slTriggerPxType: 'last', amendPxOnTriggerType: '1' },
  ]);
  p.levels[1].trigger = '105.00';
  expect(attach(p, entry).error).toContain('重复');
  p.levels[1].trigger = '106';
  p.levels[1].size = '0.02';
  expect(attach(p, entry).error).toContain('之和');
});

test('only ordinary perpetual protection offers resting TP and its editor sends a price without a trigger', () => {
  const p = protection();
  p.mode = 'stops';
  const form = (contract = instrument, trigger = false) =>
    render(<ProtectionForm instrument={contract} trigger={trigger} value={p} update={() => {}} />);
  expect(form(spot.instrument)).not.toContain('限价止盈');
  expect(form(instrument, true)).not.toContain('限价止盈');
  expect(form()).toContain('限价止盈');
  p.resting = true;
  expect(form()).toContain('止盈限价');
  const a = { ...limit, attachAlgoId: '7', sz: '0.1' },
    b = { ...a, attachAlgoId: '8', tpOrdPx: '106', sz: '0.2' };
  expect(protectionChanges([a, b], [a, { ...b, tpOrdPx: '107' }], entry)).toEqual({
    attachAlgoOrds: [{ attachAlgoId: '8', newTpOrdPx: '107' }],
  });
  expect(protectionChanges([a, b], [a, { ...b, tpOrdPx: '105.00' }], entry).error).toContain(
    '重复',
  );
  expect(protectionChanges([a, b], [a, { ...b, tpOrdPx: '-1' }], entry).error).toContain('步长');
  expect(render(<ProtectionSummary rows={[a]} />)).toContain('限价止盈');
  expect(
    render(<EditProtection original={[a, b]} rows={[a, b]} change={() => {}} quote="USDT" />),
  ).toContain('新止盈委托价 2');
});
