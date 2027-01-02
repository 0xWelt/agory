import { blocked, leveragePreview, useEstimate, type Projection } from './leveragePreview';

type Props = {
  id: string;
  mode: string;
  side: string;
  current?: string;
  value: string;
  edit: (value: string) => void;
  epoch: number;
  apply: () => void;
};

export function Leverage({ id, mode, side, current, value, edit, epoch, apply }: Props) {
  const path = current ? leveragePreview(id, mode, side, value) : '';
  const estimate = useEstimate<Projection>(path, epoch, 460);
  const row = estimate.data?.[0];
  const warning = estimate.error || blocked(row, value);
  const leg = side === 'net' ? '' : side === 'long' ? '多仓' : '空仓';
  return (
    <>
      <div className="row leverage">
        <small>
          {mode === 'isolated' ? leg : '全仓'}杠杆 {current ? current + '×' : '—'}
        </small>
        <input
          aria-label="新杠杆倍数"
          inputMode="decimal"
          placeholder="0.01–100"
          value={value}
          onChange={(e) => edit(e.target.value)}
        />
        <button disabled={!row || !!warning} onClick={apply}>
          设置
        </button>
      </div>
      {value && (
        <div className="lever-estimate" role="status">
          {warning
            ? warning
            : row && (
                <>
                  <div className="row">
                    <small>{leg}预估所需保证金</small>
                    {row.estMgn} USDT
                  </div>
                  <div className="row">
                    <small>预估强平价</small>
                    {row.estLiqPx ? row.estLiqPx + ' USDT' : '—'}
                  </div>
                  <div className="row">
                    <small>{leg}预估可开</small>
                    {row.estMaxAmt} 张
                  </div>
                  {row.estAvailTrans && (
                    <div className="row">
                      <small>预估可转出</small>
                      {row.estAvailTrans} USDT
                    </div>
                  )}
                  <div className="row">
                    <small>档位杠杆范围</small>
                    {row.minLever}–{row.maxLever}×
                  </div>
                </>
              )}
        </div>
      )}
    </>
  );
}
