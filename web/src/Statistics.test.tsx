import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { metricView, points, axis } from './metrics';
import { DataTable, SeriesChart, Statistics } from './Statistics';
import { channels } from './market';

const spot = 'BTC-USDT',
  id = spot + '-SWAP';
const start = 1800000000000;
const rows = [
  [String(start), '0', '4.2'],
  [String(start + 300000), '0.1', '0.5'],
];

test('spot and perpetual statistics use their own dimensions and units', () => {
  const cash = metricView(spot, 'taker', '1D', '1');
  expect(cash.path).toBe('rubik/stat/taker-volume?ccy=BTC&period=1D&instType=SPOT');
  expect(cash.unit).toBe('BTC');
  const swap = metricView(id, 'taker', '1H', '2');
  expect(swap.path).toBe('rubik/stat/taker-volume-contract?instId=BTC-USDT-SWAP&period=1H&unit=2');
  expect(swap.columns.map((c) => c.index)).toEqual([2, 1]);
  expect(metricView(id, 'interest', '1H', '2').columns[0].index).toBe(3);
  expect(metricView(id, 'turnover', '5m', '0').path).toContain('open-interest-volume?ccy=BTC');
  expect(metricView(id, 'size', '5m', '1').path).toContain(
    'long-short-position-ratio-contract-top-trader?instId=',
  );
  expect(metricView(id, 'all', '5m', '1').path).toContain('long-short-account-ratio?ccy=BTC');
  expect(channels('public', id, true)).toContainEqual({ channel: 'open-interest', instId: id });
  expect(channels('public', spot, false)).not.toContainEqual({
    channel: 'open-interest',
    instId: spot,
  });
});
test('unavailable samples stay blank and exact amounts are visible newest first', () => {
  const view = metricView(id, 'turnover', '5m', '1');
  const html = render(
    <DataTable
      view={view}
      rows={[...rows, [String(start + 600000), '', '9007199254740993.00000001']]}
    />,
  );
  expect(html.indexOf('9007199254740993.00000001')).toBeLessThan(html.indexOf('4.2'));
  expect(html).toContain('>—</td>');
  expect(html).toContain('>0</td>');
  const chart = render(<SeriesChart view={view} rows={rows} period="5m" width={620} />);
  expect(chart).toContain('持仓总值与成交额趋势');
  expect(chart).toContain('上一数据点');
  expect(chart.match(/<rect/g)).toHaveLength(4);
  expect(chart).not.toMatch(/NaN|Infinity/);
});
test('sparse and flat data keep finite coordinates and do not connect gaps', () => {
  const pointsOnGrid = points([...rows, [String(start + 61 * 300000), '1'], ['bad', '0']], '5m');
  expect(pointsOnGrid).toEqual([[String(start + 61 * 300000), '1']]);
  for (const n of [0, 1, 100]) expect(Number.isFinite(axis([n], false, false).y(n))).toBe(true);
  const view = metricView(id, 'top', '5m', '0');
  const chart = render(
    <SeriesChart
      view={view}
      rows={[
        [String(start), '1'],
        [String(start + 600000), '1'],
      ]}
      width={320}
      period="5m"
    />,
  );
  expect(chart.match(/<circle/g)).toHaveLength(2);
  expect(chart).not.toMatch(/NaN|Infinity|stroke-width="2"/);
  expect(render(<Statistics id={spot} epoch={0} width={620} />)).not.toContain('大户');
  expect(render(<Statistics id={id} epoch={0} width={620} />)).toContain('大户持仓多空比');
});
