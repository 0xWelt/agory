import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { PositionHistory, PnlBreakdown } from './PositionHistory';

const leg = {
  instId: 'BTC-USDT-SWAP',
  posSide: 'net',
  direction: 'short',
  mgnMode: 'isolated',
  lever: '10',
  closeTotalPos: '2.000001',
  openAvgPx: '100',
  closeAvgPx: '110.01',
  type: '4',
  realizedPnl: '-20.44100001',
  pnl: '-20.02',
  fee: '-0.00100001',
  fundingFee: '0.02',
  liqPenalty: '-0.44',
};

test.each([
  ['1', '部分平仓'],
  ['2', '全部平仓'],
  ['3', '全部强平'],
  ['4', '部分强平'],
  ['5', '自动减仓'],
  ['6', '自动减仓'],
])('shows latest close type %s without guessing from profit', (type, title) => {
  const html = render(
    <table>
      <tbody>
        <PositionHistory row={{ ...leg, type }} updated="10:30" />
      </tbody>
    </table>,
  );
  expect(html).toContain(title);
  expect(html).toContain('空');
  expect(html).toContain('2.000001');
  expect(html).toContain('aria-expanded="false"');
  expect(html).toContain('展开BTC-USDT-SWAP ' + title + '盈亏明细');
  expect(html.includes('forced-close')).toBe(['3', '4'].includes(type));
});
test('shows exact signed amounts, including credits and zeroes', () => {
  const html = render(<PnlBreakdown row={leg} />);
  for (const part of [
    '平仓盈亏',
    '交易手续费',
    '资金费',
    '强平清算费',
    '已实现盈亏',
    '-20.44100001',
    '-0.00100001',
    '0.02',
    '-0.44',
  ])
    expect(html).toContain(part);
  const empty = render(<PnlBreakdown row={{ pnl: '0', fee: '0' }} />);
  expect(empty.match(/>0<\/dd>/g)).toHaveLength(2);
  expect(empty.match(/>—<\/dd>/g)).toHaveLength(3);
  expect(empty).not.toMatch(/NaN|undefined/);
});
test('never substitutes gross PnL for an absent net value', () => {
  const html = render(
    <table>
      <tbody>
        <PositionHistory row={{ ...leg, type: 'other', realizedPnl: '' }} updated="10:30" />
      </tbody>
    </table>,
  );
  expect(html).not.toContain('-20.02');
  expect(html).not.toContain('强平');
  expect(html).toContain('—');
});
