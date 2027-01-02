import { useRef, useState } from 'react';
import { ApiError, message, useSnapshot } from './market';
import { MoveEditor } from './MoveEditor';
import { nameFor, lookup, matches, sendMove, type Request, type MoveRecord } from './moves';

export function MoveTable({ rows }: { rows: MoveRecord[] }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {[
              '时间',
              '账户',
              '合约 / 持仓编号',
              '方向',
              '张数',
              '成交价',
              '目标模式',
              '移仓编号 / 客户编号',
              '状态',
            ].map((title) => (
              <th key={title}>{title}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) =>
            row.legs.map(({ from, to }, i) => (
              <tr key={row.blockTdId + '/' + i}>
                <td>{new Date(+row.ts).toLocaleString('zh-CN', { hour12: false })}</td>
                <td>
                  {nameFor(row.fromAcct)} → {nameFor(row.toAcct)}
                </td>
                <td>
                  {from.instId}
                  <br />
                  <small>{from.posId}</small>
                </td>
                <td>
                  {from.side === 'sell' ? '卖' : '买'} → {to.side === 'sell' ? '卖' : '买'}
                </td>
                <td>{from.sz}</td>
                <td>{from.px || '—'}</td>
                <td>
                  {to.tdMode === 'isolated' ? '逐仓' : '全仓'} ·{' '}
                  {to.posSide === 'net' ? '净仓' : to.posSide === 'long' ? '多' : '空'}
                </td>
                <td>
                  {row.blockTdId}
                  <br />
                  <small>{row.clientId}</small>
                </td>
                <td>{row.state === 'filled' ? '已成交' : '处理中'}</td>
              </tr>
            )),
          )}
        </tbody>
      </table>
      {!rows.length && <p className="empty">暂无移仓记录</p>}
    </div>
  );
}

type Props = { user: string; trade: boolean; close: () => void };

export function PositionMoves({ user, trade, close }: Props) {
  const [revision, bump] = useState(0);
  const refresh = () => bump((v) => v + 1);
  const [generation, clear] = useState(0);
  const [query, setQuery] = useState(lookup('', 'clientId'));
  const [issue, show] = useState('');
  const [note, report] = useState('');
  const [pending, hold] = useState<Request>();
  const [busy, lock] = useState(false);
  const active = useRef(false);
  const history = useSnapshot<MoveRecord>(
    pending ? lookup(pending.clientId, 'clientId') : query,
    revision,
  );
  const found =
    pending && history.data?.length === 1 && matches(pending, history.data[0])
      ? history.data[0]
      : undefined;
  function done(row: MoveRecord) {
    report(
      '移仓成功 · ' +
        row.legs.length +
        ' 笔 · 移仓编号 ' +
        row.blockTdId +
        ' · 客户编号 ' +
        row.clientId,
    );
    hold(undefined);
    clear((v) => v + 1);
    setQuery(lookup('', 'clientId'));
    refresh();
  }
  async function send(order: Request) {
    if (!trade || active.current || pending) return;
    active.current = true;
    lock(true);
    report('');
    show('');
    try {
      done(await sendMove(user, order));
    } catch (error) {
      if (error instanceof ApiError) show(message(error));
      else {
        hold(order);
        refresh();
      }
    } finally {
      active.current = false;
      lock(false);
    }
  }
  return (
    <section className="manage members moves">
      <div className="row">
        <div>
          <h1>组内移仓</h1>
          <small>
            {user} · {trade ? '读取与交易' : '只读'} · USDT 永续
          </small>
        </div>
        <button disabled={busy} onClick={close}>
          返回子账户
        </button>
      </div>
      {trade && (
        <MoveEditor
          key={'editor-' + generation}
          revision={revision}
          onEdit={() => show('')}
          disabled={busy || !!pending}
          refresh={refresh}
          send={(order) => void send(order)}
        />
      )}
      <p className="pos" role="status">
        {busy ? '正在核对移仓…' : note}
      </p>
      {issue && <p role="alert">{issue}</p>}
      {pending && (
        <div className="row" role="status">
          <span>回执待核对 · 客户编号 {pending.clientId}</span>
          {found ? (
            <button onClick={() => done(found)}>确认已成交 · {found.blockTdId}</button>
          ) : (
            <button onClick={refresh}>查询原移仓</button>
          )}
        </div>
      )}
      <h2>近三天移仓 · 最近 100 条</h2>
      {!pending && (
        <form
          className="member-filter"
          key={'query-' + generation}
          onSubmit={(e) => {
            e.preventDefault();
            const fields = new FormData(e.currentTarget);
            const value = fields.get('value'),
              field = fields.get('field');
            if (typeof value !== 'string' || (field !== 'clientId' && field !== 'blockTdId'))
              return;
            setQuery(lookup(value.trim(), field));
            refresh();
          }}
        >
          <select name="field" aria-label="移仓查询方式">
            <option value="clientId">客户编号</option>
            <option value="blockTdId">移仓编号</option>
          </select>
          <label className="field">
            <input name="value" aria-label="移仓查询编号" placeholder="留空查询全部" />
          </label>
          <button disabled={busy}>查询移仓</button>
        </form>
      )}
      {history.error && <p role="alert">{history.error}</p>}
      {history.data ? <MoveTable rows={history.data} /> : !history.error && <p>正在读取历史…</p>}
    </section>
  );
}
