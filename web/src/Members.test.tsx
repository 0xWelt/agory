import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { Members, Unlock } from './Members';
import { activate, disconnect } from './signing';
import { api } from './market';
import { connectMaster, listPath, memberWrite, membersPath } from './membersApi';

const testKey = { apiKey: 'local', passphrase: 'mock-only', secretKey: 'fake' };
const access = { apiKey: 'local', trade: true, label: 'Demo', ip: '127.0.0.1', created: '1' };
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('the directory uses the master authority and requires binding for creation', () => {
  const root = { user: 'owner', close: vi.fn() };
  expect(render(<Members access={access} {...root} />)).toContain('>创建标准子账户</button>');
  expect(render(<Members access={access} {...root} level="VIP5" />)).not.toContain('组内移仓');
  expect(render(<Members access={{ ...access, trade: false }} {...root} level="VIP6" />)).toContain(
    '组内移仓',
  );
  for (const k of [
    { ...access, ip: '' },
    { ...access, trade: false },
  ]) {
    const html = render(<Members access={k} {...root} />);
    expect(html).not.toContain('>创建标准子账户</button>');
    expect(html).not.toContain('aria-label="新子账户名称"');
    expect(html).toContain('需绑定 IP');
    expect(html).toContain('筛选子账户');
  }
  const unlock = render(<Unlock access={access} close={vi.fn()} connect={vi.fn()} />);
  expect(unlock.match(/type="password"/g)).toHaveLength(2);
  expect(unlock).not.toContain('name="apiKey"');
  expect(unlock).not.toContain('local');
  expect(listPath('', '')).toBe('users/subaccount/list');
  expect(listPath('demo10', 'false', '9')).toBe(
    'users/subaccount/list?subAcct=demo10&enable=false&after=9',
  );
});

test('membership requests require the matching browser account and signed local key', async () => {
  const send = vi.fn(async (path: string, _init: RequestInit) =>
    path === '/api/session'
      ? Response.json({ user: 'owner' })
      : Response.json({ code: '0', data: [{ uid: 'owner', mainUid: 'owner', level: 'VIP6' }] }),
  );
  vi.stubGlobal('fetch', send);
  expect(await connectMaster('owner', testKey)).toBe('VIP6');
  await api(listPath('', ''));
  await memberWrite('owner', membersPath + 'create-subaccount', { subAcct: 'desk001', type: '1' });
  expect(send.mock.calls.map(([p]) => p)).toEqual([
    '/api/session',
    '/api/v5/account/config',
    '/api/v5/users/subaccount/list',
    '/api/session',
    '/api/v5/users/subaccount/create-subaccount',
  ]);
  for (const [p, init] of send.mock.calls) {
    const signed = p.startsWith('/api/v5/');
    expect(new Headers(init.headers).has('OK-ACCESS-SIGN')).toBe(signed);
    expect(init.credentials).toBe(signed ? 'omit' : 'same-origin');
  }
});
test('a changed session cannot authorize another transfer', async () => {
  await activate(testKey);
  const send = vi.fn(async () => Response.json({ user: 'someone' }));
  vi.stubGlobal('fetch', send);
  await expect(memberWrite('owner', 'asset/transfer', {})).rejects.toThrow('账户已变化');
  await expect(api(listPath('', ''))).rejects.toThrow('重新连接');
  expect(send).toHaveBeenCalledTimes(1);
});
test('membership cannot be managed with a different account UID', async () => {
  const send = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ user: 'owner' }))
    .mockResolvedValueOnce(
      Response.json({ code: '0', data: [{ uid: 'child', mainUid: 'owner' }] }),
    );
  vi.stubGlobal('fetch', send);
  await expect(connectMaster('owner', testKey)).rejects.toThrow('当前主账户');
  await expect(api(listPath('', ''))).rejects.toThrow('重新连接');
});
