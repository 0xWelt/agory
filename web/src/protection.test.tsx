import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { attach, attachments, protection, protectionChanges } from './protection';
import { ProtectionForm, ProtectionSummary, EditProtection } from './Attached';

const instrument = { instId: 'BTC-USDT', tickSz: '0.01', lotSz: '0.001', minSz: '0.01' };
const spot = { instrument, buy: true, price: '100', qty: '0.3' };
const swap = { ...spot, instrument: { ...instrument, instId: 'BTC-USDT-SWAP' } };
test('ordinary tickets omit empty protection and validate TP/SL against the entry', () => {
  const p = protection();
  expect(attach(p, spot)).toEqual({});
  p.mode = 'stops';
  expect(attach(p, spot).error).toBeTruthy();
  p.tp.trigger = '104';
  p.tp.feed = 'mark';
  expect(attach(p, spot).attachAlgoOrds).toEqual([
    { tpTriggerPx: '104', tpTriggerPxType: 'last', tpOrdPx: '-1' },
  ]);
  expect(attach(p, { ...spot, buy: false }).error).toContain('低于');
  p.sl.trigger = '95';
  p.sl.market = false;
  expect(attach(p, spot).error).toContain('止损');
  p.sl.px = '94.12';
  p.sl.feed = 'index';
  expect(attach(p, swap).attachAlgoOrds).toEqual([
    {
      tpTriggerPx: '104',
      tpTriggerPxType: 'mark',
      tpOrdPx: '-1',
      slTriggerPx: '95',
      slTriggerPxType: 'index',
      slOrdPx: '94.12',
    },
  ]);
  p.tp.trigger = '100';
  expect(attach(p, swap).error).toContain('高于');
  p.tp.trigger = '105.001';
  expect(attach(p, swap).error).toContain('步长');
});
test('trailing exits have a single distance, optional activation and no stop fields', () => {
  const p = protection();
  p.mode = 'trailing';
  p.distance = '0.5';
  expect(attach(p, spot).attachAlgoOrds).toEqual([{ callbackRatio: '0.005' }]);
  p.active = '103';
  p.percent = false;
  expect(attach(p, swap).attachAlgoOrds).toEqual([{ callbackSpread: '0.5', activePx: '103' }]);
  p.distance = '0.001';
  expect(attach(p, swap).error).toContain('价差');
});
test('split protection uses precise sizes and one source, a separate SL and no duplicate triggers', () => {
  const p = protection();
  p.mode = 'split';
  p.levels = [
    { trigger: '105', size: '0.1' },
    { trigger: '107', size: '0.2' },
  ];
  p.tp.feed = 'mark';
  expect(attach(p, spot).error).toBeTruthy();
  expect(attach(p, swap).attachAlgoOrds).toHaveLength(2);
  p.breakEven = true;
  expect(attach(p, swap).error).toContain('止损');
  p.sl.trigger = '98';
  expect(attach(p, swap).attachAlgoOrds).toEqual([
    { tpTriggerPx: '105', tpOrdPx: '-1', tpTriggerPxType: 'mark', sz: '0.1' },
    { tpTriggerPx: '107', tpOrdPx: '-1', tpTriggerPxType: 'mark', sz: '0.2' },
    { slTriggerPx: '98', slOrdPx: '-1', slTriggerPxType: 'last', amendPxOnTriggerType: '1' },
  ]);
  p.levels[1].size = '0.21';
  expect(attach(p, swap).error).toContain('之和');
  p.levels[1].trigger = '105.00';
  expect(attach(p, swap).error).toContain('重复');
});
test('edit targets only a changed attachment ID and preserves exact size before signing', () => {
  const a = { attachAlgoId: '9', tpTriggerPx: '102', tpOrdPx: '-1', sz: '0.1' };
  const b = { ...a, attachAlgoId: '10', tpTriggerPx: '107', sz: '0.2' };
  expect(protectionChanges([a, b], [a, b], swap)).toEqual({});
  expect(protectionChanges([a, b], [{ ...a, tpTriggerPx: '103' }, b], swap)).toEqual({
    attachAlgoOrds: [{ attachAlgoId: '9', newTpTriggerPx: '103' }],
  });
  expect(protectionChanges([a, b], [b, a], swap).error).toBeTruthy();
  expect(protectionChanges([a, b], [{ ...a, sz: '0.2' }, b], swap).error).toContain('之和');
  const c = { attachAlgoId: '3', callbackRatio: '0.1' };
  expect(protectionChanges([c], [{ ...c, callbackRatio: '0.05' }], spot).attachAlgoOrds).toEqual([
    { attachAlgoId: '3', newCallbackRatio: '0.05' },
  ]);
  expect(protectionChanges([c], [{ ...c, callbackRatio: '5' }], spot).error).toBeTruthy();
});
test('only swaps offer split exits and a failed attachment is visible on the parent', () => {
  const form = (m: typeof instrument) =>
    render(<ProtectionForm instrument={m} update={() => {}} value={protection()} />);
  expect(form(instrument)).not.toContain('分批止盈');
  expect(form(swap.instrument)).toContain('分批止盈');
  const failure = {
    attachAlgoId: '7',
    tpTriggerPx: '105',
    tpTriggerPxType: 'last',
    tpOrdPx: '-1',
    failCode: '51008',
    failReason: 'Insufficient balance',
  };
  expect(attachments([null, '', {}, failure])).toContainEqual(failure);
  expect(attachments('')).toHaveLength(0);
  const html = render(<ProtectionSummary rows={[failure]} />);
  for (const s of ['未生效', '51008', '止盈价', '最新价', '市价', '105', '附带单号 7'])
    expect(html).toContain(s);
});
test('the attachment editor keeps cleared fields editable and uses percentage on both forms', () => {
  const original = [{ attachAlgoId: '4', callbackRatio: '0.0125', activePx: '101' }];
  const html = render(
    <EditProtection
      original={original}
      rows={[{ ...original[0], activePx: '' }]}
      change={() => {}}
      quote="USDT"
    />,
  );
  expect(html).toContain('新激活价');
  expect(html).toContain('value="1.25"');
  expect(html).toContain('%');
  expect(attachments([{}, null, original[0]])).toEqual(original);
});

test('dynamic swap legs use signed price changes, last price, market execution and exact basis points', () => {
  const p = protection();
  p.mode = 'stops';
  p.dynamic = true;
  p.tp.trigger = '5.01';
  p.sl.trigger = '1.2';
  expect(attach(p, spot).error).toBeTruthy();
  expect(attach(p, swap).attachAlgoOrds).toEqual([
    {
      tpTriggerRatio: '0.0501',
      tpTriggerPxType: 'last',
      tpOrdPx: '-1',
      slTriggerRatio: '-0.012',
      slTriggerPxType: 'last',
      slOrdPx: '-1',
    },
  ]);
  expect(attach(p, { ...swap, buy: false }).attachAlgoOrds?.[0]).toMatchObject({
    tpTriggerRatio: '-0.0501',
    slTriggerRatio: '0.012',
  });
  for (const v of ['0', '-5', '0.011', '100', '1e-2']) {
    p.sl.trigger = v;
    expect(attach(p, swap).error).toBeTruthy();
  }
  p.sl.trigger = '0.01';
  p.tp.trigger = '110';
  expect(attach(p, swap).attachAlgoOrds?.[0]).toMatchObject({
    tpTriggerRatio: '1.1',
    slTriggerRatio: '-0.0001',
  });
  expect(attach(p, { ...swap, buy: false }).error).toBeTruthy();
});
test('partial targets use percentage magnitudes and may share a breakeven stop', () => {
  const p = protection();
  p.mode = 'split';
  p.dynamic = true;
  p.breakEven = true;
  p.levels = [
    { trigger: '5', size: '0.1' },
    { trigger: '8', size: '0.2' },
  ];
  p.sl.trigger = '3';
  const result = attach(p, swap).attachAlgoOrds;
  expect(result?.map((r) => r.tpTriggerRatio || r.slTriggerRatio)).toEqual([
    '0.05',
    '0.08',
    '-0.03',
  ]);
  expect(result?.[2].amendPxOnTriggerType).toBe('1');
  expect(result?.some((r) => r.tpTriggerPx || r.slTriggerPx)).toBe(false);
  const rows = (result ?? []).map((r, i) => ({ ...r, attachAlgoId: String(i + 1) }));
  expect(
    protectionChanges(rows, [rows[0], { ...rows[1], tpTriggerRatio: '0.05' }, rows[2]], swap).error,
  ).toBeTruthy();
  const text = render(
    <ProtectionForm value={p} update={() => {}} instrument={swap.instrument} buy={false} />,
  );
  for (const label of ['下跌止盈', '止盈幅度 1', '止盈幅度 2', '止损幅度'])
    expect(text).toContain(label);
  expect(text).not.toContain('分批止盈参考价');
});
test('dynamic edits preserve direction, support explicit deletion and keep absolute prices out', () => {
  const r = {
    attachAlgoId: '1',
    tpTriggerRatio: '0.0500',
    tpOrdPx: '-1',
    slTriggerRatio: '-0.02',
    slOrdPx: '-1',
  };
  expect(protectionChanges([r], [r], swap)).toEqual({});
  expect(protectionChanges([r], [{ ...r, tpTriggerRatio: '-0.06' }], swap).error).toBeTruthy();
  expect(
    protectionChanges([r], [{ ...r, tpTriggerRatio: '0.06', slTriggerRatio: '0' }], swap)
      .attachAlgoOrds,
  ).toEqual([{ attachAlgoId: '1', newTpTriggerRatio: '0.06', newSlTriggerRatio: '0' }]);
  const summary = render(<ProtectionSummary rows={[r]} />);
  expect(summary).toContain('止盈止损');
  expect(summary).toContain('+5%');
  expect(summary).toContain('−2%');
  expect(render(<ProtectionSummary rows={[{ ...r, slTriggerRatio: '' }]} />)).toContain('止盈');
  const html = render(<EditProtection original={[r]} rows={[r]} change={() => {}} quote="USDT" />);
  for (const label of [
    '新止盈幅度',
    '新止损幅度',
    '移除止盈',
    '移除止损',
    'value="5"',
    'value="2"',
  ])
    expect(html).toContain(label);
});
