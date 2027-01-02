import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { DemoBalance } from './DemoBalance';
import { changeBalance, draft, issue } from './demo';
import { activate, disconnect } from './signing';
import { api, ApiError } from './market';

afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('balance adjustment controls start empty and wait for account confirmation', () => {
  const screen = render(<DemoBalance user="sim" ready={false} refresh={vi.fn()} />);
  expect(screen).toContain('调整模拟余额');
  expect(screen).toContain('等待交易账户确认');
  expect(screen).toContain('增加 OKB');
  expect(screen).toMatch(/disabled=""[^>]*>确认增加/);
});

test('whole batches reject an excessive or imprecise amount', () => {
  const funds = [{ ccy: 'BTC', availBal: '0.10000001' }];
  expect(draft('increase', { BTC: '0.50', USDT: '5000', ETH: '' })).toEqual({
    type: 'increase',
    adjustments: [
      { ccy: 'BTC', amt: '0.5' },
      { ccy: 'USDT', amt: '5000' },
    ],
  });
  for (const raw of ['0', '-0.1', '1.00000001', '0.000000001', '1e-8'])
    expect(typeof draft('increase', { BTC: raw, ETH: '1' })).toBe('string');
  expect(typeof draft('increase', { USDT: '5000.00000001' })).toBe('string');
  expect(typeof draft('reduce', { BTC: '0.10000001' }, funds)).toBe('object');
  expect(typeof draft('reduce', { BTC: '0.10000002' }, funds)).toBe('string');
  expect(typeof draft('reduce', { USDT: '5001' }, [{ ccy: 'USDT', availBal: '8500' }])).toBe(
    'object',
  );
  expect(typeof draft('reduce', { OKB: '0.1' }, funds)).toBe('string');
});

test('only the demo adjustment operation sends the demo header', async () => {
  await activate({ apiKey: 'local', secretKey: 'simulation', passphrase: 'test' });
  const send = vi.fn(async (_path: string, _opts: RequestInit) =>
    Response.json({
      code: '0',
      data: [
        { remainCnt: '2', totalCnt: '3', details: [{ ccy: 'BTC', amt: '0.50000000', bal: '1.5' }] },
      ],
    }),
  );
  vi.stubGlobal('fetch', send);
  const request = { type: 'increase', adjustments: [{ ccy: 'BTC', amt: '0.5' }] } as const;
  const ack = await changeBalance({ ...request, adjustments: [...request.adjustments] });
  expect(ack.remainCnt).toBe('2');
  await api('account/balance');
  expect(send.mock.calls[0][0]).toBe('/api/v5/account/demo-adjust-balance');
  expect(send.mock.calls[0][1].body).toBe(JSON.stringify(request));
  const headers = new Headers(send.mock.calls[0][1].headers);
  expect(headers.get('x-simulated-trading')).toBe('1');
  expect(headers.get('OK-ACCESS-KEY')).toBe('local');
  expect(new Headers(send.mock.calls[1][1].headers).has('x-simulated-trading')).toBe(false);
});

test('ambiguous replies or timeouts never resubmit', async () => {
  await activate({ apiKey: 'local', secretKey: 'simulation', passphrase: 'test' });
  const call = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({ code: '0', data: [{ totalCnt: '3', remainCnt: '2', details: [] }] }),
    )
    .mockRejectedValueOnce(Error('timeout'));
  vi.stubGlobal('fetch', call);
  for (let i = 0; i < 2; i++)
    await expect(
      changeBalance({ type: 'increase', adjustments: [{ ccy: 'BTC', amt: '1' }] }),
    ).rejects.toThrow();
  expect(call).toHaveBeenCalledTimes(2);
  expect(issue(Error('timeout'))).toContain('核对');
  expect(issue(new ApiError('59693', ''))).toContain('挂单');
});
