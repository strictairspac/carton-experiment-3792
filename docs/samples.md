# 备样单

备样单（sample sheet）给一批买家逐户列出应领的纸型，并把这张单固定在一版完整报价上。

## 生成

`POST /v1/sample-sheet`（`editor`）或 `python3 -m app --role editor sample-sheet examples/sample-sheet.json`。

- `households`：稳定买家标识列表，1–500 个，必须唯一。缺省为 `count`（1–500）加 `prefix`（默认 `buyer-`）；两者都省略时使用展厅 96 户样例 `buyer-0 … buyer-95`。
- `request`：`board`、`boxes`，可选 `days`（默认 21）与 `surface`（默认 `showroom`）。也可直接在顶层写这几个字段。
- `focus_paper`：开裁关注的纸型，默认 `CT-50`。
- `today`：用于推算寄件日期的 ISO 日期，默认当天。
- `must_ship_today`：为真时建议今日开裁。
- `new_price`：可选的分/箱新价，用来重算换价风险。
- `generation` / `expected_generation`：固定到某一历史版本；省略时固定到当前发布。

返回中：

- `lines`：每户一行 `household`、`paper`（该户自己报价单上的第一款）、`sample_copies`、`pallets` 等。
- `tally`：各纸型份数。`focus_count` 与 `ct50_samples` 都取实际首选，不做整批合并。
- `advice`：开裁建议。

每户都用**自己的标识**做稳定分流，所以同一批买家不会因为换了一个操作员身份而整体落到同一支上。预览会把这张单作为待签记录保存；同一版本重复预览不会重复登记。

## 领取与签回

`POST /v1/sample-sheet/sign` 需要 `Idempotency-Key`（`editor` 或 `publisher`）。

- 单号由「固定版本 + 完整定义」派生，签回时重算即可校验，不依赖当前目录。
- 同一单号只允许一次签回；两名值班员并发重试时只有一次 `recorded: true`，同一账号同一幂等键重放直接读回原响应。
- 换价并重新发布后，旧单仍是旧版报价的完整记录，`generation`、`lines`、`tally` 不变；新单号为另一版报价。
- 待签单在目录切换后仍可按单号签回。

读取：`GET /v1/sample-sheets?sheet_id=…` 读单张，`?limit=…` 列最近单据。

## 开裁建议

`advice` 同时给出两种做法：

| 做法 | 寄件日 | 换价时白裁 |
|---|---|---|
| `cut_now` | 今天 | `wasted_if_repriced`：只有关注纸型为实际首选的户数会作废 |
| `wait_for_price` | 明天 | 0，按实际首选用纸 |

`potential_waste` 是对 `cut_now` 的估计：给了 `new_price` 就按该价重算每户首选，没给就按「关注纸型不再是任何一户首选」的最坏情况。`replacement_if_repriced` 列出换价后这批买家改领的纸型与户数。`recommendation` 在 `must_ship_today` 为真时取 `cut_now`，否则取 `wait_for_price`。
