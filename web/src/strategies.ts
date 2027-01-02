import { aligned, direction, positive } from './orders';
import { chaseChanges, chaseDraft, chaseParams } from './chase';
import { sliceDraft, sliceParams, slicing } from './slices';
import type { Row } from './market';

export const kinds = {
  trigger: '计划委托',
  conditional: '止盈止损',
  oco: 'OCO',
  move_order_stop: '移动止损',
  chase: '追逐限价',
  twap: '时间加权',
  smart_iceberg: '智能冰山',
};
export type Kind = keyof typeof kinds;
export const feeds = { last: '最新价', mark: '标记价', index: '指数价' };
export type Feed = keyof typeof feeds;
export type Leg = { trigger: string; px: string; feed: Feed; market: boolean };
export const leg = (): Leg => ({ trigger: '', px: '', feed: 'last', market: true });
export const draft = () => ({
  buy: true,
  closing: false,
  full: false,
  resting: false,
  mode: 'isolated',
  advanced: '',
  ...chaseDraft(),
  ...sliceDraft(),
  qty: '',
  stop: 'sl',
  entry: leg(),
  tp: leg(),
  sl: leg(),
  activation: '',
  callback: '',
  percent: true,
});
export type Draft = ReturnType<typeof draft>;
export type Context = {
  level?: string;
  instrument: Row;
  last: string;
  mark?: string;
  index?: string;
  mode?: string;
  positions?: Row[];
};
export function changeKind(d: Draft): Draft {
  return { ...draft(), mode: d.mode, buy: d.buy, closing: d.closing };
}
export function quoteSize(d: Draft, kind: Kind, swap: boolean) {
  if (swap || !d.buy || kind === 'chase' || slicing(kind)) return false;
  if (kind === 'move_order_stop') return true;
  if (kind === 'trigger') return d.entry.market;
  if (kind === 'oco') return d.tp.market && d.sl.market;
  return (d.stop === 'tp' ? d.tp : d.sl).market;
}

export function percentRatio(value: string) {
  if (!positive(value) || +value >= 100) return '';
  const [integer, decimal = ''] = value.split('.');
  const parts = integer.replace(/^0+/, '').padStart(2, '0') + decimal;
  const normalized = parts.replace(/0+$/, '');
  return normalized.length <= 8 ? '0.' + normalized : '';
}

type Request = Record<string, string | boolean | Row[]>;
export function strategy(kind: Kind, d: Draft, c: Context): { error?: string; order?: Request } {
  const m = c.instrument,
    swap = m.instId.endsWith('-SWAP');
  const hedge = c.mode === 'long_short_mode';
  const { side, posSide, reduceOnly } = direction(hedge, d.buy, d.closing);
  const chasing =
    kind === 'chase' || (kind === 'trigger' && !d.entry.market && d.advanced === 'chase');
  if (slicing(kind) && swap && d.closing && !hedge)
    return { error: '单向持仓的分批委托不支持只减仓' };
  if (chasing && !swap) return { error: '追逐限价仅支持永续' };
  if (swap && !c.mode) return { error: '正在读取持仓模式' };
  if (swap && kind === 'trigger' && !hedge)
    return { error: '计划委托需要双向持仓，请在普通委托中切换' };
  const closeAll = swap && d.closing && d.full && (kind === 'conditional' || kind === 'oco');
  if (d.resting && (!swap || kind !== 'oco' || !d.closing || d.full))
    return { error: '限价止盈需选择永续 OCO 平仓并填写张数' };
  const order: Request = { instId: m.instId, ordType: kind, side, tdMode: swap ? d.mode : 'cash' };
  if (swap) {
    order.posSide = posSide;
    if (reduceOnly) order.reduceOnly = true;
    if (
      d.closing &&
      !c.positions?.some(
        (r) =>
          r.mgnMode === d.mode &&
          r.posSide === posSide &&
          (hedge || (d.buy ? +r.pos < 0 : +r.pos > 0)),
      )
    )
      return { error: '当前方向没有可平仓位' };
  }
  if (!swap && d.buy && kind === 'oco' && d.tp.market !== d.sl.market)
    return { error: '买入 OCO 的两侧请选择相同委托方式' };
  const quote = quoteSize(d, kind, swap);
  if (closeAll) order.closeFraction = '1';
  else {
    if (!aligned(d.qty, quote ? '0.00000001' : m.lotSz, quote ? '0.00000001' : m.minSz))
      return {
        error: quote
          ? d.qty
            ? '请输入有效的委托金额'
            : '请输入委托金额'
          : d.qty
            ? '请检查数量步长与最小委托量'
            : '请输入委托数量',
      };
    order.sz = d.qty;
  }
  if (slicing(kind)) {
    const { error, data } = sliceParams(kind, d, m, c.last);
    return data ? { order: { ...order, ...data } } : { error };
  }
  if (chasing) {
    const params = chaseParams(d);
    if (!params) return { error: '请检查追价间距和最大追价' };
    if (kind === 'chase') return { order: { ...order, ...params } };
    order.advChaseParams = [params];
    order.advanceOrdType = 'chase';
  }
  if (kind === 'move_order_stop') {
    if (!positive(c.last)) return { error: '等待最新成交价' };
    if (d.activation) {
      if (!aligned(d.activation, m.tickSz)) return { error: '请检查激活价格步长' };
      order.activePx = d.activation;
    }
    if (d.percent) {
      const ratio = percentRatio(d.callback);
      if (!ratio) return { error: '请输入大于 0 且小于 100 的回撤百分比' };
      order.callbackRatio = ratio;
    } else {
      if (!aligned(d.callback, m.tickSz)) return { error: '请检查回撤价差' };
      order.callbackSpread = d.callback;
    }
    return { order };
  }
  const edits: ('entry' | 'tp' | 'sl')[] =
    kind === 'trigger'
      ? ['entry']
      : kind === 'oco'
        ? ['tp', 'sl']
        : [d.stop === 'tp' ? 'tp' : 'sl'];
  for (const k of edits) {
    const spec = d[k],
      source = swap ? spec.feed : 'last',
      name = k === 'entry' ? '触发' : k === 'tp' ? '止盈' : '止损';
    if (k === 'tp' && d.resting) {
      if (!aligned(spec.px, m.tickSz)) return { error: '止盈限价须符合价格步长' };
      order.tpOrdKind = 'limit';
      order.tpOrdPx = spec.px;
      order.reduceOnly = true;
      order.cxlOnClosePos = true;
      continue;
    }
    const current = c[source];
    if (!current || !positive(current)) return { error: '等待' + feeds[source] };
    if (!aligned(spec.trigger, m.tickSz)) return { error: '请输入有效的' + name + '价' };
    const market = spec.market || closeAll;
    if (!market && !chasing && !aligned(spec.px, m.tickSz)) return { error: '请输入有效的委托价' };
    const trigger = k === 'entry' ? 'triggerPx' : k + 'TriggerPx';
    order[trigger] = spec.trigger;
    order[trigger + 'Type'] = source;
    if (!chasing) order[k === 'entry' ? 'orderPx' : k + 'OrdPx'] = market ? '-1' : spec.px;
    if (k === 'entry') {
      if (+spec.trigger === +current) return { error: '触发价需区别于参考价' };
      if (!market && d.advanced) order.advanceOrdType = d.advanced;
    } else {
      const above = (k === 'sl') === d.buy;
      if (above ? +spec.trigger <= +current : +spec.trigger >= +current)
        return { error: name + '价应' + (above ? '高于' : '低于') + feeds[source] };
    }
  }
  return { order };
}

function quoteOrder(row: Row) {
  return (
    row.instType === 'SPOT' &&
    (row.tgtCcy === 'quote_ccy' ||
      (row.ordType === 'trigger' && row.side === 'buy' && row.ordPx === '-1'))
  );
}

export function sizeUnit(row: Row) {
  if (row.instType === 'SWAP') return '张';
  const [base, quote] = row.instId.split('-');
  return quoteOrder(row) ? quote : base;
}

export function linkedId(value: unknown, key: 'ordId' | 'algoId') {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return '';
  const id = (value as Record<string, unknown>)[key];
  return typeof id === 'string' ? id : '';
}

export function amendments(row: Row, values: Row, market: Row, cover?: Row[]): Request | undefined {
  const body: Request = { instId: row.instId, algoId: row.algoId };
  if (slicing(row.ordType) || ['move_order_stop', 'chase'].includes(row.ordType)) return;
  if (!row.closeFraction && values.sz !== row.sz) {
    if (linkedId(row.linkedOrd, 'ordId')) return;
    const quote = quoteOrder(row);
    if (
      !aligned(values.sz, quote ? '0.00000001' : market.lotSz, quote ? '0.00000001' : market.minSz)
    )
      return;
    body.newSz = values.sz;
  }
  if (row.ordType === 'trigger' && row.advanceOrdType === 'chase') {
    const nested = chaseChanges(row, values);
    if (!nested || !aligned(values.triggerPx, market.tickSz)) return;
    if (Object.keys(nested).length) body.advChaseParams = [nested];
    else if (!body.newSz && row.triggerPx === values.triggerPx) return;
    body.newTriggerPx = values.triggerPx;
    body.newTriggerPxType = row.triggerPxType;
  } else if (row.ordType === 'trigger') {
    if (
      !aligned(values.triggerPx, market.tickSz) ||
      (row.ordPx !== '-1' && !aligned(values.ordPx, market.tickSz))
    )
      return;
    if (cover?.length) body.attachAlgoOrds = cover;
    if (
      !body.newSz &&
      !body.attachAlgoOrds &&
      row.triggerPx === values.triggerPx &&
      row.ordPx === values.ordPx
    )
      return;
    body.newTriggerPx = values.triggerPx;
    body.newOrdPx = values.ordPx;
    body.newTriggerPxType = row.triggerPxType;
  } else {
    for (const field of ['tp', 'sl']) {
      if (!row[field + 'TriggerPx']) continue;
      const prefix = field === 'tp' ? 'newTp' : 'newSl';
      const px = values[field + 'TriggerPx'];
      if (!aligned(px, market.tickSz)) return;
      if (px !== row[field + 'TriggerPx']) body[prefix + 'TriggerPx'] = px;
      if (
        !row.closeFraction &&
        row[field + 'OrdPx'] !== '-1' &&
        values[field + 'OrdPx'] !== row[field + 'OrdPx']
      ) {
        if (!aligned(values[field + 'OrdPx'], market.tickSz)) return;
        body[prefix + 'OrdPx'] = values[field + 'OrdPx'];
      }
    }
  }
  return Object.keys(body).length > 2 ? body : undefined;
}
