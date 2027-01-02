import { positive } from './orders';
import type { Row } from './market';

export function chaseDraft() {
  return { chaseVal: '', chasePercent: false, maxChaseVal: '', maxChasePercent: false };
}

type Settings = ReturnType<typeof chaseDraft>;

// Move the decimal point as text so re-opening an edit cannot change the offset.
function scaled(amount: string, places: number) {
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
function raw(amount: string, percent: boolean) {
  if (!positive(amount)) return '';
  const v = scaled(amount, percent ? -2 : 0);
  return /^\d{1,16}(?:\.\d{1,8})?$/.test(v) ? v : '';
}
export function chaseParams(d: Settings): Row | undefined {
  const direct = !d.chaseVal || /^0+(?:\.0+)?$/.test(d.chaseVal);
  const offset = direct ? '0' : raw(d.chaseVal, d.chasePercent);
  if (!offset) return;
  const args: Row = { chaseType: d.chasePercent ? 'ratio' : 'distance', chaseVal: offset };
  if (d.maxChaseVal) {
    const limit = raw(d.maxChaseVal, d.maxChasePercent);
    if (!limit) return;
    args.maxChaseVal = limit;
    args.maxChaseType = d.maxChasePercent ? 'ratio' : 'distance';
  }
  return args;
}
export function nestedChase(r: Row): Row | undefined {
  const value: unknown = r.advChaseParams;
  if (!Array.isArray(value) || !value[0] || typeof value[0].chaseVal !== 'string') return;
  return value[0] as Row;
}
export function spawnId(r: Row): string {
  const list: unknown = r.subAlgoIdList;
  return Array.isArray(list) && typeof list[0] === 'string' ? list[0] : '';
}

export function chaseValues(r: Row): Row {
  const settings = r.ordType === 'chase' ? r : nestedChase(r);
  if (!settings) return r;
  const offset = settings.chaseVal;
  const maximum = settings.maxChaseVal;
  return {
    ...r,
    chaseVal: offset && settings.chaseType === 'ratio' ? scaled(offset, 2) : offset,
    maxChaseVal: maximum && settings.maxChaseType === 'ratio' ? scaled(maximum, 2) : maximum,
  };
}
export function chaseSummary(r: Row) {
  const p = r.ordType === 'chase' ? r : nestedChase(r);
  if (!p) return '追逐限价';
  const v: Row = chaseValues(r);
  const unit = r.instId.split('-')[1];
  return (
    (positive(v.chaseVal)
      ? '追价间距 ' + v.chaseVal + (p.chaseType === 'ratio' ? '%' : ' ' + unit)
      : '跟随最优价') +
    (v.maxChaseVal
      ? ' · 上限 ' + v.maxChaseVal + (p.maxChaseType === 'ratio' ? '%' : ' ' + unit)
      : '')
  );
}

export function chaseChanges(r: Row, editing: Row): Row | undefined {
  const p = nestedChase(r);
  if (!p) return;
  const before = chaseValues(r);
  const body: Row = {};
  if (editing.chaseVal !== before.chaseVal) {
    const next = raw(editing.chaseVal, p.chaseType === 'ratio');
    if (!next || !positive(p.chaseVal)) return;
    if (next !== p.chaseVal) body.newChaseVal = next;
  }
  if (editing.maxChaseVal !== before.maxChaseVal) {
    const next = raw(editing.maxChaseVal, p.maxChaseType === 'ratio');
    if (!next || !p.maxChaseType) return;
    if (next !== p.maxChaseVal) body.newMaxChaseVal = next;
  }
  return body;
}
