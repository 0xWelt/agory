import { useState, useRef } from 'react';
import { api, message, useSnapshot, type Row } from './market';
import { memberWrite } from './membersApi';
import {
  amountIssue,
  resolveTransfer,
  walletPath,
  betweenWallets,
  type Transfer,
} from './transfers';
import { positive, scaled } from './orders';

type Props = {
  user: string;
  name: string;
  canMove: boolean;
  revision: number;
  refresh: () => void;
  lock: (flag: boolean) => void;
};
type Funds = ReturnType<typeof useSnapshot<Row>>;
function Balances({
  name,
  revision,
  limits,
  wallet,
}: Pick<Props, 'name' | 'revision'> & { limits: Funds; wallet: Funds }) {
  const q = '?subAcct=' + encodeURIComponent(name);
  const trade = useSnapshot<{ details: Row[] }>('account/subaccount/balances' + q, revision);
  const error = trade.error || wallet.error || limits.error;
  const balances = trade.data?.[0]?.details;
  if (error) return <p role="alert">{error}</p>;
  if (!balances || !wallet.data || !limits.data) return <p>读取余额中…</p>;
  const codes = [...new Set([...balances, ...wallet.data].map((r) => r.ccy))].sort();
  if (!codes.length) return <p className="empty">子账户暂无资产</p>;
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>币种</th>
            <th>交易余额</th>
            <th>冻结</th>
            <th>交易可转</th>
            <th>资金可转</th>
          </tr>
        </thead>
        <tbody>
          {codes.map((ccy) => {
            const balance = balances.find((r) => r.ccy === ccy);
            return (
              <tr key={ccy}>
                <td>{ccy}</td>
                <td>{balance?.cashBal ?? '0'}</td>
                <td>{balance?.frozenBal ?? '0'}</td>
                <td>{limits.data?.find((r) => r.ccy === ccy)?.maxWd ?? '0'}</td>
                <td>{wallet.data?.find((r) => r.ccy === ccy)?.availBal ?? '0'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Move({
  user,
  name,
  revision,
  refresh,
  lock,
  limits,
  wallet,
}: Props & { limits: Funds; wallet: Funds }) {
  const [out, setOut] = useState(true);
  const [from, setFrom] = useState('18'),
    [to, setTo] = useState('18'),
    [ccy, choose] = useState('USDT');
  const [amt, edit] = useState(''),
    [note, show] = useState(''),
    [busy, wait] = useState(false);
  const [pending, keep] = useState<Transfer>(),
    [retry, retryable] = useState(false);
  const active = useRef(false);
  const source = out ? user : name,
    target = out ? name : user;
  const parent = useSnapshot<Row>(out ? walletPath(name, from, true) : '', revision);
  const funds = out ? parent : from === '18' ? limits : wallet;
  const coins = [...new Set(['USDT', ccy, ...(funds.data ?? []).map((row) => row.ccy)])];
  const max = funds.data
    ? (funds.data.find((row) => row.ccy === ccy)?.[from === '18' ? 'maxWd' : 'availBal'] ?? '0')
    : undefined;
  const issue = amountIssue(amt, max);
  function clear() {
    edit('');
    show('');
  }
  async function settle(send: boolean) {
    if (active.current || (!pending && (!send || issue))) return;
    const order = pending ?? betweenWallets(name, out ? '1' : '2', from, to, ccy, amt);
    lock(true);
    active.current = true;
    wait(true);
    keep(order);
    retryable(false);
    show('正在核对回执…');
    try {
      const result = await resolveTransfer(order, send, (path, body) =>
        body ? memberWrite(user, path, body) : api(path),
      );
      if (result.state === 'pending' || result.state === 'missing') {
        retryable(result.state === 'missing');
        show(
          result.state === 'pending'
            ? '划转处理中，请稍后查询。'
            : '暂未查到记录，可重新查询或按原编号重试。',
        );
        return;
      }
      keep(undefined);
      lock(false);
      if (result.state === 'success') {
        edit('');
        show(
          source +
            ' → ' +
            target +
            ' · ' +
            order.amt +
            ' ' +
            order.ccy +
            ' · 划转成功 · 编号 ' +
            result.transId,
        );
      } else show(result.issue || '划转失败。');
      refresh();
    } catch (error) {
      show('划转待确认 · ' + message(error));
    } finally {
      active.current = false;
      wait(false);
    }
  }
  return (
    <section className="member-move">
      <fieldset disabled={busy || !!pending}>
        <div className="row">
          <div>
            <b>{source}</b>
            <select
              aria-label="转出钱包"
              value={from}
              onChange={(e) => {
                setFrom(e.target.value);
                clear();
              }}
            >
              <option value="18">交易账户</option>
              <option value="6">资金账户</option>
            </select>
          </div>
          <button
            aria-label="互换主子账户"
            onClick={() => {
              setOut(!out);
              setFrom(to);
              setTo(from);
              clear();
            }}
          >
            ⇄
          </button>
          <div>
            <b>{target}</b>
            <select
              aria-label="转入钱包"
              value={to}
              onChange={(e) => {
                setTo(e.target.value);
                clear();
              }}
            >
              <option value="18">交易账户</option>
              <option value="6">资金账户</option>
            </select>
          </div>
        </div>
        <div className="wallet-currency row">
          <select
            aria-label="主子划转币种"
            value={ccy}
            onChange={(e) => {
              choose(e.target.value);
              clear();
            }}
          >
            {coins.map((code) => (
              <option key={code}>{code}</option>
            ))}
          </select>
          <small>
            可划转 {max ?? '—'} {ccy}
          </small>
        </div>
        <div className="wallet-input row">
          <label className="field">
            数量
            <input
              aria-label="主子划转数量"
              value={amt}
              inputMode="decimal"
              maxLength={40}
              placeholder="0"
              onChange={(e) => {
                edit(e.target.value);
                show('');
              }}
            />
          </label>
          <button
            disabled={!max || !positive(max)}
            onClick={() => {
              edit(max ?? '');
              show('');
            }}
          >
            全部
          </button>
        </div>
        {(funds.error || (!pending && amt && issue)) && (
          <div role="alert">{funds.error || issue}</div>
        )}
        <button className="wallet-submit" disabled={!!issue} onClick={() => void settle(true)}>
          {'划至 ' + target + (!issue ? ' · ' + scaled(amt, 0) + ' ' + ccy : '')}
        </button>
      </fieldset>
      <p role="status">{note}</p>
      {pending && (
        <>
          <small>客户端编号 {pending.clientId}</small>
          <div className="row">
            <button disabled={busy} onClick={() => void settle(false)}>
              查询划转回执
            </button>
            {retry && (
              <button disabled={busy} onClick={() => void settle(true)}>
                按原编号重试
              </button>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export function MemberWallet(props: Props) {
  const { canMove, name, revision } = props;
  const history = useSnapshot<Row>(
    'asset/subaccount/bills?subAcct=' + encodeURIComponent(name) + '&limit=10',
    revision,
  );
  const limits = useSnapshot<Row>(walletPath(name, '18', false), revision);
  const wallet = useSnapshot<Row>(walletPath(name, '6', false), revision);
  return (
    <>
      <Balances name={name} revision={revision} limits={limits} wallet={wallet} />
      <div className={canMove ? 'funding-panel' : 'member-bills'}>
        {canMove && <Move {...props} limits={limits} wallet={wallet} />}
        <section className="wallet-bills">
          <h2>最近 10 笔主子划转</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>时间</th>
                  <th>方向</th>
                  <th>数量</th>
                  <th>币种</th>
                  <th>账单号</th>
                </tr>
              </thead>
              <tbody>
                {history.data?.map((row) => (
                  <tr key={row.billId}>
                    <td>{new Date(+row.ts).toLocaleString('zh-CN', { hour12: false })}</td>
                    <td>{row.type === '0' ? '主账户拨入' : '转回主账户'}</td>
                    <td>{row.amt}</td>
                    <td>{row.ccy}</td>
                    <td>{row.billId}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!history.data?.length && (
              <p className="empty">
                {history.error || (history.data ? '暂无主子划转' : '读取中…')}
              </p>
            )}
          </div>
        </section>
      </div>
    </>
  );
}
