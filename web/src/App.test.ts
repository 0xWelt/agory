import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { App, Terminal } from './App';

test('cold start waits for the session before exposing account controls', () => {
  const html = renderToStaticMarkup(createElement(App));
  expect(html).toContain('Checking API');
  expect(html).toContain('正在连接本地交易所');
  expect(html).not.toContain('API 密钥');
});
test('an empty instrument shows no invented price, liquidity or candles', () => {
  const html = renderToStaticMarkup(
    createElement(Terminal, {
      user: 'test',
      instrument: { instId: 'BTC-USDT', tickSz: '0.01', lotSz: '0.001', minSz: '0.001' },
    }),
  );
  for (const label of [
    '暂无 K 线',
    '暂无买单',
    '暂无卖单',
    'BTC/USDT',
    '资金流水',
    '只挂单',
    'IOC',
    'FOK',
  ])
    expect(html).toContain(label);
  expect(html).not.toMatch(/NaN|Infinity|undefined|<rect/);
  expect(html).toMatch(/<button class="submit buyAct" disabled/);
});
