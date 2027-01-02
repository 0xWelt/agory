import { useState } from 'react';
import { magnitude, toChange } from './change';
import type { Row } from './market';
import { aligned, positive } from './orders';
import { leg, percentRatio, type Leg } from './strategies';

export const modes = { none: '不附带', stops: '止盈止损', trailing: '移动止损', split: '分批止盈' };
export const splitLeg = () => ({ trigger: '', size: '' });
export const protection = () => ({
  mode: 'none' as keyof typeof modes,
  dynamic: false,
  resting: false,
  tp: leg(),
  sl: leg(),
  levels: [splitLeg(), splitLeg()],
  breakEven: false,
  percent: true,
  distance: '',
  active: '',
});
export type Protection = ReturnType<typeof protection>;
export type Entry = { instrument: Row; buy: boolean; price: string; qty: string };
export type Out = { error?: string; attachAlgoOrds?: Row[] };

function units(n: string) {
  const [i, f = ''] = n.split('.');
  return BigInt(i + f.padEnd(40, '0'));
}
function protectedPrice(
  value: Leg,
  side: 'tp' | 'sl',
  { instrument: m, buy, price }: Entry,
  dynamic: boolean,
): Out {
  const name = side === 'tp' ? '止盈' : '止损';
  if (dynamic) {
    const decrease = buy === (side === 'sl');
    const change = toChange(value.trigger, decrease);
    if (!m.instId.endsWith('-SWAP')) return { error: '动态止盈止损仅支持永续合约' };
    if (!change)
      return { error: name + '幅度请用 0.01% 的整数倍' + (decrease ? '，且小于 100%' : '') };
    return {
      attachAlgoOrds: [
        {
          [side + 'TriggerRatio']: change,
          [side + 'OrdPx']: '-1',
          [side + 'TriggerPxType']: 'last',
        },
      ],
    };
  }
  if (!aligned(value.trigger, m.tickSz)) return { error: name + '触发价须符合价格步长' };
  if (!value.market && !aligned(value.px, m.tickSz))
    return { error: '请填写有效的' + name + '委托价' };
  const above = buy === (side === 'tp');
  if (
    positive(price) &&
    (above ? units(value.trigger) <= units(price) : units(value.trigger) >= units(price))
  )
    return { error: name + '价应' + (above ? '高于' : '低于') + '主单价格' };
  return {
    attachAlgoOrds: [
      {
        [side + 'TriggerPx']: value.trigger,
        [side + 'TriggerPxType']: m.instId.endsWith('-SWAP') ? value.feed : 'last',
        [side + 'OrdPx']: value.market ? '-1' : value.px,
      },
    ],
  };
}
function takeLimit(px: string, entry: Entry): Out {
  if (!entry.instrument.instId.endsWith('-SWAP')) return { error: '限价止盈仅支持永续合约' };
  if (!aligned(px, entry.instrument.tickSz)) return { error: '止盈限价须符合价格步长' };
  return { attachAlgoOrds: [{ tpOrdKind: 'limit', tpOrdPx: px }] };
}

export function attach(p: Protection, entry: Entry): Out {
  const { instrument: m, qty } = entry;
  if (p.mode === 'none') return {};
  if (p.mode === 'trailing') {
    const result: Row = {};
    if (p.active) {
      if (!aligned(p.active, m.tickSz)) return { error: '请检查激活价' };
      result.activePx = p.active;
    }
    if (p.percent) {
      const ratio = percentRatio(p.distance);
      if (!ratio) return { error: '请填写有效的回撤比例' };
      result.callbackRatio = ratio;
    } else {
      if (!aligned(p.distance, m.tickSz)) return { error: '请检查回撤价差' };
      result.callbackSpread = p.distance;
    }
    return { attachAlgoOrds: [result] };
  }
  if (p.resting && p.dynamic) return { error: '限价止盈请使用固定价格' };
  if (p.mode === 'stops') {
    const combined: Row = {};
    for (const side of ['tp', 'sl'] as const) {
      const v = p[side];
      const limit = side === 'tp' && p.resting;
      if (!limit && !v.trigger && v.market) continue;
      const value = limit ? takeLimit(v.px, entry) : protectedPrice(v, side, entry, p.dynamic);
      if (value.error) return value;
      Object.assign(combined, value.attachAlgoOrds?.[0]);
    }
    if (!Object.keys(combined).length) return { error: '请至少填写一个止盈或止损触发价' };
    return { attachAlgoOrds: [combined] };
  }
  if (!m.instId.endsWith('-SWAP') || p.levels.length < 2 || p.levels.length > 10)
    return { error: '永续合约支持 2 至 10 档止盈' };
  const rows: Row[] = [];
  const seen = new Set<bigint>();
  let total = 0n;
  for (const { trigger, size } of p.levels) {
    const result = p.resting
      ? takeLimit(trigger, entry)
      : protectedPrice({ ...p.tp, trigger, market: true }, 'tp', entry, p.dynamic);
    if (result.error) return result;
    if (seen.has(units(trigger)))
      return { error: p.resting ? '止盈限价不能重复' : '止盈触发价不能重复' };
    seen.add(units(trigger));
    if (!aligned(size, m.lotSz, m.minSz)) return { error: '请检查每档止盈张数' };
    total += units(size);
    rows.push({ ...result.attachAlgoOrds?.[0], sz: size });
  }
  if (!aligned(qty, m.lotSz, m.minSz) || total !== units(qty))
    return { error: '各档张数之和应等于主单张数' };
  if (p.sl.trigger || !p.sl.market || p.breakEven) {
    const sl = protectedPrice(p.sl, 'sl', entry, p.dynamic);
    if (sl.error) return sl;
    rows.push({ ...sl.attachAlgoOrds?.[0], amendPxOnTriggerType: p.breakEven ? '1' : '0' });
  }
  return { attachAlgoOrds: rows };
}

// REST order rows also carry a nested array, unlike the scalar fields in the table.
export function attachments(raw: unknown, trigger = false): Row[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (r): r is Row =>
      !!r &&
      typeof r === 'object' &&
      (trigger ? !('attachAlgoId' in r) && Object.keys(r).length > 0 : 'attachAlgoId' in r) &&
      Object.values(r).every((v) => typeof v === 'string'),
  );
}

export function protectionChanges(
  original: Row[],
  pending: Row[],
  entry: Entry,
  trigger = false,
): Out {
  const changes: Row[] = [];
  const m = entry.instrument;
  if (original.length !== pending.length) return { error: '请重新打开附带策略' };
  const seen = new Set<bigint>();
  const ratios = new Set<bigint>();
  let qty = 0n;
  for (const [i, item] of original.entries()) {
    const row = pending[i];
    const change: Row = trigger ? {} : { attachAlgoId: item.attachAlgoId };
    if (
      trigger
        ? original.length !== 1 || item.attachAlgoId || row.attachAlgoId
        : !item.attachAlgoId || item.attachAlgoId !== row.attachAlgoId
    )
      return { error: '附带策略已更新，请重新打开' };
    for (const side of ['tp', 'sl'] as const) {
      const key = side + 'TriggerPx',
        ord = side + 'OrdPx';
      const signed = side + 'TriggerRatio';
      if (side === 'tp' && item.tpOrdKind === 'limit') {
        const value = takeLimit(row[ord], entry);
        if (value.error) return value;
        const level = units(row[ord]);
        if (seen.has(level)) return { error: '止盈限价不能重复' };
        seen.add(level);
        if (row[ord] !== item[ord]) change.newTpOrdPx = row[ord];
        continue;
      }
      if (item[signed]) {
        const next = row[signed];
        if (next === '0' && original.length === 1) {
          change[side === 'tp' ? 'newTpTriggerRatio' : 'newSlTriggerRatio'] = '0';
          continue;
        }
        const percent = next && magnitude(next);
        const decrease = entry.buy === (side === 'sl');
        if (!percent || next.startsWith('-') !== decrease || !toChange(percent, decrease))
          return { error: '请检查动态止盈止损幅度' };
        if (side === 'tp') {
          const normalized = units(percent);
          if (ratios.has(normalized)) return { error: '止盈幅度不能重复' };
          ratios.add(normalized);
        }
        if (percent !== magnitude(item[signed]))
          change[side === 'tp' ? 'newTpTriggerRatio' : 'newSlTriggerRatio'] = next;
        continue;
      }
      if (!item[key]) continue;
      const price = protectedPrice(
        { ...leg(), trigger: row[key], market: row[ord] === '-1', px: row[ord] },
        side,
        entry,
        false,
      );
      if (price.error) return price;
      if (side === 'tp') {
        if (seen.has(units(row[key]))) return { error: '止盈触发价不能重复' };
        seen.add(units(row[key]));
      }
      if (item[key] !== row[key])
        change[side === 'tp' ? 'newTpTriggerPx' : 'newSlTriggerPx'] = row[key];
      if (item[ord] !== row[ord]) change[side === 'tp' ? 'newTpOrdPx' : 'newSlOrdPx'] = row[ord];
    }
    if (item.sz) {
      if (!aligned(row.sz, m.lotSz, m.minSz)) return { error: '请检查每档止盈张数' };
      qty += units(row.sz);
      if (item.sz !== row.sz) change.sz = row.sz;
    }
    for (const key of ['activePx', 'callbackRatio', 'callbackSpread']) {
      if (!item[key] || item[key] === row[key]) continue;
      if (
        key === 'callbackRatio'
          ? !aligned(row[key], '0.00000001') || +row[key] >= 1
          : !aligned(row[key], m.tickSz)
      )
        return { error: '请检查移动止损参数' };
      change['new' + key[0].toUpperCase() + key.slice(1)] = row[key];
    }
    if (trigger) {
      for (const leg of ['Tp', 'Sl']) {
        const prefix = 'new' + leg;
        const side = leg.toLowerCase();
        const ratio = change[prefix + 'TriggerRatio'];
        const key = prefix + 'TriggerPx';
        if (change[key] || (ratio && ratio !== '0') || change[prefix + 'OrdPx']) {
          change[prefix + 'OrdPx'] = row[side + 'OrdPx'];
          if (!ratio) change[key] = row[side + 'TriggerPx'];
        }
      }
    }
    if (Object.keys(change).length > (trigger ? 0 : 1)) changes.push(change);
  }
  if (qty && (!positive(entry.qty) || units(entry.qty) !== qty))
    return { error: '各档张数之和应等于主单张数' };
  return changes.length ? { attachAlgoOrds: changes } : {};
}

export function useProtection(entry: Entry, enabled = true) {
  const [draft, update] = useState(protection);
  const { attachAlgoOrds, error } = enabled ? attach(draft, entry) : {};
  return {
    form: enabled ? { value: draft, update, instrument: entry.instrument, buy: entry.buy } : null,
    request: attachAlgoOrds ? { attachAlgoOrds } : {},
    error,
    reset: () => update(protection()),
  };
}
