# creator-isolation-cli

> **Companion Short-Video Growth & Production Stack**:
> - **Audit your 0-3s hook & retention pacing before publishing**: [AdHook X-Ray (`https://tools.intellifin.org/adhook-xray`)](https://tools.intellifin.org/adhook-xray) inspects opening hooks, subtitle WPM density, and drop-off triggers from SRT/VTT scripts or MP4 clips (includes 1 free daily audit; `$9` Starter / `$29` Agency packs, no subscription).
> - **Need commercial 4K vertical product & menu reels?**: [IntelliFin Reels Studio (`https://studio.intellifin.org/reels/`)](https://studio.intellifin.org/reels/) delivers studio-graded 9:16 commercial reels for e-commerce brands and independent restaurants.

**License**: MIT | **Python**: `>=3.10` | **Runtime Dependencies**: `0` (100% Python standard library)

Zero-dependency Python (`>=3.10`) pre-publish safety guard and profile-isolation CLI for multi-account short-video operations (Douyin, TikTok, YouTube Shorts, Instagram Reels, WeChat Channels).

Multi-brand creator teams and local automation pipelines fail in three predictable ways: cross-contaminating browser cookies across vertical channels, uploading Brand A's video into Brand B's logged-in studio tab, or forgetting mandatory synthetic media (`AIGC`) disclosures. `creator-isolation-cli` puts deterministic OS and DOM guardrails in front of your Playwright or Chromium runner.

[中文文档请见下方 (Chinese Documentation Below)](#中文说明--多账号物理隔离与防错发门禁-cli)

## Core Guardrails

| Guardrail | Mechanism | Deterministic Exit Code |
| :--- | :--- | :--- |
| **Physical Profile Isolation** | Maps every `account_key` to a dedicated `profile_id` and isolated `user_data_dir` with `ephemeral_context_close` teardown | `0` (Plan verified) |
| **Pre-Publish Identity Hard Fuse** | Compares live DOM `observed_creator_id` + `observed_nickname` against registry anchors before file upload | **`2`** (`IdentityMismatchError`) |
| **Inactive / Unbound Account Block** | Rejects `pending_qr_login` accounts or entries missing `expected_creator_id` | **`3`** (`AccountNotActiveError`) |
| **Missing Asset Preflight** | Verifies target `.mp4` exists on disk prior to launching browser context | **`4`** (`VideoFileMissingError`) |
| **Schedule & Hashtag Schema Check** | Validates ISO-8601 `--schedule` timestamps and non-empty hashtag lists | **`5`** (`InvalidArgumentError`) |
| **Process-Level Serial Mutex** | Non-blocking `fcntl.flock` (`LOCK_EX \| LOCK_NB`) prevents concurrent browser sessions from colliding | **`6`** (`BrowserLockBusyError`) |
| **GB 45438-2025 Synthetic Label Check** | Enforces explicit synthetic/AIGC declaration flags per account or CLI `--aigc` switch | Built into payload |
| **16-Column Metrics CSV Export** | Normalizes creator studio retention (`bounce_2s`, `completion_5s`, `completion_full`) with explicit `UNKNOWN` null-fill | Standardized CSV |

## 30-Second Quick Start

```bash
# 1. Copy the sanitized example registry to your local untracked config
cp examples/accounts.example.json accounts.json

# 2. Inspect registered accounts and isolation rules
python3 creator_isolation_cli.py accounts

# 3. Verify pre-publish identity anchor (returns exit code 2 on mismatch)
python3 creator_isolation_cli.py verify-anchor \
  --account brand_alpha \
  --observed-id creator_alpha_1001 \
  --observed-nick "Alpha Demo Studio"

# 4. Dry-run an isolated publish plan with ISO-8601 schedule & AIGC flag
python3 creator_isolation_cli.py publish \
  --account brand_alpha \
  --video ./sample_reel.mp4 \
  --title "Why Cold Brew Extracts 67% Less Acid Than Espresso" \
  --tags "foodscience,coffee,extraction" \
  --schedule "2026-12-06T19:00:00+08:00" \
  --aigc \
  --dry-run

# 5. Run the offline test & compliance suite
pytest -q
```

## Pluggable Browser Driver

By default, `creator-isolation-cli` passes a verified JSON isolation contract into `global_rules.driver_command` (or the `CREATOR_ISOLATION_DRIVER` environment variable) using the `{payload_json}` placeholder:

```json
{
  "driver_command": [
    "node",
    "scripts/playwright_isolated_runner.mjs",
    "--payload={payload_json}"
  ]
}
```

Inside your Playwright / Chromium script:
1. Launch `chromium.launchPersistentContext(payload.userDataDir)` so cookies, IndexedDB, and storage stay physically separated per channel.
2. Read the creator handle displayed in the studio header and invoke `creator-isolation-cli verify-anchor --account <key> --observed-id <dom_id>` (or check `payload.expectedCreatorId` directly). Abort immediately with exit code `2` on mismatch.
3. Close all pages and tear down ephemeral contexts (`ephemeral_context_close`) in `finally` blocks, and never script cross-account follows, likes, or comments (`FORBIDDEN_NO_MUTUAL_FOLLOW_LIKE_COMMENT`).

## 中文说明 · 多账号物理隔离与防错发门禁 CLI

> **短视频增长与商业成片配套工具**：
> - **发布前 0-3 秒钩子与完播节奏诊断**：[AdHook X-Ray (`https://tools.intellifin.org/adhook-xray`)](https://tools.intellifin.org/adhook-xray) 支持粘贴脚本或上传 SRT/VTT/视频片段，逐秒定位前 3 秒划走风险点与字幕语速密度（每日含免费额度，支持 `$9` / `$29` 按次包，无包月捆绑）。
> - **商业 4K 竖屏短视频视觉定制**：[IntelliFin Reels Studio (`https://studio.intellifin.org/reels/`)](https://studio.intellifin.org/reels/) 为跨境品牌与独立餐饮门店交付电影级 9:16 产品与菜单动态成片。

`creator-isolation-cli` 是一个零第三方运行时依赖的 Python (`>=3.10`) 多账号短视频发布门禁工具，专为矩阵运营者解决三大工程事故：**浏览器缓存串号关联、多窗口切错账号误发视频、漏勾生成式合成内容显式标识**。

### 核心工程特性

1. **账号级独立目录隔离 + `fcntl.flock` 串行互斥锁（退出码 `6`）**：每个账号强制绑定独立 `profile_id` 与 `user_data_dir`，配合操作系统文件级非阻塞排他锁，防止多进程同时拉起创作者后台触发异常风控。
2. **发布前身份锚点硬熔断（`verify-anchor`，退出码 `2`）**：上传视频前强制核对页面实时创作者 ID 与昵称锚点，一旦与注册表不一致立即返回退出码 `2` 硬中止，阻断跨品牌发错号事故。
3. **支持 `GB 45438-2025` 合成内容显式标识校验**：支持账号级默认开启 `aigc_default: true` 或命令行 `--aigc` 强制声明检查，并内置 16 列完播率与互动指标标准化 CSV 导出（缺失值统一显式标记为 `UNKNOWN`）。
4. **可插拔浏览器执行器**：通过 `accounts.json` 中的 `driver_command` 或环境变量 `CREATOR_ISOLATION_DRIVER` 对接标准 Playwright / Chromium `--user-data-dir` 脚本，本地 `accounts.json` 与 `.profiles/` 默认列入 `.gitignore` 防止凭据误提交。

## License

Released under the [MIT License](./LICENSE).
