import { product } from './market';
export const kinds: Record<string, string> = {
  limit: '限价',
  market: '市价',
  post_only: '只挂单',
  ioc: 'IOC',
  fok: 'FOK',
};
export const positive = (v: string) =>
  !!v && v.length <= 40 && /^\d+(\.\d+)?$/.test(v) && Number.isFinite(+v) && +v > 0;
export function payload(instId: string, side: string, ordType: string, px: string, sz: string) {
  return {
    instId,
    tdMode: product.tdMode,
    side,
    ordType,
    sz,
    ...(ordType === 'market' ? { tgtCcy: side === 'buy' ? 'quote_ccy' : 'base_ccy' } : { px }),
  };
}
// Work in integer lots so a full-balance shortcut cannot round up past available funds.
function fraction(value: string) {
  const digits = value.split('.')[1]?.length || 0;
  return [BigInt(value.replace('.', '')), 10n ** BigInt(digits)];
}
export function size(
  funds: string,
  price: string,
  lot: string,
  percent: number,
  leverage = '1',
  fee = '0',
) {
  if (![funds, price, lot, leverage].every(positive)) return '';
  const [f, fs] = fraction(funds),
    [p, ps] = fraction(price),
    [l, ls] = fraction(lot);
  const [a, b] = fraction(leverage);
  if (fee !== '0' && !positive(fee)) return '';
  const [r, rs] = fraction(fee);
  const units =
    ((f * a * ps * ls * BigInt(percent) * rs) / (fs * (b * rs + a * r) * p * l * 100n)) * l;
  const rest = (units % ls)
    .toString()
    .padStart(ls.toString().length - 1, '0')
    .replace(/0+$/, '');
  return (units / ls).toString() + (rest ? '.' + rest : '');
}
export function aligned(value: string, step: string, min = step) {
  if (![value, step, min].every(positive)) return false;
  const [v, d] = fraction(value),
    [s, t] = fraction(step),
    [m, n] = fraction(min);
  return v * n >= m * d && (v * t) % (d * s) === 0n;
}
export function direction(hedged: boolean, buy: boolean, closing: boolean) {
  const side = buy ? 'buy' : 'sell';
  const posSide = hedged ? (buy !== closing ? 'long' : 'short') : 'net';
  return { side, posSide, ...(!hedged && closing ? { reduceOnly: true } : {}) };
}
export function swapOrder(
  instId: string,
  tdMode: string,
  hedged: boolean,
  buy: boolean,
  closing: boolean,
  ordType: string,
  px: string,
  sz: string,
) {
  return {
    instId,
    tdMode,
    ...direction(hedged, buy, closing),
    ordType,
    sz,
    ...(ordType === 'market' ? {} : { px }),
  };
}
