import { useRef, useState } from 'react';
import { ApiError, message, useSnapshot, type Row } from './market';
import { positive, scaled } from './orders';
import {
  amountIssue,
  ReceiptMismatch,
  resolveTransfer,
  transfer,
  type Transfer,
} from './transfers';

function Bills({ ccy, revision }: { ccy: string; revision: number }) {
  const [archive, setArchive] = useState(false);
  const [pages, setPages] = useState<string[]>([]);
  const head = pages.at(-1);
  const path =
    'asset/bills' +
    (archive ? '-history' : '') +
    '?ccy=' +
    encodeURIComponent(ccy) +
    (archive ? '&pagingType=2&limit=21' + (head ? '&after=' + encodeURIComponent(head) : '') : '');
  const bills = useSnapshot<Row>(path, revision);
  const visible = archive ? bills.data?.slice(0, 20) : bills.data;
  const last = visible?.at(-1)?.billId;
  return (
    <section className="wallet-bills" aria-label="资金账户账单">
      <div className="row">
        <b>{ccy} 资金账单</b>
        <nav aria-label="资金账单范围">
          {['近一个月', '全部历史'].map((label, i) => (
            <button
              key={label}
              className={archive === !!i ? 'pick' : ''}
              aria-pressed={archive === !!i}
              onClick={() => {
                setArchive(!!i);
                setPages([]);
              }}
            >
              {label}
            </button>
          ))}
        </nav>
      </div>
      <small>{archive ? '历史账单每 30 秒更新一次' : '最近 100 条 · 更多记录见全部历史'}</small>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>方向</th>
              <th>变动</th>
              <th>余额</th>
              <th>账单号</th>
              <th>客户端编号</th>
            </tr>
          </thead>
          <tbody>
            {visible?.map((row) => (
              <tr key={row.billId}>
                <td>{new Date(+row.ts).toLocaleString('zh-CN', { hour12: false })}</td>
                <td>
                  {row.type === '130' ? '交易转入' : row.type === '131' ? '转入交易' : row.type}
                </td>
                <td className={row.balChg.startsWith('-') ? 'neg' : 'pos'}>{row.balChg}</td>
                <td>{row.bal}</td>
                <td>{row.billId}</td>
                <td>{row.clientId || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!bills.data?.length && (
          <div className="empty">{bills.error || (bills.data ? '暂无资金账单' : '加载中…')}</div>
        )}
      </div>
      {archive && (
        <div className="row">
          <button disabled={!pages.length} onClick={() => setPages(pages.slice(0, -1))}>
            上一页
          </button>
          <small>第 {pages.length + 1} 页</small>
          <button
            disabled={!last || bills.data?.length !== 21}
            onClick={() => last && setPages([...pages, last])}
          >
            下一页
          </button>
        </div>
      )}
    </section>
  );
}

type Props = { active: boolean; revision: number; refresh: () => void };
export function Funding({ active, revision, refresh }: Props) {
  const trade = useSnapshot<Row>(active ? 'account/max-withdrawal' : '', revision);
  const funds = useSnapshot<Row>(active ? 'asset/balances' : '', revision);
  const [currency, choose] = useState('USDT');
  const [outward, change] = useState(true);
  const [amount, edit] = useState('');
  const [busy, lock] = useState(false);
  const [pending, keep] = useState<Transfer>();
  const [retry, offer] = useState(false);
  const [note, report] = useState('');
  const running = useRef(false);
  if (!active) return null;
  const codes = [
    ...new Set([
      'USDT',
      currency,
      ...[...(funds.data || []), ...(trade.data || [])].map((r) => r.ccy),
    ]),
  ];
  const trading = trade.data ? trade.data.find((r) => r.ccy === currency)?.maxWd || '0' : undefined;
  const funding = funds.data
    ? funds.data.find((r) => r.ccy === currency)?.availBal || '0'
    : undefined;
  const available = outward ? trading : funding;
  const problem = amountIssue(amount, available);
  const sending = busy || !!pending;
  function reset() {
    edit('');
    report('');
  }
  async function submit(send: boolean) {
    if (running.current || (!pending && (!send || problem))) return;
    const order = pending || transfer(currency, amount, outward);
    running.current = true;
    lock(true);
    keep(order);
    offer(false);
    report('正在核对划转结果…');
    try {
      const receipt = await resolveTransfer(order, send);
      if (receipt.state === 'missing') {
        offer(true);
        report('暂未查到回执。可重新查询或按原编号重试。');
      } else if (receipt.state === 'pending') report('划转处理中，请稍后查询。');
      else {
        keep(undefined);
        if (receipt.state === 'success') {
          edit('');
          report('划转成功 · ' + order.amt + ' ' + order.ccy + ' · 划转编号 ' + receipt.transId);
        } else report(receipt.issue || '划转失败。');
        refresh();
      }
    } catch (error) {
      const detail =
        error instanceof ApiError || error instanceof ReceiptMismatch
          ? message(error)
          : '暂未收到确认，请查询原回执。';
      report('划转待核对 · ' + detail);
    } finally {
      running.current = false;
      lock(false);
    }
  }
  return (
    <div className="funding-panel">
      <section aria-label="账户间划转">
        <fieldset disabled={sending}>
          <div className="row">
            <b>{outward ? '交易账户' : '资金账户'}</b>
            <button
              aria-label="切换划转方向"
              onClick={() => {
                change(!outward);
                reset();
              }}
            >
              <span aria-hidden="true">⇄</span>
            </button>
            <b>{outward ? '资金账户' : '交易账户'}</b>
          </div>
          <div className="row wallet-currency">
            <select
              aria-label="划转币种"
              value={currency}
              onChange={(e) => {
                choose(e.target.value);
                reset();
              }}
            >
              {codes.map((ccy) => (
                <option key={ccy}>{ccy}</option>
              ))}
            </select>
            <div>
              <small>可划转 {available ?? '—'}</small>
              <small>目标可划转 {(outward ? funding : trading) ?? '—'}</small>
            </div>
          </div>
          <div className="row wallet-input">
            <label className="field">
              数量
              <input
                aria-label="划转数量"
                inputMode="decimal"
                placeholder="0"
                maxLength={40}
                value={amount}
                onChange={(e) => {
                  edit(e.target.value);
                  report('');
                }}
              />
            </label>
            <button
              disabled={!available || !positive(available)}
              onClick={() => {
                edit(available || '');
                report('');
              }}
            >
              全部
            </button>
          </div>
          {!pending && amount && problem && <p role="alert">{problem}</p>}
          <button className="wallet-submit" disabled={!!problem} onClick={() => void submit(true)}>
            {outward ? '划入资金账户' : '划入交易账户'}
            {!problem && ' · ' + scaled(amount, 0) + ' ' + currency}
          </button>
        </fieldset>
        {(trade.error || funds.error) && <p role="alert">{trade.error || funds.error}</p>}
        <p role="status">{note}</p>
        {pending && (
          <>
            <small>客户端编号 {pending.clientId}</small>
            <div className="row">
              <button disabled={busy} onClick={() => void submit(false)}>
                查询回执
              </button>
              {retry && (
                <button disabled={busy} onClick={() => void submit(true)}>
                  按原编号重试
                </button>
              )}
            </div>
          </>
        )}
      </section>
      <Bills key={currency} ccy={currency} revision={revision} />
    </div>
  );
}
