import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { AccountSettings } from './AccountSettings';
import { checkResult } from './accountMode';
import { api } from './market';
import { size, tradeFee } from './orders';
import { activate, disconnect } from './signing';

afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('reading a blocked precheck keeps the reasons but an order failure remains an error', async () => {
  await activate({ apiKey: 'demo', passphrase: 'dummy', secretKey: 'local' });
  const check = {
    curAcctLv: '2',
    acctLv: '1',
    sCode: '1',
    unmatchedInfoCheck: ['pending_orders', 'pending_algos', 'all_positions'].map((type) => ({
      type,
      posList: [],
    })),
  };
  const send = vi.fn(async () => Response.json({ code: '0', data: [check] }));
  vi.stubGlobal('fetch', send);
  const path = 'account/set-account-switch-precheck?acctLv=1';
  const [row] = await api<typeof check>(path);
  expect(checkResult(row, '2', '1')).toContain('当前委托，请先撤销策略委托，请先平掉永续仓位');
  expect(checkResult({ ...row, sCode: '0', unmatchedInfoCheck: [] }, '2', '1')).toBe('');
  expect(checkResult({ ...row, sCode: '0' }, '2', '1')).not.toBe('');
  expect(checkResult(undefined, '2', '1')).not.toBe('');
  expect(checkResult(row, '1', '2')).toContain('变化');
  await expect(api('trade/order', {})).rejects.toMatchObject({ code: '1' });
  send.mockImplementationOnce(async () => Response.json({ code: '50011', data: [] }));
  await expect(api(path)).rejects.toMatchObject({ code: '50011' });
});

test('the current account mode comes only from a signed snapshot', () => {
  const form = (acctLv?: string) =>
    render(
      <AccountSettings
        revision={0}
        config={acctLv ? { acctLv } : undefined}
        busy={false}
        lock={vi.fn()}
        refresh={vi.fn()}
      />,
    );
  expect(form()).toContain('读取账户设置');
  expect(form()).not.toMatch(/合约模式|现货模式/);
  expect(form('1')).toContain('现货模式');
  expect(form('2')).toContain('合约模式');
});

test('spot quote-currency shortcuts leave room for the applicable fee', () => {
  const rates = { maker: '-0.005', taker: '-0.01' };
  const select = (kind: string) => tradeFee(rates, '', false, kind);
  expect(select('limit')).toBe('0.01');
  expect(select('post_only')).toBe('0.005');
  expect(size('101', '100', '0.000001', 100, '1', select('limit'))).toBe('1');
  expect(size('101', '1', '0.00000001', 100, '1', select('market'))).toBe('100');
  expect(size('100.5', '100', '0.000001', 100, '1', select('post_only'))).toBe('1');
  const group = { groupId: '12', maker: '-0.02', taker: '-0.01' };
  expect(tradeFee({ ...rates, feeGroup: [group] }, '12', false)).toBe('0.02');
  expect(tradeFee({ feeGroup: [group] }, '12', false, 'ioc')).toBe('0.01');
  expect(tradeFee(undefined, '12', false)).toBeUndefined();
});
