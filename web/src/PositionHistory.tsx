import { useId, useState } from 'react';
import type { Row } from './market';

const historyColumns = [
  '合约',
  '方向',
  '模式',
  '最近平仓方式',
  '开仓均价',
  '平仓均价',
  '累计平仓 (张)',
  '已实现盈亏 (USDT)',
  '更新时间',
  '明细',
];

const currentColumns = [
  '合约',
  '方向',
  '模式',
  '数量 (张)',
  '持仓均价',
  '保本价',
  '标记价格',
  '最新成交价',
  '名义价值 (USD)',
  '保证金 (USDT)',
  '未实现盈亏 (USDT) / 收益率',
  '保证金率',
  '预估强平价',
  '操作',
];

export function PositionHeaders({ history }: { history: boolean }) {
  const names = history ? historyColumns : currentColumns;
  return (
    <tr>
      {names.map((name) => (
        <th key={name}>{name}</th>
      ))}
    </tr>
  );
}

const closeTypes: Record<string, string> = {
  '1': '部分平仓',
  '2': '全部平仓',
  '3': '全部强平',
  '4': '部分强平',
  '5': '自动减仓',
  '6': '自动减仓',
};
const parts = [
  ['pnl', '平仓盈亏'],
  ['fee', '交易手续费'],
  ['fundingFee', '资金费'],
  ['liqPenalty', '强平清算费'],
  ['realizedPnl', '已实现盈亏'],
] as const;

function color(value: string) {
  if (!value || !Number.isFinite(+value)) return '';
  return +value < 0 ? 'neg' : +value > 0 ? 'pos' : '';
}

export function PnlBreakdown({ row }: { row: Row }) {
  return (
    <dl className="pnl-parts" aria-label="盈亏明细 (USDT)">
      {parts.map(([field, name]) => (
        <div key={field}>
          <dt>
            {name} <small>USDT</small>
          </dt>
          <dd className={color(row[field])}>{row[field] || '—'}</dd>
        </div>
      ))}
    </dl>
  );
}

export function PositionHistory({ row: r, updated }: { row: Row; updated: string }) {
  const panel = useId();
  const [open, setOpen] = useState(false);
  const side = r.direction || r.posSide;
  const closing = closeTypes[r.type] ?? '—';
  const forced = r.type === '3' || r.type === '4';
  return (
    <>
      <tr className={open ? 'pnl-selected' : ''}>
        <td>{r.instId}</td>
        <td className={side === 'short' ? 'neg' : side === 'long' ? 'pos' : ''}>
          {side === 'short' ? '空' : side === 'long' ? '多' : '—'}
        </td>
        <td>
          {r.mgnMode === 'cross' ? '全仓' : r.mgnMode === 'isolated' ? '逐仓' : '—'}{' '}
          {r.lever && r.lever + '×'}
        </td>
        <td>
          <span className={forced ? 'forced-close' : ''}>{closing}</span>
        </td>
        <td>{r.openAvgPx || '—'}</td>
        <td>{r.closeAvgPx || '—'}</td>
        <td>{r.closeTotalPos || '—'}</td>
        <td className={color(r.realizedPnl)}>{r.realizedPnl || '—'}</td>
        <td>{updated}</td>
        <td>
          <button
            type="button"
            aria-controls={open ? panel : undefined}
            aria-expanded={open}
            aria-label={(open ? '收起' : '展开') + r.instId + ' ' + closing + '盈亏明细 ' + updated}
            onClick={() => setOpen(!open)}
          >
            {open ? '收起' : '查看'}
          </button>
        </td>
      </tr>
      {open && (
        <tr className="pnl-selected">
          <td id={panel} colSpan={historyColumns.length}>
            <PnlBreakdown row={r} />
          </td>
        </tr>
      )}
    </>
  );
}
