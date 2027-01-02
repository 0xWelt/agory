import { membersPath, memberWrite, type Member } from './membersApi';
import { scaled } from './orders';
import type { Row } from './market';

export async function allowGroup(user: string, subAcct: string, canTransOut: boolean) {
  const rows = await memberWrite<Pick<Member, 'subAcct' | 'canTransOut'>>(
    user,
    membersPath + 'set-transfer-out',
    { subAcct, canTransOut },
  );
  if (rows.length !== 1 || rows[0].subAcct !== subAcct || rows[0].canTransOut !== canTransOut)
    throw Error('未确认权限修改，请重新查看成员列表。');
}

export function eligibleTarget(name: string, other: string, rows?: Member[]) {
  return other !== name && !!rows?.some((r) => r.subAcct === other && r.enable);
}
export function sourceLimit(data: Row[] | undefined, wallet: string, ccy: string) {
  if (!data) return;
  return data.find((r) => r.ccy === ccy)?.[wallet === '18' ? 'maxWd' : 'availBal'] ?? '0';
}
export function groupOrder(
  fromSubAccount: string,
  toSubAccount: string,
  from: string,
  to: string,
  ccy: string,
  amount: string,
) {
  return { fromSubAccount, toSubAccount, from, to, ccy, amt: scaled(amount, 0) };
}
export async function sendGroup(user: string, order: ReturnType<typeof groupOrder>) {
  const reply = await memberWrite(user, 'asset/subaccount/transfer', order);
  if (reply.length !== 1 || !reply[0].transId) throw Error('代划回执缺少编号');
  return reply[0].transId;
}
