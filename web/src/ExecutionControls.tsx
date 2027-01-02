import { policies, type ExecutionState } from './execution';
export function Execution({ state, unit }: { state: ExecutionState; unit: string }) {
  const { edge, mode, conflict, beyond, auto, prefs, set, ctx } = state;
  const { buy, accountStp, swap, kind } = ctx;
  return (
    <div className="execution">
      <div className="band-info">
        <span>{buy ? '买入上限' : '卖出下限'}</span>
        <b>{edge ? edge + ' ' + unit : ctx.band?.enabled === false ? '当前未启用' : '—'}</b>
      </div>
      {swap && auto && (
        <small>
          {kind === 'market' ? '余单留在盘口，最多跟价 10 分钟' : '按限价成交，余单即时撤销'}
        </small>
      )}
      {beyond && (
        <div className={prefs.adjust ? '' : 'neg'}>
          {prefs.adjust ? '按当前边界预计调至 ' + edge : '报价超出当前限价'}
        </div>
      )}
      <details>
        <summary>
          成交设置
          <span>
            {[
              policies[mode],
              ...(!auto && prefs.adjust ? ['允许调价'] : []),
              ...(!swap && auto && prefs.ban ? ['不减量'] : []),
            ].join(' · ')}
          </span>
        </summary>
        <label>
          自成交保护
          <select
            aria-label="自成交保护"
            value={prefs.stp}
            onChange={(e) => set({ ...prefs, stp: e.target.value })}
          >
            <option value="">账户默认 · {policies[accountStp || 'cancel_maker']}</option>
            {Object.entries(policies).map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
          </select>
        </label>
        {!auto && (
          <label>
            <input
              type="checkbox"
              checked={prefs.adjust}
              onChange={(e) => set({ ...prefs, adjust: e.target.checked })}
            />
            超限时允许自动调价
          </label>
        )}
        {!swap && kind === 'market' && (
          <label>
            <input
              type="checkbox"
              checked={prefs.ban}
              onChange={(e) => set({ ...prefs, ban: e.target.checked })}
            />
            余额不足时拒绝减量
          </label>
        )}
      </details>
      {conflict && <div role="alert">FOK 不支持两单都撤，请更换自成交保护方式。</div>}
    </div>
  );
}
