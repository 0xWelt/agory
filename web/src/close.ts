import { api, ApiError, message, type Row } from './market';
import { positive } from './orders';

export type CloseRequest = { instId: string; mgnMode: string; posSide: string; clOrdId: string };
type Result = { final: boolean; notice: string };

export function closeRequest({ instId, mgnMode, posSide }: Row): CloseRequest {
  return { instId, mgnMode, posSide, clOrdId: crypto.randomUUID().replaceAll('-', '') };
}

// An acknowledgment identifies the request. Only the resulting order and account
// data tell us whether any contracts were actually closed.
export async function reconcileClose(
  request: CloseRequest,
  submit: boolean,
  call: (path: string, body?: object) => Promise<Row[]> = api,
): Promise<Result> {
  const { instId, posSide, mgnMode, clOrdId } = request;
  const query = 'instId=' + encodeURIComponent(instId);
  const unknown = { final: false, notice: '平仓结果待确认 · ' + clOrdId };
  if (submit) {
    try {
      await call('trade/close-position', request);
    } catch (error) {
      if (error instanceof ApiError && !['50004', '50054'].includes(error.code)) {
        return { final: true, notice: '平仓未受理 · ' + message(error) };
      }
      // A disconnection may have lost the acknowledgment after the commit.
    }
  }
  try {
    const [order] = await call('trade/order?' + query + '&clOrdId=' + encodeURIComponent(clOrdId));
    if (
      !order?.ordId ||
      order.instId !== instId ||
      order.clOrdId !== clOrdId ||
      order.tdMode !== mgnMode ||
      order.posSide !== posSide ||
      !['filled', 'canceled'].includes(order.state)
    )
      return unknown;
    const [positions, fills] = await Promise.all([
      call('account/positions?instType=SWAP&' + query),
      call('trade/fills?instType=SWAP&' + query + '&ordId=' + encodeURIComponent(order.ordId)),
    ]);
    const remaining = positions.find(
      (p) => p.instId === instId && p.mgnMode === mgnMode && p.posSide === posSide,
    );
    const left = remaining ? remaining.pos?.replace(/^-/, '') : '0';
    if (left !== '0' && !positive(left)) return unknown;
    if (order.accFillSz === '0' && order.state === 'canceled' && !fills.length) {
      return { final: true, notice: '未成交，当前持仓 ' + left + ' 张' };
    }
    if (
      !order.tradeId ||
      !positive(order.accFillSz) ||
      !fills.some(
        (f) => f.ordId === order.ordId && f.tradeId === order.tradeId && positive(f.fillSz),
      )
    )
      return unknown;
    return {
      final: true,
      notice:
        '已平 ' +
        order.accFillSz +
        ' 张，' +
        (left === '0' ? '当前无持仓' : '当前持仓 ' + left + ' 张'),
    };
  } catch {
    return unknown;
  }
}
