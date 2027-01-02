import type { Credentials } from './accountApi';
import { api, request, type Row, type Session } from './market';
import { activate, disconnect } from './signing';

export type Member = {
  subAcct: string;
  uid: string;
  label: string;
  ts: string;
  enable: boolean;
  canTransOut: boolean;
  type: string;
};
export const membersPath = 'users/subaccount/';
export const memberName = '(?=.*[a-zA-Z])[a-zA-Z0-9]{6,20}';
export function listPath(name: string, status: string, after = '') {
  const args = new URLSearchParams();
  if (name) args.set('subAcct', name);
  if (status) args.set('enable', status);
  if (after) args.set('after', after);
  return membersPath + 'list' + (args.size ? '?' + args.toString() : '');
}
async function session(user: string) {
  const profile = await request<Session>('/api/session');
  if (profile.user !== user) {
    disconnect();
    throw Error('登录账户已变化，请重新连接。');
  }
}
export async function connectMaster(user: string, creds: Credentials) {
  await session(user);
  try {
    await activate(creds);
    const [config] = await api('account/config');
    if (config?.uid !== user || config.mainUid !== user)
      throw Error('需要使用当前主账户的本地密钥。');
    return config.level || '';
  } catch (error) {
    disconnect();
    throw error;
  }
}
export async function memberWrite<T = Row>(user: string, path: string, body: object) {
  await session(user);
  return api<T>(path, body);
}
