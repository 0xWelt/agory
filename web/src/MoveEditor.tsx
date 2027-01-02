import { useState } from 'react';
import { type Row, useSnapshot } from './market';
import { listPath, memberName, type Member } from './membersApi';
import { nameFor, blank, prepare, reduceSide, MAX_LEGS, type Draft, type Request } from './moves';
import { positive } from './orders';
import { openPositions } from './useSwap';

function LegRow({
  index,
  model,
  patch,
  positions,
  remove,
}: {
  index: number;
  model: Draft;
  patch: (fields: Partial<Draft>) => void;
  positions?: Row[];
  remove?: () => void;
}) {
  const selected = positions?.find((p) => p.posId === model.id);
  const title = '第' + (index + 1) + '笔';
  const exposure = (p: Row) =>
    p.instId +
    ' · ' +
    (p.mgnMode === 'isolated' ? '逐仓' : '全仓') +
    (reduceSide(p) === 'sell' ? '多' : '空') +
    ' · ' +
    p.pos.replace(/^-/, '') +
    ' 张';
  return (
    <div role="group" aria-label={title} className="move-leg">
      {positions ? (
        <label className="field">
          持仓
          <select
            value={selected?.posId || ''}
            aria-label={title + '来源持仓'}
            onChange={(e) => {
              const row = positions.find((r) => r.posId === e.target.value);
              patch({ id: row?.posId || '', side: row ? reduceSide(row) : '', sz: '' });
            }}
          >
            <option value="">选择永续仓位</option>
            {positions.map((r) => (
              <option key={r.posId} value={r.posId}>
                {exposure(r)}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <div>
          <label className="field">
            持仓编号
            <input
              aria-label={title + '持仓编号'}
              value={model.id}
              onChange={(e) => patch({ id: e.target.value.trim() })}
            />
          </label>
          <label className="field">
            来源持仓
            <select
              aria-label={title + '来源方向'}
              value={model.side}
              onChange={(e) => patch({ side: e.target.value })}
            >
              <option value="">选择方向</option>
              <option value="sell">多仓 · 卖出</option>
              <option value="buy">空仓 · 买入</option>
            </select>
          </label>
        </div>
      )}
      <div className="move-size">
        <label className="field">
          张数
          <input
            aria-label={title + '移仓张数'}
            value={model.sz}
            inputMode="decimal"
            onChange={(e) => patch({ sz: e.target.value })}
          />
        </label>
        {selected && (
          <button
            type="button"
            aria-label={title + '全部移出'}
            onClick={() => patch({ sz: selected.pos.replace(/^-/, '') })}
          >
            全部
          </button>
        )}
      </div>
      <label className="field">
        目标保证金
        <select
          aria-label={title + '目标保证金'}
          value={model.tdMode}
          onChange={(e) => patch({ tdMode: e.target.value })}
        >
          <option value="cross">全仓</option>
          <option value="isolated">逐仓</option>
        </select>
      </label>
      <label className="field">
        目标持仓
        <select
          aria-label={title + '目标持仓'}
          value={model.posSide}
          onChange={(e) => patch({ posSide: e.target.value })}
        >
          <option value="">自动</option>
          <option value="net">单向净仓</option>
          <option value="long">双向多仓</option>
          <option value="short">双向空仓</option>
        </select>
      </label>
      {remove && (
        <button type="button" onClick={remove} aria-label={'移除' + title}>
          移除
        </button>
      )}
    </div>
  );
}

function AccountSelect({
  label,
  selected,
  choose,
  options,
}: {
  label: string;
  selected: string;
  choose: (value: string) => void;
  options: string[];
}) {
  return (
    <label className="field">
      {label}
      <select
        aria-label={label}
        value={options.includes(selected) ? selected : ''}
        onChange={(e) => choose(e.target.value)}
      >
        <option value="">选择账户</option>
        {options.map((name) => (
          <option key={name} value={name}>
            {nameFor(name)}
          </option>
        ))}
      </select>
    </label>
  );
}

export function MoveEditor({
  revision,
  disabled,
  onEdit,
  refresh,
  send,
}: {
  revision: number;
  disabled: boolean;
  onEdit: () => void;
  refresh: () => void;
  send: (order: Request) => void;
}) {
  const [source, from] = useState('0'),
    [target, to] = useState('');
  const [drafts, edit] = useState<Draft[]>([blank()]);
  const [search, lookup] = useState('');
  const [extra, add] = useState<string[]>([]);
  const members = useSnapshot<Member>(listPath('', 'true'), revision);
  const found = useSnapshot<Member>(search ? listPath(search, 'true') : '', revision);
  const all = [
    '0',
    ...new Set([...(members.data || []).filter((r) => r.enable).map((r) => r.subAcct), ...extra]),
  ];
  const positions = useSnapshot<Row>(
    source === '0' ? 'account/positions?instType=SWAP' : '',
    revision,
  );
  const options = source === '0' ? openPositions(positions.data) || [] : undefined;
  const legs = prepare(drafts, options);
  const ready = !!legs && source !== target && all.includes(source) && all.includes(target);
  function reset() {
    edit([blank()]);
  }
  return (
    <fieldset disabled={disabled}>
      {((members.data?.length ?? 0) >= 100 || search) && (
        <form
          className="member-filter"
          onSubmit={(e) => {
            e.preventDefault();
            const name = new FormData(e.currentTarget).get('name');
            if (typeof name === 'string') lookup(name);
          }}
        >
          <label className="field">
            其他子账户
            <input required name="name" pattern={memberName} aria-label="其他子账户名称" />
          </label>
          <button>查找成员</button>
          {found.data &&
            (found.data.some((r) => r.enable && r.subAcct === search) ? (
              <button
                type="button"
                onClick={() => {
                  add([...extra, search]);
                  lookup('');
                }}
              >
                加入选项 · {search}
              </button>
            ) : (
              <small>未找到可用账户</small>
            ))}
          {found.error && <small role="alert">{found.error}</small>}
        </form>
      )}
      <form
        className="move-form"
        onChange={onEdit}
        onSubmit={(e) => {
          e.preventDefault();
          if (!ready || !legs || disabled) return;
          const details = legs.map(({ from, to }) => {
            const position = options?.find((p) => p.posId === from.posId);
            const title = position?.instId || '持仓 ' + from.posId;
            const side = from.side === 'sell' ? '平多' : '平空';
            const mode = to.tdMode === 'cross' ? '全仓' : '逐仓';
            const dest =
              to.posSide === 'long'
                ? '双向多仓'
                : to.posSide === 'short'
                  ? '双向空仓'
                  : to.posSide === 'net'
                    ? '单向净仓'
                    : '自动';
            return title + ' · ' + side + ' ' + from.sz + ' 张 · ' + mode + ' / ' + dest;
          });
          if (
            !window.confirm(
              ['确认移仓 ' + nameFor(source) + ' → ' + nameFor(target) + '？', ...details].join(
                '\n',
              ),
            )
          )
            return;
          send({
            fromAcct: source,
            toAcct: target,
            clientId: crypto.randomUUID().replaceAll('-', ''),
            legs,
          });
        }}
      >
        <div className="move-pair">
          <AccountSelect
            label="转出账户"
            selected={source}
            choose={(v) => {
              from(v);
              reset();
              if (v === target) to('');
            }}
            options={all}
          />
          <AccountSelect
            label="转入账户"
            selected={target}
            choose={to}
            options={all.filter((v) => v !== source)}
          />
          <button type="button" onClick={refresh}>
            刷新持仓
          </button>
        </div>
        {source === '0' ? (
          positions.data && !options?.length && <p>主账户没有永续持仓。</p>
        ) : (
          <p>持仓编号取自来源子账户的持仓查询。转出方向必须减少原有仓位。</p>
        )}
        {(positions.error || members.error) && (
          <p role="alert">{positions.error || members.error}</p>
        )}
        {drafts.map((draft, i) => (
          <LegRow
            key={i}
            index={i}
            model={draft}
            positions={options}
            patch={(next) => edit(drafts.map((row, j) => (j === i ? { ...row, ...next } : row)))}
            remove={drafts.length > 1 ? () => edit(drafts.filter((_, j) => i !== j)) : undefined}
          />
        ))}
        <div className="row">
          <button
            type="button"
            disabled={drafts.length >= MAX_LEGS}
            onClick={() => edit([...drafts, blank()])}
          >
            添加仓位
          </button>
          <small>取前 60 个完整分钟的标记均价 · 双向模式选自动时开仓</small>
          <button className="move-submit" disabled={!ready}>
            确认移仓 · {drafts.length} 笔
          </button>
        </div>
        {!legs && drafts.some((d) => positive(d.sz)) && (
          <small role="alert">请核对方向和张数。相同仓位请合并填写。</small>
        )}
      </form>
    </fieldset>
  );
}
