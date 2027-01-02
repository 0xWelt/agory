import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { StrategyTicket } from './Strategy';
import { EditProtection, ProtectionSummary, ProtectionForm } from './Attached';
import { protection, attachments, protectionChanges } from './protection';
import { amendments } from './strategies';

const instrument = { instId: 'BTC-USDT-SWAP', tickSz: '0.01', minSz: '0.01', lotSz: '0.01' };
const entry = { instrument, buy: true, qty: '2', price: '100' };
const parent = {
  instId: instrument.instId,
  algoId: '12',
  sz: '2',
  ordType: 'trigger',
  triggerPx: '101',
  triggerPxType: 'mark',
  ordPx: '100',
};
const dynamic = { tpTriggerRatio: '0.04', tpOrdPx: '-1', slTriggerRatio: '-0.05', slOrdPx: '-1' };
test('a trigger has a single attachment slot in futures mode only', () => {
  function ticket(level: string) {
    return render(
      <StrategyTicket
        kind="trigger"
        context={{ instrument, level, last: '100', mode: 'long_short_mode' }}
        pick={() => {}}
        refresh={() => {}}
      />,
    );
  }
  expect(ticket('1')).not.toContain('附带策略');
  expect(ticket('2')).toContain('附带策略');
  expect(ticket('2')).not.toContain('分批止盈');
  const form = render(
    <ProtectionForm
      trigger
      update={() => {}}
      value={{ ...protection(), mode: 'stops', dynamic: true }}
      instrument={instrument}
    />,
  );
  expect(form).toContain('止盈幅度');
  expect(form).not.toContain('分批止盈');
});
test('only trigger protection can omit an attachment ID', () => {
  const item = { tpTriggerPx: '105', tpOrdPx: '104' };
  const normal = { ...item, attachAlgoId: 'copy' };
  expect(attachments([normal, item])).toEqual([normal]);
  expect(attachments([item, {}, null, normal], true)).toEqual([item]);
  expect(protectionChanges([item], [item], entry).error).toBeTruthy();
  expect(protectionChanges([item], [item], entry, true)).toEqual({});
  const change = protectionChanges([item], [{ ...item, tpTriggerPx: '106' }], entry, true);
  expect(change.attachAlgoOrds).toEqual([{ newTpTriggerPx: '106', newTpOrdPx: '104' }]);
  expect(amendments(parent, parent, instrument, change.attachAlgoOrds)).toEqual({
    instId: parent.instId,
    algoId: '12',
    newTriggerPx: '101',
    newOrdPx: '100',
    newTriggerPxType: 'mark',
    attachAlgoOrds: [{ newTpTriggerPx: '106', newTpOrdPx: '104' }],
  });
  expect(
    protectionChanges([item], [{ ...item, tpTriggerPx: '97' }], entry, true).error,
  ).toBeTruthy();
});
test('nested percentage deletion and trailing edits omit ordinary and client identifiers', () => {
  const rows = [dynamic];
  const change = protectionChanges(
    rows,
    [{ ...dynamic, tpTriggerRatio: '0.05', slTriggerRatio: '0' }],
    entry,
    true,
  );
  expect(change.attachAlgoOrds).toEqual([
    { newTpTriggerRatio: '0.05', newTpOrdPx: '-1', newSlTriggerRatio: '0' },
  ]);
  expect(
    protectionChanges([{ callbackRatio: '0.02' }], [{ callbackRatio: '0.03' }], entry, true)
      .attachAlgoOrds,
  ).toEqual([{ newCallbackRatio: '0.03' }]);
  const history = render(<ProtectionSummary rows={rows} />);
  expect(history).toContain('止盈止损');
  expect(history).not.toContain('附带单号');
  const html = render(
    <EditProtection original={rows} rows={rows} quote="USDT" change={() => {}} />,
  );
  expect(html).toContain('新止盈幅度');
  expect(html).toContain('附带保护');
  expect(html).not.toContain('附带单号');
});
