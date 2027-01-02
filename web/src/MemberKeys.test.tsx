import { renderToStaticMarkup as render } from 'react-dom/server';
import { expect, test, vi, afterEach } from 'vite-plus/test';
import { MemberKeys } from './MemberKeys';
import { activate, disconnect } from './signing';
import { memberKeys, issueKey, updateKey, deleteKey, options, keyChanges } from './memberKeyApi';
import { membersPath } from './membersApi';

const form = { label: 'Agent01', ip: '127.0.0.1', perm: 'read_only' };
const key = { ...form, apiKey: 'child-key', ts: '1' };
const user = 'master',
  name = 'agent01';
afterEach(() => {
  disconnect();
  vi.unstubAllGlobals();
});

test('metadata is visible with read access, only bound writers see issuance', () => {
  const props = { user, name, lock: vi.fn() };
  const reader = render(<MemberKeys {...props} canWrite={false} />);
  expect(reader).toContain('刷新密钥');
  expect(reader).not.toContain('签发成员密钥');
  const writer = render(<MemberKeys {...props} canWrite />);
  expect(writer).toContain('签发成员密钥');
  expect(writer).not.toContain('Secret Key');
  expect(writer).toMatch(/<option value="read_only" selected="">只读/);
});
test('canonical networks and only changed fields are sent, including an explicit unbind', () => {
  const data = new FormData();
  for (const [k, v] of Object.entries(form)) data.set(k, v);
  data.set('ip', '127.0.0.1, ::1');
  expect(options(data).ip).toBe('127.0.0.1,::1');
  expect(keyChanges(key, form)).toEqual({});
  expect(keyChanges(key, { ...form, ip: '' })).toEqual({ ip: '' });
  expect(keyChanges(key, { ...form, label: 'Agent02' })).toEqual({ label: 'Agent02' });
  data.set('perm', 'withdraw');
  expect(() => options(data)).toThrow('权限');
  data.set('label', ' ');
  expect(() => options(data)).toThrow('名称');
});

test('master checks each write and uses signed v5 key operations, with a one-time secret', async () => {
  await activate({ apiKey: 'demo', secretKey: 'stub', passphrase: 'stub' });
  const sent: Record<string, string>[] = [];
  const writes: string[] = [];
  const fetcher = vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/session') return Response.json({ user });
    expect(init.credentials).toBe('omit');
    expect(new Headers(init.headers).has('OK-ACCESS-SIGN')).toBe(true);
    writes.push(path);
    const p = JSON.parse(typeof init.body === 'string' ? init.body : '');
    sent.push(p);
    return Response.json({
      code: '0',
      data: [
        writes.length === 1
          ? { ...p, ...key, secretKey: 'mock-result' }
          : writes.length === 2
            ? { ...key, ...p }
            : { subAcct: p.subAcct },
      ],
    });
  });
  vi.stubGlobal('fetch', fetcher);
  const secret = await issueKey(user, name, form);
  expect(secret.apiKey).toBe(key.apiKey);
  expect(secret.secretKey).toBe('mock-result');
  expect(secret.passphrase).toMatch(/^(?=.*[A-Z])(?=.*[a-z])(?=.*[0-9])(?=.*[^a-zA-Z0-9]).{8,32}$/);
  expect(sent[0]).toEqual({ ...form, subAcct: name, passphrase: secret.passphrase });
  await updateKey(user, name, key, { ip: '' });
  await deleteKey(user, name, key.apiKey);
  expect(sent.slice(1)).toEqual([
    { subAcct: name, apiKey: key.apiKey, ip: '' },
    { subAcct: name, apiKey: key.apiKey },
  ]);
  expect(writes).toEqual(
    [memberKeys, membersPath + 'modify-apikey', membersPath + 'delete-apikey'].map(
      (p) => '/api/v5/' + p,
    ),
  );
  expect(fetcher).toHaveBeenCalledTimes(6);
});

test('do not present credentials or success for another member', async () => {
  await activate({ apiKey: 'demo', secretKey: 'stub', passphrase: 'stub' });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) =>
    path === '/api/session'
      ? Response.json({ user })
      : Response.json({
          code: '0',
          data: [
            {
              ...key,
              ...JSON.parse(typeof init.body === 'string' ? init.body : ''),
              subAcct: 'other',
              secretKey: 'mock-result',
            },
          ],
        }),
  );
  await expect(issueKey(user, name, form)).rejects.toThrow('核对签发');
  await expect(updateKey(user, name, key, { ip: '' })).rejects.toThrow('核对修改');
  await expect(deleteKey(user, name, key.apiKey)).rejects.toThrow('核对撤销');
});
