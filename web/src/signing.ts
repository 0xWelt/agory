import type { Credentials } from './accountApi';

const encoder = new TextEncoder();
type Access = {
  apiKey: string;
  passphrase: string;
  key: CryptoKey;
};
let current: Access | undefined;

export async function activate({ apiKey, passphrase, secretKey }: Credentials) {
  if (!crypto.subtle) throw Error('浏览器签名需要 HTTPS 或 localhost。');
  const key = await crypto.subtle.importKey(
    'raw',
    encoder.encode(secretKey),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  current = { apiKey, passphrase, key };
}
export function disconnect() {
  current = undefined;
}
async function sign(text: string) {
  const access = current;
  if (!access) throw Error('请重新连接交易台。');
  const bytes = await crypto.subtle.sign('HMAC', access.key, encoder.encode(text));
  if (access !== current) throw Error('账户已切换，请重新连接。');
  return {
    apiKey: access.apiKey,
    passphrase: access.passphrase,
    sign: btoa(String.fromCharCode(...new Uint8Array(bytes))),
  };
}
export async function authHeaders(method: string, path: string, body: string) {
  const stamp = new Date().toISOString();
  const auth = await sign(stamp + method + path + body);
  return {
    'OK-ACCESS-KEY': auth.apiKey,
    'OK-ACCESS-PASSPHRASE': auth.passphrase,
    'OK-ACCESS-TIMESTAMP': stamp,
    'OK-ACCESS-SIGN': auth.sign,
  };
}
export async function loginFrame() {
  const timestamp = String(Math.floor(Date.now() / 1000));
  return {
    op: 'login',
    args: [{ timestamp, ...(await sign(timestamp + 'GET/users/self/verify')) }],
  };
}
