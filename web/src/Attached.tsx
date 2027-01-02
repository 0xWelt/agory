import { useState } from 'react';
import { Field } from './Field';
import { Prices } from './Strategy';
import { feeds, percentRatio, type Feed, type Leg } from './strategies';
import { modes, protection, splitLeg, type Protection } from './protection';
import type { Row } from './market';

export function ProtectionForm({
  value: p,
  update,
  instrument,
}: {
  value: Protection;
  update: (value: Protection) => void;
  instrument: Row;
}) {
  const swap = instrument.instId.endsWith('-SWAP');
  const quote = instrument.instId.split('-')[1];
  const change = (fields: Partial<Protection>) => update({ ...p, ...fields });
  const prices = (key: 'tp' | 'sl') => (
    <Prices
      name={key === 'tp' ? '止盈' : '止损'}
      value={p[key]}
      update={(value: Leg) => change({ [key]: value })}
      swap={swap}
      full={false}
      quote={quote}
    />
  );
  return (
    <div className="strategy protection">
      <div className="row strategy-head">
        <span>附带策略</span>
        <select
          aria-label="附带策略"
          value={p.mode}
          onChange={(e) => update({ ...protection(), mode: e.target.value as Protection['mode'] })}
        >
          {Object.entries(modes)
            .filter(([key]) => key !== 'split' || swap)
            .map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
        </select>
      </div>
      {p.mode === 'stops' && (
        <>
          {prices('tp')}
          {prices('sl')}
          <small>可单独填写。两侧同时设置时，任一触发即取消另一侧。</small>
        </>
      )}
      {p.mode === 'trailing' && (
        <>
          <div className="tools">
            {['回撤比例', '回撤价差'].map((v, i) => (
              <button
                key={v}
                className={p.percent === !i ? 'on' : ''}
                onClick={() => change({ percent: !i, distance: '' })}
              >
                {v}
              </button>
            ))}
          </div>
          <Field
            name="回撤幅度"
            unit={p.percent ? '%' : quote}
            value={p.distance}
            change={(distance) => change({ distance })}
          />
          <Field
            name="激活价"
            hint="跟随主单成交"
            unit={quote}
            value={p.active}
            change={(active) => change({ active })}
          />
        </>
      )}
      {p.mode === 'split' && (
        <>
          <div className="row">
            <strong>市价止盈</strong>
            <select
              aria-label="分批止盈参考价"
              value={p.tp.feed}
              onChange={(e) => change({ tp: { ...p.tp, feed: e.target.value as Feed } })}
            >
              {Object.entries(feeds).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </div>
          {p.levels.map((level, i) => {
            const set = (values: Partial<typeof level>) =>
              change({ levels: p.levels.map((l, j) => (i === j ? { ...l, ...values } : l)) });
            return (
              <div className="profit-level" key={i}>
                <div className="row">
                  <strong>第 {i + 1} 档</strong>
                  {p.levels.length > 2 && (
                    <button
                      aria-label={'移除第' + (i + 1) + '档'}
                      onClick={() => change({ levels: p.levels.filter((_, j) => i !== j) })}
                    >
                      移除
                    </button>
                  )}
                </div>
                <Field
                  name={'止盈价 ' + (i + 1)}
                  value={level.trigger}
                  unit={quote}
                  change={(trigger) => set({ trigger })}
                />
                <Field
                  name={'止盈张数 ' + (i + 1)}
                  value={level.size}
                  unit="张"
                  change={(size) => set({ size })}
                />
              </div>
            );
          })}
          {p.levels.length < 10 && (
            <button
              className="add-level"
              onClick={() => change({ levels: [...p.levels, splitLeg()] })}
            >
              ＋ 添加止盈档
            </button>
          )}
          {prices('sl')}
          <label className="check">
            <input
              type="checkbox"
              checked={p.breakEven}
              onChange={(e) => change({ breakEven: e.target.checked })}
            />
            首次止盈触发后，止损价移到主单成交均价
          </label>
          <small>分批止盈需主单全部成交才生效。</small>
        </>
      )}
    </div>
  );
}

const labels: Row = {
  tpTriggerPx: '止盈价',
  tpOrdPx: '止盈委托价',
  slTriggerPx: '止损价',
  slOrdPx: '止损委托价',
  sz: '止盈张数',
  callbackRatio: '回撤比例',
  callbackSpread: '回撤价差',
  activePx: '激活价',
};

export function ProtectionSummary({ rows }: { rows: Row[] }) {
  if (!rows.length) return <>—</>;
  const failed = rows.some((r) => r.failCode && r.failCode !== '0');
  return (
    <details className="attached-info">
      <summary className={failed ? 'neg' : ''}>
        {failed ? '未生效 · ' : ''}
        {rows.length > 1
          ? '分批止盈'
          : rows[0].callbackRatio || rows[0].callbackSpread
            ? '移动止损'
            : rows[0].tpTriggerPx && rows[0].slTriggerPx
              ? '止盈止损'
              : rows[0].tpTriggerPx
                ? '止盈'
                : '止损'}
      </summary>
      {rows.map((row) => (
        <div key={row.attachAlgoId}>
          <small>附带单号 {row.attachAlgoId}</small>
          {Object.entries(labels)
            .filter(([key]) => row[key])
            .map(([key, label]) => {
              const feed = feeds[row[key + 'Type'] as Feed];
              return (
                <div key={key}>
                  {label} {feed && '· ' + feed + ' '}
                  {row[key] === '-1'
                    ? '市价'
                    : key === 'callbackRatio'
                      ? Number((+row[key] * 100).toFixed(6)) + '%'
                      : row[key]}
                </div>
              );
            })}
          {row.amendPxOnTriggerType === '1' && <small>首次止盈触发后止损移至成交均价</small>}
          {row.failCode && row.failCode !== '0' && (
            <div className="neg">
              {row.failCode} {row.failReason}
            </div>
          )}
        </div>
      ))}
    </details>
  );
}

function RatioField({
  name,
  ratio,
  change,
}: {
  name: string;
  ratio: string;
  change: (ratio: string) => void;
}) {
  const [display, write] = useState(() => String(Number((Number(ratio) * 100).toFixed(6))));
  return (
    <Field
      name={name}
      unit="%"
      value={display}
      change={(v) => {
        write(v);
        change(percentRatio(v));
      }}
    />
  );
}
export function EditProtection({
  original,
  rows,
  change,
  quote,
}: {
  original: Row[];
  rows: Row[];
  change: (next: Row[]) => void;
  quote: string;
}) {
  return (
    <div className="edit-protection">
      {rows.map((r, i) => (
        <div key={r.attachAlgoId}>
          <small>附带单号 {r.attachAlgoId}</small>
          {Object.entries(labels)
            .filter(([k]) => original[i]?.[k] && original[i][k] !== '-1')
            .map(([k, v]) => {
              const name = '新' + v + (rows.length > 1 ? ' ' + (i + 1) : '');
              const set = (s: string) =>
                change(rows.map((row, j) => (j === i ? { ...row, [k]: s } : row)));
              return k === 'callbackRatio' ? (
                <RatioField key={k} name={name} ratio={original[i][k]} change={set} />
              ) : (
                <Field
                  key={k}
                  name={name}
                  value={r[k]}
                  unit={k === 'sz' ? '张' : quote}
                  change={set}
                />
              );
            })}
        </div>
      ))}
    </div>
  );
}
