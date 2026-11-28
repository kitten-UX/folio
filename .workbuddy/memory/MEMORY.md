# pubx 项目记忆

## 项目
去中心化文字论坛 beta 0.1（Python/Linux），五阶段：身份与事件、存储与过滤、中继与同步、MD3 Web + CLI、Android。
核心原则：**中继只牵线不存数据**——普通事件仅实时转播不落盘；中继通过 `peers`/`advertise` 引荐节点，
节点之间直连交换（`cli --serve --listen [host:]port`，默认 7800）；唯一例外是保护数据
（`POST /protect` HTTP 默认 7701 或 WS `protect`），存储在中继并优先交换（TTL 30 天 `--protected-ttl`）。

## 技术约定
- Python 3.11+；依赖：PyNaCl、argon2-cffi、FastAPI、uvicorn、websockets、pytest。
- `core/` 不依赖 Web；`server/` 只做本地 API + 静态托管，绑定 127.0.0.1。
- 事件签名：`id = sha256(canonical [0,pubkey,created_at,kind,tags,content])`，Ed25519 签 id 摘要。
- 同步流程：发布→中继实时转播（订阅 `req` 持续收）；`pull` 先取中继保护数据，再向 peers 直连
  `node_req/node_events` 交换；`hold/holders` 记录"谁有该数据"便于找节点直取，不再要求中继存过事件。
- 测试注意：默认中继是公网 `ws://56.10.14.116:7700`，节点会实时订阅并吸入网上真实帖子，
  CLI/节点类测试必须先把 `config.json` 的 relay_urls 指向死地址再 init。
- 中继测试 API 变化：store 用 `protected_count()/query_protected()`，stats 用 `protected_events`；
  RelayServer 构造参数 `protected_ttl_seconds/protect_keys/protect_port`（0 关闭 HTTP protect）。
- 助记词：BIP39 中文词表 + HKDF-SHA256（刻意不用 PBKDF2，为了靓号速度）。
  另有双字词模式：128 常用汉字成对 = 2048 双字词，位流同 BIP39；12 词 = 24 汉字，适配 12 格备份卡。
  keystore 密码可选：空密码存明文 base64（0600），`/api/status.encrypted` 标记是否加密。
- 私钥/种子/助记词不得进日志；keystore、config、server_token 权限 0600。
- Web API 需要 X-Forum-Token + 写操作 X-CSRF-Token；Origin 校验；CSP 已配置。
- 前端 Material Design 3：baseline light/dark 色彩角色、typescale、shape、elevation、state layer；
  桌面 rail / 移动 bottom nav；无构建工具。

## 常用命令
```bash
python -m pytest -q
python scripts/demo.py
python scripts/upload.py --dry-run --server 1.2.3.4 --key ./key
python -m relay --port 7700
python -m cli                 # 交互 CLI，/help
python -m cli --serve         # 只启动 Web 服务并输出日志
```

## 网络状态
- 中继 `presence` 表：节点每 30s 心跳，`stats` 返回 90s 窗口内活跃 node_id 数。
- `/api/network` 返回可服务中继 + 在线节点；Web 顶部网络芯片、CLI `forum network`。
- 多中继时顶部在线节点取第一个在线中继，明细分别展示；计数可伪造，README 标注估算。


## Android 手机版（folio）
- 位置 `android/`，Kotlin + Jetpack Compose，包名 `com.quantstrato.folio`；
  compileSdk/targetSdk 35，minSdk 26，JVM 17，versionName 0.1.0-beta（versionCode 2）。
- 代码结构：`Crypto.kt`（Ed25519 + 多账号 IdentityStore，账号=加密种子+可选熵，Keystore AES-GCM 包装，
  旧单账号自动迁移）、`Mnemonic.kt`（BIP39 中文 + HKDF-SHA256，词表在 `assets/chinese_simplified.txt`，
  与桌面端完全互通）、`Event.kt`（含 `address` 计算属性、标题校验、kind 6 资料事件）、
  `RelayClient.kt`（OkHttp WS + `Subscription` 实时订阅线程，断线指数退避重连）、
  `ForumViewModel.kt`（多账号/资料/订阅/合并）、`MainActivity.kt`、`MyScreen.kt`、`Identicon.kt`、`ui/Theme.kt`。
- 已实现：发帖/回复/删除、实时订阅 + 保护数据拉取、置顶广播（kind 8/9）、关注、备注、
  保护服务器与请求、多账号（新建/导入/切换/导出助记词）、个人主页（kind 6 昵称/简介/头像 URL，
  与桌面端主页互通）、公钥头像、设备 ID（device_id 随 hello 上报，另一会话并行加入）。
- 底部导航首页用 `Icons.Default.Home`（曾经误用 Refresh 图标）。
- 未实现：多账号下 events 缓存按账号隔离较粗糙（切换即清空）；guard `/protect` 密钥分发。
- 构建/发布：本机不编译，构建交给 GitHub Actions `.github/workflows/android-release.yml`；
  PKCS12 统一签名，密钥 `.secrets/folio-release.p12`（已 gitignore），Secrets 通过
  `scripts/setup_github_secrets.sh` 写入（默认仓库 `folio`，支持 `--repo`/`GITHUB_REPO`/`--print`）。
- CI 踩坑记录：`android-actions/setup-android@v3` 安装废弃 SDK 会失败，改用 runner 预装
  `$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager`；Kotlin `Thread` 子类覆盖 `_stop`
  导致 join 报 `TypeError`，已改名 `_stop_event`（中继侧）。
- 未做真机/本地编译验证，产物在 `release-apk/`（folio-release-apk）。

## 注意
- 刷新缓存保留自己的帖子与收藏；墓碑在原文未到时先 pending，不隐藏。
- 过滤在存储/转播前；墓碑绕过内容过滤。
- 保活计数来自中继 holder 声明，可伪造，仅估算。
- 前端未做真实浏览器截图回归（当前环境无浏览器）。
