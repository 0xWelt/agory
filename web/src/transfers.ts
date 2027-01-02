import { api, ApiError, message, type Row } from './market';
import { exceeds, positive, scaled } from './orders';

export type Transfer = { ccy: string; amt: string; from: string; to: string; clientId: string };

export function amountIssue(amount: string, available: string | undefined) {
  if (!positive(amount) || !/^\d{1,16}(?:\.\d{1,8}0*)?$/.test(amount))
    return '请输入正数，最多 8 位小数。';
  if (available === undefined) return '等待可划转余额。';
  if (!positive(available) || exceeds(amount, available)) return '超过可划转余额。';
  return '';
}

export function transfer(ccy: string, amount: string, toFunding: boolean): Transfer {
  return {
    ccy,
    amt: scaled(amount, 0),
    from: toFunding ? '18' : '6',
    to: toFunding ? '6' : '18',
    clientId: crypto.randomUUID().replaceAll('-', ''),
  };
}

export class ReceiptMismatch extends Error {}

export type Resolution = 'success' | 'pending' | 'failed' | 'missing';
export async function resolveTransfer(
  order: Transfer,
  send: boolean,
  call: (path: string, body?: object) => Promise<Row[]> = api,
): Promise<{ state: Resolution; transId?: string; issue?: string }> {
  let transId = '';
  if (send) {
    try {
      const [ack] = await call('asset/transfer', order);
      transId = ack?.transId || '';
    } catch (error) {
      // A lost response or duplicate ID requires a read, never an automatic second POST.
      if (error instanceof ApiError && error.code !== '58404')
        return { state: 'failed', issue: message(error) };
    }
  }
  const [row] = await call(
    'asset/transfer-state?' +
      (transId
        ? 'transId=' + encodeURIComponent(transId)
        : 'clientId=' + encodeURIComponent(order.clientId)),
  );
  if (!row) return { state: 'missing' };
  if (
    !row.transId ||
    (transId && row.transId !== transId) ||
    row.type !== '0' ||
    row.ccy !== order.ccy ||
    row.clientId !== order.clientId ||
    row.from !== order.from ||
    row.to !== order.to ||
    !positive(row.amt) ||
    scaled(row.amt, 0) !== order.amt
  )
    throw new ReceiptMismatch('回执内容与申请不符，请核对原编号。');
  const state = row.state === 'success' || row.state === 'failed' ? row.state : 'pending';
  return { state, transId: row.transId };
}
