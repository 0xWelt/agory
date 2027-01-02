import { useEffect, useState } from 'react';
import { useSnapshot } from './market';
import { aligned } from './orders';

export type Projection = {
  existOrd: boolean;
  minLever: string;
  maxLever: string;
  estMgn: string;
  estLiqPx: string;
  estAvailTrans: string;
  estMaxAmt: string;
};

export function validLever(value: string) {
  return value.length <= 40 && aligned(value, '0.00000001', '0.01') && +value <= 100;
}

export function leveragePreview(id: string, mode: string, side: string, value: string) {
  if (!validLever(value)) return '';
  const params = new URLSearchParams({
    instType: 'SWAP',
    instId: id,
    mgnMode: mode,
    posSide: side,
    lever: value,
  });
  return 'account/adjust-leverage-info?' + params.toString();
}

export function blocked(row: Projection | undefined, value: string) {
  if (!validLever(value)) return '请输入 0.01 至 100 倍杠杆';
  if (!row) return '正在预估…';
  if (row.existOrd) return '请先撤销当前仓位的挂单';
  if (+value > +row.maxLever) return '当前档位最高 ' + row.maxLever + '×';
  if (+value < +row.minLever) return '最低杠杆 ' + row.minLever + '×';
  return '';
}

// Keep responses tied to the full query while the user changes price, size or leg.
export function useEstimate<T>(path: string, epoch: number, delay: number) {
  const [stable, settle] = useState('');
  useEffect(() => {
    if (!path) return;
    const id = window.setTimeout(() => settle(path), delay);
    return () => window.clearTimeout(id);
  }, [path, delay]);
  return useSnapshot<T>(stable === path ? path : '', epoch);
}
