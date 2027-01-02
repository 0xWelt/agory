import { useState } from 'react';
import { magnitude, signedPercent, toChange } from './change';
import { Field, Prices } from './Field';
import { feeds, percentRatio, type Feed, type Leg } from './strategies';
import { modes, protection, splitLeg, type Protection } from './protection';
import type { Row } from './market';

export function ProtectionForm({
  value: p,
  update,
  instrument,
  buy = true,
  trigger = false,
}: {
  value: Protection;
  update: (value: Protection) => void;
  instrument: Row;
  buy?: boolean;
  trigger?: boolean;
}) {
  const swap = instrument.instId.endsWith('-SWAP');
  const quote = instrument.instId.split('-')[1];
  const selected = p.resting ? '限价止盈' : p.dynamic ? '涨跌幅' : '触发价格';
  const change = (fields: Partial<Protection>) => update({ ...p, ...fields });
  const prices = (key: 'tp' | 'sl') =>
    p.dynamic ? (
      <Field
        name={key === 'tp' ? '止盈幅度' : '止损幅度'}
        unit="%"
        hint={buy === (key === 'sl') ? '下跌' : '上涨'}
        value={p[key].trigger}
        change={(trigger) => change({ [key]: { ...p[key], trigger } })}
      />
    ) : (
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
            .filter(([key]) => key !== 'split' || (swap && !trigger))
            .map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
        </select>
      </div>
      {swap && (p.mode === 'stops' || p.mode === 'split') && (
        <>
          <div className="tools">
            {['触发价格', '涨跌幅', ...(trigger ? [] : ['限价止盈'])].map((label) => (
              <button
                key={label}
                type="button"
                aria-pressed={selected === label}
                className={selected === label ? 'on' : ''}
                onClick={() => {
                  if (label !== selected)
                    update({
                      ...protection(),
                      mode: p.mode,
                      dynamic: label === '涨跌幅',
                      resting: label === '限价止盈',
                      breakEven: p.breakEven,
                      levels: p.levels.map((row) => ({ ...row, trigger: '' })),
                    });
                }}
              >
                {label}
              </button>
            ))}
          </div>
          {p.dynamic && (
            <small>
              {buy ? '上涨止盈，下跌止损' : '下跌止盈，上涨止损'} ·
              以成交均价计算，最新价触发市价委托
            </small>
          )}
        </>
      )}
      {p.mode === 'stops' && (
        <>
          {p.resting ? (
            <Field
              name="止盈限价"
              unit={quote}
              value={p.tp.px}
              change={(px) => change({ tp: { ...p.tp, px } })}
            />
          ) : (
            prices('tp')
          )}
          {prices('sl')}
          <small>
            {p.resting
              ? '主单成交后挂出限价止盈，可同时设置关联止损。'
              : '可单独填写。两侧同时设置时，任一触发即取消另一侧。'}
          </small>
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
          {!p.dynamic && !p.resting && (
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
          )}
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
                  name={(p.dynamic ? '止盈幅度 ' : p.resting ? '止盈限价 ' : '止盈价 ') + (i + 1)}
                  value={level.trigger}
                  unit={p.dynamic ? '%' : quote}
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
            {p.resting
              ? '首笔止盈成交后，止损价移到主单成交均价'
              : '首次止盈触发后，止损价移到主单成交均价'}
          </label>
          <small>分批止盈需主单全部成交才生效。</small>
        </>
      )}
    </div>
  );
}

const labels: Row = {
  tpTriggerPx: '止盈价',
  tpTriggerRatio: '止盈幅度',
  slTriggerRatio: '止损幅度',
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
          : rows[0].tpOrdKind === 'limit'
            ? rows[0].slTriggerPx
              ? '限价止盈与止损'
              : '限价止盈'
            : rows[0].callbackRatio || rows[0].callbackSpread
              ? '移动止损'
              : (rows[0].tpTriggerPx || rows[0].tpTriggerRatio) &&
                  (rows[0].slTriggerPx || rows[0].slTriggerRatio)
                ? '止盈止损'
                : rows[0].tpTriggerPx || rows[0].tpTriggerRatio
                  ? '止盈'
                  : '止损'}
      </summary>
      {rows.map((row) => (
        <div key={row.attachAlgoId || 'trigger'}>
          {rows.length > 1 && row.tpOrdKind === 'limit' && <small>限价止盈</small>}
          {row.attachAlgoId && <small>附带单号 {row.attachAlgoId}</small>}
          {Object.entries(labels)
            .filter(([key]) => row[key])
            .map(([key, label]) => {
              const feed = feeds[row[key + 'Type'] as Feed];
              return (
                <div key={key}>
                  {label} {feed && '· ' + feed + ' '}
                  {row[key] === '-1'
                    ? '市价'
                    : key.endsWith('TriggerRatio')
                      ? signedPercent(row[key])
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
  dynamic = false,
}: {
  name: string;
  ratio: string;
  change: (ratio: string) => void;
  dynamic?: boolean;
}) {
  const [display, write] = useState(() => magnitude(ratio));
  return (
    <Field
      name={name}
      unit="%"
      value={display}
      change={(v) => {
        write(v);
        change(dynamic ? toChange(v, ratio.startsWith('-')) : percentRatio(v));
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
        <div key={r.attachAlgoId || 'trigger'}>
          {r.attachAlgoId ? <small>附带单号 {r.attachAlgoId}</small> : <small>附带保护</small>}
          {Object.entries(labels)
            .filter(([k]) => original[i]?.[k] && original[i][k] !== '-1')
            .map(([k, v]) => {
              const name = '新' + v + (rows.length > 1 ? ' ' + (i + 1) : '');
              const set = (s: string) =>
                change(rows.map((row, j) => (j === i ? { ...row, [k]: s } : row)));
              if (k.endsWith('TriggerRatio')) {
                const removed = r[k] === '0';
                return (
                  <div key={k}>
                    {!removed && (
                      <RatioField name={name} ratio={original[i][k]} change={set} dynamic />
                    )}
                    {rows.length === 1 && (
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={removed}
                          onChange={(e) => set(e.target.checked ? '0' : original[i][k])}
                        />
                        {k === 'tpTriggerRatio' ? '移除止盈' : '移除止损'}
                      </label>
                    )}
                  </div>
                );
              }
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
