import { renderToStaticMarkup as render } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vite-plus/test';
import { Admin, Keys, ProtectedValue, LoginFields } from './Management';
import { manage, revoke, isLocal } from './accountApi';
afterEach(() => vi.unstubAllGlobals());
test('creation and login use the same username and password limits', () => {
  for (const create of [false, true]) {
    const html = render(<LoginFields create={create} />);
    expect(html).toContain('pattern="[A-Za-z0-9_\\-]{1,48}"');
    expect(html).toMatch(/minlength="8"/i);
    expect(html).toMatch(/maxlength="128"/i);
    expect(html).toContain(create ? 'new-password' : 'current-password');
  }
  expect(isLocal('127.0.0.1')).toBe(true);
  expect(isLocal('localhost.example.org')).toBe(false);
});
test('private values are absent from the initial markup', () => {
  for (const label of ['API Key', 'Secret Key', 'Passphrase']) {
    const html = render(<ProtectedValue label={label} value="never-reveal-this" />);
    expect(html).not.toContain('never-reveal-this');
    expect(html).toContain('显示');
    expect(html).toContain('复制');
  }
});
test('default scope is read-only and admin has both deposit currencies', () => {
  const html = render(<Keys />);
  expect(html).toMatch(/<option value="read">只读/);
  expect(html.indexOf('只读')).toBeLessThan(html.indexOf('读取与交易'));
  const admin = render(<Admin user="admin" />);
  expect(admin).toContain('BTC');
  expect(admin).toContain('USDT');
  expect(admin).toContain('确认入金');
});
test('management uses same-origin JSON and an escaped DELETE query', async () => {
  const fetcher = vi.fn(async () => Response.json({ code: '0', msg: '', data: [] }));
  vi.stubGlobal('fetch', fetcher);
  const body = { user: 'demo', ccy: 'BTC', amount: '0.1', commandId: crypto.randomUUID() };
  await manage('admin/credit', body);
  expect(fetcher).toHaveBeenCalledWith(
    '/api/admin/credit',
    expect.objectContaining({ method: 'POST', body: JSON.stringify(body) }),
  );
  await revoke('a&b+c');
  expect(fetcher).toHaveBeenCalledWith(
    '/api/keys?apiKey=a%26b%2Bc',
    expect.objectContaining({ method: 'DELETE' }),
  );
});
test('server failures cannot be reported as completed', async () => {
  vi.stubGlobal('fetch', async () => Response.json({ code: '1', msg: 'denied', data: [] }));
  await expect(manage('admin/status', { user: 'demo', enabled: false })).rejects.toThrow('denied');
});
