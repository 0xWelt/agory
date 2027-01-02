import { type Row } from './market';
import { memberWrite } from './membersApi';
import { positive, scaled, exceeds } from './orders';

export const movePath = 'account/move-positions';
export const historyPath = movePath + '-history';
export const MAX_LEGS = 30;
export type Draft = { id: string; side: string; sz: string; tdMode: string; posSide: string };
export const blank = (): Draft => ({ id: '', side: '', sz: '', tdMode: 'cross', posSide: '' });
type Leg = {
  from: { posId: string; side: string; sz: string };
  to: { tdMode: string; posSide?: string };
};
export type Request = { fromAcct: string; toAcct: string; clientId: string; legs: Leg[] };
export type MoveRecord = Omit<Request, 'legs'> & {
  blockTdId: string;
  ts: string;
  state: string;
  legs: { from: Row; to: Row }[];
};

export function nameFor(id: string) {
  return id === '0' ? '主账户' : id;
}

export function reduceSide(row: Row) {
  return row.posSide === 'short' || row.pos.startsWith('-') ? 'buy' : 'sell';
}

export function prepare(rows: Draft[], positions?: Row[]): Leg[] | undefined {
  if (!rows.length || rows.length > MAX_LEGS) return;
  const legs: Leg[] = [];
  for (const { id, side, sz, tdMode, posSide } of rows) {
    if (
      !id ||
      !positive(sz) ||
      !/^\d{1,16}(?:\.\d{1,8}0*)?$/.test(sz) ||
      !['sell', 'buy'].includes(side)
    )
      return;
    if (positions) {
      const source = positions.find((p) => p.posId === id);
      const max = source?.pos.replace(/^-/, '');
      if (!source || !max || !positive(max) || reduceSide(source) !== side || exceeds(sz, max))
        return;
    }
    if (legs.some((r) => r.from.posId === id)) return;
    legs.push({
      from: { posId: id, side, sz: scaled(sz, 0) },
      to: { tdMode, ...(posSide ? { posSide } : {}) },
    });
  }
  return legs;
}

export function matches(move: Request, record: MoveRecord, receipt = false) {
  if (
    record.state !== 'filled' ||
    !record.blockTdId ||
    record.clientId !== move.clientId ||
    record.fromAcct !== move.fromAcct ||
    record.toAcct !== move.toAcct ||
    record.legs?.length !== move.legs.length
  )
    return false;
  return move.legs.every(({ from, to }, i) => {
    const r = record.legs[i],
      a = r?.from,
      b = r?.to;
    const destSide = from.side === 'sell' ? 'buy' : 'sell';
    return (
      a &&
      b &&
      (!receipt || (a.sCode === '0' && b.sCode === '0')) &&
      a.posId === from.posId &&
      a.side === from.side &&
      b.side === destSide &&
      !!a.instId &&
      a.instId === b.instId &&
      positive(a.px) &&
      positive(b.px) &&
      scaled(a.px, 0) === scaled(b.px, 0) &&
      positive(a.sz) &&
      positive(b.sz) &&
      scaled(a.sz, 0) === from.sz &&
      scaled(b.sz, 0) === from.sz &&
      b.tdMode === to.tdMode &&
      (to.posSide
        ? b.posSide === to.posSide
        : b.posSide === 'net' || b.posSide === (destSide === 'buy' ? 'long' : 'short'))
    );
  });
}

export async function sendMove(user: string, order: Request) {
  const reply = await memberWrite<MoveRecord>(user, movePath, order);
  if (reply.length !== 1 || !matches(order, reply[0], true)) throw Error('回执内容不匹配。');
  return reply[0];
}

export function lookup(filter: string, field: 'blockTdId' | 'clientId') {
  return historyPath + (filter ? '?' + field + '=' + encodeURIComponent(filter) : '');
}
