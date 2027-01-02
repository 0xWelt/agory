import { useState } from 'react';
import { MarketArchive } from './ArchivePanels';
import { useSnapshot, type Row, type Level } from './market';
import {
  metrics,
  metricView,
  axis,
  points,
  numeric,
  periods,
  type Metric,
  type Period,
} from './metrics';

type View = ReturnType<typeof metricView>;
const date = (ts: string) =>
  new Date(+ts).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
const tick = (v: number) =>
  new Intl.NumberFormat('en-US', {
    maximumSignificantDigits: 5,
    notation: Math.abs(v) >= 1e6 ? 'compact' : 'standard',
  }).format(v);

export function SeriesChart({
  rows,
  view,
  width,
  period,
}: {
  rows: Level[];
  view: View;
  width: number;
  period: Period;
}) {
  const [cursor, select] = useState<string>();
  const values = rows.flatMap((row) =>
    view.columns.map((col) => numeric(row[col.index])).filter((v) => v !== undefined),
  );
  if (!rows.length || !values.length)
    return <div className="placeholder stats-empty">该时段暂无可用数据</div>;
  const { lo, hi, y } = axis(values, view.bars, !view.unit);
  const w = Math.max(width, 240),
    right = w - 78,
    span = periods[period];
  const first = +rows[0][0],
    last = +rows[rows.length - 1][0];
  const step = right / ((last - first) / span + 1);
  const x = (time: string) => step * ((+time - first) / span + 0.5);
  const chosen = rows.find((r) => r[0] === cursor) || rows[rows.length - 1];
  const i = rows.indexOf(chosen);
  const bar = Math.min(step * 0.36, 36);
  const shift = (amount: number) =>
    select(rows[Math.min(rows.length - 1, Math.max(0, i + amount))][0]);
  return (
    <>
      <div className="stat-legend">
        <div>
          <button aria-label="上一数据点" disabled={i === 0} onClick={() => shift(-1)}>
            ‹
          </button>
          <time>{date(chosen[0])}</time>
          <button aria-label="下一数据点" disabled={i === rows.length - 1} onClick={() => shift(1)}>
            ›
          </button>
        </div>
        {view.columns.map((col) => (
          <div key={col.index}>
            {col.title} <strong style={{ color: col.color }}>{chosen[col.index] || '—'}</strong>
          </div>
        ))}
      </div>
      <div className="chart stat-plot">
        <svg
          role="img"
          aria-label={view.columns.map((c) => c.title).join('与') + '趋势'}
          viewBox={'0 0 ' + w + ' 294'}
          preserveAspectRatio="none"
          onPointerMove={(e) => {
            const box = e.currentTarget.getBoundingClientRect();
            const target = ((e.clientX - box.left) * w) / box.width;
            const item = rows.reduce((a, b) =>
              Math.abs(x(a[0]) - target) < Math.abs(x(b[0]) - target) ? a : b,
            );
            select(item[0]);
          }}
          onPointerLeave={() => select(undefined)}
        >
          {[0, 1, 2, 3, 4].map((j) => (
            <g key={j}>
              <line
                x2={right}
                y1={27 + (225 * j) / 4}
                y2={27 + (225 * j) / 4}
                stroke="var(--line)"
              />
              <text x={right + 7} y={31 + (225 * j) / 4}>
                {tick(hi - ((hi - lo) * j) / 4)}
              </text>
            </g>
          ))}
          {!view.unit && (
            <line x2={right} y1={y(1)} y2={y(1)} stroke="var(--sub)" strokeDasharray="4 4" />
          )}
          <line
            x1={x(chosen[0])}
            x2={x(chosen[0])}
            y1={16}
            y2={253}
            stroke="var(--sub)"
            strokeDasharray="3 4"
          />
          {rows.map((r, k) => (
            <g key={r[0]}>
              {view.columns.map((col, j) => {
                const value = numeric(r[col.index]);
                if (value === undefined) return null;
                const prev = rows[k - 1],
                  old = prev && numeric(prev[col.index]);
                if (view.bars)
                  return (
                    <rect
                      key={col.index}
                      x={x(r[0]) + (j === 0 ? -bar - 0.5 : 0.5)}
                      y={y(value)}
                      height={Math.max(0, 252 - y(value))}
                      width={bar}
                      rx={Math.min(2, bar / 3)}
                      fill={col.color}
                      opacity={r === chosen ? 1 : 0.72}
                    />
                  );
                return (
                  <g key={col.index} fill={col.color}>
                    {old !== undefined && +r[0] - +prev[0] === span && (
                      <line
                        x1={x(prev[0])}
                        x2={x(r[0])}
                        y1={y(old)}
                        y2={y(value)}
                        stroke={col.color}
                        strokeWidth={2}
                      />
                    )}
                    <circle cx={x(r[0])} cy={y(value)} r={r === chosen ? 4.3 : 2} />
                  </g>
                );
              })}
            </g>
          ))}
          <text x={2} y={278}>
            {date(rows[0][0])}
          </text>
          {rows.length > 1 && right >= 166 && (
            <text textAnchor="end" x={right} y={278}>
              {date(rows[rows.length - 1][0])}
            </text>
          )}
        </svg>
      </div>
    </>
  );
}

export function DataTable({ rows, view }: { rows: Level[]; view: View }) {
  return (
    <div className="scroll stat-table">
      <table>
        <thead>
          <tr>
            <th>时间</th>
            {view.columns.map((c) => (
              <th key={c.index}>
                {c.title}
                {view.unit ? ' (' + view.unit + ')' : ''}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.toReversed().map((r) => (
            <tr key={r[0]}>
              <td>{date(r[0])}</td>
              {view.columns.map((c) => (
                <td key={c.index} style={{ color: c.color }}>
                  {r[c.index] || '—'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Statistics({ id, epoch, width }: { id: string; epoch: number; width: number }) {
  const [metric, setMetric] = useState<Metric>('taker');
  const [period, choose] = useState<Period>('5m');
  const [unit, denominate] = useState('1');
  const [table, switchMode] = useState(false);
  const [refresh, reload] = useState(0);
  const view = metricView(id, metric, period, unit);
  const swap = id.endsWith('-SWAP');
  const data = useSnapshot<Level>(view.path, epoch + refresh);
  const market = useSnapshot<Row>('market/platform-24-volume', epoch + refresh);
  const total = market.data?.[0];
  const rows = points(data.data || [], period);
  const eligible = swap && ['taker', 'interest'].includes(metric);
  const top = metric === 'top' || metric === 'size';
  return (
    <section aria-label="市场交易统计" className="market-stats">
      <div className="stat-controls">
        {swap ? (
          <select
            aria-label="统计指标"
            value={metric}
            onChange={(e) => setMetric(e.target.value as Metric)}
          >
            {Object.entries(metrics).map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </select>
        ) : (
          <b>主动买卖量</b>
        )}
        {eligible && (
          <select aria-label="统计单位" value={unit} onChange={(e) => denominate(e.target.value)}>
            <option value="1">张</option>
            <option value="0">{id.split('-')[0]}</option>
            <option value="2">{metric === 'interest' ? 'USD' : 'USDT'}</option>
          </select>
        )}
        <div className="tools" role="group" aria-label="统计周期">
          {Object.keys(periods).map((t) => (
            <button
              key={t}
              className={period === t ? 'on' : ''}
              aria-pressed={t === period}
              onClick={() => choose(t as Period)}
            >
              {t}
            </button>
          ))}
        </div>
        <button className="stat-switch" onClick={() => switchMode(!table)}>
          {table ? '查看图表' : '查看表格'}
        </button>
        <button aria-label="刷新交易数据" onClick={() => reload((n) => n + 1)}>
          ↻
        </button>
      </div>
      <small>
        {view.scope}
        {view.unit ? ' · ' + view.unit : ''} · 最近 60 个周期{top ? ' · 按持仓价值取前 5%' : ''}
      </small>
      {!rows.length ? (
        <div role="status" className="placeholder stats-empty">
          {data.error ||
            (!data.data
              ? '加载交易数据中…'
              : top
                ? '暂无可划分前 5% 的样本'
                : '暂无该时段交易数据')}
        </div>
      ) : table ? (
        <DataTable rows={rows} view={view} />
      ) : (
        <SeriesChart key={view.path} rows={rows} view={view} width={width} period={period} />
      )}
      <div className="stat-total">
        <span>全平台 24 小时成交额</span>
        {market.error ? (
          <small role="alert">{market.error}</small>
        ) : (
          <>
            <span>
              <b>{total?.volUsd || '—'}</b> USD
            </span>
            <span>
              <b>{total?.volCny || '—'}</b> CNY
            </span>
          </>
        )}
      </div>
      <MarketArchive key={id} id={id} />
    </section>
  );
}
