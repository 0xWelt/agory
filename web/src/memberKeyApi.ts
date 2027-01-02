import { keyNetworks, type Credentials } from './accountApi';
import { membersPath, memberWrite } from './membersApi';

export type MemberKey = { apiKey: string; label: string; ip: string; perm: string; ts: string };
export const memberKeys = membersPath + 'apikey';

export function options(input: FormData) {
  const label = input.get('label'),
    access = input.get('perm');
  if (typeof label !== 'string' || !/^[a-zA-Z0-9]{1,50}$/.test(label))
    throw Error('密钥名称需为 1 至 50 位字母或数字。');
  if (access !== 'read_only' && access !== 'read_only,trade') throw Error('请确认密钥权限。');
  return { label, perm: access, ip: keyNetworks(input.get('ip')) };
}

export async function issueKey(
  user: string,
  subAcct: string,
  fields: ReturnType<typeof options>,
): Promise<Credentials> {
  const entropy = crypto.getRandomValues(new Uint8Array(21));
  const passphrase = 'Ag#9' + btoa(String.fromCharCode(...entropy));
  const [row] = await memberWrite<Credentials & MemberKey & { subAcct: string }>(user, memberKeys, {
    subAcct,
    ...fields,
    passphrase,
  });
  if (
    !row?.apiKey ||
    !row.secretKey ||
    row.passphrase !== passphrase ||
    row.subAcct !== subAcct ||
    row.label !== fields.label ||
    row.ip !== fields.ip ||
    row.perm !== fields.perm
  )
    throw Error('请刷新密钥列表核对签发结果。');
  return { apiKey: row.apiKey, secretKey: row.secretKey, passphrase };
}

export function keyChanges(key: MemberKey, fields: ReturnType<typeof options>) {
  const patch: Partial<Pick<MemberKey, 'label' | 'ip' | 'perm'>> = {};
  if (fields.label !== key.label) patch.label = fields.label;
  if (fields.ip !== key.ip) patch.ip = fields.ip;
  if (fields.perm !== key.perm) patch.perm = fields.perm;
  return patch;
}
export async function updateKey(
  user: string,
  subAcct: string,
  key: MemberKey,
  patch: ReturnType<typeof keyChanges>,
) {
  const [row] = await memberWrite<MemberKey & { subAcct: string }>(
    user,
    membersPath + 'modify-apikey',
    { subAcct, apiKey: key.apiKey, ...patch },
  );
  if (
    row?.subAcct !== subAcct ||
    row.apiKey !== key.apiKey ||
    Object.entries(patch).some(([field, value]) => row[field as keyof MemberKey] !== value)
  )
    throw Error('请刷新密钥列表核对修改结果。');
}
export async function deleteKey(user: string, subAcct: string, apiKey: string) {
  const [row] = await memberWrite(user, membersPath + 'delete-apikey', { subAcct, apiKey });
  if (row?.subAcct !== subAcct) throw Error('请刷新密钥列表核对撤销结果。');
}
