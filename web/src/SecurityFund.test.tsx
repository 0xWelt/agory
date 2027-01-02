import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { FundMovements, SecurityFund } from './SecurityFund';

test('matches UTC boundaries, signed movements and the family balance', () => {
  const base = { ts: '1798790400000', ccy: 'USDT', balance: '990.415' };
  const html = render(
    <FundMovements
      rows={[
        { ...base, type: 'rebalance', amt: '1000' },
        { ...base, type: 'liquidation_balance_deposit', amt: '0.415' },
        { ...base, type: 'bankruptcy_loss', amt: '-10' },
      ]}
    />,
  );
  expect(html.match(/990\.415/g)).toHaveLength(3);
  for (const s of [
    '2027-01-01 08:00',
    '+1000',
    '-10',
    '+0.415',
    '强平结余',
    '穿仓损失',
    '准备金调拨',
  ])
    expect(html).toContain(s);
});
test('no fund totals are synthesized before loading', () => {
  const page = render(<SecurityFund id="SOL-USDT-SWAP" />);
  expect(page).toContain('全平台准备金 (USD)');
  expect(page).toContain('SOL-USDT');
  expect(page).not.toContain('SOL-USDT-SWAP');
  expect(page).toContain('加载准备金');
  expect(page).not.toMatch(/>0<|undefined|NaN/);
  expect(render(<FundMovements rows={[]} />)).toContain('暂无匹配的变动');
});
test('empty times and zero amounts do not imply an epoch event or cash inflow', () => {
  const html = render(
    <FundMovements rows={[{ ts: '', ccy: 'USDT', type: 'rebalance', balance: '0', amt: '0' }]} />,
  );
  expect(html).not.toMatch(/1970|\+0|NaN/);
  expect(html).toContain('—');
  expect(html.match(/>0<\/td>/g)).toHaveLength(2);
});
