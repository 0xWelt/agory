import { useState } from 'react';
import { chaseValues, chaseSummary, nestedChase, spawnId } from './chase';
import { api, message, clock, useSnapshot, type Row } from './market';
import {
  draft,
  leg as blankLeg,
  linkedId,
  changeKind,
  sizeUnit,
  strategy,
  kinds,
  feeds,
  quoteSize,
  amendments,
  type Draft,
  type Context,
  type Kind,
  type Feed,
} from './strategies';

import { Field, Prices } from './Field';
import { ProtectionForm, ProtectionSummary, EditProtection } from './Attached';
import { useProtection, attachments, protectionChanges } from './protection';
import { SliceTicket } from './SliceTicket';
import { slicing, sliceSummary, sliceStatus } from './slices';

function ChaseTicket({
  d,
  quote,
  change,
}: {
  d: Draft;
  quote: string;
  change: (fields: Partial<Draft>) => void;
}) {
  return (
    <div className="leg">
      {(['chaseVal', 'maxChaseVal'] as const).map((key) => {
        const cap = key === 'maxChaseVal';
        const percentage = cap ? 'maxChasePercent' : 'chasePercent';
        const title = cap ? '最大追价' : '追价间距';
        return (
          <div key={key} className="chase-row">
            <Field
              name={title}
              value={d[key]}
              unit={d[percentage] ? '%' : quote}
              hint={cap ? '不设上限' : '跟随最优价'}
              change={(v) => change({ [key]: v })}
            />
            <select
              aria-label={title + '单位'}
              value={d[percentage] ? 'ratio' : 'distance'}
              onChange={(e) => change({ [percentage]: e.target.value === 'ratio', [key]: '' })}
            >
              <option value="distance">价差</option>
              <option value="ratio">比例</option>
            </select>
          </div>
        );
      })}
    </div>
  );
}

export function StrategyTicket({
  kind,
  pick,
  context: c,
  onPlaced,
  refresh,
}: {
  kind: Kind;
  pick: (value: Kind) => void;
  context: Context;
  onPlaced?: (id: string) => void;
  refresh: () => void;
}) {
  const [d, set] = useState(draft);
  const [notice, report] = useState('');
  const [busy, lock] = useState(false);
  const swap = c.instrument.instId.endsWith('-SWAP');
  const [asset, quote] = c.instrument.instId.split('-');
  const sliced = slicing(kind);
  const net = sliced && swap && c.mode === 'net_mode';
  const stops = kind === 'oco' || kind === 'conditional';
  const chasing =
    kind === 'chase' || (kind === 'trigger' && !d.entry.market && d.advanced === 'chase');
  const all = swap && stops && d.closing && d.full;
  const amount = quoteSize(d, kind, swap);
  const { order, error } = strategy(kind, d, c);
  const protect = useProtection(
    {
      instrument: c.instrument,
      buy: d.buy,
      qty: d.qty,
      price: d.entry.market ? d.entry.trigger : d.entry.px,
    },
    kind === 'trigger' && !chasing && !d.closing && c.level === '2',
  );
  function change(values: Partial<Draft>) {
    report('');
    if (
      ('buy' in values && values.buy !== d.buy) ||
      ('closing' in values && values.closing !== d.closing) ||
      values.advanced === 'chase'
    )
      protect.reset();
    if (d.resting && (values.closing === false || ('buy' in values && values.buy !== d.buy))) {
      values = { ...values, resting: false, tp: blankLeg(), sl: blankLeg() };
    }
    set((prev) => ({ ...prev, ...values }));
  }
  const leg = (id: 'entry' | 'tp' | 'sl', name: string) => (
    <Prices
      key={id}
      name={name}
      value={d[id]}
      swap={swap}
      quote={quote}
      full={all}
      chasing={chasing}
      update={(v) =>
        change({
          [id]: v,
          ...(id === 'entry' && v.market ? { advanced: '' } : {}),
          ...(d.buy && !swap && d[id].market !== v.market ? { qty: '' } : {}),
        })
      }
    />
  );
  const action =
    swap && !net
      ? d.closing
        ? d.buy
          ? '买入平空'
          : '卖出平多'
        : d.buy
          ? '买入开多'
          : '卖出开空'
      : d.buy
        ? '买入'
        : '卖出';
  async function submit() {
    if (!order || busy || protect.error) return;
    lock(true);
    report('');
    try {
      const [ack] = await api('trade/order-algo', { ...order, ...protect.request });
      protect.reset();
      report('最近提交 · 策略单 ' + ack.algoId);
      onPlaced?.(ack.algoId);
      set((current) => ({ ...current, qty: '' }));
    } catch (e) {
      report(message(e));
    } finally {
      lock(false);
      refresh();
    }
  }
  const picker = (
    <select
      aria-label="策略类型"
      value={kind}
      onChange={(e) => {
        protect.reset();
        pick(e.target.value as Kind);
        const next = changeKind(d);
        if (slicing(e.target.value) && c.mode === 'net_mode') next.closing = false;
        set(next);
        report('');
      }}
    >
      {Object.entries(kinds)
        .filter(([k]) => swap || k !== 'chase')
        .map(([k, v]) => (
          <option key={k} value={k}>
            {v}
          </option>
        ))}
    </select>
  );
  if (c.instrument.state === 'post_only')
    return (
      <section className="box ticket strategy">
        <div className="strategy-head">{picker}</div>
        <p>仅限挂单期间可查看和撤销已有策略单。</p>
        {notice && <div role="status">{notice}</div>}
      </section>
    );
  return (
    <section className="box ticket strategy">
      <fieldset disabled={busy}>
        <div className="strategy-head">
          {picker}
          {swap ? (
            <select
              aria-label="策略保证金模式"
              value={d.mode}
              onChange={(e) => change({ mode: e.target.value })}
            >
              <option value="isolated">逐仓</option>
              <option value="cross">全仓</option>
            </select>
          ) : (
            <small>
              现货 · {asset}/{quote}
            </small>
          )}
        </div>
        {swap && (
          <div className="row action-mode">
            {net ? (
              <small>按买卖方向调整净仓</small>
            ) : (
              <div className="tools">
                {['开仓', '平仓'].map((v, i) => (
                  <button
                    key={v}
                    className={d.closing === !!i ? 'on' : ''}
                    onClick={() => change({ closing: !!i, full: false, qty: '' })}
                  >
                    {v}
                  </button>
                ))}
              </div>
            )}
            <small>{c.mode === 'net_mode' ? '单向持仓' : c.mode ? '双向持仓' : '读取中'}</small>
          </div>
        )}
        <div className="seg">
          {[true, false].map((b) => (
            <button
              key={String(b)}
              className={d.buy === b ? (b ? 'buyAct' : 'sellAct') : ''}
              onClick={() => change({ buy: b, qty: '' })}
            >
              {swap && !net
                ? d.closing
                  ? b
                    ? '平空'
                    : '平多'
                  : b
                    ? '开多'
                    : '开空'
                : b
                  ? '买入'
                  : '卖出'}
            </button>
          ))}
        </div>
        {kind === 'conditional' && (
          <div className="tools">
            {['tp', 'sl'].map((k) => (
              <button
                key={k}
                onClick={() => change({ stop: k, qty: '' })}
                className={d.stop === k ? 'on' : ''}
              >
                {k === 'tp' ? '止盈' : '止损'}
              </button>
            ))}
          </div>
        )}
        {kind === 'trigger' && leg('entry', '触发')}
        {kind === 'trigger' && !d.entry.market && (
          <div className="tools">
            {(swap ? ['', 'ioc', 'fok', 'chase'] : ['', 'ioc', 'fok']).map((v, i) => (
              <button
                key={v}
                className={v === d.advanced ? 'on' : ''}
                onClick={() => change({ advanced: v })}
              >
                {['限价', 'IOC', 'FOK', '追逐'][i]}
              </button>
            ))}
          </div>
        )}
        {sliced && (
          <SliceTicket
            d={d}
            twap={kind === 'twap'}
            quote={quote}
            unit={swap ? '张' : asset}
            change={change}
          />
        )}
        {chasing && <ChaseTicket d={d} quote={quote} change={change} />}
        {swap && d.closing && kind === 'oco' && (
          <div className="tools">
            {[false, true].map((resting) => (
              <button
                key={String(resting)}
                type="button"
                aria-pressed={d.resting === resting}
                className={d.resting === resting ? 'on' : ''}
                onClick={() => {
                  if (resting !== d.resting) change({ resting, tp: blankLeg(), full: false });
                }}
              >
                {resting ? '限价止盈' : '触发止盈'}
              </button>
            ))}
          </div>
        )}
        {d.resting ? (
          <Field
            name="止盈限价"
            value={d.tp.px}
            unit={quote}
            change={(px) => change({ tp: { ...d.tp, px } })}
          />
        ) : (
          (kind === 'oco' || (kind === 'conditional' && d.stop === 'tp')) && leg('tp', '止盈')
        )}
        {(kind === 'oco' || (kind === 'conditional' && d.stop === 'sl')) && leg('sl', '止损')}
        {kind === 'move_order_stop' && (
          <>
            <div className="tools">
              {['回撤比例', '回撤价差'].map((v, i) => (
                <button
                  key={v}
                  className={d.percent === !i ? 'on' : ''}
                  onClick={() => change({ percent: !i, callback: '' })}
                >
                  {v}
                </button>
              ))}
            </div>
            <Field
              name="回撤幅度"
              unit={d.percent ? '%' : quote}
              value={d.callback}
              change={(callback) => change({ callback })}
            />
            <Field
              name="激活价"
              hint="立即激活"
              unit={quote}
              value={d.activation}
              change={(activation) => change({ activation })}
            />
          </>
        )}
        {swap && stops && d.closing && !d.resting && (
          <label className="check">
            <input
              type="checkbox"
              checked={d.full}
              onChange={(e) => change({ full: e.target.checked })}
            />
            触发时市价平掉全部可平仓位
          </label>
        )}
        {!all && (
          <Field
            name={sliced ? '总数量' : amount ? '委托金额' : '委托数量'}
            value={d.qty}
            unit={swap ? '张' : amount ? quote : asset}
            change={(qty) => change({ qty })}
          />
        )}
        <div className="row">
          <small>最新价</small>
          <span>
            {c.last || '—'} {quote}
          </span>
        </div>
        {swap &&
          (['mark', 'index'] as const).map((feed) => (
            <div className="row" key={feed}>
              <small>{feeds[feed]}</small>
              <span>
                {c[feed] || '—'} {quote}
              </span>
            </div>
          ))}
        {protect.form && (
          <ProtectionForm
            {...protect.form}
            trigger
            update={(value) => {
              report('');
              protect.form?.update(value);
            }}
          />
        )}
        <button
          className={'submit ' + (d.buy ? 'buyAct' : 'sellAct')}
          disabled={!order || busy || !!protect.error}
          onClick={() => void submit()}
        >
          {busy ? '提交中…' : action + ' · ' + kinds[kind]}
        </button>
        <div role="status">
          {notice ||
            error ||
            protect.error ||
            (sliced
              ? kind === 'twap'
                ? '分批尝试成交，未成交部分自动撤回。'
                : '按盘口分档挂单，成交后补量。'
              : chasing
                ? kind === 'trigger'
                  ? '触发后启动追逐限价。'
                  : '只挂单，跟随同侧最优价。'
                : d.resting
                  ? '止盈立即挂单，止损触发时撤销未成交部分。'
                  : kind === 'oco'
                    ? '任一条件触发后，另一侧失效。'
                    : '触发后生成普通委托。')}
        </div>
      </fieldset>
    </section>
  );
}

const states: Row = {
  live: '当前策略',
  effective: '已触发',
  canceled: '已撤销',
  order_failed: '触发失败',
};
function label(kind: Kind, key: string) {
  if (key === 'effective') {
    if (slicing(kind)) return '已完成';
    if (kind === 'chase') return '已成交';
  }
  if (key === 'order_failed' && slicing(kind)) return '执行失败';
  return states[key];
}

function description(r: Row) {
  if (slicing(r.ordType)) return sliceSummary(r, sizeUnit(r));
  if (r.ordType === 'chase') return chaseSummary(r) + (r.actualPx ? ' · 委托价 ' + r.actualPx : '');
  if (r.advanceOrdType === 'chase')
    return feeds[r.triggerPxType as Feed] + ' ' + r.triggerPx + ' → ' + chaseSummary(r);
  if (r.ordType === 'move_order_stop')
    return (
      (r.callbackRatio
        ? Number((Number(r.callbackRatio) * 100).toFixed(6)) + '%'
        : r.callbackSpread) +
      ' 回撤 · ' +
      (r.moveTriggerPx || '等待激活')
    );
  const leg = (name: string, source: string, level: string, px: string) =>
    name + ' ' + feeds[source as Feed] + ' ' + level + ' → ' + (px === '-1' ? '市价' : px);
  if (r.ordType === 'trigger') return leg('触发', r.triggerPxType, r.triggerPx, r.ordPx);
  return [
    r.tpTriggerPx && leg('止盈', r.tpTriggerPxType, r.tpTriggerPx, r.tpOrdPx),
    r.slTriggerPx && leg('止损', r.slTriggerPxType, r.slTriggerPx, r.slOrdPx),
  ]
    .filter(Boolean)
    .join('  /  ');
}
function RecentChild({ r, epoch }: { r: Row; epoch: number }) {
  const { data, error } = useSnapshot<Row>(
    'trade/order?instId=' + encodeURIComponent(r.instId) + '&ordId=' + encodeURIComponent(r.ordId),
    epoch,
  );
  const child = data?.[0];
  const status: Row = {
    live: '挂单中',
    filled: '全部成交',
    partially_filled: '部分成交',
    canceled: '已撤销',
  };
  return (
    <small>
      {error ||
        (child
          ? status[child.state] +
            ' · 已成交 ' +
            child.accFillSz +
            ' ' +
            (r.instType === 'SWAP' ? '张' : r.instId.split('-')[0]) +
            ' · 均价 ' +
            (child.avgPx || '—')
          : '查询中…')}
    </small>
  );
}
function Edit({
  row,
  market,
  busy,
  submit,
  cancel,
}: {
  row: Row;
  market: Row;
  busy: boolean;
  submit: (body: object) => void;
  cancel: () => void;
}) {
  const [editing, set] = useState(() => chaseValues(row));
  const original = chaseValues(row);
  const chase = nestedChase(row);
  const fields: Row = {
    triggerPx: '触发价',
    ordPx: '委托价',
    tpTriggerPx: '止盈价',
    tpOrdPx: '止盈委托价',
    slTriggerPx: '止损价',
    slOrdPx: '止损委托价',
    ...(chase && Number(chase.chaseVal) > 0 ? { chaseVal: '追价间距' } : {}),
    ...(chase?.maxChaseVal ? { maxChaseVal: '最大追价' } : {}),
    ...(linkedId(row.linkedOrd, 'ordId') ? {} : { sz: '数量' }),
  };
  const cover = attachments(row.attachAlgoOrds, true);
  const [pending, update] = useState(cover);
  const edits = protectionChanges(
    cover,
    pending,
    {
      instrument: market,
      buy: row.side === 'buy',
      qty: editing.sz,
      price: editing.ordPx === '-1' ? editing.triggerPx : editing.ordPx,
    },
    true,
  );
  const changes = edits.error ? undefined : amendments(row, editing, market, edits.attachAlgoOrds);
  return (
    <fieldset disabled={busy} className="amend-strategy">
      {Object.keys(fields)
        .filter((k) => original[k] && original[k] !== '-1')
        .map((k) => (
          <Field
            key={k}
            name={'新' + fields[k]}
            unit={
              k === 'sz'
                ? sizeUnit(row)
                : (k === 'chaseVal' && chase?.chaseType === 'ratio') ||
                    (k === 'maxChaseVal' && chase?.maxChaseType === 'ratio')
                  ? '%'
                  : row.instId.split('-')[1]
            }
            value={editing[k]}
            change={(v) => set({ ...editing, [k]: v })}
          />
        ))}
      {!!cover.length && (
        <EditProtection
          original={cover}
          rows={pending}
          change={update}
          quote={row.instId.split('-')[1]}
        />
      )}
      {edits.error && (
        <small role="alert" className="neg">
          {edits.error}
        </small>
      )}
      <button disabled={!changes} onClick={() => changes && submit(changes)}>
        确认修改
      </button>
      <button onClick={cancel}>放弃</button>
    </fieldset>
  );
}
export function StrategyActivity({
  kind,
  market,
  epoch,
  refresh,
  status,
}: {
  kind: Kind;
  market: Row;
  epoch: number;
  refresh: () => void;
  status: string;
}) {
  const [filter, select] = useState('live');
  const [notice, report] = useState('');
  const [active, open] = useState('');
  const [busy, lock] = useState(false);
  const [pages, move] = useState<string[]>([]);
  const live = filter === 'live';
  const paired = kind === 'oco' && market.instId.endsWith('-SWAP');
  const title = paired ? '止盈止损与 OCO' : kinds[kind];
  const path =
    (live ? 'trade/orders-algo-pending?' : 'trade/orders-algo-history?state=' + filter + '&') +
    'ordType=' +
    (paired ? 'conditional,oco' : kind) +
    '&instId=' +
    encodeURIComponent(market.instId) +
    '&limit=20' +
    (pages.length ? '&after=' + pages.at(-1) : '');
  const { data, error } = useSnapshot<Row>(path, epoch);
  async function act(edit: boolean, body: object) {
    if (busy) return;
    lock(true);
    report('');
    try {
      const [result] = await api(edit ? 'trade/amend-algos' : 'trade/cancel-algos', body);
      report((edit ? '已修改' : '已撤销') + ' · 策略单 ' + result.algoId);
      open('');
    } catch (e) {
      report(message(e));
    } finally {
      lock(false);
      refresh();
    }
  }
  return (
    <section className="activity strategies">
      <nav>
        <strong>{title}</strong>
        {Object.keys(states).map((k) => (
          <button
            disabled={busy}
            key={k}
            onClick={() => {
              select(k);
              open('');
              report('');
              move([]);
            }}
            className={k === filter ? 'pick' : ''}
          >
            {label(kind, k)}
          </button>
        ))}
        <button onClick={refresh}>刷新 · {status}</button>
      </nav>
      <div role="status">{notice || error}</div>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              {[
                '时间',
                '策略单号',
                '方向',
                '数量',
                slicing(kind) ? '策略参数' : '触发条件 → 委托价',
                '执行结果',
                '操作',
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data?.map((r) => (
              <StrategyLine
                key={r.algoId}
                {...{ r, market, busy, active, open, live, act, epoch }}
              />
            ))}
          </tbody>
        </table>
        {!data?.length && !error && (
          <div className="empty">
            {data ? '暂无' + (live ? '进行中' : label(kind, filter)) + '的' + title : '读取策略中…'}
          </div>
        )}
      </div>
      {(pages.length > 0 || data?.length === 20) && (
        <div className="tools">
          <button disabled={!pages.length} onClick={() => move(pages.slice(0, -1))}>
            上一页
          </button>
          <button
            disabled={data?.length !== 20}
            onClick={() => data && move([...pages, data[data.length - 1].algoId])}
          >
            下一页
          </button>
        </div>
      )}
    </section>
  );
}
function StrategyLine({
  r,
  market,
  busy,
  active,
  open,
  live,
  act,
  epoch,
}: {
  r: Row;
  epoch: number;
  market: Row;
  busy: boolean;
  active: string;
  open: (id: string) => void;
  live: boolean;
  act: (edit: boolean, body: object) => Promise<void>;
}) {
  const show = active === r.algoId;
  const sliced = slicing(r.ordType);
  const adjustable =
    market.state !== 'post_only' && !sliced && !['move_order_stop', 'chase'].includes(r.ordType);
  const spawned = spawnId(r);
  const cover = attachments(r.attachAlgoOrds, true);
  const action = r.actualSide === 'tp' ? '止盈' : r.actualSide === 'sl' ? '止损' : '';
  return (
    <>
      <tr>
        <td>{clock(r.uTime)}</td>
        <td>{r.algoId}</td>
        <td className={r.side === 'buy' ? 'pos' : 'neg'}>
          {r.side === 'buy' ? '买入' : '卖出'}{' '}
          {r.posSide === 'long' ? '多仓' : r.posSide === 'short' ? '空仓' : ''}
        </td>
        <td>
          {r.closeFraction ? '全部' : r.sz + ' ' + sizeUnit(r)}
          {sliced ? (
            <small className="child-size">
              已成交 {r.actualSz || '0'} {sizeUnit(r)}
              {r.actualPx && ' · 均价 ' + r.actualPx}
            </small>
          ) : (
            r.actualSz &&
            r.actualSz !== r.sz && (
              <small className="child-size">
                实际委托 {r.actualSz} {sizeUnit(r)}
              </small>
            )
          )}
        </td>
        <td>
          {description(r)}
          {linkedId(r.linkedOrd, 'ordId') && (
            <small className="child-size">关联限价止盈 {linkedId(r.linkedOrd, 'ordId')}</small>
          )}
          {cover.length > 0 && <ProtectionSummary rows={cover} />}
        </td>
        <td>
          {sliced ? (
            <>
              {sliceStatus(r)}
              {r.failCode && ' · ' + r.failCode}
              {r.ordId && <small className="child-size">最近子单 {r.ordId}</small>}
            </>
          ) : (
            r.failCode ||
            (spawned && '追逐策略单 ' + spawned) ||
            (r.ordId
              ? (action ? action + ' · ' : '') + '子单 ' + r.ordId
              : live
                ? '等待触发'
                : '已撤销')
          )}
        </td>
        <td>
          {live ? (
            <>
              <button
                disabled={busy}
                onClick={() => void act(false, [{ instId: r.instId, algoId: r.algoId }])}
              >
                撤单
              </button>
              {!adjustable && r.ordId && (
                <button onClick={() => open(show ? '' : r.algoId)}>
                  {show ? '收起' : '查子单'}
                </button>
              )}
              {adjustable && (
                <button disabled={busy} onClick={() => open(show ? '' : r.algoId)}>
                  {show ? '收起' : '修改'}
                </button>
              )}
            </>
          ) : (
            r.ordId && (
              <button onClick={() => open(show ? '' : r.algoId)}>{show ? '收起' : '查子单'}</button>
            )
          )}
        </td>
      </tr>
      {show && ((live && adjustable) || r.ordId) && (
        <tr>
          <td colSpan={7}>
            {live && adjustable ? (
              <Edit
                key={r.uTime}
                row={r}
                market={market}
                busy={busy}
                submit={(body) => void act(true, body)}
                cancel={() => open('')}
              />
            ) : (
              <RecentChild r={r} epoch={epoch} />
            )}
          </td>
        </tr>
      )}
    </>
  );
}
