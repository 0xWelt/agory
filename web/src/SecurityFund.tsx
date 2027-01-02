import { useState } from 'react';
import { useSnapshot } from './market';

type Movement = { ts: string; ccy: string; type: string; amt: string; balance: string };
type Fund = { total: string; instFamily: string; instType: string; details: Movement[] };

const reasons: Record<string, string> = {
  liquidation_balance_deposit: '强平结余',
  bankruptcy_loss: '穿仓损失',
  rebalance: '准备金调拨',
};

function utc(ts: string) {
  const t = new Date(Number(ts));
  return ts && Number.isFinite(t.valueOf()) ? t.toISOString().slice(0, 16).replace('T', ' ') : '—';
}

export function FundMovements({ rows }: { rows: Movement[] }) {
  if (!rows.length) return <div className="empty">近 30 天暂无匹配的变动</div>;
  return (
    <div className="scroll">
      <table aria-label="风险准备金变动">
        <thead>
          <tr>
            {['结算时间 (UTC)', '变动类型', '币种', '变动金额', '该合约族日终余额'].map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={[r.ts, r.type, r.ccy].join('-')}>
              <td>{utc(r.ts)}</td>
              <td>{reasons[r.type] || r.type || '—'}</td>
              <td>{r.ccy || '—'}</td>
              <td className={+r.amt > 0 ? 'pos' : +r.amt < 0 ? 'neg' : ''}>
                {+r.amt > 0 ? '+' : ''}
                {r.amt || '—'}
              </td>
              <td>{r.balance || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SecurityFund({ id }: { id: string }) {
  const family = id.replace(/-SWAP$/, '');
  const [revision, refresh] = useState(0);
  const [kind, choose] = useState('');
  const snap = useSnapshot<Fund>(
    'public/insurance-fund?instType=SWAP&instFamily=' + encodeURIComponent(family),
    revision,
  );
  const fund = snap.data?.find((r) => r.instType === 'SWAP' && r.instFamily === family);
  const error = snap.error || (snap.data && !fund ? '未收到该合约族的准备金数据' : '');
  // Three movement types over 30 daily settlements fit within the single
  // documented 100-row response. Keep the API's full closing balances.
  const rows = fund?.details.filter((r) => !kind || r.type === kind);
  return (
    <section className="fund-panel" aria-label="风险准备金">
      <div className="fund-heading">
        <div>
          <small>全平台准备金 (USD)</small>
          <b>{fund?.total || '—'}</b>
        </div>
        <div>
          <small>合约族</small>
          <b>{family}</b>
        </div>
        <div className="fund-actions">
          <span>近 30 天</span>
          <select aria-label="准备金变动类型" value={kind} onChange={(e) => choose(e.target.value)}>
            <option value="">全部变动</option>
            {Object.entries(reasons).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <button type="button" onClick={() => refresh((v) => v + 1)}>
            刷新准备金
          </button>
        </div>
      </div>
      {error ? (
        <div role="alert">{error}</div>
      ) : rows ? (
        <FundMovements rows={rows} />
      ) : (
        <div className="empty">加载准备金…</div>
      )}
    </section>
  );
}
