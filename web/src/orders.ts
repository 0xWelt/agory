import { api, product, type Row } from './market';
export const kinds: Record<string, string> = {
  limit: '限价',
  market: '市价',
  post_only: '只挂单',
  ioc: 'IOC',
  fok: 'FOK',
};
export const swapKinds: Record<string, string> = { ...kinds, optimal_limit_ioc: '最优 IOC' };
export function canAmend(row: Row, market?: Row) {
  return (
    row.ordType !== 'market' &&
    !['13', '34'].includes(row.source) &&
    (market?.state !== 'post_only' || row.ordType === 'post_only')
  );
}

export const positive = (v: string) =>
  !!v && v.length <= 40 && /^\d+(\.\d+)?$/.test(v) && Number.isFinite(+v) && +v > 0;
// rpi describes the instrument and maker role. Taker eligibility is still
// checked on the server. Never retry a rejected order with different terms.
export function takerAccess(markets: Row[] | undefined, id: string, kind: string) {
  if (!['limit', 'market', 'fok', 'ioc'].includes(kind)) return {};
  const role = markets?.find((row) => row.instId === id)?.rpi;
  return role === '1' || role === '2' ? { rpiTakerAccess: true } : {};
}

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
// Move the decimal point as text so re-opening an edit cannot change the offset.
export function scaled(amount: string, places: number) {
  const [whole, fraction = ''] = amount.split('.');
  const digits = whole + fraction;
  const end = whole.length + places;
  const integer =
    end <= 0
      ? '0'
      : digits
          .padEnd(end, '0')
          .slice(0, end)
          .replace(/^0+(?=\d)/, '');
  const tail = ('0'.repeat(Math.max(0, -end)) + digits.slice(Math.max(0, end))).replace(/0+$/, '');
  return integer + (tail ? '.' + tail : '');
}

// Work in integer lots so a full-balance shortcut cannot round up past available funds.
function fraction(value: string) {
  const digits = value.split('.')[1]?.length || 0;
  return [BigInt(value.replace('.', '')), 10n ** BigInt(digits)];
}
export function exceeds(a: string, b: string) {
  if (!positive(a) || !positive(b)) return false;
  const [u, p] = fraction(a),
    [v, q] = fraction(b);
  return u * q > v * p;
}

export function aboveAmount(limit: string, qty: string, price: string, face = '1') {
  if (![limit, price, qty, face].every(positive)) return false;
  const [cap, c] = fraction(limit),
    [amount, a] = fraction(qty),
    [px, p] = fraction(price),
    [value, v] = fraction(face);
  return amount * px * value * c > cap * a * p * v;
}

export function cappedSize(
  available: string,
  limit: string,
  price: string,
  lot: string,
  face = '1',
) {
  if (!positive(lot) || !aboveAmount(limit, available, price, face)) return available;
  const [cap, c] = fraction(limit),
    [px, p] = fraction(price),
    [value, v] = fraction(face),
    [step, l] = fraction(lot);
  return decimal(((cap * p * v * l) / (c * px * value * step)) * step, l);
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
  return decimal(units, ls);
}

function decimal(units: bigint, scale: bigint) {
  const rest = (units % scale)
    .toString()
    .padStart(scale.toString().length - 1, '0')
    .replace(/0+$/, '');
  return (units / scale).toString() + (rest ? '.' + rest : '');
}

// Only the opening part of a net reversal needs new margin. Round up once, like settlement.
export function openingMargin(
  quantity: string,
  offset: string,
  price: string,
  face: string,
  leverage: string,
) {
  if (![quantity, price, face, leverage].every(positive) || (offset !== '0' && !positive(offset)))
    return '—';
  const [q, qs] = fraction(quantity),
    [o, os] = fraction(offset);
  const opened = q * os - o * qs;
  if (opened <= 0n) return '0';
  const [p, ps] = fraction(price),
    [c, cs] = fraction(face),
    [a, b] = fraction(leverage);
  const scale = 100000000n;
  const numerator = opened * p * c * b * scale;
  const denominator = qs * os * ps * cs * a;
  return decimal((numerator + denominator - 1n) / denominator, scale);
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
    ...(['market', 'optimal_limit_ioc'].includes(ordType) ? {} : { px }),
  };
}

export type TradeFees = {
  feeGroup?: { groupId: string; maker: string; taker: string }[];
  maker?: string;
  taker?: string;
  makerU?: string;
  takerU?: string;
};
export function tradeFee(
  fees: TradeFees | undefined,
  groupId: string,
  swap: boolean,
  kind = 'limit',
) {
  if (!fees) return undefined;
  const rate = fees.feeGroup?.find((row) => row.groupId === groupId);
  const maker = rate?.maker ?? (swap ? fees.makerU : fees.maker);
  const taker = rate?.taker ?? (swap ? fees.takerU : fees.taker);
  if (!maker || !taker || !Number.isFinite(+maker) || !Number.isFinite(+taker)) return undefined;
  const rateToPay =
    kind === 'post_only' ? maker : kind === 'limit' && +maker < +taker ? maker : taker;
  return +rateToPay < 0 ? rateToPay.replace(/^-/, '') : '0';
}

export async function pendingOrders(path: string, load: (path: string) => Promise<Row[]> = api) {
  const rows: Row[] = [];
  const seen = new Set<string>();
  let target = path;
  for (;;) {
    const page = await load(target);
    for (const order of page) {
      if (!order.ordId || seen.has(order.ordId)) throw Error('未能核对未成交委托，请刷新。');
      seen.add(order.ordId);
      rows.push(order);
    }
    if (page.length < 100) return rows;
    target = path + '&after=' + encodeURIComponent(page[page.length - 1].ordId);
  }
}

export function closable(position: Row, side: string, orders: Row[]) {
  // Use exact fixed-point lots. A partially filled close reserves only its remainder.
  const scale = 100000000n;
  const units = (s: string) => {
    const [amount, denominator] = fraction(s);
    return (amount * scale) / denominator;
  };
  let free = units(position.pos.replace(/^-/, ''));
  for (const o of orders) {
    if (
      o.instId === position.instId &&
      o.tdMode === position.mgnMode &&
      o.posSide === position.posSide &&
      o.side === side
    )
      free -= units(o.sz) - units(o.accFillSz);
  }
  if (free <= 0n) return '0';
  const tail = String(free % scale)
    .padStart(8, '0')
    .replace(/0+$/, '');
  return String(free / scale) + (tail ? '.' + tail : '');
}

export function billLabel(type: string, subType: string) {
  const labels: Record<string, string> = {
    '1': '现货买入',
    '2': '现货卖出',
    '3': '开多',
    '4': '开空',
    '5': '平多',
    '6': '平空',
    '11': '转入',
    '12': '转出',
    '100': '部分强平多仓',
    '101': '部分强平空仓',
    '104': '强平多仓',
    '105': '强平空仓',
    '160': '增加保证金',
    '161': '减少保证金',
    '173': '资金费支出',
    '174': '资金费收入',
    '326': '移仓开多',
    '327': '移仓开空',
    '328': '移仓平多',
    '329': '移仓平空',
  };
  return labels[subType] ?? type;
}
