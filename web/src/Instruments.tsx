import { useState } from 'react';
import { manage, useManagement, type Instrument } from './accountApi';
import { aligned, positive } from './orders';

const fields = [
  ['tickSz', '价格步长', '0.01'],
  ['lotSz', '数量步长', '0.000001'],
  ['minSz', '最小数量', '0.000001'],
  ['makerFee', '挂单费率', '0'],
  ['takerFee', '吃单费率', '0'],
] as const;

export function Instruments({ model }: { model: ReturnType<typeof useManagement<Instrument>> }) {
  const [swap, product] = useState(false);
  const [pair, setPair] = useState('');
  const [underlying, select] = useState('');
  const [validation, show] = useState('');
  const list = model.rows ?? [];
  const candidates = list.filter(
    (m) =>
      m.instType === 'SPOT' &&
      m.enabled &&
      m.quoteCcy === 'USDT' &&
      !list.some((other) => other.instId === m.instId + '-SWAP'),
  );
  const base = candidates.find((m) => m.instId === underlying) || candidates[0];
  const id = swap ? (base ? base.instId + '-SWAP' : '') : pair.trim().toUpperCase();
  const duplicate = list.some((m) => m.instId === id);
  const valid =
    !!id &&
    !duplicate &&
    (swap || (/^[A-Z0-9]{1,16}-[A-Z0-9]{1,16}$/.test(id) && id.split('-')[0] !== id.split('-')[1]));

  return (
    <section className="manage venue">
      <div className="row">
        <div>
          <h1>交易品种</h1>
          <small>每个品种使用独立订单簿，同币种余额由所有市场共享。</small>
        </div>
        <button disabled={model.busy} onClick={model.refresh}>
          刷新品种
        </button>
      </div>
      <fieldset disabled={model.busy}>
        <div className="listing-grid">
          <form
            onChange={() => show('')}
            onSubmit={(e) => {
              e.preventDefault();
              if (!valid) return;
              const values = new FormData(e.currentTarget);
              const value = (key: string) => {
                const field = values.get(key);
                return typeof field === 'string' ? field.trim() : '';
              };
              const tick = value('tickSz'),
                lot = value('lotSz'),
                min = value('minSz');
              if (
                !aligned(tick, '0.00000001') ||
                !aligned(lot, '0.00000001') ||
                !aligned(min, lot)
              ) {
                show('请检查价格、数量步长和最小数量，最小数量须为数量步长的整数倍。');
                return;
              }
              if (
                !['makerFee', 'takerFee'].every(
                  (k) =>
                    /^0(\.0+)?$/.test(value(k)) ||
                    (positive(value(k)) && +value(k) < 1 && aligned(value(k), '0.00000001')),
                )
              ) {
                show('费率请填写 0 至 1 之间的小数，最多 8 位，不含 1。');
                return;
              }
              void model.run(async () => {
                await manage('admin/instruments', {
                  instType: swap ? 'SWAP' : 'SPOT',
                  instId: id,
                  tickSz: tick,
                  lotSz: lot,
                  minSz: min,
                  makerFee: value('makerFee'),
                  takerFee: value('takerFee'),
                });
                setPair('');
                select('');
              }, '已上线 ' + id);
            }}
          >
            <h2>新增品种</h2>
            <div className="seg">
              {['现货交易对', '永续合约'].map((v, i) => (
                <button
                  type="button"
                  key={v}
                  className={swap === !!i ? 'on' : ''}
                  onClick={() => {
                    product(!!i);
                    show('');
                  }}
                >
                  {v}
                </button>
              ))}
            </div>
            {swap ? (
              <label className="field">
                指数现货
                <select
                  aria-label="指数现货"
                  value={base?.instId ?? ''}
                  onChange={(e) => select(e.target.value)}
                >
                  {!base && <option value="">暂无可用 USDT 现货</option>}
                  {candidates.map((m) => (
                    <option key={m.instId}>{m.instId}</option>
                  ))}
                </select>
              </label>
            ) : (
              <label className="field">
                交易对
                <input
                  aria-label="新交易对"
                  placeholder="ETH-USDT"
                  maxLength={33}
                  value={pair}
                  onChange={(e) => setPair(e.target.value.toUpperCase())}
                />
              </label>
            )}
            {fields.map(([name, label, initial]) => (
              <label className="field" key={name}>
                {label}
                <input
                  name={name}
                  aria-label={label}
                  inputMode="decimal"
                  required
                  defaultValue={initial}
                />
              </label>
            ))}
            <small>费率使用小数，0.001 表示 0.1%。</small>
            <div role="alert">{validation || (duplicate ? '该交易品种已存在' : '')}</div>
            <button className="submit buyAct" disabled={!valid}>
              {valid ? '上线 ' + id : '上线品种'}
            </button>
          </form>
          <div>
            <div className="pos" role="status">
              {model.notice}
            </div>
            <div role="alert">{model.error}</div>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    {[
                      '品种',
                      '价格步长',
                      '数量步长',
                      '最小数量',
                      '挂单费率',
                      '吃单费率',
                      '状态',
                      '操作',
                    ].map((h) => (
                      <th key={h}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {list.map((m) => (
                    <tr key={m.instId}>
                      <td>
                        <b>{m.instId}</b>
                      </td>
                      <td>{m.tickSz}</td>
                      <td>{m.lotSz}</td>
                      <td>{m.minSz}</td>
                      <td>{m.makerFee}</td>
                      <td>{m.takerFee}</td>
                      <td className={m.enabled ? 'pos' : 'neg'}>
                        {m.enabled ? '交易中' : '已暂停'}
                      </td>
                      <td>
                        <button
                          aria-label={(m.enabled ? '暂停 ' : '恢复 ') + m.instId}
                          onClick={() => {
                            void model.run(
                              async () => {
                                await manage('admin/instruments/status', {
                                  instId: m.instId,
                                  enabled: !m.enabled,
                                });
                              },
                              (m.enabled ? '已暂停 ' : '已恢复 ') + m.instId,
                            );
                          }}
                        >
                          {m.enabled ? '暂停' : '恢复'}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!model.rows && !model.error && <div className="empty">加载交易品种中…</div>}
            </div>
            <small>暂停前需清空挂单和持仓。现货作为指数来源时，先暂停对应永续。</small>
          </div>
        </div>
      </fieldset>
    </section>
  );
}
