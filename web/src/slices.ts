import { aligned, positive, scaled } from './orders';
import type { Row } from './market';

export const pace = { conservative: '排队', mid: '平衡', radical: '快速' } as const;
export const launch = { instant: '立即启动', price: '价格触发', rsi: 'RSI 触发' } as const;
export const rules = {
  cross_up: '向上穿越',
  cross_down: '向下穿越',
  above: '高于',
  below: '低于',
  cross: '穿越',
} as const;
export const periods = ['3m', '5m', '15m', '30m', '1H', '4H', '1D'] as const;
export const slicing = (kind: string) => kind === 'twap' || kind === 'smart_iceberg';
export const sliceDraft = () => ({
  piece: '',
  limit: '',
  variance: '',
  relative: true,
  seconds: '',
  visible: '1',
  pace: 'mid',
  launch: 'instant',
  startPrice: '',
  threshold: '',
  rule: 'cross_up',
  bar: '3m',
});
type Draft = ReturnType<typeof sliceDraft> & { qty: string };
type Params = Record<string, string | Row[]>;

function units(text: string) {
  const [whole, dec = ''] = text.split('.');
  return BigInt(whole + dec.padEnd(8, '0').slice(0, 8));
}
function exact(value: string) {
  return positive(value) && /^\d{1,16}(?:\.\d{1,8}0*)?$/.test(value);
}
export function sliceParams(
  kind: string,
  d: Draft,
  m: Row,
  last: string,
): { error?: string; data?: Params } {
  const twap = kind === 'twap';
  if (!exact(d.qty) || !aligned(d.qty, m.lotSz, m.minSz)) return { error: '请检查总数量' };
  if (!exact(d.piece) || !aligned(d.piece, m.lotSz, m.minSz))
    return { error: '请检查单笔数量与步长' };
  const amount = units(d.qty),
    piece = units(d.piece);
  const data: Params = { szLimit: d.piece };
  if (d.limit && !(twap && d.limit === '0')) {
    if (!exact(d.limit) || !aligned(d.limit, m.tickSz)) return { error: '请检查策略限价步长' };
    data.pxLimit = d.limit;
  }
  if (twap) {
    data.pxLimit = d.limit || '0';
    if (amount <= piece || amount < 2n * units(m.minSz))
      return { error: '总数量须大于平均单笔量且至少能拆成两笔' };
    if (!/^[1-9]\d{0,15}$/.test(d.seconds) || !Number.isSafeInteger(+d.seconds))
      return { error: '请输入正整数秒数' };
    data.timeInterval = d.seconds;
    if (d.relative) {
      const ratio = positive(d.variance) ? scaled(d.variance, -2) : '';
      if (!exact(ratio) || units(ratio) < 10000n || units(ratio) > 1000000n)
        return { error: '价格偏移范围为 0.01% 到 1%' };
      data.pxVar = ratio;
    } else {
      if (d.variance !== '0' && !exact(d.variance)) return { error: '请输入非负价差' };
      data.pxSpread = d.variance;
    }
    return { data };
  }
  if (piece > amount || piece * 1000n <= amount)
    return { error: '单笔量须大于总量的 1/1000，且不超过总量' };
  if (!/^[1-5]$/.test(d.visible) || !Object.hasOwn(pace, d.pace))
    return { error: '请检查挂单档数与偏好' };
  data.lmtOrderNumber = d.visible;
  data.aggressiveness = d.pace;
  if (!Object.hasOwn(launch, d.launch)) return { error: '请选择启动方式' };
  const start: Row = { triggerAction: 'start', triggerStrategy: d.launch };
  if (d.launch === 'price') {
    if (!positive(last)) return { error: '等待最新成交价' };
    if (!exact(d.startPrice) || !aligned(d.startPrice, m.tickSz))
      return { error: '请检查启动价格步长' };
    start.triggerPx = d.startPrice;
  } else if (d.launch === 'rsi') {
    if (
      !Object.hasOwn(rules, d.rule) ||
      !periods.some((v) => v === d.bar) ||
      !/^([1-9]\d?|100)$/.test(d.threshold)
    )
      return { error: '请选择 K 线和条件，阈值为 1 到 100 的整数' };
    Object.assign(start, {
      triggerCond: d.rule,
      timeframe: d.bar,
      thold: d.threshold,
      timePeriod: '14',
    });
  }
  data.triggerParams = d.launch === 'instant' ? [] : [start];
  return { data };
}
function condition(r: Row): Row | undefined {
  const params: unknown = r.triggerParams;
  if (!Array.isArray(params) || !params[0] || typeof params[0].triggerStrategy !== 'string') return;
  return params[0] as Row;
}
export function activation(r: Row) {
  const start = condition(r);
  if (start?.triggerStrategy === 'rsi')
    return (
      'RSI(14) ' +
      start.timeframe +
      ' ' +
      rules[start.triggerCond as keyof typeof rules] +
      ' ' +
      start.thold
    );
  return start?.triggerStrategy === 'price' ? '最新价 ' + start.triggerPx : '立即启动';
}
export function sliceSummary(r: Row, unit: string) {
  const quote = r.instId.split('-')[1];
  const limit = r.pxLimit && r.pxLimit !== '0' ? ' · 限价 ' + r.pxLimit : '';
  if (r.ordType === 'twap') {
    const variance = r.pxVar ? scaled(r.pxVar, 2) + '%' : r.pxSpread + ' ' + quote;
    return (
      '间隔 ' +
      r.timeInterval +
      ' 秒 · 平均 ' +
      r.szLimit +
      ' ' +
      unit +
      ' · 偏移 ' +
      variance +
      limit
    );
  }
  return (
    activation(r) +
    ' · ' +
    pace[r.aggressiveness as keyof typeof pace] +
    ' ' +
    r.lmtOrderNumber +
    ' 档 · 最少 ' +
    r.szLimit +
    ' ' +
    unit +
    limit
  );
}

export function sliceStatus(r: Row) {
  if (r.state === 'pause') return '超出限价，已暂停';
  if (r.state === 'effective') return '已完成';
  if (r.state === 'canceled') return '已撤销';
  if (r.state === 'order_failed') return '执行失败';
  if (condition(r) && !r.triggerTime && !r.ordId && condition(r)?.triggerStrategy !== 'instant')
    return '等待触发';
  return r.ordId ? '执行中' : '等待行情';
}
