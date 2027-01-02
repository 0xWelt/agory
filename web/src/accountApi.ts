import { useState, useEffect } from 'react';
import { request, message } from './market';

export interface Instrument {
  instId: string;
  instType: 'SPOT' | 'SWAP';
  baseCcy: string;
  quoteCcy: string;
  enabled: boolean;
  tickSz: string;
  lotSz: string;
  minSz: string;
  makerFee: string;
  takerFee: string;
}

export function creditCurrencies(rows: Instrument[] | undefined) {
  return [
    ...new Set(rows?.length ? rows.flatMap((m) => [m.quoteCcy, m.baseCcy]) : ['USDT', 'BTC']),
  ].sort((a, b) => (a === b ? 0 : a === 'USDT' ? -1 : b === 'USDT' ? 1 : a.localeCompare(b)));
}

export function creditId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) =>
    x.toString(16).padStart(2, '0'),
  ).join('');
}
export interface Account {
  user: string;
  admin: boolean;
  enabled: boolean;
  balances: { ccy: string; availBal: string; frozenBal: string }[];
}
export interface KeyInfo {
  ip: string;
  apiKey: string;
  label: string;
  trade: boolean;
  created: string;
}
export interface Credentials {
  apiKey: string;
  secretKey: string;
  passphrase: string;
}
export async function manage<T>(path: string, body?: object, method?: string) {
  const result = await request<{ code: string; msg: string; data: T[] }>(
    '/api/' + path,
    body,
    method,
  );
  if (String(result.code) !== '0') throw Error(result.msg || '操作失败');
  return result.data;
}
export function keyNetworks(input: FormDataEntryValue | null) {
  if (typeof input !== 'string') throw Error('未能读取 IP 绑定，请重新确认。');
  if (!input.trim()) return '';
  const items = input.split(',').map((part) => part.trim());
  if (items.length > 20) throw Error('每把密钥最多可绑定 20 个地址或网段。');
  if (items.some((part) => !part)) throw Error('请补全 IP 地址，或删掉多余的逗号。');
  return items.join(',');
}

export function revoke(apiKey: string) {
  return manage('keys?apiKey=' + encodeURIComponent(apiKey), undefined, 'DELETE');
}
export function useManagement<T>(path: string) {
  const [rows, setRows] = useState<T[]>(),
    [epoch, bump] = useState(0),
    [error, show] = useState(''),
    [notice, report] = useState(''),
    [busy, lock] = useState(false);
  function refresh() {
    show('');
    bump((n) => n + 1);
  }
  useEffect(() => {
    let active = true;
    void manage<T>(path)
      .then((data) => {
        if (active) setRows(data);
      })
      .catch((e) => {
        if (active) {
          setRows(undefined);
          show(message(e));
        }
      });
    return () => {
      active = false;
    };
  }, [path, epoch]);
  async function run(action: () => Promise<void>, success: string) {
    if (busy) return;
    lock(true);
    show('');
    report('');
    try {
      await action();
      report(success);
      refresh();
    } catch (e) {
      show(message(e));
    } finally {
      lock(false);
    }
  }
  return { rows, error, notice, busy, run, refresh };
}
export function isLocal(host: string) {
  return ['localhost', '127.0.0.1', '[::1]'].includes(host);
}
