import { useEffect, useRef, useState } from 'react';
import { Statistics } from './Statistics';
import { cumulative, clock, number, periods, useSnapshot, type Level, type Epoch } from './market';

type Book = { asks: Level[]; bids: Level[] };
export function Chart({ id, epoch, book }: { id: string; epoch: Epoch; book: Book }) {
  const [mode, view] = useState(0),
    [bar, period] = useState('1m'),
    [cursor, hover] = useState<number>(),
    [count, zoom] = useState(60);
  const depth = mode === 1;
  const ref = useRef<HTMLElement>(null);
  const [width, resize] = useState(600);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => resize(entry.contentRect.width));
    observer.observe(ref.current!);
    return () => observer.disconnect();
  }, []);
  const { data, error } = useSnapshot<Level>(
    id && mode === 0
      ? 'market/candles?instId=' + encodeURIComponent(id) + '&bar=' + bar + '&limit=100'
      : '',
    epoch('trades'),
  );
  const rows = (data || []).toSorted((a, b) => +a[0] - +b[0]).slice(-count);
  const curves = [cumulative(book.bids), cumulative(book.asks)];
  const points = curves.flat();
  const values = depth ? points.map((p) => +p.px) : rows.flatMap((r) => [+r[2], +r[3]]);
  const low = Math.min(...values),
    high = Math.max(...values),
    spread = high - low || Math.abs(high) * 0.002 || 1;
  const max = Math.max(...points.map((p) => p.total), 0);
  const volume = Math.max(...rows.map((r) => +r[5]), 0) || 1;
  const w = Math.max(width - 77, 100),
    step = w / Math.max(rows.length, 12);
  const x = (i: number) => w - (rows.length - i - 0.5) * step;
  const y = (n: number) => (high === low ? 130 : 20 + (220 * (high - n)) / spread);
  const dx = (n: number) => (high === low ? w / 2 : (w * (n - low)) / spread);
  const dy = (n: number) => 315 - (290 * n) / max;
  const index =
    cursor === undefined
      ? rows.length - 1
      : Math.min(rows.length - 1, Math.max(0, rows.length + Math.floor((cursor - w) / step)));
  const selected = rows[index];
  const nearest = points.toSorted(
    (a, b) => Math.abs(dx(+a.px) - (cursor ?? w / 2)) - Math.abs(dx(+b.px) - (cursor ?? w / 2)),
  )[0];
  const tone = (r: Level) => (+r[4] >= +r[1] ? 'var(--up)' : 'var(--down)');
  const tabs = (
    <nav aria-label="图表类型">
      {['K 线', '深度图', '交易数据'].map((name, i) => (
        <button
          key={name}
          aria-pressed={mode === i}
          className={mode === i ? 'pick' : ''}
          onClick={() => {
            hover(undefined);
            view(i);
          }}
        >
          {name}
        </button>
      ))}
    </nav>
  );
  if (mode === 2)
    return (
      <section className="box chartbox" ref={ref}>
        {tabs}
        <Statistics key={id} id={id} width={width} epoch={epoch('trades', 'open-interest')} />
      </section>
    );
  return (
    <section className="box chartbox" ref={ref}>
      <div className="row">
        {tabs}
        {!depth && (
          <div className="tools">
            {[1, -1].map((sign) => (
              <button
                key={sign}
                aria-label={sign > 0 ? '放大' : '缩小'}
                onClick={() => zoom(Math.min(100, Math.max(10, count - sign * 10)))}
              >
                {sign > 0 ? '＋' : '−'}
              </button>
            ))}
          </div>
        )}
      </div>
      <div className="tools">
        {depth ? (
          <small>累计数量 · 买盘 / 卖盘</small>
        ) : (
          periods.map((p) => (
            <button key={p} className={bar === p ? 'on' : ''} onClick={() => period(p)}>
              {p}
            </button>
          ))
        )}
      </div>
      <div className="legend">
        {depth
          ? nearest && (
              <>
                价格 {nearest.px}　累计 {number(nearest.total)}
              </>
            )
          : selected && (
              <>
                {new Date(+selected[0]).toLocaleString('zh-CN')}{' '}
                {['开', '高', '低', '收', '量'].map((label, i) => (
                  <span key={label}>
                    {label} <b style={{ color: tone(selected) }}>{selected[i + 1]}</b>
                  </span>
                ))}
              </>
            )}
      </div>
      <div className="chart">
        {!values.length ? (
          <div className="placeholder">
            {error || (depth ? '暂无盘口深度' : '暂无 K 线，等待成交')}
          </div>
        ) : (
          <svg
            viewBox={'0 0 ' + width + ' 350'}
            preserveAspectRatio="none"
            role="img"
            aria-label={depth ? '买卖深度' : '价格与成交量'}
            onPointerMove={(e) => hover(e.clientX - e.currentTarget.getBoundingClientRect().left)}
            onPointerLeave={() => hover(undefined)}
          >
            {[0, 1, 2, 3, 4].map((i) => {
              const py = depth ? 25 + i * 72.5 : 20 + i * 55;
              return (
                <g key={i}>
                  <path d={'M0 ' + py + 'H' + w} stroke="var(--line)" />
                  <text x={w + 6} y={py + 4}>
                    {number(
                      depth
                        ? max * (1 - i / 4)
                        : (high === low ? high + spread / 2 : high) - (spread * i) / 4,
                    )}
                  </text>
                </g>
              );
            })}
            {depth
              ? curves.map((curve, i) => {
                  const color = i ? 'var(--down)' : 'var(--up)';
                  return (
                    curve.length > 0 && (
                      <g key={i}>
                        <path
                          d={
                            'M' +
                            dx(+curve[0].px) +
                            ' 315' +
                            curve.map((p) => 'H' + dx(+p.px) + 'V' + dy(p.total)).join('') +
                            'V315Z'
                          }
                          fill={color}
                          fillOpacity=".15"
                          stroke={color}
                        />
                        <text x={i ? w : 0} textAnchor={i ? 'end' : 'start'} y="341">
                          {number(i ? high : low)}
                        </text>
                      </g>
                    )
                  );
                })
              : rows.map((r, i) => (
                  <g key={r[0]} fill={tone(r)} transform={'translate(' + x(i) + ' 0)'}>
                    <line y1={y(+r[2])} y2={y(+r[3])} stroke={tone(r)} />
                    <rect
                      x={-step * 0.32}
                      width={step * 0.64}
                      y={y(Math.max(+r[1], +r[4]))}
                      height={Math.max(1, Math.abs(y(+r[1]) - y(+r[4])))}
                    />
                    <rect
                      x={-step * 0.32}
                      width={step * 0.64}
                      y={315 - 48 * (+r[5] / volume)}
                      height={48 * (+r[5] / volume)}
                      opacity=".6"
                    />
                    {i % Math.ceil(90 / step) === 0 && x(i) < w - 55 && (
                      <text y="341">
                        {bar === '1D'
                          ? new Date(+r[0]).toLocaleDateString('zh-CN')
                          : clock(r[0]).slice(0, 5)}
                      </text>
                    )}
                  </g>
                ))}
            {cursor !== undefined && (
              <line
                x1={depth ? dx(+nearest.px) : x(index)}
                x2={depth ? dx(+nearest.px) : x(index)}
                y2="315"
                stroke="#9ca4b0"
                strokeDasharray="4 4"
              />
            )}
          </svg>
        )}
      </div>
      <small>{depth ? '移动查看各价位累计委托量' : '移动查看开高低收 · ＋ / − 调整可见根数'}</small>
    </section>
  );
}
export function OrderBook({
  id,
  epoch,
  book,
  last,
  pick,
  error,
}: {
  id: string;
  epoch: number;
  book: Book;
  last: string;
  pick: (px: string) => void;
  error?: string;
}) {
  const [trades, set] = useState(false);
  const recent = useSnapshot<Record<string, string>>(
    trades && id ? 'market/trades?instId=' + encodeURIComponent(id) : '',
    epoch,
  );
  const [base, quote] = id.split('-');
  const levels = [cumulative(book.asks.slice(0, 7)), cumulative(book.bids.slice(0, 7))];
  const max = Math.max(...levels.flat().map((p) => p.total));
  function side(i: number) {
    const rows = i ? levels[i] : levels[i].toReversed();
    return (
      <div className={i ? 'levels' : 'levels asks'}>
        {rows.length ? (
          rows.map((p) => (
            <button
              className="bookrow"
              key={p.px}
              onClick={() => pick(p.px)}
              style={{
                background:
                  'linear-gradient(to left, ' +
                  (i ? '#44e2b619' : '#ff687f19') +
                  ' ' +
                  (p.total / max) * 100 +
                  '%, transparent 0)',
              }}
            >
              <span className={i ? 'pos' : 'neg'}>{p.px}</span>
              <span>{p.sz}</span>
              <span>{number(p.total)}</span>
            </button>
          ))
        ) : (
          <div className="empty">{i ? '暂无买单' : '暂无卖单'}</div>
        )}
      </div>
    );
  }
  return (
    <section className="box book">
      <nav>
        {['订单簿', '最新成交'].map((label, i) => (
          <button key={label} className={trades === !!i ? 'pick' : ''} onClick={() => set(!!i)}>
            {label}
          </button>
        ))}
      </nav>
      <div className="bookrow head">
        <span>价格 {quote}</span>
        <span>数量 {id.endsWith('-SWAP') ? '张' : base}</span>
        <span>{trades ? '时间' : '累计'}</span>
      </div>
      {trades ? (
        recent.data?.length ? (
          recent.data.slice(0, 16).map((r) => (
            <button key={r.tradeId} className="bookrow" onClick={() => pick(r.px)}>
              <span className={r.side === 'buy' ? 'pos' : 'neg'}>{r.px}</span>
              <span>{r.sz}</span>
              <span>{clock(r.ts)}</span>
            </button>
          ))
        ) : (
          <div className="empty">{recent.error || '暂无成交'}</div>
        )
      ) : error ? (
        <div className="empty">{error}</div>
      ) : (
        <>
          {side(0)}
          <div className="row centerprice">
            <b>{last || '—'}</b>
            <small>最新价</small>
          </div>
          {side(1)}
        </>
      )}
    </section>
  );
}
