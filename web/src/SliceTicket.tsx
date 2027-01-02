import { Field } from './Field';
import { launch, pace, periods, rules } from './slices';
import type { Draft } from './strategies';

type Props = {
  d: Draft;
  twap: boolean;
  quote: string;
  unit: string;
  change: (patch: Partial<Draft>) => void;
};
export function SliceTicket({ d, twap, quote, unit, change }: Props) {
  return (
    <div className="leg slice-ticket">
      {twap ? (
        <>
          <div className="tools">
            {[true, false].map((relative) => (
              <button
                key={String(relative)}
                className={d.relative === relative ? 'on' : ''}
                onClick={() => change({ relative, variance: '' })}
              >
                {relative ? '偏移比例' : '固定价差'}
              </button>
            ))}
          </div>
          <Field
            name="价格偏移"
            unit={d.relative ? '%' : quote}
            value={d.variance}
            hint={d.relative ? '0.01–1' : '≥ 0'}
            change={(variance) => change({ variance })}
          />
          <Field
            name="委托间隔"
            unit="秒"
            value={d.seconds}
            hint="正整数"
            change={(seconds) => change({ seconds })}
          />
        </>
      ) : (
        <>
          <div className="row">
            <span>挂单偏好</span>
            <select
              aria-label="挂单偏好"
              value={d.pace}
              onChange={(e) => change({ pace: e.target.value })}
            >
              {Object.entries(pace).map(([key, value]) => (
                <option key={key} value={key}>
                  {value}
                </option>
              ))}
            </select>
            <select
              aria-label="挂单档数"
              value={d.visible}
              onChange={(e) => change({ visible: e.target.value })}
            >
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={String(n)}>
                  {n} 档
                </option>
              ))}
            </select>
          </div>
          <div className="row">
            <span>启动条件</span>
            <select
              aria-label="启动条件"
              value={d.launch}
              onChange={(e) => change({ launch: e.target.value })}
            >
              {Object.entries(launch).map(([key, value]) => (
                <option key={key} value={key}>
                  {value}
                </option>
              ))}
            </select>
          </div>
          {d.launch === 'price' && (
            <Field
              name="启动价格"
              unit={quote}
              value={d.startPrice}
              change={(startPrice) => change({ startPrice })}
            />
          )}
          {d.launch === 'rsi' && (
            <>
              <div className="row">
                <span>RSI (14)</span>
                <select
                  aria-label="RSI 周期"
                  value={d.bar}
                  onChange={(e) => change({ bar: e.target.value })}
                >
                  {periods.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="RSI 条件"
                  value={d.rule}
                  onChange={(e) => change({ rule: e.target.value })}
                >
                  {Object.entries(rules).map(([key, value]) => (
                    <option key={key} value={key}>
                      {value}
                    </option>
                  ))}
                </select>
              </div>
              <Field
                name="RSI 阈值"
                unit=""
                hint="1–100"
                value={d.threshold}
                change={(threshold) => change({ threshold })}
              />
            </>
          )}
        </>
      )}
      <Field
        name={twap ? '平均单笔量' : '最小单笔量'}
        unit={unit}
        value={d.piece}
        change={(piece) => change({ piece })}
      />
      <Field
        name="策略限价"
        unit={quote}
        value={d.limit}
        change={(limit) => change({ limit })}
        hint="不限"
      />
    </div>
  );
}
