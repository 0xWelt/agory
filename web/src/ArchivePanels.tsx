import { useState } from 'react';
import type { Row } from './market';
import {
  explain,
  issueDates,
  labels,
  loadFiles,
  marketPath,
  quarters,
  resource,
  statement,
  type Entry,
  type Frequency,
  type Module,
} from './archives';

const types = [
  ['1', '划转'],
  ['2', '交易'],
  ['5', '强平'],
  ['6', '保证金调整'],
  ['8', '资金费'],
  ['32', '移仓'],
] as const;

export function BillArchive() {
  const [periods] = useState(() => quarters(Date.now()));
  const [i, pick] = useState(0);
  const [selected, filter] = useState<string[]>([]);
  const [report, show] = useState<Row>();
  const [busy, wait] = useState(false);
  const [error, warn] = useState('');
  const which = periods[i];
  if (!which) return null;
  function clear() {
    show(undefined);
    warn('');
  }
  async function request(apply: boolean) {
    wait(true);
    clear();
    try {
      show(
        await statement(
          { ...which, ...(selected.length ? { type: selected.join(',') } : {}) },
          apply,
        ),
      );
    } catch (reason) {
      warn(explain(reason));
    } finally {
      wait(false);
    }
  }
  async function save() {
    if (!report?.fileHref) return;
    wait(true);
    warn('');
    try {
      const path = resource(report.fileHref, location.origin, true);
      if (!path) throw Error('请重新查询下载链接。');
      const res = await fetch(path, {
        credentials: 'same-origin',
        redirect: 'error',
        cache: 'no-store',
        referrerPolicy: 'no-referrer',
      });
      if (!res.ok || res.headers.get('Content-Type') !== 'application/zip')
        throw Error('下载链接不可用，请重新查询。');
      const file = URL.createObjectURL(await res.blob());
      const el = document.createElement('a');
      el.href = file;
      el.download = 'bills-' + which.year + '-' + which.quarter + '.zip';
      try {
        el.click();
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(file), 30000);
      }
    } catch {
      warn('下载未完成，请重新查询进度。');
      show(undefined);
    } finally {
      wait(false);
    }
  }
  return (
    <details className="archives">
      <summary>导出季度账单</summary>
      <fieldset disabled={busy}>
        <div className="archive-filters">
          <select
            aria-label="账单季度"
            value={i}
            onChange={(e) => {
              pick(+e.target.value);
              clear();
            }}
          >
            {periods.map(({ year, quarter }, index) => (
              <option key={year + quarter} value={index}>
                {year} {quarter}
              </option>
            ))}
          </select>
          <div role="group" aria-label="账单类型" className="archive-options">
            <button
              aria-pressed={!selected.length}
              onClick={() => {
                filter([]);
                clear();
              }}
            >
              全部
            </button>
            {types.map(([code, label]) => (
              <button
                key={code}
                aria-pressed={selected.includes(code)}
                onClick={() => {
                  filter(
                    selected.includes(code)
                      ? selected.filter((v) => v !== code)
                      : [...selected, code],
                  );
                  clear();
                }}
              >
                {label}
              </button>
            ))}
          </div>
          <button className="archive-submit" onClick={() => void request(true)}>
            申请账单
          </button>
          <button onClick={() => void request(false)}>查询进度</button>
        </div>
      </fieldset>
      <small>
        按 UTC 自然季度 · 2021 年首季从 2 月起 · 申请后约 2 小时可下载，30 天内可重新取链接
      </small>
      <div className="archive-status" role="status">
        {busy
          ? '请求中…'
          : error ||
            (report && (
              <>
                {report.state === 'failed'
                  ? '生成失败，请重新申请。'
                  : report.state === 'finished'
                    ? '账单已生成'
                    : '账单生成中'}
                {report.ts && (
                  <time>
                    申请于 {new Date(+report.ts).toLocaleString('zh-CN', { hour12: false })}
                  </time>
                )}
                {report.state === 'finished' && (
                  <>
                    <button className="archive-submit" onClick={() => void save()}>
                      下载账单 ZIP
                    </button>
                    <small>链接有效期 5.5 小时</small>
                  </>
                )}
              </>
            ))}
      </div>
    </details>
  );
}

export function MarketArchive({ id }: { id: string }) {
  const swap = id.endsWith('-SWAP');
  const [dates] = useState(() => issueDates(Date.now()));
  const [freq, period] = useState<Frequency>('daily');
  const [module, choose] = useState<Module>('1');
  const [all, combine] = useState(false);
  const [from, start] = useState(dates.daily);
  const [through, end] = useState(dates.daily);
  const [items, show] = useState<Entry[]>();
  const [error, warn] = useState('');
  const [busy, wait] = useState(false);
  const both = freq === 'daily' && (module === '3' || all);
  const path = marketPath(id, module, freq, from, through, both);
  function clear() {
    show(undefined);
    warn('');
  }
  async function load() {
    wait(true);
    clear();
    try {
      show(await loadFiles(path));
    } catch (reason) {
      warn(explain(reason));
    } finally {
      wait(false);
    }
  }
  return (
    <details className="archives">
      <summary>下载历史行情</summary>
      <fieldset className="archive-filters" disabled={busy}>
        <select
          aria-label="行情文件类型"
          value={module}
          onChange={(e) => {
            choose(e.target.value as Module);
            clear();
          }}
        >
          {Object.entries(labels)
            .filter(([code]) => swap || code !== '3')
            .map(([code, label]) => (
              <option key={code} value={code}>
                {label}
              </option>
            ))}
        </select>
        <select
          aria-label="归档频率"
          value={freq}
          onChange={(e) => {
            const f = e.target.value as Frequency;
            period(f);
            start(dates[f]);
            end(dates[f]);
            clear();
          }}
        >
          <option value="daily">按日</option>
          <option value="monthly">按月</option>
        </select>
        <select
          aria-label="归档市场"
          value={both ? 'all' : 'one'}
          disabled={freq === 'monthly' || module === '3'}
          onChange={(e) => {
            combine(e.target.value === 'all');
            clear();
          }}
        >
          <option value="one">{id}</option>
          <option value="all">{swap ? '全部永续' : '全部现货'}</option>
        </select>
        <label>
          从
          <input
            type={freq === 'daily' ? 'date' : 'month'}
            placeholder={freq === 'daily' ? 'YYYY-MM-DD' : 'YYYY-MM'}
            value={from}
            aria-label="归档开始日期"
            onChange={(e) => {
              start(e.target.value);
              clear();
            }}
          />
        </label>
        <label>
          至
          <input
            type={freq === 'daily' ? 'date' : 'month'}
            placeholder={freq === 'daily' ? 'YYYY-MM-DD' : 'YYYY-MM'}
            value={through}
            aria-label="归档结束日期"
            onChange={(e) => {
              end(e.target.value);
              clear();
            }}
          />
        </label>
        <button className="archive-submit" disabled={!path} onClick={() => void load()}>
          查询文件
        </button>
      </fieldset>
      <small>
        UTC+8 · 可查询连续 10 {freq === 'daily' ? '天' : '个月'} · 最后一个交易日的两天后提供
      </small>
      <div role="status" className="archive-status">
        {busy
          ? '查询中…'
          : error ||
            (!path
              ? '请检查日期和查询范围。'
              : items && !items.length
                ? '暂无可下载的行情文件'
                : '')}
      </div>
      {items?.map((item) => {
        const href = resource(item.url, location.origin, false);
        return (
          <div key={item.filename} className="archive-item">
            <span>{item.filename}</span>
            <small>{item.sizeMB === '0' ? '< 0.01' : item.sizeMB} MB</small>
            {href ? (
              <a href={href} download={item.filename} rel="noreferrer">
                下载
              </a>
            ) : (
              <small>链接不可用</small>
            )}
          </div>
        );
      })}
    </details>
  );
}
