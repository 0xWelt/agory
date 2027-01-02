import { expect, test } from 'vite-plus/test';
import { ApiError, channels, cumulative, depthChannel, message } from './market';
import { takerAccess } from './orders';

const spot = 'BTC-USDT';
const swap = spot + '-SWAP';
const books = [
  { instId: spot, rpi: '1' },
  { instId: swap, rpi: '2' },
  { instId: 'ETH-USDT', rpi: '0' },
];

test('only configured instruments take combined depth and show total size', () => {
  expect(depthChannel({ instId: spot })).toBe('books');
  expect(depthChannel({ instId: spot, rpiMinLevel: '', rpiMinPxBand: '' })).toBe('books');
  for (const id of [spot, swap]) {
    const m = { instId: id, rpiMinLevel: '0', rpiMinPxBand: '0' };
    const feed = channels('public', id, id === swap, depthChannel(m));
    expect(feed.filter((a) => a.channel.includes('book') || a.channel.includes('rpi'))).toEqual([
      { channel: 'books-rpi', instId: id },
    ]);
  }
  expect(
    cumulative([
      ['100', '7', '1', '2'],
      ['101', '6', '0', '1'],
    ]),
  ).toEqual([
    { px: '100', sz: '7', total: 7 },
    { px: '101', sz: '6', total: 13 },
  ]);
});

test('match by order instrument on placement and amendment, regardless of the selected pair or maker role', () => {
  for (const name of ['limit', 'ioc', 'fok', 'market']) {
    expect(takerAccess(books, spot, name)).toEqual({ rpiTakerAccess: true });
    expect(takerAccess(books, swap, name)).toEqual({ rpiTakerAccess: true });
    expect(takerAccess(books, 'ETH-USDT', name)).toEqual({});
    expect(takerAccess(undefined, spot, name)).toEqual({});
  }
  for (const kind of ['post_only', 'optimal_limit_ioc', 'rpi'])
    expect(takerAccess(books, swap, kind)).toEqual({});
  expect(takerAccess([{ instId: spot, rpi: 'unknown' }], spot, 'limit')).toEqual({});
});

test('server rejections keep the reason and never change the order implicitly', () => {
  expect(message(new ApiError('54044', ''))).toContain('已关闭');
  expect(message(new ApiError('54046', ''))).toContain('该账户');
});
