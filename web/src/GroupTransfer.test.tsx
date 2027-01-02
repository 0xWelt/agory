import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test, vi, afterEach } from 'vite-plus/test';
import { activate, disconnect } from './signing';
import { GroupTransfer } from './GroupTransfer';
import { allowGroup, eligibleTarget, groupOrder, sendGroup, sourceLimit } from './groupApi';

const source = {
  subAcct: 'Agent01',
  uid: '1',
  label: '',
  ts: '1',
  type: '1',
  enable: true,
  canTransOut: false,
};
const peer = { ...source, subAcct: 'Agent02', uid: '2' };
const user = 'owner';
const order = groupOrder(source.subAcct, peer.subAcct, '18', '6', 'USDT', '000.00000001');
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('a master distinguishes direct permission from its own transfer', () => {
  const view = (enabled: boolean) =>
    render(
      <GroupTransfer
        user={user}
        source={{ ...source, canTransOut: enabled }}
        lock={vi.fn()}
        refresh={vi.fn()}
      />,
    );
  expect(view(false)).toContain('开启组内转出');
  expect(view(true)).toContain('关闭组内转出');
  expect(view(true)).not.toContain('由主账户代划');
  expect(view(false)).toContain('组内收款成员');
});

test('require an exact enabled peer and use the appropriate transferable balance', () => {
  expect(eligibleTarget('Agent01', 'Agent01', [source])).toBe(false);
  expect(eligibleTarget('Agent01', 'Agent02', undefined)).toBe(false);
  expect(eligibleTarget('Agent01', 'agent02', [peer])).toBe(false);
  expect(eligibleTarget('Agent01', 'Agent02', [{ ...peer, enable: false }])).toBe(false);
  expect(eligibleTarget('Agent01', 'Agent02', [peer])).toBe(true);
  const data = [{ ccy: 'USDT', availBal: '8', maxWd: '6' }];
  expect(sourceLimit(data, '18', 'USDT')).toBe('6');
  expect(sourceLimit(data, '6', 'USDT')).toBe('8');
  expect(sourceLimit(data, '18', 'BTC')).toBe('0');
  expect(sourceLimit(undefined, '18', 'BTC')).toBeUndefined();
});

async function connect(response: object[]) {
  await activate({ apiKey: 'demo', secretKey: 'stub', passphrase: 'stub' });
  const send = vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/session') return Response.json({ user });
    expect(init.credentials).toBe('omit');
    expect(new Headers(init.headers).has('OK-ACCESS-SIGN')).toBe(true);
    return Response.json({ code: '0', data: response });
  });
  vi.stubGlobal('fetch', send);
  return send;
}
test('master transfer only sends the six supported fields and consumes transId alone', async () => {
  const send = await connect([{ transId: '21' }]);
  await expect(sendGroup(user, order)).resolves.toBe('21');
  expect(send.mock.calls.map(([path]) => path)).toEqual([
    '/api/session',
    '/api/v5/asset/subaccount/transfer',
  ]);
  expect(JSON.parse(send.mock.calls[1][1].body as string)).toEqual({
    fromSubAccount: 'Agent01',
    toSubAccount: 'Agent02',
    from: '18',
    to: '6',
    ccy: 'USDT',
    amt: '0.00000001',
  });
});
test('missing receipts never trigger automatic retries or a synthesized state query', async () => {
  const send = await connect([{}]);
  await expect(sendGroup(user, order)).rejects.toThrow('回执');
  expect(send).toHaveBeenCalledTimes(2);
});
test('permission changes check both the member and the returned boolean', async () => {
  const send = await connect([{ subAcct: 'Agent01', canTransOut: false }]);
  await allowGroup(user, 'Agent01', false);
  expect(send.mock.calls[1][0]).toBe('/api/v5/users/subaccount/set-transfer-out');
  expect(JSON.parse(send.mock.calls[1][1].body as string)).toEqual({
    subAcct: 'Agent01',
    canTransOut: false,
  });
  await expect(allowGroup(user, 'Agent02', false)).rejects.toThrow('权限');
  await expect(allowGroup(user, 'Agent01', true)).rejects.toThrow('权限');
});
