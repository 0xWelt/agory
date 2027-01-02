export type Check = {
  curAcctLv: string;
  acctLv: string;
  sCode: string;
  unmatchedInfoCheck: { type: string; posList: string[] }[];
};
const reasons = new Map([
  ['pending_orders', '请先撤销当前委托'],
  ['pending_algos', '请先撤销策略委托'],
  ['all_positions', '请先平掉永续仓位'],
]);

export function checkResult(row: Check | undefined, current: string, target: string) {
  if (row?.curAcctLv !== current || row.acctLv !== target) return '账户模式已变化，请刷新重试';
  if (row.sCode === '0' && row.unmatchedInfoCheck?.length === 0) return '';
  const items = row.unmatchedInfoCheck?.map((v) => reasons.get(v.type) || '账户尚不满足切换条件');
  return items?.join('，') || '账户尚不满足切换条件';
}
