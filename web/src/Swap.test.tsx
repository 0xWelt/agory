import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { Terminal } from './App';
import { StrategyTicket } from './Strategy';
import { PositionReturn, Positions } from './Swap';
import { ApiError, availableMarkets, channels, message } from './market';
import {
  aligned,
  canAmend,
  direction,
  size,
  swapOrder,
  tradeFee,
  closable,
  pendingOrders,
} from './orders';
import { openPositions, usable } from './useSwap';

const id = 'BTC-USDT-SWAP';
const restricted = {
  instId: id,
  state: 'post_only',
  tickSz: '0.01',
  lotSz: '0.000001',
  minSz: '0.000001',
};

test('a restricted swap remains selectable and uses the instruments channel for updates', () => {
  const live = { instId: 'ETH-USDT-SWAP', state: 'live' };
  const markets = [live, restricted, { instId: 'SOL-USDT-SWAP', state: 'suspend' }];
  expect(availableMarkets(markets, true)).toEqual([restricted, live]);
  expect(availableMarkets(markets, false)).toEqual([live]);
  expect(channels('public', id, true)).toContainEqual({ channel: 'instruments', instType: 'SWAP' });
  expect(message(new ApiError('54012', ''))).toContain('深度不足');
});
test('the restricted ticket only places post-only orders and supports strategy lookup', () => {
  const html = render(<Terminal instrument={restricted} user="demo" />);
  expect(html).toContain('仅限挂单');
  expect(html).toContain('>只挂单</button>');
  for (const caption of ['市价', '限价', 'IOC', 'FOK', '最优 IOC'])
    expect(html).not.toContain('>' + caption + '</button>');
  expect(html).not.toContain('新杠杆倍数');
  const view = render(
    <StrategyTicket
      kind="trigger"
      context={{ instrument: restricted, last: '100', mode: 'long_short_mode' }}
      pick={() => {}}
      refresh={() => {}}
    />,
  );
  expect(view).toContain('策略类型');
  expect(view).toContain('撤销已有策略单');
  expect(view).not.toContain('class="submit');
});
test('legacy orders may only be amended after recovery except for independent post-only orders', () => {
  expect(canAmend({ ordType: 'post_only' }, restricted)).toBe(true);
  expect(canAmend({ ordType: 'limit' }, restricted)).toBe(false);
  expect(canAmend({ ordType: 'post_only', source: '13' }, restricted)).toBe(false);
  expect(canAmend({ ordType: 'limit' }, { state: 'live' })).toBe(true);
  expect(canAmend({ ordType: 'market' }, { state: 'live' })).toBe(false);
});

test('swap cold start offers spot discovery, risk controls and no invented quotes', () => {
  const html = render(
    <Terminal
      user="demo"
      instrument={{ instId: id, tickSz: '0.01', lotSz: '0.000001', minSz: '0.000001' }}
    />,
  );
  for (const title of [
    '前往现货成交',
    '数量 张',
    '可用保证金',
    '当前持仓',
    '按标记价',
    '按最新价',
    '最新成交价',
    '保本价',
    '名义价值 (USD)',
    '历史持仓',
    '新杠杆倍数',
    '只减仓',
    '逐仓',
    '全仓',
    '保证金率',
    '0.000001 张',
  ])
    expect(html).toContain(title);
  expect(html).not.toMatch(/NaN|Infinity|undefined|<rect/);
  expect(html).toMatch(/<button class="submit buyAct" disabled/);
});
test('position return keeps mark and last trade prices independent', () => {
  const view = (last: boolean, extra = {}) =>
    render(
      <table>
        <tbody>
          <tr>
            <PositionReturn
              last={last}
              row={{
                upl: '-2.01000001',
                uplRatio: '-0.000002',
                uplLastPx: '0',
                uplRatioLastPx: '0',
                ...extra,
              }}
            />
          </tr>
        </tbody>
      </table>,
    );
  expect(view(false)).toContain('class="neg">-2.01000001');
  expect(view(false)).toContain('-0.0002%');
  expect(view(true)).toContain('>0<span');
  expect(view(true)).toContain('>0%');
  expect(view(true, { uplLastPx: '', uplRatioLastPx: '' }).match(/—/g)).toHaveLength(2);
  expect(view(false, { uplLastPx: '3' })).not.toContain('>3<');
});
test('index and mark require positive non-stale prices', () => {
  expect(usable(undefined, 'idxPx')).toBe(false);
  expect(usable({ idxPx: '0' }, 'idxPx')).toBe(false);
  expect(usable({ markPx: '' }, 'markPx')).toBe(false);
  expect(usable({ markPx: '10' }, 'markPx')).toBe(true);
  expect(usable({ idxPx: '10' }, 'idxPx')).toBe(true);
});
test('explicit position queries can include flat legs without enabling close controls', () => {
  const rows = [{ pos: '0' }, { pos: '-0.000001' }, { pos: '2' }, { pos: '0.00' }];
  expect(openPositions(rows)).toEqual([rows[1], rows[2]]);
  expect(openPositions(undefined)).toBeUndefined();
});
test('stale prices do not suppress existing position controls', () => {
  const html = render(
    <Positions
      id={id}
      epoch={1}
      refresh={() => {}}
      state={{
        positions: [
          {
            instId: id,
            posSide: 'net',
            pos: '-0.002',
            mgnMode: 'isolated',
            lever: '5',
            avgPx: '50000',
          },
        ],
        ready: false,
        mode: 'net_mode',
        mark: undefined,
        index: undefined,
        error: undefined,
        funding: undefined,
      }}
    />,
  );
  expect(html).toContain('市价全平');
  expect(html).toContain('调整保证金');
  expect(html).toContain('0.002');
});
test('hedged opening and closing use opposite sides on the same position', () => {
  expect(direction(true, true, false)).toEqual({ side: 'buy', posSide: 'long' });
  expect(direction(true, false, true)).toEqual({ side: 'sell', posSide: 'long' });
  expect(direction(true, false, false)).toEqual({ side: 'sell', posSide: 'short' });
  expect(direction(true, true, true)).toEqual({ side: 'buy', posSide: 'short' });
});
test('net orders permit reversal unless explicitly reduce-only and never send spot sizing', () => {
  expect(swapOrder(id, 'cross', false, true, false, 'market', '42', '0.001')).toEqual({
    instId: id,
    tdMode: 'cross',
    posSide: 'net',
    side: 'buy',
    ordType: 'market',
    sz: '0.001',
  });
  expect(swapOrder(id, 'isolated', false, false, true, 'limit', '10.01', '0.000001')).toEqual({
    instId: id,
    tdMode: 'isolated',
    posSide: 'net',
    side: 'sell',
    reduceOnly: true,
    ordType: 'limit',
    px: '10.01',
    sz: '0.000001',
  });
});
test('tick and lot validation uses exact decimal steps, sizing rounds down after leverage', () => {
  expect(aligned('0.000001', '0.000001')).toBe(true);
  expect(aligned('0.0000009', '0.000001')).toBe(false);
  expect(aligned('0.000001', '0.000001', '0.000002')).toBe(false);
  expect(aligned('100.011', '0.01')).toBe(false);
  expect(aligned('100.01', '0.01')).toBe(true);
  expect(size('1', '3', '0.000001', 100, '5')).toBe('1.666666');
});
test('swap feed subscribes to the spot index and private positions separately', () => {
  expect(channels('public', id, true)).toEqual(
    expect.arrayContaining([
      { channel: 'index-tickers', instId: 'BTC-USDT' },
      { channel: 'funding-rate', instId: id },
      { channel: 'mark-price', instId: id },
    ]),
  );
  expect(channels('private', 'demo', true)).toContainEqual({
    channel: 'positions',
    instType: 'SWAP',
  });
  expect(channels('private', 'demo', false)).toEqual([
    { channel: 'orders', instType: 'SPOT' },
    { channel: 'account' },
  ]);
});
test('full-balance sizing includes the fee on leveraged notional', () => {
  expect(size('100.2', '100', '0.000001', 100, '1', '0.002')).toBe('1');
  expect(size('20.2', '100', '0.000001', 100, '5', '0.002')).toBe('1');
  expect(size('108.8', '300', '0.000001', 100, '1', '0.002')).toBe('0.361942');
});

test('fee estimates select the instrument group and USDT swap fallback', () => {
  const fees = {
    feeGroup: [
      { groupId: '4', maker: '0', taker: '0' },
      { groupId: '5', maker: '-0.0002', taker: '-0.0008' },
    ],
  };
  expect(tradeFee(fees, '5', true)).toBe('0.0008');
  expect(tradeFee(fees, '4', true)).toBe('0');
  expect(tradeFee(fees, 'other', true)).toBeUndefined();
  expect(tradeFee({ makerU: '-0.0003', takerU: '-0.001' }, '', true)).toBe('0.001');
});

test('closable size accounts for all pages and only the unfilled part of this leg', async () => {
  const pos = { instId: id, mgnMode: 'isolated', posSide: 'net', pos: '-3.00000001' };
  const order = {
    instId: id,
    tdMode: 'isolated',
    posSide: 'net',
    side: 'buy',
    sz: '2',
    accFillSz: '1.5',
  };
  const rows = await pendingOrders('orders?instType=SWAP', async (path) =>
    path.endsWith('after=101')
      ? [{ ...order, ordId: '100' }]
      : Array.from({ length: 100 }, (_, i) => ({
          ...order,
          ordId: String(200 - i),
          tdMode: 'cross',
        })),
  );
  expect(rows).toHaveLength(101);
  expect(closable(pos, 'buy', rows)).toBe('2.50000001');
  expect(closable(pos, 'sell', rows)).toBe('3.00000001');
  expect(closable({ ...pos, pos: '0.1' }, 'buy', rows)).toBe('0');
});
