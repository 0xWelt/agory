# Upgrading an agent from Agory 0.2.0

[English](#english) · [简体中文](#简体中文)

## English

Use the [tagged API guide](https://github.com/0xWelt/agory/blob/v0.2.0/docs/API.md) for the **0.2.0 distribution**. For **0.3.0**, use the [0.3.0 API guide](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md). The [current guide](API.md) follows the source checkout. Identify a source build by its Git commit and inspect the running server at `/openapi.json`.

### Before switching

1. Pause agent submissions. Record pending orders, recent fills, balances and open positions. Keep the 0.2.0 server and a [consistent backup](operations.md#health-access-and-recovery) together. A running database can have committed data in its WAL.
2. Start 0.3.0 with a **copy** of that market on a separate port using `uvx --python 3.14 agory@0.3.0 serve --port 18080 --db market-copy.sqlite3` or the [source build](operations.md#python-and-the-bundled-terminal). Run a single server per database. Use the terminal built from the same commit.
3. Sign the comparison queries with an existing labeled Agory key. Compare order and trade IDs, quantities, held funds and positions. A browser session must obtain a fresh temporary key after a restart. If you roll back, restore the saved copy with its original build. A restore discards changes made since the backup.

### What to change

| Client behavior | Current source build |
| --- | --- |
| Authentication | [Sign private REST requests](API.md#connect-an-agent) and send WebSocket `login` on every private connection. Cookies only authorize local session and administration tasks. |
| Instrument selection | Use `instId` in REST orders. For WS orders, amend and cancel, read the integer `instIdCode` from this server's `public/instruments` for the corresponding `instType`. Refresh the list after reconnecting. |
| Amend and cancel batches | REST uses `amend-batch-orders` and `cancel-batch-orders`. WS uses `batch-amend-orders` and `batch-cancel-orders`. Check every `sCode`, including when the envelope reports partial success. |
| Deadlines and retries | Remove `Idempotency-Key`. Use `expTime` only on order placement and amendment, including batches. Assign a fresh `clOrdId` before submission. If the reply is lost, look up the order by instrument and client ID before deciding what remains to do. |
| SPOT | A market order can shrink to available funds. Set `banAmend` to `true` to reject that adjustment. Interpret `sz` using `tgtCcy`. Accumulated fills use base units. |
| SWAP | `close-position` acknowledges only `instId`, `posSide`, `clOrdId` and `tag`. [Reconcile the close](API.md#reconcile-a-position-close) using orders, fills and the current leg. A flat position may appear with `pos="0"`. A new cycle can reuse a `posId`. |
| Account and execution events | Read `acctStpMode` on account configuration and `stpMode` on orders. Subscribe to `orders` with `instType` before trading. Local Lv1 accounts receive `64003` on the [VIP4 fills channel](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-fills-channel). Use REST fills for reconciliation. |
| Market data | Check `idxPx` and `markPx` directly. Remove dependencies on `valid` or `stale`. Rebuild `books` from a snapshot and follow `prevSeqId` → `seqId`. Resubscribe on a broken link. The checksum is zero. `trades` aggregates matches and `trades-all` reports individual fills. |
| History and limits | Recent fills cover 3 days. Recent orders and bills cover 7 days, with a 2-hour window for unfilled cancellations in recent orders. Use the corresponding history or archive endpoints for up to 3 months. [Order quotas](API.md#request-limits) apply across keys and transports. Back off on rate errors and reconcile uncertain writes. |

### Check before resuming

With two test accounts, place a sell for 10 BTC at 100 USDT. Have the other account buy 4 at 101. The resting price is 100. Confirm 4 filled and 6 frozen, then cancel and confirm 6 released. On an isolated swap position of 3 contracts, provide one contract of closing liquidity. A successful close request can leave **2 contracts open**. Repeat the read checks after a restart. The [package check](../.github/smoke.py) exercises both scenarios with disposable accounts.

## 简体中文

使用 **0.2.0 发行包**时请查阅[对应版本的接口文档](https://github.com/0xWelt/agory/blob/v0.2.0/docs/API.md)。**0.3.0** 请参阅[该版接口文档](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md)。[当前文档](API.md)跟随源码更新。核对源码部署时请记录 Git 提交，并查看运行中实例的 `/openapi.json`。

### 切换前

1. 暂停 Agent 提交，记录活动订单、近期成交、余额和持仓。保留 0.2.0 服务和[一致性备份](operations.md#health-access-and-recovery)。运行中的 SQLite 可能还有已提交数据留在 WAL。
2. 在独立端口用市场**副本**运行 `uvx --python 3.14 agory@0.3.0 serve --port 18080 --db market-copy.sqlite3`，也可以使用[源码构建](operations.md#python-and-the-bundled-terminal)。每个库只启动一个服务，交易台和后端使用同一提交。
3. 用原有的具名 Agory 密钥签名查询，核对订单号、成交编号、数量、冻结及持仓。浏览器重启连接时会重新申请临时密钥。若需回退，使用旧版本和切换前保存的副本。恢复备份会丢失备份后的变化。

### 客户端改动

| 场景 | 当前源码的行为 |
| --- | --- |
| 认证 | [私有 REST 逐次签名](API.md#connect-an-agent)，私有 WS 每次连接都发 `login`。Cookie 仅用于站点会话和本地管理。 |
| 品种选择 | REST 交易使用 `instId`。WS 下单、改单和撤单使用整数 `instIdCode`，从当前实例按 `instType` 查询 `public/instruments` 获取。重连后重新拉取品种。 |
| 批量改撤 | REST 用 `amend-batch-orders` 和 `cancel-batch-orders`。WS 用 `batch-amend-orders` 和 `batch-cancel-orders`。部分成功时也要逐项检查 `sCode`。 |
| 超时和重试 | 移除 `Idempotency-Key`。只有下单、改单及其批量操作使用 `expTime`。提交前生成新的 `clOrdId`，丢失回执时先按品种和客户订单号查单，再决定剩余操作。 |
| 现货 | 市价单可能按可用资金缩量。若资金不足时希望整单拒绝，设置 `banAmend` 为 `true`。按 `tgtCcy` 解读 `sz`，累计成交量以基础资产计。 |
| 永续 | `close-position` 只回报 `instId`、`posSide`、`clOrdId` 和 `tag`。用订单、成交和对应方向的持仓[确认平仓结果](API.md#reconcile-a-position-close)。平仓后可能查到 `pos="0"` 的记录，再次开仓可能复用 `posId`。 |
| 账户与成交 | 账户配置读 `acctStpMode`，订单读 `stpMode`。交易前带 `instType` 订阅 `orders`。本地 Lv1 账户订阅[私有 fills 频道](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-fills-channel)会收到 `64003`，可用 REST 查询成交。 |
| 行情 | 直接检查 `idxPx` 和 `markPx`，移除对 `valid` 和 `stale` 的依赖。`books` 从快照起步，按 `prevSeqId` 和 `seqId` 衔接，断链后重订。校验和固定为零。`trades` 聚合成交，`trades-all` 逐笔推送。 |
| 历史与限频 | 近期成交可查 3 天，近期订单和账单可查 7 天，其中完全未成交的撤单在近期订单中保留 2 小时。更早数据可查对应的 3 个月历史或归档接口。同账户的不同密钥和两种传输共享[交易额度](API.md#request-limits)。限频时退避，写入结果不明时先对账。 |

### 恢复提交前复核

用两个测试账户验证。甲以 100 USDT 挂卖 10 BTC，乙以 101 买入 4 BTC，应按挂单价 100 成交。确认甲成交 4、冻结 6，撤单后释放 6。逐仓永续开仓 3 张，仅提供 1 张平仓流动性。平仓受理成功后应仍有 **2 张持仓**。重启后再核对一次。[安装包检查](../.github/smoke.py)使用临时账户验证这两个场景。
