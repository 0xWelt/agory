import { useState } from 'react';
import type { Credentials, KeyInfo } from './accountApi';
import { message, useSnapshot, type Row } from './market';
import { listPath, memberName, membersPath, memberWrite, type Member } from './membersApi';

type Gate = { access: KeyInfo; close: () => void };
export function Unlock({
  access,
  close,
  connect,
}: Gate & { connect: (input: Credentials) => Promise<void> }) {
  const [busy, wait] = useState(false),
    [error, report] = useState('');
  return (
    <section className="manage">
      <div className="row">
        <h1>连接子账户管理</h1>
        <button disabled={busy} onClick={close}>
          返回密钥页
        </button>
      </div>
      <form
        className="login"
        autoComplete="off"
        onSubmit={async (e) => {
          e.preventDefault();
          if (busy) return;
          const form = e.currentTarget;
          const fields = new FormData(form);
          const secretKey = fields.get('secret'),
            passphrase = fields.get('phrase');
          form.reset();
          if (typeof secretKey !== 'string' || typeof passphrase !== 'string') return;
          wait(true);
          report('');
          try {
            await connect({ apiKey: access.apiKey, secretKey, passphrase });
          } catch (failure) {
            report(message(failure));
          } finally {
            wait(false);
          }
        }}
      >
        <b>
          {access.label} · {access.trade ? '读取与交易' : '只读'}
        </b>
        <p>使用这把本地模拟密钥签名，离开页面后需重新连接。</p>
        <label className="field">
          Secret Key
          <input required type="password" name="secret" autoComplete="off" />
        </label>
        <label className="field">
          Passphrase
          <input required type="password" name="phrase" autoComplete="off" />
        </label>
        <div role="alert">{error}</div>
        <button disabled={busy} className="submit buyAct">
          连接子账户
        </button>
      </form>
    </section>
  );
}

function Balances({ name, revision }: { name: string; revision: number }) {
  const q = '?subAcct=' + encodeURIComponent(name);
  const trade = useSnapshot<{ details: Row[] }>('account/subaccount/balances' + q, revision);
  const wallet = useSnapshot<Row>('asset/subaccount/balances' + q, revision);
  const limits = useSnapshot<Row>('account/subaccount/max-withdrawal' + q, revision);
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

export function Members({ user, access, close }: Gate & { user: string }) {
  const [revision, bump] = useState(0),
    [filter, search] = useState(''),
    [status, choose] = useState('');
  const [pages, setPages] = useState<string[]>([]),
    [selected, select] = useState('');
  const [note, report] = useState(''),
    [error, show] = useState(''),
    [busy, wait] = useState(false);
  const listing = useSnapshot<Member>(listPath(filter, status, pages.at(-1)), revision);
  const current = listing.data?.find((row) => row.subAcct === selected);
  const last = listing.data?.at(-1)?.ts;
  const canCreate = access.trade && !!access.ip;
  function refresh() {
    bump((n) => n + 1);
  }
  function reset() {
    setPages([]);
    select('');
    report('');
    show('');
  }
  return (
    <section className="manage members">
      <div className="row">
        <div>
          <h1>子账户</h1>
          <small>
            {user} · {access.label} · {access.trade ? '读取与交易' : '只读'}
          </small>
        </div>
        <button disabled={busy} onClick={close}>
          断开并返回密钥页
        </button>
      </div>
      {canCreate ? (
        <form
          className="newkey"
          onSubmit={async (e) => {
            e.preventDefault();
            if (busy) return;
            const form = e.currentTarget,
              fields = new FormData(form);
            const name = fields.get('name'),
              label = fields.get('label');
            if (typeof name !== 'string' || typeof label !== 'string') return;
            wait(true);
            report('');
            show('');
            try {
              const [result] = await memberWrite(user, membersPath + 'create-subaccount', {
                subAcct: name,
                type: '1',
                ...(label ? { label } : {}),
              });
              if (result?.subAcct !== name) throw Error('请刷新列表核对创建结果。');
              form.reset();
              reset();
              search('');
              choose('');
              refresh();
              select(name);
              report('已创建 ' + name);
            } catch (failure) {
              show(message(failure));
            } finally {
              wait(false);
            }
          }}
        >
          <div>
            <label className="field">
              名称
              <input
                name="name"
                aria-label="新子账户名称"
                required
                pattern={memberName}
                maxLength={20}
                placeholder="6 至 20 位字母或数字"
              />
            </label>
            <label className="field">
              备注
              <input
                name="label"
                aria-label="子账户备注"
                minLength={6}
                maxLength={32}
                placeholder="选填，6 至 32 位"
              />
            </label>
          </div>
          <button className="submit buyAct" disabled={busy}>
            创建标准子账户
          </button>
        </form>
      ) : (
        <p>创建标准子账户需绑定 IP 的主账户交易密钥。</p>
      )}
      <div className="pos" role="status">
        {note}
      </div>
      <div role="alert">{error}</div>
      <form
        className="member-filter"
        key={filter}
        onSubmit={(e) => {
          e.preventDefault();
          const text = new FormData(e.currentTarget).get('filter');
          if (typeof text === 'string') {
            reset();
            search(text);
            refresh();
          }
        }}
      >
        <label className="field">
          名称
          <input
            name="filter"
            aria-label="筛选子账户"
            defaultValue={filter}
            placeholder="完整名称"
            pattern={memberName}
          />
        </label>
        <select
          aria-label="账户状态"
          value={status}
          onChange={(e) => {
            reset();
            choose(e.target.value);
          }}
        >
          <option value="">全部状态</option>
          <option value="true">正常</option>
          <option value="false">冻结</option>
        </select>
        <button>查询</button>
        <button
          type="button"
          onClick={(e) => {
            e.currentTarget.form?.reset();
            reset();
            search('');
            choose('');
            refresh();
          }}
        >
          重置
        </button>
      </form>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>子账户</th>
              <th>备注</th>
              <th>状态</th>
              <th>组内转出</th>
              <th>创建时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {listing.data?.map((row) => (
              <tr key={row.uid}>
                <td>{row.subAcct}</td>
                <td>{row.label || '—'}</td>
                <td>{row.enable ? '正常' : '冻结'}</td>
                <td>{row.canTransOut ? '允许' : '关闭'}</td>
                <td>{new Date(+row.ts).toLocaleString('zh-CN', { hour12: false })}</td>
                <td>
                  <button
                    disabled={!row.enable}
                    aria-expanded={selected === row.subAcct}
                    onClick={() => select(selected === row.subAcct ? '' : row.subAcct)}
                  >
                    {selected === row.subAcct ? '收起' : '查看余额'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!listing.data?.length && (
          <div className="empty">
            {listing.error || (listing.data ? '暂无符合条件的子账户' : '读取中…')}
          </div>
        )}
      </div>
      {(!!pages.length || listing.data?.length === 100) && (
        <div className="row">
          <button
            disabled={!pages.length}
            onClick={() => {
              select('');
              setPages(pages.slice(0, -1));
            }}
          >
            上一页
          </button>
          <button
            disabled={!last || listing.data?.length !== 100}
            onClick={() => {
              if (last) {
                select('');
                setPages([...pages, last]);
              }
            }}
          >
            下一页
          </button>
        </div>
      )}
      {current?.enable && (
        <section key={current.uid} className="member-detail">
          <div className="row">
            <h2>{current.subAcct} · 资产</h2>
            <button onClick={refresh}>刷新余额</button>
          </div>
          <Balances name={current.subAcct} revision={revision} />
        </section>
      )}
    </section>
  );
}
