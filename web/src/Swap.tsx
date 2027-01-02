import { useEffect, useRef, useState } from 'react';
import { SecurityFund } from './SecurityFund';
import { PositionHeaders, PositionHistory } from './PositionHistory';
import { useExecution } from './execution';
import { Execution } from './ExecutionControls';
import { Leverage } from './Leverage';
import { useEstimate } from './leveragePreview';
import { useProtection } from './protection';
import { ProtectionForm } from './Attached';
import { closeRequest, reconcileClose, type CloseRequest } from './close';
import { api, message, number, snapshotReader, useSnapshot, type Row } from './market';
import {
  aboveAmount,
  cappedSize,
  aligned,
  openingMargin,
  takerAccess,
  closable,
  pendingOrders,
  direction,
  swapKinds,
  positive,
  size,
  swapOrder,
} from './orders';
import type { Props } from './Trading';
import type { SwapState } from './useSwap';

function percent(value: string) {
  return value && Number.isFinite(+value) ? number(Number((+value * 100).toFixed(8))) + '%' : '—';
}
function time(ts: string) {
  return +ts ? new Date(+ts).toLocaleString('zh-CN', { hour12: false }) : '—';
}
function useCommand(refresh: () => void) {
  const [busy, lock] = useState(false),
    [notice, report] = useState('');
  async function run(path: string, body: object, success: string, done?: () => void) {
    if (busy) return;
    lock(true);
    report('');
    try {
      const [row] = await api(path, body);
      report(success + (row?.ordId ? ' · ' + row.ordId : ''));
      done?.();
    } catch (e) {
      report(message(e));
    } finally {
      lock(false);
      refresh();
    }
  }
  return { busy, notice, run, clear: () => report('') };
}
export function SwapQuotes({
  state: s,
  spot,
  futures,
}: {
  state: SwapState;
  spot: () => void;
  futures: boolean;
}) {
  return (
    <div className="swapQuotes">
      <div>
        <small>标记价格</small>
        <b>{s.ready ? s.mark : '—'}</b>
      </div>
      <div>
        <small>现货指数</small>
        <b>{s.ready ? s.index : '—'}</b>
      </div>
      <div>
        <small>资金费率</small>
        <b>{percent(s.funding?.fundingRate || '')}</b>
      </div>
      <div>
        <small>下次结算</small>
        <b>{time(s.funding?.fundingTime || s.funding?.nextFundingTime || '')}</b>
      </div>
      {!s.ready && (
        <div className="stale" role="status">
          {futures ? '现货指数待更新，仅可减仓。' : '现货指数待更新。'}
          <button onClick={spot}>前往现货成交更新指数 →</button>
        </div>
      )}
      {s.error && <div role="alert">{s.error}</div>}
    </div>
  );
}

export function SwapTicket({
  products,
  instrument: m,
  balances,
  price,
  setPrice,
  qty,
  setQty,
  kind,
  setKind,
  band,
  accountStp,
  refresh,
  state: s,
  epoch,
}: { state: SwapState; epoch: number } & Props) {
  const [tdMode, margin] = useState('isolated'),
    [buy, choose] = useState(true),
    [closing, close] = useState(false),
    [input, set] = useState('');
  const command = useCommand(refresh);
  const hedged = s.mode === 'long_short_mode';
  const { side, posSide } = direction(hedged, buy, closing);
  const id = m.instId;
  const postOnly = m.state === 'post_only';
  const lev = useSnapshot<Row>(
    'account/leverage-info?instId=' + encodeURIComponent(id) + '&mgnMode=' + tdMode,
    epoch,
  );
  const lever =
    lev.data?.find((r) => r.posSide === posSide)?.lever ||
    lev.data?.find((r) => !r.posSide || r.posSide === 'net')?.lever;
  const position = s.positions?.find((r) => r.mgnMode === tdMode && r.posSide === posSide);
  const canClose = position && (hedged || (buy ? +position.pos < 0 : +position.pos > 0));
  const holds = useSnapshot<Row>(
    closing && canClose
      ? 'trade/orders-pending?instType=SWAP&instId=' + encodeURIComponent(id)
      : '',
    epoch,
    pendingOrders,
  );
  const closableSize = canClose ? (holds.data ? closable(position, side, holds.data) : '') : '0';
  const usdt = balances?.find((b) => b.ccy === 'USDT');
  const free = usdt?.availEq || usdt?.availBal || (balances ? '0' : '');
  const options = useExecution({ swap: true, price, kind, buy, band, accountStp });
  const market = options.auto,
    ref = market ? options.edge || s.mark : options.effective;
  const validPrice = market || aligned(price, m.tickSz);
  const maxPath =
    !closing && s.ready && lever && validPrice
      ? 'account/max-size?' +
        new URLSearchParams({
          instId: id,
          tdMode,
          leverage: lever,
          ...(positive(options.effective) ? { px: options.effective } : {}),
        }).toString()
      : '';
  const maximum = useEstimate<Row>(maxPath, epoch, 240);
  const maximumSize = maximum.data?.[0]?.[buy ? 'maxBuy' : 'maxSell'];
  const offset = !hedged && canClose ? position.pos.replace(/^-/, '') : '0';
  const validQty = aligned(qty, m.lotSz, m.minSz);
  const action = hedged
    ? closing
      ? buy
        ? '平空'
        : '平多'
      : buy
        ? '开多'
        : '开空'
    : closing
      ? buy
        ? '买入平空'
        : '卖出平多'
      : buy
        ? '买入 / 做多'
        : '卖出 / 做空';
  const protect = useProtection(
    { instrument: m, buy, price: market ? '' : options.effective, qty },
    !closing,
  );
  const configured = hedged || s.mode === 'net_mode';
  const cap = kind === 'market' ? '' : m.maxLmtAmt;
  const over = aboveAmount(cap, qty, options.effective, m.ctVal || '1');
  const bounded = (value: string) =>
    cappedSize(value, cap, options.effective, m.lotSz, m.ctVal || '1');
  const capacity = maximumSize === undefined ? undefined : bounded(maximumSize);
  const available = bounded(closableSize);
  const valid =
    !over &&
    configured &&
    (!postOnly || kind === 'post_only') &&
    !options.conflict &&
    !protect.error &&
    validPrice &&
    validQty &&
    (closing ? canClose && +qty <= +available : s.ready && !!lever && !!balances);
  const leverageBody = {
    instId: id,
    mgnMode: tdMode,
    ...(hedged && tdMode === 'isolated' ? { posSide } : {}),
  };
  function reset() {
    options.reset();
    protect.reset();
    set('');
    setQty('');
  }
  return (
    <section className="box ticket swapTicket">
      <fieldset disabled={command.busy} onChangeCapture={command.clear}>
        <div className="row">
          <select
            aria-label="保证金模式"
            value={tdMode}
            onChange={(e) => {
              margin(e.target.value);
              reset();
            }}
          >
            <option value="isolated">逐仓</option>
            <option value="cross">全仓</option>
          </select>
          <select
            aria-label="持仓模式"
            value={s.mode || ''}
            disabled={!configured}
            onChange={(e) => {
              const posMode = e.target.value;
              void command.run('account/set-position-mode', { posMode }, '持仓模式已更新', () => {
                reset();
                close(false);
              });
            }}
          >
            {!configured && <option value="">读取模式中</option>}
            <option value="net_mode">单向持仓</option>
            <option value="long_short_mode">双向持仓</option>
          </select>
        </div>
        {postOnly ? (
          <div className="row">
            <small>当前杠杆</small>
            <span>{lever ? lever + '×' : '—'}</span>
          </div>
        ) : (
          <Leverage
            id={id}
            mode={tdMode}
            side={posSide}
            value={input}
            edit={set}
            current={configured ? lever : undefined}
            epoch={epoch}
            apply={() =>
              void command.run(
                'account/set-leverage',
                { ...leverageBody, lever: input },
                '杠杆已设置',
                reset,
              )
            }
          />
        )}
        {lev.error && <small role="alert">{lev.error}</small>}
        {hedged ? (
          <div className="tools">
            {['开仓', '平仓'].map((v, i) => (
              <button
                key={v}
                className={closing === !!i ? 'on' : ''}
                onClick={() => {
                  command.clear();
                  close(!!i);
                  reset();
                }}
              >
                {v}
              </button>
            ))}
          </div>
        ) : (
          <label className="reduce">
            <input
              type="checkbox"
              checked={closing}
              onChange={(e) => {
                close(e.target.checked);
                reset();
              }}
            />
            只减仓 <small>{closing ? '不会反向开仓' : '超出原仓位将反向开仓'}</small>
          </label>
        )}
        <div className="seg">
          {[true, false].map((b) => (
            <button
              key={String(b)}
              className={buy === b ? (b ? 'buyAct' : 'sellAct') : ''}
              onClick={() => {
                command.clear();
                choose(b);
                reset();
              }}
            >
              {closing ? (b ? '买入平空' : '卖出平多') : b ? '买入开多' : '卖出开空'}
            </button>
          ))}
        </div>
        <div className="tools kinds swap-types">
          {Object.entries(swapKinds)
            .filter(([key]) => !postOnly || key === 'post_only')
            .map(([key, v]) => (
              <button
                key={key}
                className={kind === key ? 'on' : ''}
                onClick={() => {
                  command.clear();
                  options.reset();
                  setKind(key);
                  setQty('');
                }}
              >
                {v}
              </button>
            ))}
        </div>
        <label className="field">
          价格
          <input
            aria-label="价格"
            inputMode="decimal"
            disabled={market}
            placeholder={market ? (kind === 'market' ? '最优市价' : '按当前限价') : m.tickSz}
            value={market ? '' : price}
            onChange={(e) => setPrice(e.target.value)}
          />
          USDT
        </label>
        <label className="field">
          数量
          <input
            aria-label="合约张数"
            inputMode="decimal"
            value={qty}
            placeholder={m.minSz}
            onChange={(e) => setQty(e.target.value)}
          />
          张
        </label>
        <div className="percent">
          {[25, 50, 75, 100].map((n) => (
            <button
              key={n}
              disabled={!positive((closing ? available : capacity) || '')}
              onClick={() => {
                command.clear();
                setQty(size((closing ? available : capacity) || '', '1', m.lotSz, n));
              }}
            >
              {n}%
            </button>
          ))}
        </div>
        <div className="row">
          <small>可用保证金</small>
          {free || '—'} USDT
        </div>
        {!closing && (
          <div className="row">
            <small>可开{buy ? '多' : '空'}</small>
            {capacity !== undefined
              ? capacity + ' 张'
              : maximum.error || (maxPath ? '核对中…' : '—')}
          </div>
        )}
        <div className="row">
          <small>{closing ? '可平数量' : '预估初始保证金'}</small>
          {closing
            ? available
              ? available + ' 张'
              : holds.error || '核对中…'
            : validQty && validPrice && ref && lever
              ? openingMargin(qty, offset, ref, m.ctVal || '1', lever) + ' USDT'
              : '—'}
        </div>
        {positive(cap) && <small className={over ? 'neg' : ''}>单笔上限 {cap} USD</small>}
        <Execution state={options} unit="USDT" />
        {protect.form && <ProtectionForm {...protect.form} />}
        <button
          className={'submit ' + side + 'Act'}
          disabled={!valid}
          onClick={() =>
            void command.run(
              'trade/order',
              {
                ...swapOrder(id, tdMode, hedged, buy, closing, kind, price, qty),
                ...takerAccess(products, id, kind),
                ...options.fields,
                ...protect.request,
              },
              '委托已提交',
              () => {
                setQty('');
                if (options.beyond && options.prefs.adjust) setPrice('');
                options.reset();
                protect.reset();
              },
            )
          }
        >
          {action}
        </button>
        <div role="status">
          {!market && price && !validPrice
            ? '价格须为 ' + m.tickSz + ' 的整数倍'
            : qty && !validQty
              ? '请检查最小张数和数量步长'
              : closing && available && +qty > +available
                ? '超过可平数量'
                : over
                  ? '委托金额超过单笔上限'
                  : protect.error || command.notice}
        </div>
        <small>
          1 张 = {m.ctVal || '1'} {m.ctValCcy || id.split('-')[0]} · 价格步长 {m.tickSz}
          <br />
          最少 {m.minSz} 张 · 步长 {m.lotSz} 张
        </small>
      </fieldset>
    </section>
  );
}

function PositionActions({
  row: r,
  refresh,
  close,
  closing,
  postOnly,
}: {
  postOnly: boolean;
  row: Row;
  refresh: () => void;
  close: (row: Row) => void;
  closing: boolean;
}) {
  const [amount, set] = useState(''),
    [edit, toggle] = useState(false);
  const { run, busy, notice } = useCommand(refresh);
  const { instId, mgnMode, posSide } = r;
  return (
    <fieldset disabled={busy || closing}>
      {mgnMode === 'isolated' && <button onClick={() => toggle(!edit)}>调整保证金</button>}
      <button
        disabled={postOnly}
        onClick={() => {
          if (window.confirm('确认按市价平掉该仓位？')) close(r);
        }}
      >
        市价全平
      </button>
      {edit && (
        <div>
          <input
            aria-label="调整金额 USDT"
            inputMode="decimal"
            placeholder="USDT"
            value={amount}
            onChange={(e) => set(e.target.value)}
          />
          {['add', 'reduce'].map((type) => (
            <button
              key={type}
              disabled={!positive(amount) || (postOnly && type === 'reduce')}
              onClick={() =>
                void run(
                  'account/position/margin-balance',
                  { instId, posSide, type, amt: amount },
                  '保证金已调整',
                  () => {
                    toggle(false);
                    set('');
                  },
                )
              }
            >
              {type === 'add' ? '增加' : '减少'}
            </button>
          ))}
        </div>
      )}
      <div role="status">{notice}</div>
    </fieldset>
  );
}
export function PositionReturn({ row, last }: { row: Row; last: boolean }) {
  const pnl = last ? row.uplLastPx : row.upl;
  const ratio = last ? row.uplRatioLastPx : row.uplRatio;
  return (
    <td className={+pnl < 0 ? 'neg' : +pnl > 0 ? 'pos' : ''}>
      {pnl || '—'}
      <span className="position-return">{percent(ratio)}</span>
    </td>
  );
}

export function Positions({
  postOnly = false,
  id,
  state,
  epoch,
  refresh,
}: {
  id: string;
  postOnly?: boolean;
  state: SwapState;
  epoch: number;
  refresh: () => void;
}) {
  const [view, select] = useState('当前持仓');
  const history = view === '历史持仓';
  const [last, setLastPrice] = useState(false);
  const [pending, track] = useState<CloseRequest>();
  const [checking, setChecking] = useState(false);
  const [notice, report] = useState('');
  // Track the same receipt on order/position updates. Queries may repeat,
  // but only the explicit close action is allowed to create a new order.
  const reconcile = useRef<() => void>(() => {});
  useEffect(() => {
    if (!pending || checking) return;
    const reader = snapshotReader(
      pending.clOrdId,
      async () => [await reconcileClose(pending, false)],
      ({ data }) => {
        const current = data?.[0];
        if (!current) return;
        report(current.notice);
        if (current.final) track(undefined);
      },
    );
    reconcile.current = reader.refresh;
    return reader.stop;
  }, [pending, checking]);
  useEffect(() => {
    if (pending && !checking) reconcile.current();
  }, [pending, checking, epoch]);
  async function verify(request: CloseRequest, submit: boolean) {
    if (checking || (submit && pending)) return;
    setChecking(true);
    track(request);
    report('正在核对平仓结果…');
    try {
      const result = await reconcileClose(request, submit);
      report(result.notice);
      if (result.final) track(undefined);
    } finally {
      setChecking(false);
      refresh();
    }
  }
  const past = useSnapshot<Row>(
    history ? 'account/positions-history?instType=SWAP&instId=' + encodeURIComponent(id) : '',
    epoch,
  );
  const rows = history ? past.data : state.positions;
  return (
    <section className="activity positions">
      <nav>
        {['当前持仓', '历史持仓', '风险准备金'].map((n) => (
          <button
            key={n}
            aria-pressed={view === n}
            className={view === n ? 'pick' : ''}
            onClick={() => select(n)}
          >
            {n}
          </button>
        ))}
        {view === '当前持仓' && (
          <div className="pnl-basis" role="group" aria-label="未实现盈亏计价方式">
            <button aria-pressed={!last} onClick={() => setLastPrice(false)}>
              按标记价
            </button>
            <button aria-pressed={last} onClick={() => setLastPrice(true)}>
              按最新价
            </button>
          </div>
        )}
      </nav>
      {notice && (
        <div role="status">
          {notice}
          {pending && !checking && (
            <button onClick={() => void verify(pending, false)}>核对平仓结果</button>
          )}
        </div>
      )}
      {view === '风险准备金' ? (
        <SecurityFund key={id} id={id} />
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <PositionHeaders history={history} />
            </thead>
            <tbody>
              {rows?.map((r, i) => {
                if (history)
                  return (
                    <PositionHistory
                      key={[r.posId, r.cTime, r.uTime, i].join('-')}
                      row={r}
                      updated={time(r.uTime)}
                    />
                  );
                const short = r.posSide === 'short' || +r.pos < 0;
                return (
                  <tr key={r.posId || [r.mgnMode, r.posSide, i].join('-')}>
                    <td>{r.instId}</td>
                    <td className={short ? 'neg' : 'pos'}>{short ? '空' : '多'}</td>
                    <td>
                      {r.mgnMode === 'cross' ? '全仓' : '逐仓'} {r.lever && r.lever + '×'}
                    </td>
                    <td>{r.pos.replace(/^-/, '')}</td>
                    <td>{r.avgPx}</td>
                    <td>{r.bePx || '—'}</td>
                    <td>{r.markPx || '—'}</td>
                    <td>{r.last || '—'}</td>
                    <td>{r.notionalUsd || '—'}</td>
                    <td>{r.margin || r.imr || '—'}</td>
                    <PositionReturn row={r} last={last} />
                    <td>{percent(r.mgnRatio)}</td>
                    <td>{r.liqPx || '—'}</td>
                    <td>
                      <PositionActions
                        postOnly={postOnly}
                        row={r}
                        refresh={refresh}
                        closing={!!pending}
                        close={(row) => void verify(closeRequest(row), true)}
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!rows?.length && (
            <div className="empty">
              {(history ? past.error : state.error) || (rows ? '暂无持仓' : '加载持仓中…')}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
