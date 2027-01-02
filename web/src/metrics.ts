import type { Level } from './market';

export const periods = { '5m': 300000, '1H': 3600000, '1D': 86400000 };
export type Period = keyof typeof periods;
export const metrics = {
  taker: '主动买卖量',
  interest: '合约持仓量',
  turnover: '持仓与成交额',
  traders: '合约多空人数比',
  all: '币种多空人数比',
  top: '大户多空人数比',
  size: '大户持仓多空比',
} as const;
export type Metric = keyof typeof metrics;
export type Column = { title: string; index: number; color: string };
const up = 'var(--up)',
  down = 'var(--down)',
  blue = '#82baff',
  gold = '#f3bd70';
const contracts = 'rubik/stat/contracts/';
const ratioPaths = {
  traders: 'long-short-account-ratio-contract',
  all: 'long-short-account-ratio',
  top: 'long-short-account-ratio-contract-top-trader',
  size: 'long-short-position-ratio-contract-top-trader',
};

export function metricView(id: string, metric: Metric, period: Period, unit: string) {
  const base = id.split('-')[0],
    swap = id.endsWith('-SWAP');
  const ccy = new URLSearchParams({ ccy: base, period });
  const contract = new URLSearchParams({ instId: id, period });
  const single = (title: string, index: number, color = blue): Column[] => [
    { title, index, color },
  ];
  if (!swap || metric === 'taker') {
    const path = swap
      ? 'rubik/stat/taker-volume-contract?' + contract.toString() + '&unit=' + unit
      : 'rubik/stat/taker-volume?' + ccy.toString() + '&instType=SPOT';
    const name = !swap || unit === '0' ? base : unit === '1' ? '张' : 'USDT';
    return {
      path,
      scope: swap ? id : base + ' 全部现货',
      bars: true,
      unit: name,
      columns: [...single('主动买入', 2, up), ...single('主动卖出', 1, down)],
    };
  }
  if (metric === 'turnover') {
    return {
      path: contracts + 'open-interest-volume?' + ccy.toString(),
      scope: base + ' 永续',
      bars: true,
      unit: 'USD',
      columns: [...single('持仓总值', 1), ...single('成交额', 2, gold)],
    };
  }
  if (metric === 'interest') {
    const name = unit === '0' ? base : unit === '1' ? '张' : 'USD';
    return {
      path: contracts + 'open-interest-history?' + contract.toString(),
      scope: id,
      bars: false,
      unit: name,
      columns: single('持仓量', unit === '0' ? 2 : unit === '1' ? 1 : 3),
    };
  }
  return {
    path: contracts + ratioPaths[metric] + '?' + (metric === 'all' ? ccy : contract).toString(),
    scope: metric === 'all' ? base + ' 永续' : id,
    bars: false,
    unit: '',
    columns: single(metrics[metric], 1, gold),
  };
}

export const numeric = (raw: string) =>
  raw !== undefined && raw !== '' && Number.isFinite(+raw) ? +raw : undefined;
export function points(data: Level[], period: Period) {
  const recent = data.filter((r) => /^\d+$/.test(r[0])).toSorted((a, b) => +a[0] - +b[0]);
  const end = +(recent.at(-1)?.[0] || 0);
  return recent.filter((r) => +r[0] > end - 60 * periods[period]);
}
export function axis(values: number[], bars: boolean, ratio: boolean) {
  const min = Math.min(...values, ratio ? 1 : Infinity),
    max = Math.max(...values, ratio ? 1 : 0);
  const pad = (max - min || Math.abs(max) * 0.08 || 1) * 0.12;
  const hi = max + pad,
    lo = bars ? 0 : Math.max(0, min - pad);
  return { hi, lo, y: (value: number) => 252 - (225 * (value - lo)) / (hi - lo) };
}
