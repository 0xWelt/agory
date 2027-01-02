import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test, vi } from 'vite-plus/test';
import { MemberWallet } from './MemberWallet';
import { fundingType, betweenWallets, walletPath, resolveTransfer } from './transfers';

test('only a trading key gets the member movement panel', () => {
  const props = { user: 'main', name: 'child01', revision: 0, refresh: vi.fn(), lock: vi.fn() };
  const read = render(<MemberWallet {...props} canMove={false} />);
  expect(read).toContain('最近 10 笔主子划转');
  expect(read).not.toContain('主子划转数量');
  const writer = render(<MemberWallet {...props} canMove />);
  expect(writer).toContain('划至 child01');
  expect(writer).toContain('转出钱包');
  expect(writer).toContain('转入钱包');
});
test('the source selects the correct signed limit path', () => {
  expect(walletPath('child01', '6', true)).toBe('asset/balances');
  expect(walletPath('child01', '18', true)).toBe('account/max-withdrawal');
  expect(walletPath('child01', '6', false)).toBe('asset/subaccount/balances?subAcct=child01');
  expect(walletPath('child01', '18', false)).toBe(
    'account/subaccount/max-withdrawal?subAcct=child01',
  );
  expect(['20', '21', '22', '23'].map(fundingType)).toEqual([
    '转至子账户',
    '子账户转入',
    '转至主账户',
    '主账户转入',
  ]);
});

test.each(['1', '2'] as const)(
  'typed receipts need the same member and direction for %s',
  async (type) => {
    const body = betweenWallets('child01', type, '18', '18', 'USDT', '001.00000001');
    const result = { ...body, state: 'success', transId: '123' };
    expect(body.amt).toBe('1.00000001');
    const run = vi
      .fn()
      .mockResolvedValueOnce([{ transId: '123' }])
      .mockResolvedValueOnce([result])
      .mockResolvedValueOnce([{ ...result, subAcct: 'child02' }])
      .mockResolvedValueOnce([{ ...result, type: '0' }]);
    await expect(resolveTransfer(body, true, run)).resolves.toEqual({
      state: 'success',
      transId: '123',
    });
    expect(run.mock.calls[1]).toEqual(['asset/transfer-state?transId=123&type=' + type]);
    await expect(resolveTransfer(body, false, run)).rejects.toThrow('回执');
    expect(run.mock.calls[2]).toEqual([
      'asset/transfer-state?clientId=' + body.clientId + '&type=' + type,
    ]);
    await expect(resolveTransfer(body, false, run)).rejects.toThrow('回执');
    expect(run.mock.calls.filter(([p]) => p === 'asset/transfer')).toHaveLength(1);
  },
);
