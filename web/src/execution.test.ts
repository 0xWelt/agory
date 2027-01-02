import { expect, test } from 'vite-plus/test';
import { execution } from './execution';
import { channels } from './market';
import { swapOrder } from './orders';
const instId = 'BTC-USDT-SWAP';
const band = { enabled: true, buyLmt: '102.03', sellLmt: '98.03', instId };
const limit = { price: '110', buy: true, kind: 'limit', swap: true, band };
const prefs = { stp: '', adjust: false, ban: false };

test('price-limit feed is scoped to the requested product', () => {
  for (const id of [instId, 'BTC-USDT']) {
    expect(channels('public', id, id === instId)).toContainEqual({
      channel: 'price-limit',
      instId: id,
    });
  }
  expect(execution({ ...limit, band: { ...band, enabled: false } }, prefs).edge).toBe('');
});
test('opt-in repricing observes the correct boundary without changing the submitted price', () => {
  const original = execution(limit, prefs);
  expect(original.fields).toEqual({});
  expect(original.effective).toBe(limit.price);
  expect(original.beyond).toBe(true);
  const adjusted = execution(limit, { ...prefs, adjust: true, ban: true });
  expect(adjusted.effective).toBe('102.03');
  expect(adjusted.fields).toEqual({ pxAmendType: '1' });
  expect(
    execution({ ...limit, buy: false, price: '98' }, { ...prefs, adjust: true }).effective,
  ).toBe('98.03');
  const edge = '1000000000000000.00000001';
  const large = { ...limit, band: { ...band, buyLmt: edge } };
  expect(execution({ ...large, price: '1000000000000000.00000002' }, prefs).beyond).toBe(true);
  expect(execution({ ...large, price: edge }, prefs).beyond).toBe(false);
});
test('automatic prices do not copy an old limit or send unsupported controls', () => {
  for (const kind of ['market', 'optimal_limit_ioc']) {
    const rules = execution({ ...limit, kind }, { ...prefs, adjust: true, ban: true });
    expect(rules.effective).toBe(band.buyLmt);
    expect(rules.fields).toEqual({});
    const result = swapOrder(instId, 'cross', false, false, true, kind, '428', '1');
    expect(result).not.toHaveProperty('px');
    expect(result).toMatchObject({ ordType: kind, side: 'sell', reduceOnly: true });
  }
  expect(
    execution({ ...limit, kind: 'market', swap: false }, { ...prefs, adjust: true, ban: true })
      .fields,
  ).toEqual({ banAmend: true });
});
test('inherited FOK conflicts clear only with a compatible override', () => {
  const fok = { ...limit, kind: 'fok', accountStp: 'cancel_both' };
  expect(execution(fok, prefs).conflict).toBe(true);
  const override = execution(fok, { ...prefs, stp: 'cancel_maker' });
  expect(override.conflict).toBe(false);
  expect(override.fields).toEqual({ stpMode: 'cancel_maker' });
});
