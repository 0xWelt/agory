import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test, vi } from 'vite-plus/test';
import { Leverage } from './Leverage';
import { blocked, leveragePreview, validLever } from './leveragePreview';
import { openingMargin, size } from './orders';

test('only valid decimal multiples request a preview of the selected leg', () => {
  for (const n of ['0.01', '0.5', '2.50', '66.66', '100.0']) expect(validLever(n)).toBe(true);
  for (const n of ['', '0', '0.009', '100.00000001', '1e2', '1.000000001', '2.']) {
    expect(leveragePreview('BTC-USDT-SWAP', 'isolated', 'long', n)).toBe('');
  }
  expect(leveragePreview('BTC-USDT-SWAP', 'cross', 'short', '2.50')).toBe(
    'account/adjust-leverage-info?instType=SWAP&instId=BTC-USDT-SWAP&mgnMode=cross&posSide=short&lever=2.50',
  );
});

test('preview, pending orders and the actual tier gate the write', () => {
  const limits = {
    minLever: '0.01',
    maxLever: '66.66',
    existOrd: false,
    estAvailTrans: '',
    estMaxAmt: '400',
    estLiqPx: '',
    estMgn: '0',
  };
  expect(blocked(undefined, '5')).toContain('预估');
  expect(blocked({ ...limits, existOrd: true }, '5')).toContain('挂单');
  expect(blocked(limits, '67')).toContain('66.66');
  expect(blocked(limits, '66.66')).toBe('');
  expect(blocked({ ...limits, minLever: '1' }, '0.5')).toContain('最低杠杆');
  expect(size(limits.estMaxAmt, '1', '0.000001', 75)).toBe('300');
});

test('a pending preview never enables setting leverage', () => {
  const html = render(
    <Leverage
      id="BTC-USDT-SWAP"
      mode="isolated"
      side="short"
      current="3.33"
      value="1.25"
      edit={vi.fn()}
      apply={vi.fn()}
      epoch={0}
    />,
  );
  expect(html).toContain('空仓杠杆 3.33×');
  expect(html).toContain('正在预估');
  expect(html).toMatch(/button disabled[^>]*>设置/);
});

test('a net reversal uses exact quantities and rounds only the new margin up', () => {
  expect(openingMargin('1000', '0', '94', '1', '99.5')).toBe('944.7236181');
  expect(openingMargin('1.000001', '1', '94', '1', '99.5')).toBe('0.00000095');
  expect(openingMargin('1000000000.000001', '1000000000', '94', '1', '99.5')).toBe('0.00000095');
  expect(openingMargin('0.1', '1', '94', '1', '99.5')).toBe('0');
  expect(openingMargin('1', '0', '100', '0.01', '2.5')).toBe('0.4');
  expect(openingMargin('1', '0', '100', '1', '0')).toBe('—');
});
