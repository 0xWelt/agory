import { api, ApiError, message, type Row } from './market';
import { exceeds, positive, scaled } from './orders';

export const limits = { BTC: '1', ETH: '1', USDT: '5000', OKB: '100' };
export type Direction = 'increase' | 'reduce';
type Amount = { ccy: string; amt: string };
export type Adjustment = { type: Direction; adjustments: Amount[] };
export type Receipt = {
  remainCnt: string;
  totalCnt: string;
  details: (Amount & { bal: string })[];
};
const amount = /^\d{1,16}(?:\.\d{1,8})?$/;

export function draft(type: Direction, values: Row, balances?: Row[]): Adjustment | string {
  const adjustments: Amount[] = [];
  for (const [ccy, cap] of Object.entries(limits)) {
    const amt = values[ccy] || '';
    if (!amt) continue;
    if (!amount.test(amt) || !positive(amt)) return ccy + ' 请输入正数，最多 8 位小数。';
    if (type === 'increase' && exceeds(amt, cap)) return ccy + ' 单次最多增加 ' + cap + '。';
    if (type === 'reduce') {
      if (!balances) return '等待可用余额。';
      const free = balances.find((row) => row.ccy === ccy)?.availBal || '0';
      if (!positive(free) || exceeds(amt, free)) return ccy + ' 超过账户当前可用余额。';
    }
    adjustments.push({ ccy, amt: scaled(amt, 0) });
  }
  return { type, adjustments };
}

export async function changeBalance(request: Adjustment): Promise<Receipt> {
  const [receipt] = await api<Receipt>('account/demo-adjust-balance', request);
  if (
    receipt &&
    /^\d+$/.test(receipt.totalCnt) &&
    /^\d+$/.test(receipt.remainCnt) &&
    Number(receipt.remainCnt) <= Number(receipt.totalCnt) &&
    Array.isArray(receipt.details) &&
    receipt.details.length === request.adjustments.length &&
    request.adjustments.every((item) =>
      receipt.details.some(
        (row) =>
          row.ccy === item.ccy &&
          typeof row.amt === 'string' &&
          amount.test(row.amt) &&
          scaled(row.amt, 0) === item.amt &&
          typeof row.bal === 'string' &&
          /^\d+(?:\.\d{1,8})?$/.test(row.bal),
      ),
    )
  ) {
    return receipt;
  }
  throw Error('未收到完整回执');
}

export function issue(reason: unknown) {
  if (!(reason instanceof ApiError)) return '结果未知，请核对下方余额。';
  if (reason.code === '50101') return '此服务未启用模拟余额调整。';
  if (reason.code === '59691') return '今日增加次数已用完，UTC 零点重置。';
  if (reason.code === '59692') return '余额不足，请检查金额。';
  if (reason.code === '59693') return '挂单或持仓占用资金，请核对可用余额和保证金。';
  return message(reason);
}
