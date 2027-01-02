import { useState } from 'react';
import { Funding } from './Funding';
import { BillArchive } from './ArchivePanels';
import { DemoBalance } from './DemoBalance';
import { Valuation } from './Valuation';
import { linkedId } from './strategies';
import { useExecution, type LiveRules } from './execution';
import { Execution } from './ExecutionControls';
import { EditProtection, ProtectionSummary, ProtectionForm } from './Attached';
import { attachments, protectionChanges, useProtection } from './protection';
import { api, number, message, product, useSnapshot, type Epoch, type Row } from './market';
import {
  aboveAmount,
  cappedSize,
  aligned,
  billLabel,
  canAmend,
  kinds,
  swapKinds,
  payload,
  positive,
  size,
  tradeFee,
  takerAccess,
  type TradeFees,
} from './orders';

export type Props = LiveRules & {
  products?: Row[];
  instrument: Row;
  qty: string;
  setQty: (v: string) => void;
  balances?: Row[];
  refresh: () => void;
  price: string;
  setPrice: (p: string) => void;
  kind: string;
  setKind: (k: string) => void;
};
export function Ticket({
  products,
  instrument: m,
  qty,
  setQty,
  balances,
  refresh,
  price,
  setPrice,
  kind,
  setKind,
  band,
  accountStp,
  quoteFee,
  collecting = false,
}: Props & { quoteFee: boolean; collecting?: boolean }) {
  const [side, direction] = useState('buy'),
    [notice, report] = useState(''),
    [busy, lock] = useState(false);
  const buy = side === 'buy',
    market = kind === 'market',
    budget = market && buy;
  const [base, quote] = m.instId.split('-'),
    currency = buy ? quote : base;
  const funds = balances?.find((r) => r.ccy === currency);
  const available = funds?.availBal ?? (balances ? '0' : '');
  const fees = useSnapshot<TradeFees>(
    quoteFee && buy ? 'account/trade-fee?instType=SPOT&instId=' + encodeURIComponent(m.instId) : '',
    0,
  );
  const rate = quoteFee && buy ? tradeFee(fees.data?.[0], m.groupId, false, kind) : '0';
  const validQty = budget ? aligned(qty, '0.00000001') : aligned(qty, m.lotSz, m.minSz);
  const options = useExecution({ kind, price, buy, band, accountStp, swap: false });
  const cap = market ? m.maxMktAmt : m.maxLmtAmt;
  // A base-sized market sell has no known quote proceeds before execution.
  const over = (!market || budget) && aboveAmount(cap, qty, budget ? '1' : options.effective);
  const valid =
    !over &&
    (!collecting || kind === 'limit') &&
    !options.conflict &&
    validQty &&
    (market || aligned(price, m.tickSz));
  const lot = budget ? '0.00000001' : m.lotSz;
  const basis = buy && !market ? options.effective : '1';
  const full = rate === undefined ? '' : size(available, basis, lot, 100, '1', rate);
  const bounded = cappedSize(full, cap, budget ? '1' : market ? '' : options.effective, lot);
  const protect = useProtection({
    instrument: m,
    buy,
    price: market ? '' : options.effective,
    qty,
  });
  async function submit() {
    if (!valid || busy || protect.error) return;
    lock(true);
    report('');
    try {
      const [r] = await api('trade/order', {
        ...payload(m.instId, side, kind, price, qty),
        ...takerAccess(products, m.instId, kind),
        ...options.fields,
        ...protect.request,
      });
      report('委托已提交 · ' + r.ordId);
      protect.reset();
      if (options.beyond && options.prefs.adjust) setPrice('');
      options.reset();
      setQty('');
    } catch (e) {
      report(message(e));
    } finally {
      lock(false);
      refresh();
    }
  }
  return (
    <section className="box ticket">
      <fieldset disabled={busy} onChangeCapture={() => report('')}>
        <div className="seg">
          {['buy', 'sell'].map((s) => (
            <button
              key={s}
              className={s === side ? s + 'Act' : ''}
              onClick={() => {
                options.reset();
                direction(s);
                protect.reset();
                setQty('');
                report('');
              }}
            >
              {s === 'buy' ? '买入' : '卖出'}
            </button>
          ))}
        </div>
        <div className="tools kinds">
          {Object.entries(kinds)
            .filter(([k]) => !collecting || k === 'limit')
            .map(([k, name]) => (
              <button
                className={kind === k ? 'on' : ''}
                key={k}
                title={
                  (
                    {
                      post_only: '只作为挂单方成交',
                      ioc: '立即成交并撤销剩余',
                      fok: '立即全部成交或撤销',
                    } as Record<string, string>
                  )[k]
                }
                onClick={() => {
                  options.reset();
                  setKind(k);
                  setQty('');
                  report('');
                }}
              >
                {name}
              </button>
            ))}
        </div>
        <label className="field">
          价格
          <input
            aria-label="价格"
            inputMode="decimal"
            disabled={market}
            placeholder={market ? '最优市价' : m.tickSz}
            value={market ? '' : price}
            onChange={(e) => setPrice(e.target.value)}
          />
          <span className="sz">{quote}</span>
        </label>
        <label className="field">
          {budget ? '金额' : '数量'}
          <input
            aria-label={budget ? '金额' : '数量'}
            inputMode="decimal"
            placeholder={budget ? '0' : m.minSz}
            value={qty}
            onChange={(e) => setQty(e.target.value)}
          />
          <span className="sz">{budget ? quote : base}</span>
        </label>
        <div className="percent">
          {[25, 50, 75, 100].map((n) => (
            <button
              key={n}
              disabled={!positive(bounded) || (!market && positive(cap) && !positive(price))}
              onClick={() =>
                setQty(
                  bounded === full
                    ? size(available, basis, lot, n, '1', rate)
                    : size(bounded, '1', lot, n),
                )
              }
            >
              {n}%
            </button>
          ))}
        </div>
        <div className="row">
          <small>可用</small>
          {available || '—'} {currency}
        </div>
        <div className="row">
          <small>冻结</small>
          {funds?.frozenBal ?? (balances ? '0' : '—')} {currency}
        </div>
        <div className="row">
          <small>委托金额</small>
          {!valid
            ? '—'
            : budget
              ? qty
              : market
                ? '按成交价结算'
                : number(+options.effective * +qty)}{' '}
          {quote}
        </div>
        {quoteFee && buy && (
          <div className="row">
            <small>预留手续费率</small>
            {rate === undefined ? fees.error || '读取中…' : number(+rate * 100) + '% · ' + quote}
          </div>
        )}
        {positive(cap) && <small className={over ? 'neg' : ''}>单笔上限 {cap} USD</small>}
        <Execution state={options} unit={quote} />
        {protect.form && <ProtectionForm {...protect.form} />}
        <button
          className={'submit ' + side + 'Act'}
          disabled={!valid || !balances || !!protect.error}
          onClick={() => void submit()}
        >
          {busy ? '提交中…' : (buy ? '买入 ' : '卖出 ') + base}
        </button>
        <div role="status" id="msg">
          {price && !market && !aligned(price, m.tickSz)
            ? '价格须为 ' + m.tickSz + ' 的整数倍'
            : qty && !validQty
              ? budget
                ? '请输入有效的买入金额'
                : '请检查最小数量和数量步长'
              : over
                ? '委托金额超过单笔上限'
                : protect.error || notice}
        </div>
        <small>
          点盘口填价 · 价格步长 {m.tickSz} {quote}
          <br />
          最小数量 {m.minSz} {base} · 步长 {m.lotSz}
        </small>
      </fieldset>
    </section>
  );
}

const tabs = [
  ['当前委托', 'trade/orders-pending', 'cTime ordId instId side ordType px sz accFillSz state'],
  [
    '历史委托',
    'trade/orders-history',
    'uTime ordId instId side ordType px sz accFillSz avgPx state cancelSource',
  ],
  ['成交明细', 'trade/fills', 'ts instId side fillPx fillSz fee feeCcy ordId'],
  ['资金流水', 'account/bills', 'ts ccy type balChg posBalChg bal instId billId'],
  ['资产', '', 'ccy availBal frozenBal cashBal eq eqUsd upl isoUpl'],
  ['资金划转', '', ''],
];
const labels: Row = {
  cTime: '委托时间',
  uTime: '更新时间',
  ts: '时间',
  instId: '交易对',
  posSide: '持仓方向',
  side: '方向',
  ordType: '类型',
  px: '价格',
  sz: '委托量',
  accFillSz: '已成交',
  state: '状态',
  cancelSource: '撤单原因',
  avgPx: '成交均价',
  fillPx: '成交价',
  fillSz: '成交量',
  fee: '手续费',
  feeCcy: '费用币种',
  ordId: '订单号',
  ccy: '币种',
  type: '类型',
  balChg: '变动',
  bal: '余额',
  billId: '流水号',
  posBalChg: '仓位余额变动',
  availBal: '可用',
  frozenBal: '冻结',
  cashBal: '现金余额',
  eq: '币种权益',
  eqUsd: '折合权益 (USD)',
  upl: '未实现盈亏',
  isoUpl: '逐仓未实现盈亏',
};
const cancelReasons: Row = {
  '0': '系统撤单',
  '1': '用户撤单',
  '3': '保证金风控',
  '13': 'FOK 未全成',
  '14': 'IOC 撤余',
  '15': '价格超限',
  '17': '已平仓',
  '20': '定时撤单',
  '27': '价格保护',
  '31': '只挂单会吃单',
  '32': '自成交保护',
  '33': '成交笔数超限',
  '36': '关联止损已触发',
  '37': '关联止损已取消',
};
const states: Row = {
  live: '挂单中',
  partially_filled: '部分成交',
  filled: '全部成交',
  canceled: '已撤销',
};
function cell(r: Row, key: string) {
  const v = r[key];
  if (!v) return '—';
  if (['cTime', 'uTime', 'ts'].includes(key))
    return new Date(+v).toLocaleString('zh-CN', { hour12: false });
  if (key === 'posSide') return v === 'net' ? '净仓' : v === 'long' ? '多' : '空';
  if (key === 'side')
    return <span className={v === 'buy' ? 'pos' : 'neg'}>{v === 'buy' ? '买入' : '卖出'}</span>;
  if (key === 'type') return billLabel(v, r.subType);
  if (key === 'cancelSource') return cancelReasons[v] || r.cancelSourceReason || v;
  if (key === 'ordType' && r.isTpLimit === 'true') {
    const id = linkedId(r.linkedAlgoOrd, 'algoId');
    return <>限价止盈{id && <small className="child-size">关联止损 {id}</small>}</>;
  }
  if (key === 'ordType') return swapKinds[v] || v;
  if (key === 'state') return states[v] || v;
  if (key === 'sz' && r.tgtCcy === 'quote_ccy') return v + ' ' + r.instId.split('-')[1];
  return v;
}
function Actions({
  products,
  instrument,
  r,
  refresh,
  report,
}: {
  products?: Row[];
  instrument: Row;
  r: Row;
  refresh: () => void;
  report: (s: string) => void;
}) {
  const [adjust, allow] = useState(false);
  const [edit, set] = useState(false),
    [px, price] = useState(r.px),
    [sz, quantity] = useState(r.sz),
    [busy, lock] = useState(false);
  const original = attachments(r.attachAlgoOrds);
  const [pending, update] = useState<Row[]>([]);
  const local = r.instId === instrument.instId;
  const editable = canAmend(r, local ? instrument : products?.find((p) => p.instId === r.instId));
  const { error, attachAlgoOrds } =
    edit && local && original.length
      ? protectionChanges(original, pending, {
          instrument,
          qty: sz,
          buy: r.side === 'buy',
          price: px,
        })
      : {};
  const changes = {
    ...(px !== r.px ? { newPx: px, ...(adjust ? { pxAmendType: '1' } : {}) } : {}),
    ...(sz !== r.sz ? { newSz: sz } : {}),
    ...(attachAlgoOrds ? { attachAlgoOrds } : {}),
  };
  const invalid =
    !Object.keys(changes).length ||
    !!error ||
    (local
      ? !aligned(px, instrument.tickSz) || !aligned(sz, instrument.lotSz, instrument.minSz)
      : !positive(px) || !positive(sz));
  async function change(amend: boolean) {
    if (busy || (amend && (!editable || invalid))) return;
    lock(true);
    report('');
    try {
      if (amend && !products?.some((p) => p.instId === r.instId)) {
        report('尚未取得该交易对权限，请稍后再试。');
        return;
      }
      await api(amend ? 'trade/amend-order' : 'trade/cancel-order', {
        instId: r.instId,
        ordId: r.ordId,
        ...(amend ? { ...changes, ...takerAccess(products, r.instId, r.ordType) } : {}),
      });
      set(false);
      report(amend ? '改单已提交' : '撤单已提交');
    } catch (e) {
      report(message(e));
    } finally {
      lock(false);
      refresh();
    }
  }
  return (
    <fieldset disabled={busy}>
      {edit && editable ? (
        <>
          <input aria-label="新价格" value={px} onChange={(e) => price(e.target.value)} />
          <input aria-label="新总数量" value={sz} onChange={(e) => quantity(e.target.value)} />
          {px !== r.px && (
            <label className="adjust-edit">
              <input type="checkbox" checked={adjust} onChange={(e) => allow(e.target.checked)} />
              超限时允许调价
            </label>
          )}
          {local && pending.length > 0 && (
            <EditProtection
              original={original}
              rows={pending}
              change={update}
              quote={r.instId.split('-')[1]}
            />
          )}
          {error && (
            <div className="neg" role="alert">
              {error}
            </div>
          )}
          <button disabled={invalid} onClick={() => void change(true)}>
            确认
          </button>
          <button onClick={() => set(false)}>取消</button>
        </>
      ) : (
        <>
          {editable && (
            <button
              onClick={() => {
                allow(false);
                price(r.px);
                quantity(r.sz);
                update(original);
                set(true);
              }}
            >
              改单
            </button>
          )}
          <button onClick={() => void change(false)}>撤单</button>
        </>
      )}
    </fieldset>
  );
}
export function Activity({
  user,
  confirmed,
  products,
  instrument,
  epoch,
  balances,
  refresh,
  error,
}: {
  user: string;
  confirmed: boolean;
  products?: Row[];
  instrument: Row;
  epoch: Epoch;
  balances?: Row[];
  refresh: () => void;
  error?: string;
}) {
  const [tab, select] = useState(0),
    [notice, report] = useState('');
  const swap = instrument.instId.endsWith('-SWAP');
  const [name, path, fields] = tabs[tab];
  const history = useSnapshot<Row>(
    path
      ? path + (path.startsWith('trade/') ? '?instType=' + (swap ? 'SWAP' : product.instType) : '')
      : '',
    path === 'account/bills' ? epoch('account', 'orders', 'positions') : epoch('orders'),
  );
  const data = path ? history.data : balances;
  const keys = (swap ? fields.replace('instId side', 'instId posSide side') : fields).split(' ');
  return (
    <section className="activity">
      <nav>
        {tabs.map(([label], i) => (
          <button
            key={label}
            className={tab === i ? 'pick' : ''}
            onClick={() => {
              select(i);
              report('');
            }}
          >
            {label}
          </button>
        ))}
        <button onClick={refresh} aria-label="刷新">
          ↻
        </button>
      </nav>
      {(name === '资产' || name === '资金划转') && (
        <Valuation revision={epoch('account', 'orders', 'positions')} />
      )}
      <Funding
        active={name === '资金划转'}
        refresh={refresh}
        revision={epoch('account', 'orders', 'positions')}
      />
      <div role="status">{notice}</div>
      {path === 'account/bills' && <BillArchive />}
      {name === '资产' &&
        (import.meta.env.MODE === 'demo' ||
          (typeof document !== 'undefined' &&
            document.body.hasAttribute('data-demo-adjustments'))) && (
          <DemoBalance ready={confirmed} user={user} balances={balances} refresh={refresh} />
        )}
      {name !== '资金划转' && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {keys.map((k) => (
                  <th key={k}>
                    {labels[k]}
                    {swap && ['sz', 'fillSz', 'accFillSz'].includes(k) ? ' (张)' : ''}
                  </th>
                ))}
                {tab < 2 && <th>附带策略</th>}
                {!tab && <th>操作</th>}
              </tr>
            </thead>
            <tbody>
              {data?.map((r, i) => (
                <tr key={r.billId || r.ordId || r.tradeId || r.ccy || i}>
                  {keys.map((k) => (
                    <td key={k}>{cell(r, k)}</td>
                  ))}
                  {tab < 2 && (
                    <td>
                      <ProtectionSummary rows={attachments(r.attachAlgoOrds)} />
                    </td>
                  )}
                  {!tab && (
                    <td>
                      <Actions
                        products={products}
                        key={r.uTime}
                        instrument={instrument}
                        r={r}
                        refresh={refresh}
                        report={report}
                      />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {!data?.length && (
            <div className="empty">
              {(path ? history.error : error) || (data ? '暂无' + name : '加载中…')}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
