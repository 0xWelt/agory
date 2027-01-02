import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { ApiError, api } from './market';
import { activate, disconnect } from './signing';
import { Funding } from './Funding';
import { ValueSummary, Valuation } from './Valuation';
import { amountIssue, resolveTransfer, transfer } from './transfers';

afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('only an active wallet shows the transfer panel and it starts disabled', () => {
  const props = { revision: 0, refresh: vi.fn() };
  expect(render(<Funding {...props} active={false} />)).toBe('');
  const html = render(<Funding {...props} active />);
  expect(html).toContain('划入资金账户');
  expect(html).toContain('资金账单');
  expect(html).toContain('划转数量');
  expect(html).toMatch(/disabled=""[^>]*>划入资金账户/);
});

test('both wallets keep decimal strings and unavailable valuations remain distinct from zero', () => {
  const empty = render(<Valuation revision={0} />);
  expect(empty).toContain('估值中');
  expect(empty).toMatch(/aria-pressed="true">USDT/);
  const quote = { totalBal: '', details: { trading: '', funding: '0' }, ts: '1700000000000' };
  const partial = render(<ValueSummary unit="BTC" value={quote} />);
  expect(partial).toContain('缺少有效行情');
  expect(partial.match(/<dd>—<\/dd>/g)).toHaveLength(2);
  expect(partial).toContain('<dd>0</dd>');
  const full = render(
    <ValueSummary
      unit="USDT"
      value={{
        ...quote,
        totalBal: '9007199254740993.00000001',
        details: { trading: '9007199254740993', funding: '0.00000001' },
      }}
    />,
  );
  expect(full).toContain('9007199254740993.00000001');
  expect(full).toContain('估值时间');
  expect(full).not.toContain('缺少');
  expect(render(<ValueSummary unit="USDT" error="查询失败" />)).toContain('查询失败');
});

test('maximum uses exact decimal comparisons and amounts remain strings', () => {
  expect(amountIssue('0.00000001', '0.00000001')).toBe('');
  expect(amountIssue('9999999999999999.00000002', '9999999999999999.00000001')).toContain('超过');
  for (const x of ['-1', '0', '5e4', '0.123456789', '1.0.2', '10000000000000000'])
    expect(amountIssue(x, '10')).not.toBe('');
  expect(amountIssue('1', undefined)).not.toBe('');
  expect(amountIssue('1', '0')).not.toBe('');
  const a = transfer('BTC', '001.00000200', true);
  expect(a).toMatchObject({ from: '18', to: '6', amt: '1.000002', ccy: 'BTC' });
  expect(a.clientId).toMatch(/^[a-f0-9]{32}$/);
  expect(transfer('BTC', '1', false)).toMatchObject({ from: '6', to: '18' });
});

test('asset calls are signed and only confirmed transfer states count as success', async () => {
  await activate({ apiKey: 'local', secretKey: 'simulation', passphrase: 'test' });
  const item = transfer('USDT', '2', true);
  const ack = { ...item, transId: '31' };
  const send = vi.fn(async (path: string, _opts: RequestInit) =>
    Response.json({
      code: '0',
      data: [path.endsWith('transfer') ? ack : { ...ack, type: '0', state: 'success' }],
    }),
  );
  vi.stubGlobal('fetch', send);
  expect(await resolveTransfer(item, true)).toEqual({ state: 'success', transId: '31' });
  await api('asset/balances');
  await api('asset/bills-history');
  expect(send.mock.calls[0][1].body).toBe(JSON.stringify(item));
  expect(send.mock.calls[1][0]).toBe('/api/v5/asset/transfer-state?transId=31');
  for (const [, init] of send.mock.calls) {
    expect(new Headers(init.headers).get('OK-ACCESS-KEY')).toBe('local');
    expect(init.credentials).toBe('omit');
  }
});

test('network loss and a duplicate can only cause a lookup, never a second transfer', async () => {
  const item = transfer('USDT', '3', false);
  for (const error of [new Error('timeout'), new ApiError('58404', 'duplicate')]) {
    const call = vi
      .fn()
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([{ ...item, type: '0', state: 'pending', transId: '17' }]);
    expect(await resolveTransfer(item, true, call)).toEqual({ state: 'missing' });
    expect(await resolveTransfer(item, false, call)).toEqual({ state: 'pending', transId: '17' });
    const read = ['asset/transfer-state?clientId=' + item.clientId];
    expect(call.mock.calls).toEqual([['asset/transfer', item], read, read]);
  }
});

test('conflicting acknowledgments, query errors and explicit rejections stay distinct', async () => {
  const item = transfer('BTC', '2', true);
  const receipt = { ...item, type: '0', state: 'success', transId: '15' };
  for (const change of [
    { amt: '2.00000001' },
    { clientId: 'X' },
    { ccy: 'USDT' },
    { transId: '10' },
    { type: '1' },
    { from: '6' },
  ]) {
    const call = vi
      .fn()
      .mockResolvedValueOnce([receipt])
      .mockResolvedValueOnce([{ ...receipt, ...change }]);
    await expect(resolveTransfer(item, true, call)).rejects.toThrow('回执内容');
  }
  const limit = new ApiError('58102', 'rate');
  const call = vi.fn().mockRejectedValue(limit);
  expect(await resolveTransfer(item, true, call)).toMatchObject({
    state: 'failed',
    issue: expect.stringContaining('频繁'),
  });
  await expect(resolveTransfer(item, false, call)).rejects.toBe(limit);
});
