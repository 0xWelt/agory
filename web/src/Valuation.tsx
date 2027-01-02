import { useState } from 'react';
import { clock, useSnapshot } from './market';

type ValueRow = {
  totalBal: string;
  details: { trading: string; funding: string };
  ts: string;
};
type Unit = 'USDT' | 'BTC';

export function ValueSummary({
  value,
  unit,
  error,
}: {
  value?: ValueRow;
  unit: Unit;
  error?: string;
}) {
  const fields = [
    ['总资产估值', value?.totalBal],
    ['交易账户', value?.details.trading],
    ['资金账户', value?.details.funding],
  ];
  return (
    <>
      <dl>
        {fields.map(([label, amount]) => (
          <div key={label}>
            <dt>
              {label} <small>({unit})</small>
            </dt>
            <dd>{amount || '—'}</dd>
          </div>
        ))}
      </dl>
      <small role="status">
        {error ||
          (value
            ? (value.totalBal ? '估值时间 ' : '缺少有效行情 · ') + clock(value.ts)
            : '估值中…')}
      </small>
    </>
  );
}

function Summary({ unit, revision }: { unit: Unit; revision: number }) {
  const result = useSnapshot<ValueRow>('asset/asset-valuation?ccy=' + unit, revision);
  return <ValueSummary unit={unit} value={result.data?.[0]} error={result.error} />;
}

export function Valuation({ revision }: { revision: number }) {
  const [unit, choose] = useState<Unit>('USDT');
  return (
    <section className="wallet-value" aria-label="两账户估值">
      <Summary key={unit} unit={unit} revision={revision} />
      <div role="group" aria-label="估值单位">
        {(['USDT', 'BTC'] as const).map((ccy) => (
          <button key={ccy} aria-pressed={unit === ccy} onClick={() => choose(ccy)}>
            {ccy}
          </button>
        ))}
      </div>
    </section>
  );
}
