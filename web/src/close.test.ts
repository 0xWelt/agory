import { expect, test, vi } from 'vite-plus/test';
import { closeRequest, reconcileClose } from './close';
import { ApiError, type Row } from './market';

const leg = { instId: 'BTC-USDT-SWAP', mgnMode: 'isolated', posSide: 'net' };
const request = closeRequest(leg);
const order = {
  instId: leg.instId,
  clOrdId: request.clOrdId,
  ordId: '101',
  tradeId: '42',
  tdMode: leg.mgnMode,
  posSide: leg.posSide,
  state: 'canceled',
  accFillSz: '1',
};
function market(result: Row, position: string, lost = false) {
  return vi.fn(async (path: string, _body?: object): Promise<Row[]> => {
    if (path === 'trade/close-position') {
      if (lost) throw Error('timeout');
      return [{ ...request, tag: '' }];
    }
    if (path === 'trade/order?instId=BTC-USDT-SWAP&clOrdId=' + request.clOrdId) return [result];
    if (path === 'account/positions?instType=SWAP&instId=BTC-USDT-SWAP')
      return [
        { ...leg, pos: '99', mgnMode: 'cross' },
        ...(position ? [{ ...leg, pos: position }] : []),
      ];
    if (path === 'trade/fills?instType=SWAP&instId=BTC-USDT-SWAP&ordId=101')
      return result.accFillSz === '0'
        ? []
        : [{ tradeId: '42', ordId: '101', fillSz: result.accFillSz }];
    throw Error(path);
  });
}
test('closing checks only the target leg with a fresh client ID', async () => {
  expect(request.clOrdId).toMatch(/^[0-9a-f]{32}$/);
  expect(closeRequest(leg).clOrdId).not.toEqual(request.clOrdId);
  const send = market(order, '-2');
  expect(await reconcileClose(request, true, send)).toEqual({
    final: true,
    notice: '上次平仓成交 1 张，核对时剩余 2 张',
  });
  expect(send.mock.calls[0]).toEqual(['trade/close-position', request]);
  expect(send).toHaveBeenCalledTimes(4);
});
test('empty books and lost receipts never cause a second close', async () => {
  const empty = market({ ...order, accFillSz: '0', tradeId: '' }, '3');
  expect((await reconcileClose(request, true, empty)).notice).toBe(
    '上次平仓未成交，核对时剩余 3 张',
  );
  const full = market({ ...order, accFillSz: '3', state: 'filled' }, '', true);
  const result = await reconcileClose(request, true, full);
  expect(result.notice).toBe('上次平仓成交 3 张，核对时剩余 0 张');
  expect(await reconcileClose(request, false, full)).toEqual(result);
  expect(full.mock.calls.filter(([path]) => path === 'trade/close-position')).toHaveLength(1);
});
test('a retained zero-size leg is a historical receipt, not a live position assertion', async () => {
  const full = market({ ...order, accFillSz: '1', state: 'filled' }, '0');
  expect(await reconcileClose(request, false, full)).toEqual({
    final: true,
    notice: '上次平仓成交 1 张，核对时剩余 0 张',
  });
});
test('partial information stays unconfirmed, explicit rejections unlock the controls', async () => {
  for (const row of [
    { ...order, state: 'live' },
    { ...order, clOrdId: 'other' },
    { ...order, tradeId: 'missing' },
  ]) {
    expect((await reconcileClose(request, true, market(row, '2'))).final).toBe(false);
  }
  const failed = await reconcileClose(request, true, async () => {
    throw new ApiError('51023', 'Position does not exist');
  });
  expect(failed.final).toBe(true);
  expect(failed.notice).toContain('平仓未受理');
  const unknown = await reconcileClose(request, true, async () => {
    throw new ApiError('50004', 'timeout');
  });
  expect(unknown.final).toBe(false);
});

test('a resting swap close keeps tracking the original order without sending another request', async () => {
  const waiting = market({ ...order, accFillSz: '0', tradeId: '', state: 'live', px: '98' }, '3');
  expect(await reconcileClose(request, false, waiting)).toEqual({
    final: false,
    notice: '平仓委托在 98 排队，当前持仓 3 张',
  });
  const partial = market({ ...order, state: 'partially_filled' }, '2');
  expect(await reconcileClose(request, false, partial)).toEqual({
    final: false,
    notice: '已平 1 张，余单仍在排队，当前持仓 2 张',
  });
  expect(
    [...waiting.mock.calls, ...partial.mock.calls].every(
      ([path]) => path !== 'trade/close-position',
    ),
  ).toBe(true);
});
