import { useState } from 'react';
import { positive, exceeds } from './orders';

export type Band = { instId: string; enabled: boolean; buyLmt: string; sellLmt: string };
export type LiveRules = { band?: Band; accountStp?: string };
export type Controls = { stp: string; adjust: boolean; ban: boolean };
type Context = LiveRules & { kind: string; swap: boolean; buy: boolean; price: string };
const initial: Controls = { stp: '', adjust: false, ban: false };
export const policies: Record<string, string> = {
  cancel_maker: '撤挂单',
  cancel_taker: '撤吃单',
  cancel_both: '两单都撤',
};
export function execution(ctx: Context, prefs: Controls) {
  const { buy, band, price, kind, swap, accountStp } = ctx;
  const mode = prefs.stp || accountStp || 'cancel_maker';
  const conflict = kind === 'fok' && mode === 'cancel_both';
  const limit = band?.enabled === true ? (buy ? band.buyLmt : band.sellLmt) : '';
  const edge = positive(limit) ? limit : '';
  const auto = kind === 'market' || kind === 'optimal_limit_ioc';
  const beyond =
    !auto && !!edge && positive(price) && (buy ? exceeds(price, edge) : exceeds(edge, price));
  const effective = auto ? edge : beyond && prefs.adjust ? edge : price;
  const fields = {
    ...(prefs.stp ? { stpMode: prefs.stp } : {}),
    ...(!auto && prefs.adjust ? { pxAmendType: '1' } : {}),
    ...(!swap && kind === 'market' && prefs.ban ? { banAmend: true } : {}),
  };
  return { fields, mode, conflict, edge, auto, beyond, effective };
}
export function useExecution(ctx: Context) {
  const [prefs, set] = useState(initial);
  const summary = execution(ctx, prefs);
  return { ...summary, ctx, prefs, set, reset: () => set(initial) };
}
export type ExecutionState = ReturnType<typeof useExecution>;
