import { useRef, useState } from 'react';
import { ApiError, message, useSnapshot, type Row } from './market';
import { memberName, listPath, type Member } from './membersApi';
import { allowGroup, eligibleTarget, groupOrder, sendGroup, sourceLimit } from './groupApi';
import { amountIssue, walletPath } from './transfers';
import { positive } from './orders';

type Props = { user: string; source: Member; refresh: () => void; lock: (v: boolean) => void };
type WalletProps = {
  title: string;
  account: string;
  wallet: string;
  set: (value: string) => void;
  value?: string;
  balance?: string;
  ccy: string;
};
function Wallet({ title, account, wallet, set, value, balance, ccy }: WalletProps) {
  return (
    <div>
      <label className="field">
        {account}
        <select aria-label={title} value={wallet} onChange={(e) => set(e.target.value)}>
          <option value="18">交易账户</option>
          <option value="6">资金账户</option>
        </select>
      </label>
      <small>
        余额 {balance ?? '—'} · 可转 {value ?? '—'} {ccy}
      </small>
    </div>
  );
}

function useWallet(member: string, kind: string, ccy: string, revision: number) {
  const state = useSnapshot<Row>(member ? walletPath(member, kind, false) : '', revision);
  const trading = useSnapshot<{ details: Row[] }>(
    member && kind === '18'
      ? 'account/subaccount/balances?subAcct=' + encodeURIComponent(member)
      : '',
    revision,
  );
  const money = kind === '18' ? trading.data?.[0]?.details : state.data;
  const balance = money
    ? (money.find((row) => row.ccy === ccy)?.[kind === '18' ? 'cashBal' : 'bal'] ?? '0')
    : undefined;
  return { balance, data: state.data, error: state.error || trading.error };
}

export function GroupTransfer({ user, source, lock, refresh }: Props) {
  const name = source.subAcct;
  const [other, setOther] = useState(''),
    [target, select] = useState(''),
    [revision, bump] = useState(0);
  const [from, setFrom] = useState('18'),
    [to, setTo] = useState('18'),
    [ccy, choose] = useState('USDT');
  const [amount, edit] = useState(''),
    [busy, wait] = useState(false),
    [uncertain, hold] = useState(false);
  const [note, report] = useState(''),
    [error, show] = useState('');
  const active = useRef(false);
  const directory = useSnapshot<Member>(
    target && name !== target ? listPath(target, 'true') : '',
    revision,
  );
  const verified = eligibleTarget(name, target, directory.data);
  const sender = useWallet(name, from, ccy, revision);
  const receiver = useWallet(verified ? target : '', to, ccy, revision);
  const coins = [...new Set(['USDT', ccy, ...(sender.data ?? []).map((row) => row.ccy)])];
  const max = sourceLimit(sender.data, from, ccy),
    incoming = sourceLimit(receiver.data, to, ccy);
  const issue =
    amountIssue(amount, max) ||
    (sender.balance === undefined || receiver.balance === undefined ? '等待双方余额。' : '');
  const targetError =
    target === name
      ? '请选择另一子账户。'
      : directory.error || (directory.data && !verified ? '未找到正常的同组成员。' : '');
  function reload() {
    bump((n) => n + 1);
  }
  function reset() {
    show('');
    report('');
    edit('');
  }
  function block(value: boolean) {
    active.current = value;
    wait(value);
    lock(value);
  }
  async function permission() {
    if (active.current || uncertain) return;
    const allow = !source.canTransOut;
    if (!window.confirm((allow ? '允许' : '禁止') + name + ' 主动向同组其他成员划转？')) return;
    block(true);
    reset();
    try {
      await allowGroup(user, name, allow);
      report(name + (allow ? ' 已开启组内转出' : ' 已关闭组内转出'));
    } catch (failure) {
      show(message(failure));
    } finally {
      block(false);
      refresh();
    }
  }
  async function submit() {
    if (active.current || uncertain || issue || !verified || incoming === undefined) return;
    const order = groupOrder(name, target, from, to, ccy, amount);
    const title =
      name +
      (from === '18' ? ' 交易' : ' 资金') +
      ' → ' +
      target +
      (to === '18' ? ' 交易' : ' 资金') +
      ' · ' +
      order.amt +
      ' ' +
      ccy;
    if (!window.confirm('确认代划 ' + title + '？')) return;
    block(true);
    reset();
    let pending = false;
    try {
      const id = await sendGroup(user, order);
      report(title + ' · 划转编号 ' + id);
    } catch (failure) {
      if (failure instanceof ApiError) show(message(failure));
      else {
        pending = true;
        hold(true);
        show('代划结果待核对 · ' + title + '。请检查双方余额，避免重复提交。');
      }
    } finally {
      active.current = false;
      wait(false);
      lock(pending);
      reload();
    }
  }
  return (
    <section className="member-detail">
      <div className="row">
        <h2>{name} · 组内划转</h2>
        <button disabled={busy} onClick={reload}>
          刷新双方余额
        </button>
      </div>
      <fieldset disabled={busy || uncertain}>
        <div className="row">
          <small>组内转出权限仅影响该成员主动发起的划转，主账户可独立代划。</small>
          <button onClick={() => void permission()}>
            {source.canTransOut ? '关闭组内转出' : '开启组内转出'}
          </button>
        </div>
        <form
          className="member-filter"
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy && !uncertain) {
              reset();
              select(other);
              reload();
            }
          }}
        >
          <label className="field">
            转入成员
            <input
              aria-label="组内收款成员"
              required
              pattern={memberName}
              placeholder="输入完整成员名"
              value={other}
              onChange={(e) => {
                reset();
                setOther(e.target.value);
                select('');
              }}
            />
          </label>
          <button>核对成员</button>
        </form>
        {targetError && <p role="alert">{targetError}</p>}
        {target && !targetError && !directory.data && <p>正在核对成员…</p>}
        {verified && (
          <div className="member-send">
            <Wallet
              account={name}
              title="组内转出钱包"
              wallet={from}
              value={max}
              balance={sender.balance}
              ccy={ccy}
              set={(v) => {
                setFrom(v);
                reset();
              }}
            />
            <Wallet
              account={target}
              title="组内转入钱包"
              wallet={to}
              value={incoming}
              balance={receiver.balance}
              ccy={ccy}
              set={(v) => {
                setTo(v);
                reset();
              }}
            />
            <div className="wallet-input row">
              <select
                aria-label="代划币种"
                value={ccy}
                onChange={(e) => {
                  choose(e.target.value);
                  reset();
                }}
              >
                {coins.map((code) => (
                  <option key={code}>{code}</option>
                ))}
              </select>
              <label className="field">
                数量
                <input
                  aria-label="代划数量"
                  value={amount}
                  placeholder="0"
                  maxLength={40}
                  inputMode="decimal"
                  onChange={(e) => {
                    reset();
                    edit(e.target.value);
                  }}
                />
              </label>
              <button
                disabled={!max || !positive(max)}
                onClick={() => {
                  reset();
                  edit(max ?? '');
                }}
              >
                全部
              </button>
            </div>
            <button
              className="wallet-submit"
              disabled={!!issue || incoming === undefined}
              onClick={() => void submit()}
            >
              由主账户代划
            </button>
          </div>
        )}
        {(sender.error || receiver.error || (amount && issue)) && (
          <div role="alert">{sender.error || receiver.error || issue}</div>
        )}
      </fieldset>
      <div role="alert">{error}</div>
      <div role="status">{note}</div>
      {uncertain && (
        <button
          onClick={() => {
            hold(false);
            lock(false);
            reset();
          }}
        >
          已核对双方账户
        </button>
      )}
    </section>
  );
}
