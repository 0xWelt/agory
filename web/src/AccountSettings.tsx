import { useState } from 'react';
import { api, message, type Row } from './market';
import { checkResult, type Check } from './accountMode';

type Props = {
  config?: Row;
  error?: string;
  revision: number;
  busy: boolean;
  lock: (loading: boolean) => void;
  refresh: () => void;
};
export function AccountSettings({ config, error, revision, busy, lock, refresh }: Props) {
  const [open, show] = useState(false),
    [checkedAt, stamp] = useState(revision),
    [ready, confirm] = useState(''),
    [warning, report] = useState('');
  const level = config?.acctLv;
  const spot = level === '1';
  const target = spot ? '2' : '1';
  const current = spot ? '现货模式' : '合约模式';
  const next = spot ? '合约模式' : '现货模式';
  async function change(action: 'check' | 'switch' | 'fee', fee?: string) {
    if (busy || !level) return;
    lock(true);
    stamp(revision);
    confirm('');
    report('');
    try {
      if (action === 'check') {
        const [row] = await api<Check>('account/set-account-switch-precheck?acctLv=' + target);
        const reason = checkResult(row, level, target);
        if (reason) {
          report(reason);
          if (row?.curAcctLv !== level) refresh();
        } else confirm(target);
        return;
      }
      if (action === 'switch') await api('account/set-account-level', { acctLv: target });
      else await api('account/set-fee-type', { feeType: fee });
    } catch (e) {
      report(message(e));
    } finally {
      if (action !== 'check') refresh();
      lock(false);
    }
  }
  if (!config || !level)
    return (
      <div className="account-settings" role="status">
        {error || '读取账户设置…'} {error && <button onClick={refresh}>重试</button>}
      </div>
    );
  return (
    <section className="account-settings">
      <button
        className="row"
        aria-expanded={open}
        disabled={busy}
        onClick={() => {
          show(!open);
          confirm('');
          report('');
        }}
      >
        <span>账户设置</span>
        <b>
          {current} {open ? '▴' : '▾'}
        </b>
      </button>
      {open && (
        <fieldset disabled={busy}>
          {ready === target && checkedAt === revision ? (
            <>
              <small>{spot ? '切换后可交易现货和永续合约。' : '切换后只能进行现货交易。'}</small>
              <div className="row">
                <button onClick={() => confirm('')}>取消切换</button>
                <button className="on" onClick={() => void change('switch')}>
                  确认切换到{next}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className="row">
                <small>账户模式</small>
                <button className="on" onClick={() => void change('check')}>
                  切换到{next}
                </button>
              </div>
              {spot && (
                <div>
                  <div className="row">
                    <small>现货手续费</small>
                    <div className="seg">
                      {['所得币', '计价币'].map((label, i) => (
                        <button
                          key={label}
                          aria-pressed={config.feeType === String(i)}
                          disabled={config.feeType === String(i)}
                          onClick={() => void change('fee', String(i))}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  </div>
                  <small>
                    {config.feeType === '1'
                      ? '买入时另扣计价币，卖出时从所得中扣除。'
                      : '买入和卖出时，手续费均从所得中扣除。'}
                  </small>
                </div>
              )}
            </>
          )}
          {checkedAt === revision && warning && <div role="alert">{warning}</div>}
        </fieldset>
      )}
    </section>
  );
}
