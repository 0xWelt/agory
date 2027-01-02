import { api, ApiError, message, type Row } from './market';

export const labels = { '1': '逐笔成交', '2': '分钟 K 线', '3': '资金费率' };
export type Module = keyof typeof labels;
export type Frequency = 'daily' | 'monthly';
export type Entry = { dateTs: string; filename: string; sizeMB: string; url: string };
export type Listing = { details: { groupDetails: Entry[] }[]; totalSizeMB: string };
export const bills = 'account/bills-history-archive';
export const history = 'public/market-data-history';
const day = 86400000;
const offset = day / 3;
export function issueDates(now: number) {
  const end = new Date(now + offset - 2 * day).toISOString().slice(0, 10);
  const next = new Date(now + offset - day);
  const month = new Date(Date.UTC(next.getUTCFullYear(), next.getUTCMonth() - 1, 1));
  return { daily: end, monthly: month.toISOString().slice(0, 7) };
}

export function quarters(now: number) {
  const at = new Date(now);
  const count = (at.getUTCFullYear() - 2021) * 4 + Math.floor(at.getUTCMonth() / 3);
  return Array.from({ length: Math.max(0, count) }, (_, i) => {
    const q = count - i - 1;
    return { year: String(2021 + Math.floor(q / 4)), quarter: 'Q' + ((q % 4) + 1) };
  });
}

function start(value: string, monthly: boolean) {
  const full = value + (monthly ? '-01' : '');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(full)) return NaN;
  const date = Date.parse(full + 'T00:00Z');
  if (!Number.isFinite(date) || new Date(date).toISOString().slice(0, 10) !== full) return NaN;
  return date - offset;
}

export function marketPath(
  id: string,
  module: Module,
  freq: Frequency,
  from: string,
  through: string,
  all: boolean,
) {
  const swap = id.endsWith('-SWAP');
  if (
    !id ||
    (!swap && module === '3') ||
    (freq === 'monthly' && all) ||
    (module === '3' && freq === 'daily' && !all)
  )
    return '';
  const begin = start(from, freq === 'monthly'),
    end = start(through, freq === 'monthly');
  if (!(begin >= 0 && end >= begin)) return '';
  const n = (s: string) => Number(s.slice(0, 4)) * 12 + Number(s.slice(5, 7));
  if ((freq === 'monthly' ? n(through) - n(from) : (end - begin) / day) >= 10) return '';
  const args = new URLSearchParams({
    module,
    instType: swap ? 'SWAP' : 'SPOT',
    dateAggrType: freq,
    begin: String(begin),
    end: String(end),
  });
  args.set(swap ? 'instFamilyList' : 'instIdList', all ? 'ANY' : swap ? id.slice(0, -5) : id);
  return history + '?' + args.toString();
}

export function resource(value: string, origin: string, isBill: boolean) {
  try {
    const url = new URL(value, origin);
    const prefix = isBill ? '/download/' : '/cdn/okex/traderecords/';
    if (
      url.origin === origin &&
      !url.username &&
      !url.password &&
      url.pathname.startsWith(prefix) &&
      url.pathname.endsWith('.zip') &&
      !url.hash
    )
      return url.pathname + url.search;
  } catch {
    return '';
  }
  return '';
}

export async function loadFiles(path: string) {
  const [item] = await api<Listing>(path);
  if (!item || !Array.isArray(item.details)) throw Error('未收到文件清单，请重新查询。');
  const files = item.details.flatMap((group) => group?.groupDetails);
  if (
    files.some(
      (file) =>
        !file ||
        typeof file.filename !== 'string' ||
        typeof file.sizeMB !== 'string' ||
        typeof file.url !== 'string',
    )
  )
    throw Error('行情文件清单不完整，请重新查询。');
  return files;
}

export function explain(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === '51604') return '还没有可用的申请，请先申请本期账单。';
    if (error.code === '51607') return '账单生成中，可稍后查询进度。';
    if (error.code === '51610' || error.code === '51611') return '请选择 2021 年起已经结束的季度。';
    if (error.code === '50076' || error.code === '50077') return '请选择最多 10 天或 10 个月。';
  }
  return message(error);
}

export async function statement(p: Record<string, string>, apply: boolean): Promise<Row> {
  if (apply) {
    let reply;
    try {
      [reply] = await api<Row>(bills, p);
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw Error('申请结果未知，请查询进度后再操作。');
    }
    if (reply?.result === 'false') return { state: 'ongoing', ts: reply.ts };
    if (reply?.result !== 'true') throw Error('申请结果未知，请查询进度后再操作。');
  }
  const [row] = await api<Row>(bills + '?' + new URLSearchParams(p).toString());
  if (
    !row ||
    !['ongoing', 'finished', 'failed'].includes(row.state) ||
    (row.state === 'finished' && !resource(row.fileHref, location.origin, true))
  )
    throw Error('未收到有效的下载信息，请重新查询。');
  return row;
}
