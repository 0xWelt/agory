import { useRef, useState } from 'react';
import type { Credentials } from './accountApi';
import { ApiError, message, useSnapshot } from './market';
import {
  memberKeys,
  options,
  issueKey,
  updateKey,
  keyChanges,
  deleteKey,
  type MemberKey,
} from './memberKeyApi';
import { ProtectedValue } from './ProtectedValue';

type Props = { user: string; name: string; canWrite: boolean; lock: (flag: boolean) => void };

export function MemberKeys({ user, name, canWrite, lock }: Props) {
  const [revision, bump] = useState(0),
    [busy, wait] = useState(false);
  const [current, edit] = useState<MemberKey>(),
    [secret, save] = useState<Credentials>();
  const [note, report] = useState(''),
    [error, show] = useState('');
  const active = useRef(false);
  const listing = useSnapshot<MemberKey>(
    memberKeys + '?subAcct=' + encodeURIComponent(name),
    revision,
  );
  function refresh() {
    bump((n) => n + 1);
  }
  function change(row?: MemberKey) {
    edit(row);
    report('');
    show('');
  }
  async function run(action: () => Promise<Credentials | void>, success: string) {
    if (active.current || !canWrite || secret) return;
    active.current = true;
    wait(true);
    lock(true);
    show('');
    report('');
    let hold = false;
    try {
      const value = await action();
      if (value) {
        hold = true;
        save(value);
      }
      edit(undefined);
      report(success);
    } catch (failure) {
      if (failure instanceof ApiError)
        show(
          failure.code === '59502'
            ? '该账户已有同名密钥。'
            : failure.code === '59506'
              ? '该密钥已不存在。'
              : message(failure),
        );
      else show('未能确认操作结果，请先检查刷新后的密钥列表。');
    } finally {
      active.current = false;
      wait(false);
      lock(hold);
      refresh();
    }
  }
  return (
    <section className="member-detail">
      <div className="row">
        <h2>{name} · 成员密钥</h2>
        <button disabled={busy} onClick={refresh}>
          刷新密钥
        </button>
      </div>
      <div className="pos" role="status">
        {note}
      </div>
      <div role="alert">{error}</div>
      {secret ? (
        <section className="reveal">
          <h2>{name} · 请立即保存密钥</h2>
          <p>Secret Key 和 Passphrase 仅在本次签发时返回。</p>
          <ProtectedValue label="API Key" value={secret.apiKey} />
          <ProtectedValue label="Secret Key" value={secret.secretKey} />
          <ProtectedValue label="Passphrase" value={secret.passphrase} />
          <button
            className="submit buyAct"
            onClick={() => {
              save(undefined);
              report('');
              lock(false);
            }}
          >
            已保存，关闭成员密钥
          </button>
        </section>
      ) : canWrite ? (
        <form
          className="newkey"
          key={current?.apiKey ?? 'new'}
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            if (busy) return;
            let fields;
            try {
              fields = options(new FormData(e.currentTarget));
            } catch (problem) {
              show(message(problem));
              return;
            }
            if (current) {
              const patch = keyChanges(current, fields);
              if (!Object.keys(patch).length) {
                show('请修改名称、权限或绑定 IP。');
                return;
              }
              if (
                !window.confirm(
                  '确认修改 ' +
                    name +
                    ' 的 ' +
                    current.label +
                    '？' +
                    (patch.ip === '' ? '将解除 IP 限制。' : '') +
                    '已有私有连接将断开。',
                )
              )
                return;
              void run(() => updateKey(user, name, current, patch), '已更新 ' + fields.label);
            } else void run(() => issueKey(user, name, fields), '已签发 ' + fields.label);
          }}
        >
          <fieldset disabled={busy}>
            <label className="field">
              名称
              <input
                aria-label="成员密钥名称"
                required
                name="label"
                maxLength={50}
                pattern="[A-Za-z0-9]+"
                defaultValue={current?.label}
                placeholder="1 至 50 位字母或数字"
              />
            </label>
            <label className="field">
              权限
              <select
                aria-label="成员密钥权限"
                name="perm"
                defaultValue={current?.perm ?? 'read_only'}
              >
                <option value="read_only">只读</option>
                <option value="read_only,trade">读取与交易</option>
              </select>
            </label>
          </fieldset>
          <fieldset disabled={busy}>
            <label className="field">
              绑定 IP
              <input
                aria-label="成员绑定 IP"
                name="ip"
                defaultValue={current?.ip}
                placeholder="留空不限制来源"
              />
            </label>
            <small>
              {current ? '修改后需重新连接。' : '签发时自动生成口令。'}最多 20
              个地址或网段，用英文逗号分隔。
            </small>
            <div className="row">
              <button className="submit buyAct">{current ? '保存成员密钥' : '签发成员密钥'}</button>
              {current && (
                <button type="button" onClick={() => change()}>
                  取消修改
                </button>
              )}
            </div>
          </fieldset>
        </form>
      ) : (
        <p>管理成员密钥需绑定 IP 的主账户交易密钥。</p>
      )}
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>名称</th>
              <th>标识</th>
              <th>权限</th>
              <th>绑定 IP</th>
              <th>创建时间</th>
              {canWrite && <th>操作</th>}
            </tr>
          </thead>
          <tbody>
            {listing.data?.map((row) => (
              <tr key={row.apiKey}>
                <td>{row.label}</td>
                <td>
                  <ProtectedValue label="API Key" value={row.apiKey} />
                </td>
                <td>{row.perm.split(',').includes('trade') ? '读取与交易' : '只读'}</td>
                <td>{row.ip || '不限'}</td>
                <td>{new Date(+row.ts).toLocaleString('zh-CN', { hour12: false })}</td>
                {canWrite && (
                  <td>
                    <button disabled={busy || !!secret} onClick={() => change(row)}>
                      修改密钥
                    </button>
                    <button
                      disabled={busy || !!secret}
                      onClick={() => {
                        if (
                          window.confirm(
                            '确认撤销 ' + name + ' 的 ' + row.label + '？已有委托将保留。',
                          )
                        )
                          void run(() => deleteKey(user, name, row.apiKey), '已撤销 ' + row.label);
                      }}
                    >
                      撤销成员密钥
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
        {!listing.data?.length && (
          <div className="empty">
            {listing.error || (listing.data ? '暂无成员密钥' : '读取中…')}
          </div>
        )}
      </div>
    </section>
  );
}
