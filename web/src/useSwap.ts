import { useSnapshot, type Row } from './market';
import { positive } from './orders';
export function usable(row: Row | undefined, field: string) {
  return !!row && positive(row[field]);
}
export function openPositions(rows: Row[] | undefined) {
  return rows?.filter((p) => positive(p.pos.replace(/^-/, '')));
}

export function useSwap(id: string, market: number, account: number) {
  const indexId = id.replace(/-SWAP$/, '');
  const query = '?instId=' + encodeURIComponent(id);
  const mark = useSnapshot<Row>(id && 'public/mark-price' + query + '&instType=SWAP', market);
  const index = useSnapshot<Row>(
    id && 'market/index-tickers?instId=' + encodeURIComponent(indexId),
    market,
  );
  const funding = useSnapshot<Row>(id && 'public/funding-rate' + query, market);
  const config = useSnapshot<Row>(id && 'account/config', account);
  const positions = useSnapshot<Row>(
    id && 'account/positions' + query + '&instType=SWAP',
    account + market,
  );
  const mode = config.data?.[0]?.posMode;
  const ready = usable(mark.data?.[0], 'markPx') && usable(index.data?.[0], 'idxPx');
  return {
    mark: mark.data?.[0]?.markPx,
    index: index.data?.[0]?.idxPx,
    funding: funding.data?.[0],
    ready,
    mode,
    positions: openPositions(positions.data),
    error: mark.error || index.error || funding.error || config.error || positions.error,
  };
}
export type SwapState = ReturnType<typeof useSwap>;
