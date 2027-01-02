import { useCallback, useEffect, useState } from 'react';
import { Admin, Keys, LoginFields } from './Management';
import { isLocal, manage, type Credentials } from './accountApi';
import { activate, disconnect } from './signing';
import { SwapQuotes, SwapTicket, Positions } from './Swap';
import type { Band } from './execution';
import { AccountSettings } from './AccountSettings';
import { useSwap } from './useSwap';
import { Chart, OrderBook } from './Chart';
import { Activity, Ticket } from './Trading';
import { StrategyActivity, StrategyTicket } from './Strategy';
import type { Kind } from './strategies';
import {
  availableMarkets,
  depthChannel,
  message,
  openingPhase,
  product,
  request,
  useSnapshot,
  useStream,
  type Level,
  type Row,
  type Session,
} from './market';

function Login({ setup, done }: { setup: boolean; done: (s: Session) => void }) {
  const [busy, lock] = useState(false),
    [error, show] = useState('');
  return (
    <section className="login">
      <h1>{setup ? '创建管理员' : '登录模拟账户'}</h1>
      <small>{setup ? '首次使用 · 创建本地管理员账户' : '仅限本地模拟交易'}</small>
      {setup && !isLocal(location.hostname) ? (
        <p role="alert">首次创建管理员请在服务器本机通过 localhost 访问。</p>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const values = new FormData(e.currentTarget);
            lock(true);
            void request<Session>('/api/session', {
              user: values.get('user'),
              password: values.get('password'),
            })
              .then(done)
              .catch((e) => show(message(e)))
              .finally(() => lock(false));
          }}
        >
          <LoginFields create={setup} />
          <button disabled={busy} className="submit buyAct">
            {setup ? '创建管理员' : '登录'}
          </button>
          <div role="alert">{error}</div>
        </form>
      )}
    </section>
  );
}
export function Terminal({
  instrument: m,
  user,
  spot,
  reloadListing,
}: {
  instrument: Row;
  user: string;
  spot?: () => void;
  reloadListing?: () => void;
}) {
  const id = m.instId,
    query = '?instId=' + encodeURIComponent(id);
  const swap = id.endsWith('-SWAP');
  const depth = depthChannel(m);
  const market = useStream('public', id, swap, depth),
    account = useStream('private', user, swap);
  const postOnly = swap && m.state === 'post_only';
  const instrumentUpdates = market.epoch('instruments') - market.epoch();
  useEffect(() => {
    if (instrumentUpdates) reloadListing?.();
  }, [instrumentUpdates, reloadListing]);
  const [advanced, toggle] = useState(false);
  const [strategy, selectStrategy] = useState<Kind>('trigger');
  const [lastStrategy, placed] = useState('');
  const business = useStream('business', advanced ? id : '', swap);
  const [changing, lock] = useState(false);
  const [revision, advance] = useState(0);
  const [beforeWrite, hold] = useState<Row>();
  const config = useSnapshot<Row>('account/config', account.epoch());
  const settings = config.data?.[0];
  const updating = changing || (!!settings && settings === beforeWrite);
  const state = useSwap(swap ? id : '', market.epoch, account.epoch, settings?.posMode);
  const [boundary, checkTime] = useState(0);
  const ticker = useSnapshot<Row>('market/ticker' + query, market.epoch('tickers') + boundary);
  const { stage, wait } = openingPhase(m, ticker.data?.[0]?.ts);
  const collecting = stage === 'collect' || stage === 'checking';
  // Schedule from the exchange timestamp. Refresh even if the book is idle.
  useEffect(() => {
    if (!wait) return;
    const handle = window.setTimeout(
      () => {
        checkTime((n) => n + 1);
        reloadListing?.();
      },
      Math.min(wait + 50, 2_147_483_647),
    );
    return () => window.clearTimeout(handle);
  }, [wait, boundary, reloadListing]);
  const limits = useSnapshot<Band>(
    'public/price-limit' + query,
    market.epoch('price-limit') + boundary,
  );
  const products = useSnapshot<Row>(
    'account/instruments?instType=' + (swap ? 'SWAP' : 'SPOT'),
    account.epoch() + instrumentUpdates + boundary,
  );
  const rules = {
    band: limits.data?.[0],
    accountStp: settings?.acctStpMode,
    products: products.data,
  };
  const checking =
    depth === 'books-rpi' &&
    !products.data?.some((p) => p.instId === id && (p.rpi === '1' || p.rpi === '2'));
  const books = useSnapshot<{ asks: Level[]; bids: Level[] }>(
    'market/' + depth + query + '&sz=50',
    market.epoch(depth),
  );
  const balance = useSnapshot<{ details: Row[] }>(
    'account/balance',
    account.epoch('account', 'orders', 'positions'),
  );
  const [price, setPrice] = useState(''),
    [qty, setQty] = useState(''),
    [kind, setKind] = useState(postOnly ? 'post_only' : 'limit');
  // Never bring back a previously selected market order when the book reopens.
  const only = postOnly ? 'post_only' : collecting ? 'limit' : '';
  if (only && kind !== only) {
    setKind(only);
    setQty('');
  }
  const book = books.data?.[0] || { asks: [], bids: [] };
  const t = ticker.data?.[0] || {},
    change = +t.last / +t.open24h - 1;
  const balances = balance.data ? (balance.data[0]?.details ?? []) : undefined;
  const refresh = () => {
    advance((n) => n + 1);
    market.refresh();
    account.refresh();
    if (advanced) business.refresh();
  };
  return (
    <>
      <div className="strip">
        <div>
          <b className="pair">
            {id.replace('-SWAP', '').replace('-', '/')}{' '}
            <small>{swap ? '永续' : product.name}</small>
          </b>
          <small>{id}</small>
        </div>
        <div>
          <b className={'price ' + (change > 0 ? 'pos' : change < 0 ? 'neg' : '')}>
            {t.last || '—'}
          </b>
          <small>
            {t.last && +t.open24h > 0
              ? (change >= 0 ? '+' : '') + (change * 100).toFixed(2) + '%'
              : '暂无涨跌幅'}
          </small>
        </div>
        <div>
          <small>24h 最高 / 最低</small>
          <b>
            {t.high24h || '—'} / {t.low24h || '—'}
          </b>
        </div>
        <div>
          <small>24h 成交量 ({swap ? '张' : id.split('-')[0]})</small>
          <b>{t.vol24h || '—'}</b>
        </div>
        <div>
          <small>最优买 / 卖</small>
          <b>
            <span className="pos">{book.bids[0]?.[0] || '—'}</span> /{' '}
            <span className="neg">{book.asks[0]?.[0] || '—'}</span>
          </b>
        </div>
        <div className="streams">
          <small>行情 · {market.status}</small>
          <small>账户 · {account.status}</small>
        </div>
      </div>
      {(ticker.error || balance.error) && <p role="alert">{ticker.error || balance.error}</p>}
      {swap && (
        <SwapQuotes futures={settings?.acctLv === '2'} state={state} spot={() => spot?.()} />
      )}
      <div className="cols">
        <Chart id={id} epoch={market.epoch} book={book} />
        <OrderBook
          id={id}
          epoch={market.epoch('trades')}
          book={book}
          last={t.last}
          error={books.error}
          pick={(p) => {
            setPrice(p);
            if (kind === 'market' || kind === 'optimal_limit_ioc') {
              setQty('');
              setKind('limit');
            }
          }}
        />
        <div className="order-panel">
          {stage === 'checking' && (
            <div className="depth-status" role="status">
              正在核对开盘时间…
            </div>
          )}
          {stage === 'collect' && (
            <div className="depth-status" role="status">
              <b>
                预挂单 · {new Date(+m.contTdSwTime).toLocaleString('zh-CN', { hour12: false })} 开盘
              </b>
              当前可挂限价单、改价和撤单。开盘前不成交，买一可能高于卖一。
            </div>
          )}
          {stage === 'guard' && (
            <div className="depth-status" role="status">
              <b>已开盘 · 连续交易</b>
              前 5 分钟单笔最多 10,000 USD，品种上限更低时按较低值执行。
            </div>
          )}
          {postOnly && (
            <div className="depth-status" role="status">
              <b>仅限挂单</b> 可改撤只挂单、撤销其他委托或追加保证金。
            </div>
          )}
          <AccountSettings
            revision={revision + account.epoch('orders') - account.epoch()}
            config={settings}
            error={config.error}
            busy={updating}
            lock={lock}
            refresh={() => {
              hold(settings);
              account.refresh();
            }}
          />
          {swap && settings?.acctLv === '1' ? (
            <div className="empty">现货模式下可查看行情。交易永续合约请先切换到合约模式。</div>
          ) : (
            <>
              {checking && <small role="status">{products.error || '正在核对交易对权限…'}</small>}
              <fieldset
                disabled={updating || !settings?.acctLv || checking || stage === 'checking'}
              >
                <nav className="order-tabs" aria-label="委托方式">
                  <button className={!advanced ? 'pick' : ''} onClick={() => toggle(false)}>
                    普通委托
                  </button>
                  <button
                    disabled={collecting}
                    className={advanced ? 'pick' : ''}
                    onClick={() => toggle(true)}
                  >
                    策略委托
                  </button>
                </nav>
                {advanced ? (
                  <StrategyTicket
                    kind={strategy}
                    pick={selectStrategy}
                    onPlaced={placed}
                    context={{ instrument: m, last: t.last, level: settings?.acctLv, ...state }}
                    refresh={refresh}
                  />
                ) : swap ? (
                  <SwapTicket
                    {...rules}
                    state={state}
                    epoch={
                      account.epoch('positions', 'orders', 'account') + market.epoch('mark-price')
                    }
                    {...{
                      instrument: m,
                      qty,
                      setQty,
                      balances,
                      refresh,
                      price,
                      setPrice,
                      kind,
                      setKind,
                    }}
                  />
                ) : (
                  <Ticket
                    collecting={collecting}
                    {...rules}
                    quoteFee={settings?.feeType === '1'}
                    {...{
                      instrument: m,
                      qty,
                      setQty,
                      balances,
                      refresh,
                      price,
                      setPrice,
                      kind,
                      setKind,
                    }}
                  />
                )}
              </fieldset>
            </>
          )}
        </div>
      </div>
      {advanced && (
        <StrategyActivity
          key={strategy + ':' + lastStrategy}
          kind={strategy}
          market={m}
          epoch={business.epoch('orders-algo', 'algo-advance') + account.epoch('orders')}
          status={business.status}
          refresh={refresh}
        />
      )}
      {swap && (
        <Positions
          postOnly={postOnly}
          id={id}
          state={state}
          epoch={account.epoch('positions', 'orders')}
          refresh={refresh}
        />
      )}
      <Activity
        user={user}
        confirmed={settings?.uid === user && !!settings?.perm?.split(',').includes('trade')}
        products={products.data}
        instrument={m}
        epoch={account.epoch}
        refresh={refresh}
        balances={balances}
        error={balance.error}
      />
    </>
  );
}
function SignedWorkspace({ user }: { user: string }) {
  const [ready, setReady] = useState(false);
  const [error, show] = useState('');
  useEffect(() => {
    let active = true;
    async function connect() {
      if (!crypto.subtle) throw Error('浏览器签名需要 HTTPS 或 localhost。');
      const [key] = await manage<Credentials>('keys', { trade: true });
      // A login in a second tab may have replaced the management session.
      const session = await request<Session>('/api/session');
      if (!active) return;
      if (session.user !== user) {
        location.reload();
        return;
      }
      await activate(key);
      if (active) setReady(true);
      else disconnect();
    }
    void connect().catch((e) => {
      if (active) show(message(e));
    });
    return () => {
      active = false;
      disconnect();
    };
  }, [user]);
  if (error)
    return (
      <div role="alert">
        {error} <button onClick={() => location.reload()}>重新连接</button>
      </div>
    );
  return ready ? <Workspace user={user} /> : <div className="empty">正在连接交易台…</div>;
}

function Workspace({ user }: { user: string }) {
  const [swap, change] = useState(false);
  const [family, select] = useState('BTC-USDT');
  return (
    <>
      <nav className="products">
        {['现货', '永续'].map((v, i) => (
          <button key={v} className={swap === !!i ? 'pick' : ''} onClick={() => change(!!i)}>
            {v}
          </button>
        ))}
      </nav>
      <Listing
        key={String(swap)}
        user={user}
        swap={swap}
        family={family}
        select={select}
        spot={() => change(false)}
      />
    </>
  );
}

function Listing({
  user,
  swap,
  spot,
  family,
  select,
}: {
  user: string;
  swap: boolean;
  spot: () => void;
  family: string;
  select: (s: string) => void;
}) {
  const [epoch, bump] = useState(0);
  const { data, error } = useSnapshot<Row>(
    'public/instruments?instType=' + (swap ? 'SWAP' : product.instType),
    epoch,
  );
  const update = useCallback(() => bump((n) => n + 1), []);
  useEffect(() => {
    const timer = window.setInterval(update, 15000);
    window.addEventListener('focus', update);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', update);
    };
  }, [update]);
  const list = availableMarkets(data, swap);
  const current = list.find((m) => (m.instFamily || m.instId) === family) || list[0];
  const active = current?.instFamily || current?.instId;
  useEffect(() => {
    if (active && active !== family) select(active);
  }, [active, family, select]);
  if (!current)
    return (
      <div className="empty">
        {error || (data ? '暂无可交易品种' : '加载交易对…')}{' '}
        <button onClick={() => bump(epoch + 1)}>刷新</button>
      </div>
    );
  return (
    <>
      {list.length > 1 && (
        <select
          aria-label="选择交易对"
          value={current.instId}
          onChange={(e) => {
            const picked = list.find((m) => m.instId === e.target.value);
            if (picked) select(picked.instFamily || picked.instId);
          }}
        >
          {list.map((m) => (
            <option key={m.instId} value={m.instId}>
              {m.instId}
              {m.state === 'post_only' ? ' · 仅限挂单' : ''}
            </option>
          ))}
        </select>
      )}
      <Terminal
        reloadListing={update}
        spot={spot}
        key={current.instId}
        instrument={current}
        user={user}
      />
    </>
  );
}
export function App() {
  const path = typeof location === 'undefined' ? '/' : location.pathname.replace(/\/$/, '');
  const [health, status] = useState('Checking API…'),
    [session, set] = useState<Session>(),
    [error, show] = useState('');
  useEffect(() => {
    function check() {
      void request<{ status: string }>('/health')
        .then((r) => status(r.status === 'ok' ? 'API online' : 'API unavailable'))
        .catch(() => status('API unavailable'));
    }
    check();
    const timer = setInterval(check, 15000);
    void request<Session>('/api/session')
      .then(set)
      .catch((e) => show(message(e)));
    return () => clearInterval(timer);
  }, []);
  return (
    <main className="desk">
      <header>
        <div className="bar">
          <b className="logo">
            <img src="/agory.svg" width="32" height="32" alt="" />
            Agory
          </b>
          <span className="mode">模拟环境</span>
          <small role="status" className={health === 'API online' ? 'pos' : ''}>
            {health}
          </small>
        </div>
        {session?.user && (
          <div className="bar">
            <b>{session.user}</b>
            {path && <a href="/">返回交易台</a>}
            {session.admin && <a href="/admin">管理</a>}
            <a href="/keys">API 密钥</a>
            <button
              onClick={() =>
                void request<Session>('/api/session', undefined, 'DELETE')
                  .then(() => location.reload())
                  .catch((e) => show(message(e)))
              }
            >
              退出
            </button>
          </div>
        )}
      </header>
      {error && (
        <div role="alert">
          {error} <button onClick={() => location.reload()}>重新连接</button>
        </div>
      )}
      {session?.user ? (
        path === '/admin' ? (
          session.admin ? (
            <Admin user={session.user} />
          ) : (
            <div className="empty">仅管理员可访问此页面</div>
          )
        ) : path === '/keys' ? (
          <Keys user={session.user} />
        ) : (
          <SignedWorkspace key={session.user} user={session.user} />
        )
      ) : session ? (
        <Login setup={session.setup} done={set} />
      ) : (
        !error && <div className="empty">正在连接本地交易所…</div>
      )}
    </main>
  );
}
