import { useState } from 'react';
import { changeBalance, draft, issue, limits, type Direction, type Receipt } from './demo';
import type { Row } from './market';

export function DemoBalance({
  user,
  balances,
  refresh,
  ready,
}: {
  user: string;
  balances?: Row[];
  refresh: () => void;
  ready: boolean;
}) {
  const [type, select] = useState<Direction>('increase');
  const [values, set] = useState<Row>({});
  const [receipt, show] = useState<Receipt>();
  const [error, warn] = useState('');
  const [busy, wait] = useState(false);
  const adding = type === 'increase';
  const action = adding ? '增加' : '减少';
  const order = draft(type, values, balances);
  const valid = typeof order !== 'string' && order.adjustments.length > 0;
  function clear() {
    warn('');
    show(undefined);
  }
  async function submit() {
    if (!valid || !ready || busy) return;
    wait(true);
    clear();
    try {
      show(await changeBalance(order));
      set({});
    } catch (error) {
      warn(issue(error));
      set({});
    } finally {
      refresh();
      wait(false);
    }
  }
  return (
    <details className="archives">
      <summary>调整模拟余额</summary>
      <fieldset disabled={busy}>
        <div className="archive-filters">
          <b>{user} · 交易账户</b>
          <div role="group" aria-label="调整方向" className="archive-options">
            {(['increase', 'reduce'] as const).map((value) => (
              <button
                aria-pressed={type === value}
                key={value}
                onClick={() => {
                  if (value !== type) {
                    select(value);
                    set({});
                    clear();
                  }
                }}
              >
                {value === 'increase' ? '增加' : '减少'}
              </button>
            ))}
          </div>
          <small>每天可增加 3 次 · UTC 零点重置 · 多币种同时提交计 1 次，减少不计次</small>
        </div>
        <div className="demo-grid">
          {Object.entries(limits).map(([ccy, cap]) => {
            const free =
              balances?.find((row) => row.ccy === ccy)?.availBal || (balances ? '0' : '—');
            return (
              <label key={ccy}>
                <span>{ccy}</span>
                <small>{adding ? '上限 ' + cap : '可用 ' + free}</small>
                <input
                  aria-label={action + ' ' + ccy}
                  inputMode="decimal"
                  autoComplete="off"
                  placeholder="留空跳过"
                  value={values[ccy] || ''}
                  onChange={(e) => {
                    clear();
                    set({ ...values, [ccy]: e.target.value.trim() });
                  }}
                />
              </label>
            );
          })}
        </div>
        <div className="archive-filters">
          <button
            className="archive-submit"
            disabled={!valid || !ready}
            onClick={() => void submit()}
          >
            {busy ? '提交中…' : '确认' + action}
          </button>
          {!ready ? (
            <small>等待交易账户确认</small>
          ) : typeof order === 'string' ? (
            <span role="alert">{order}</span>
          ) : (
            valid && (
              <span>
                {action} {order.adjustments.map((item) => item.amt + ' ' + item.ccy).join('、')}
              </span>
            )
          )}
        </div>
      </fieldset>
      {error && <div role="alert">{error}</div>}
      {receipt && (
        <div className="archive-status" role="status">
          <b>已{action}</b>
          {receipt.details.map((row) => (
            <span key={row.ccy}>
              {row.ccy} {adding ? '+' : '−'}
              {row.amt} · 余额 {row.bal}
            </span>
          ))}
          <small>
            本次回执剩余增加次数 {receipt.remainCnt} / {receipt.totalCnt}
          </small>
        </div>
      )}
    </details>
  );
}
