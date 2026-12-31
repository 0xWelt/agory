import { product } from './market';
export const kinds: Record<string, string> = {
  limit: '限价',
  market: '市价',
  post_only: '只挂单',
  ioc: 'IOC',
  fok: 'FOK',
};
export const positive = (v: string) => /^\d+(\.\d+)?$/.test(v) && Number.isFinite(+v) && +v > 0;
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
export function size(funds: string, price: string, lot: string, percent: number) {
  if (![funds, price, lot].every(positive)) return '';
  const [f, fs] = fraction(funds),
    [p, ps] = fraction(price),
    [l, ls] = fraction(lot);
  const units = ((f * ps * ls * BigInt(percent)) / (fs * p * l * 100n)) * l;
  const rest = (units % ls)
    .toString()
    .padStart(ls.toString().length - 1, '0')
    .replace(/0+$/, '');
  return (units / ls).toString() + (rest ? '.' + rest : '');
}
