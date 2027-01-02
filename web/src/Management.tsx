import { useEffect, useRef, useState } from 'react';
import { positive } from './orders';
import { Members, Unlock } from './Members';
import { connectMaster } from './membersApi';
import { disconnect } from './signing';
import { Instruments } from './Instruments';
import {
  manage,
  creditCurrencies,
  creditId,
  keyNetworks,
  type Instrument,
  revoke,
  useManagement,
  type Account,
  type Credentials,
  type KeyInfo,
} from './accountApi';

export function LoginFields({ create }: { create: boolean }) {
  return (
    <>
      <label className="field">
        用户名
        <input
          name="user"
          autoComplete="username"
          required
          maxLength={48}
          pattern="[A-Za-z0-9_\-]{1,48}"
          title="1 至 48 位英文字母、数字、下划线或连字符"
        />
      </label>
      <label className="field">
        密码
        <input
          name="password"
          type="password"
          required
          minLength={8}
          maxLength={128}
          autoComplete={create ? 'new-password' : 'current-password'}
          placeholder="8 至 128 个字符"
        />
      </label>
    </>
  );
}
function Heading({
  title,
  description,
  model,
}: {
  title: string;
  description: string;
  model: ReturnType<typeof useManagement>;
}) {
  return (
    <>
      <div className="row">
        <div>
          <h1>{title}</h1>
          <small>{description}</small>
        </div>
        <button disabled={model.busy} onClick={model.refresh}>
          刷新
        </button>
      </div>
      <div role="alert">{model.error}</div>
      <div className="pos" role="status">
        {model.notice}
      </div>
    </>
  );
}
export function Admin({ user }: { user: string }) {
  const model = useManagement<Account>('admin/accounts');
  const markets = useManagement<Instrument>('admin/instruments');
  const [listings, showListings] = useState(false);
  const currencies = creditCurrencies(markets.rows);
  const [target, select] = useState(''),
    [ccy, currency] = useState('USDT'),
    [amount, setAmount] = useState('');
  const amountField = useRef<HTMLInputElement>(null);
  const pending = useRef<{ key: string; commandId: string } | null>(null);
  const accounts = model.rows || [];
  const selected = accounts.find((a) => a.user === target);
  return (
    <>
      <nav className="products manageTabs">
        <button
          className={!listings ? 'pick' : ''}
          onClick={() => {
            showListings(false);
            model.refresh();
          }}
        >
          账户与资金
        </button>
        <button
          className={listings ? 'pick' : ''}
          onClick={() => {
            showListings(true);
            markets.refresh();
          }}
        >
          品种管理
        </button>
      </nav>
      {listings ? (
        <Instruments model={markets} />
      ) : (
        <section className="manage">
          <Heading
            title="账户管理"
            description="创建本地账户，分配模拟资产并管理访问权限。"
            model={model}
          />
          <fieldset disabled={model.busy}>
            <div className="panels">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const form = e.currentTarget,
                    values = new FormData(form);
                  const name = values.get('user');
                  if (typeof name !== 'string') return;
                  void model.run(async () => {
                    await manage('admin/accounts', {
                      user: name,
                      password: values.get('password'),
                    });
                    form.reset();
                    select(name);
                    setAmount('');
                  }, '已创建账户 ' + name);
                }}
              >
                <h2>创建账户</h2>
                <LoginFields create />
                <button className="submit buyAct">创建账户</button>
              </form>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!selected || !positive(amount)) return;
                  void model.run(
                    async () => {
                      const key = JSON.stringify([target, ccy, amount]);
                      if (pending.current?.key !== key)
                        pending.current = { key, commandId: creditId() };
                      await manage('admin/credit', {
                        user: target,
                        ccy,
                        amount,
                        commandId: pending.current.commandId,
                      });
                      pending.current = null;
                      setAmount('');
                    },
                    target + ' 已入金 ' + amount + ' ' + ccy,
                  );
                }}
              >
                <h2>模拟入金</h2>
                <label className="field">
                  账户
                  <select
                    required
                    value={selected?.user || ''}
                    onChange={(e) => {
                      select(e.target.value);
                      setAmount('');
                    }}
                  >
                    <option value="">选择账户</option>
                    {accounts.map((a) => (
                      <option key={a.user}>{a.user}</option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  金额
                  <input
                    required
                    ref={amountField}
                    inputMode="decimal"
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                    placeholder="0"
                  />
                  <select
                    aria-label="入金币种"
                    value={ccy}
                    onChange={(e) => {
                      currency(e.target.value);
                      setAmount('');
                    }}
                  >
                    {currencies.map((code) => (
                      <option key={code}>{code}</option>
                    ))}
                  </select>
                </label>
                <div className="percent">
                  {(ccy === 'USDT' ? ['1000', '10000', '100000'] : ['0.1', '1', '10']).map((n) => (
                    <button key={n} type="button" onClick={() => setAmount(n)}>
                      {n} {ccy}
                    </button>
                  ))}
                </div>
                <button className="submit buyAct" disabled={!selected || !positive(amount)}>
                  确认入金
                </button>
              </form>
            </div>
            <h2>账户与资金</h2>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    {['账户', '角色', '状态', '币种', '可用', '冻结', '操作'].map((n) => (
                      <th key={n}>{n}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {accounts.map((a) => (
                    <tr key={a.user}>
                      <td>{a.user}</td>
                      <td>{a.admin ? '管理员' : '用户'}</td>
                      <td className={a.enabled ? 'pos' : 'neg'}>
                        {a.enabled ? '已启用' : '已停用'}
                      </td>
                      {(['ccy', 'availBal', 'frozenBal'] as const).map((k) => (
                        <td key={k}>
                          {a.balances.length
                            ? a.balances.map((b) => <div key={b.ccy}>{b[k]}</div>)
                            : '—'}
                        </td>
                      ))}
                      <td>
                        <button
                          onClick={() => {
                            select(a.user);
                            setAmount('');
                            amountField.current?.focus();
                          }}
                        >
                          入金
                        </button>
                        {a.user !== user && (
                          <button
                            onClick={() => {
                              const verb = a.enabled ? '停用' : '启用';
                              if (window.confirm('确认' + verb + '账户 ' + a.user + '？'))
                                void model.run(
                                  async () => {
                                    await manage('admin/status', {
                                      user: a.user,
                                      enabled: !a.enabled,
                                    });
                                  },
                                  '已' + verb + ' ' + a.user,
                                );
                            }}
                          >
                            {a.enabled ? '停用' : '启用'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!model.rows && !model.error && <div className="empty">加载账户中…</div>}
            </div>
          </fieldset>
        </section>
      )}
    </>
  );
}

export function ProtectedValue({ label, value }: { label: string; value: string }) {
  const [visible, toggle] = useState(false),
    [notice, report] = useState('');
  return (
    <div className="protected">
      <small>{label}</small>
      <code>{visible ? value : '••••••••' + (label === 'API Key' ? value.slice(-4) : '')}</code>
      <button type="button" onClick={() => toggle(!visible)}>
        {visible ? '隐藏' : '显示'}
      </button>
      <button
        type="button"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            report('已复制');
          } catch {
            report('请显示后手动复制');
          }
        }}
      >
        复制
      </button>
      <small role="status">{notice}</small>
    </div>
  );
}
function date(value: string) {
  const created = new Date(/^\d+$/.test(value) ? Number(value) : value);
  return Number.isNaN(created.getTime())
    ? value
    : created.toLocaleString('zh-CN', { hour12: false });
}
export function Keys({ user }: { user?: string }) {
  const [access, select] = useState<KeyInfo>();
  const [connected, setConnected] = useState(false);
  const attempt = useRef(0);
  function invalidate() {
    ++attempt.current;
    disconnect();
  }
  function close() {
    invalidate();
    select(undefined);
    setConnected(false);
  }
  const model = useManagement<KeyInfo>('keys');
  const [secret, save] = useState<Credentials>();
  useEffect(() => {
    const clear = () => {
      save(undefined);
      close();
    };
    window.addEventListener('pagehide', clear);
    return () => {
      window.removeEventListener('pagehide', clear);
      invalidate();
    };
  }, []);
  async function connect(key: KeyInfo, credentials: Credentials) {
    if (!user) return;
    const token = ++attempt.current;
    await connectMaster(user, credentials);
    if (token !== attempt.current) {
      disconnect();
      return;
    }
    select(key);
    setConnected(true);
    save(undefined);
  }
  if (user && access) {
    if (connected) return <Members user={user} access={access} close={close} />;
    return <Unlock access={access} close={close} connect={(creds) => connect(access, creds)} />;
  }
  const fresh = model.rows?.find((k) => k.apiKey === secret?.apiKey);
  return (
    <section className="manage">
      <Heading
        title="API 密钥"
        description="密钥仅用于本地模拟账户。按需授予交易权限。"
        model={model}
      />
      <fieldset disabled={model.busy}>
        {secret ? (
          <section className="reveal">
            <h2>请立即保存密钥</h2>
            <p>Secret Key 和 Passphrase 仅显示一次，关闭或离开后无法再次查看。</p>
            {[
              ['API Key', secret.apiKey],
              ['Secret Key', secret.secretKey],
              ['Passphrase', secret.passphrase],
            ].map(([label, value]) => (
              <ProtectedValue key={label} label={label} value={value} />
            ))}
            <button className="submit buyAct" onClick={() => save(undefined)}>
              已保存，关闭
            </button>
            {user && fresh && (
              <button
                className="submit"
                onClick={() => void model.run(() => connect(fresh, secret), '')}
              >
                已保存，进入子账户
              </button>
            )}
          </section>
        ) : (
          <form
            className="newkey"
            onSubmit={(e) => {
              e.preventDefault();
              const form = e.currentTarget,
                values = new FormData(form);
              const raw = values.get('label');
              const label = typeof raw === 'string' ? raw.trim() : '';
              if (!label) return;
              void model.run(async () => {
                const [created] = await manage<Credentials>('keys', {
                  label,
                  trade: values.get('scope') === 'trade',
                  ip: keyNetworks(values.get('ip')),
                });
                save(created);
                form.reset();
              }, '密钥已生成');
            }}
          >
            <label className="field">
              名称
              <input
                name="label"
                aria-label="密钥名称"
                maxLength={64}
                required
                pattern=".*\S.*"
                placeholder="例如 本地行情工具"
              />
            </label>
            <label className="field">
              权限
              <select aria-label="密钥权限" name="scope">
                <option value="read">只读</option>
                <option value="trade">读取与交易</option>
              </select>
            </label>
            <div className="key-networks">
              <label className="field">
                绑定 IP
                <input
                  name="ip"
                  aria-label="绑定 IP"
                  aria-describedby="key-sources"
                  placeholder="例如 127.0.0.1,::1"
                  maxLength={1000}
                  autoComplete="off"
                  spellCheck={false}
                />
              </label>
              <small id="key-sources">
                留空不限制来源。最多 20 个 IPv4、IPv6 地址或 CIDR 网段，用英文逗号分隔。
              </small>
            </div>
            <button className="submit buyAct">生成密钥</button>
          </form>
        )}
        <h2>我的密钥</h2>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {['名称', '标识', '权限', '绑定 IP', '创建时间', '操作'].map((n) => (
                  <th key={n}>{n}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {model.rows?.map((k) => (
                <tr key={k.apiKey}>
                  <td>{k.label}</td>
                  <td>
                    <ProtectedValue label="API Key" value={k.apiKey} />
                  </td>
                  <td>{k.trade ? '读取与交易' : '只读'}</td>
                  <td className="key-addresses">{k.ip || '未限制'}</td>
                  <td>{date(k.created)}</td>
                  <td>
                    {user && !secret && <button onClick={() => select(k)}>子账户</button>}
                    <button
                      onClick={() => {
                        if (
                          window.confirm(
                            '确认撤销 ' + k.label + '？使用此密钥的程序将失去访问权限。',
                          )
                        )
                          void model.run(async () => {
                            await revoke(k.apiKey);
                            if (secret?.apiKey === k.apiKey) save(undefined);
                          }, '已撤销 ' + k.label);
                      }}
                    >
                      撤销
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!model.rows?.length && !model.error && (
            <div className="empty">{model.rows ? '暂无 API 密钥' : '加载密钥中…'}</div>
          )}
        </div>
      </fieldset>
    </section>
  );
}
