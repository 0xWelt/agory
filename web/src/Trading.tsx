import { useState } from 'react';
import { api, number, message, product, useSnapshot, type Row } from './market';
import { aligned, kinds, payload, positive, size } from './orders';

export type Props = {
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
  instrument: m,
  qty,
  setQty,
  balances,
  refresh,
  price,
  setPrice,
  kind,
  setKind,
}: Props) {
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
  const validQty = budget ? aligned(qty, '0.00000001') : aligned(qty, m.lotSz, m.minSz);
  const valid = validQty && (market || aligned(price, m.tickSz));
  async function submit() {
    if (!valid || busy) return;
    lock(true);
    report('');
    try {
      const [r] = await api('trade/order', payload(m.instId, side, kind, price, qty));
      report('委托已提交 · ' + r.ordId);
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
                direction(s);
                setQty('');
                report('');
              }}
            >
              {s === 'buy' ? '买入' : '卖出'}
            </button>
          ))}
        </div>
        <div className="tools kinds">
          {Object.entries(kinds).map(([k, name]) => (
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
              disabled={!positive(available) || (buy && !market && !positive(price))}
              onClick={() =>
                setQty(
                  size(available, buy && !market ? price : '1', budget ? '0.00000001' : m.lotSz, n),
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
          {!valid ? '—' : budget ? qty : market ? '按成交价结算' : number(+price * +qty)} {quote}
        </div>
        <button
          className={'submit ' + side + 'Act'}
          disabled={!valid || !balances}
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
              : notice}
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
    'uTime ordId instId side ordType px sz accFillSz avgPx state',
  ],
  ['成交明细', 'trade/fills', 'ts instId side fillPx fillSz fee feeCcy ordId'],
  ['资金流水', 'account/bills', 'ts ccy type balChg bal instId billId'],
  ['资产', '', 'ccy availBal frozenBal cashBal'],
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
  availBal: '可用',
  frozenBal: '冻结',
  cashBal: '总额',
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
  if (key === 'type')
    return (
      (
        {
          deposit: '入金',
          reserve: '委托冻结',
          release: '解冻',
          trade: '现货成交',
          swap_trade: '永续成交',
          funding: '资金费',
          adjust_margin: '调整保证金',
          leverage: '调整杠杆',
          liquidation: '强平',
          margin_loss: '保证金扣减',
          bankruptcy: '保险补偿',
          transfer: '划转',
        } as Row
      )[r.notes] ||
      r.notes ||
      v
    );
  if (key === 'ordType') return kinds[v] || v;
  if (key === 'state') return states[v] || v;
  if (key === 'sz' && r.tgtCcy === 'quote_ccy') return v + ' ' + r.instId.split('-')[1];
  return v;
}
function Actions({
  instrument,
  r,
  refresh,
  report,
}: {
  instrument: Row;
  r: Row;
  refresh: () => void;
  report: (s: string) => void;
}) {
  const [edit, set] = useState(false),
    [px, price] = useState(r.px),
    [sz, quantity] = useState(r.sz),
    [busy, lock] = useState(false);
  async function change(amend: boolean) {
    lock(true);
    report('');
    try {
      await api(amend ? 'trade/amend-order' : 'trade/cancel-order', {
        instId: r.instId,
        ordId: r.ordId,
        ...(amend ? { newPx: px, newSz: sz } : {}),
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
      {edit ? (
        <>
          <input aria-label="新价格" value={px} onChange={(e) => price(e.target.value)} />
          <input aria-label="新总数量" value={sz} onChange={(e) => quantity(e.target.value)} />
          <button
            disabled={
              r.instId === instrument.instId
                ? !aligned(px, instrument.tickSz) ||
                  !aligned(sz, instrument.lotSz, instrument.minSz)
                : !positive(px) || !positive(sz)
            }
            onClick={() => void change(true)}
          >
            确认
          </button>
          <button onClick={() => set(false)}>取消</button>
        </>
      ) : (
        <>
          <button
            onClick={() => {
              price(r.px);
              quantity(r.sz);
              set(true);
            }}
          >
            改单
          </button>
          <button onClick={() => void change(false)}>撤单</button>
        </>
      )}
    </fieldset>
  );
}
export function Activity({
  instrument,
  epoch,
  balances,
  refresh,
  error,
}: {
  instrument: Row;
  epoch: number;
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
    epoch,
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
      <div role="status">{notice}</div>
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
              {!tab && <th>操作</th>}
            </tr>
          </thead>
          <tbody>
            {data?.map((r, i) => (
              <tr key={r.billId || r.ordId || r.tradeId || r.ccy || i}>
                {keys.map((k) => (
                  <td key={k}>{cell(r, k)}</td>
                ))}
                {!tab && (
                  <td>
                    <Actions instrument={instrument} r={r} refresh={refresh} report={report} />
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
    </section>
  );
}
