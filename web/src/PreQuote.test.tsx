import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { Ticket } from './Trading';
import { Terminal } from './App';
import { ApiError, message, channels, openingPhase } from './market';
import { aboveAmount, cappedSize, size } from './orders';

const pair = {
  instId: 'LIST-USDT',
  tickSz: '0.01',
  minSz: '0.000001',
  lotSz: '0.000001',
  openType: 'pre_quote',
  contTdSwTime: '80000',
};

test('pre-open follows exchange timestamps, including an idle switch and guard expiry', () => {
  expect(openingPhase(pair)).toEqual({ stage: 'checking', wait: 0 });
  expect(openingPhase(pair, '79999')).toEqual({ stage: 'collect', wait: 1 });
  expect(openingPhase(pair, '80000')).toEqual({ stage: 'guard', wait: 300000 });
  expect(openingPhase(pair, '380000').stage).toBe('live');
  expect(openingPhase({ ...pair, openType: 'fix_price' }, '1').stage).toBe('live');
  expect(channels('public', pair.instId, false)).toContainEqual({
    channel: 'instruments',
    instType: 'SPOT',
  });
  expect(message(new ApiError('51196', ''))).toContain('限价委托');
  expect(message(new ApiError('51185', ''))).toContain('单笔上限');
});

test('an unresolved listing cannot submit a market order and pre-open only shows limits', () => {
  const first = render(<Terminal instrument={pair} user="demo" />);
  expect(first).toContain('核对开盘时间');
  expect(first).not.toContain('>市价</button>');
  const props = {
    instrument: { ...pair, maxLmtAmt: '100' },
    price: '100',
    qty: '1.000001',
    kind: 'limit',
    quoteFee: false,
    balances: [{ ccy: 'USDT', availBal: '400' }],
    setPrice: () => {},
    setQty: () => {},
    setKind: () => {},
    refresh: () => {},
  };
  const active = render(<Ticket {...props} collecting />);
  expect(active).toContain('>限价</button>');
  expect(active).not.toContain('只挂单');
  expect(active).toContain('委托金额超过单笔上限');
  expect(active).toMatch(/class="submit buyAct" disabled/);
  const regular = render(<Ticket {...props} qty="1" />);
  expect(regular).toContain('>市价</button>');
  expect(regular).not.toContain('超过单笔上限');
});

test('notional limits use exact decimals and the contract face value', () => {
  expect(aboveAmount('0.01001', '0.1', '0.1001')).toBe(false);
  expect(aboveAmount('0.01000999', '0.1', '0.1001')).toBe(true);
  expect(aboveAmount('1200', '3', '4000', '0.1')).toBe(false);
  expect(aboveAmount('1200', '3.000001', '4000', '0.1')).toBe(true);
  expect(aboveAmount('', '2', '777777')).toBe(false);
  expect(aboveAmount('10000', '10000.00000001', '1')).toBe(true);
});

test('quick sizing is bounded before applying a percentage and floors to a tradable lot', () => {
  const maximum = cappedSize('2396.297701', '25', '100', '0.000001');
  expect(maximum).toBe('0.25');
  expect(size(maximum, '1', '0.000001', 50)).toBe('0.125');
  expect(cappedSize('10', '25', '30', '0.01')).toBe('0.83');
  expect(cappedSize('10', '25', '30', '0.01', '0.1')).toBe('8.33');
  expect(cappedSize('0.001', '25', '30', '0.001')).toBe('0.001');
  expect(cappedSize('50000', '10000', '1', '0.00000001')).toBe('10000');
  expect(cappedSize('25', '0.001', '20', '0.1')).toBe('0');
});
