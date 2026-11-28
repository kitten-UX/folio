# 折页 · 去中心化文字论坛 beta 0.1

一个只做文字的本地优先论坛，核心设计是「身份自持 + 中继牵线 + 节点直连交换 + 本地缓存/过滤」。没有区块链、视频、点赞，也没有管理服务依赖。

**中继只牵线、不存数据**：普通事件只在中继上实时转播，不落盘；中继通过 `peers`/`advertise` 帮节点互相发现，节点之间直接同步数据（`python -m cli --serve --listen 0.0.0.0:7800` 开启直连端点）。唯一例外是「保护数据」：通过 `POST /protect`（默认 `7701` 端口）或 WS `protect` 消息提交的事件会存储在中继上，并且拉取时优先交换。

五个阶段均已实现并有 pytest 覆盖：

1. 身份与事件：Ed25519、BIP39 中文助记词、靓号、加密 keystore、事件签名/校验
2. 存储与过滤：SQLite 缓存池/收藏池、滚动淘汰、墓碑、签名过滤列表
3. 网络与同步：WebSocket 中继（实时转播 + 节点引荐 + 保护数据）、节点直连交换、限速去重转播、保活估算、在线节点统计
4. 界面与命令行：Material Design 3 Web 界面、交互式 CLI、一键三节点演示、SSH 上传脚本
5. 公网中继与 Android：中继互相发现、公网 IP/端口展示、默认中继 `ws://56.10.14.116:7700`、Android 客户端（多账号/导入导出助记词/个人主页/实时订阅）与 GitHub Actions 构建

默认中继已指向本项目使用的公网服务器：**`ws://56.10.14.116:7700`**。Web、CLI 和 Android 都不需要再手填。

---

## 目录

```
core/               核心库（不依赖 Web）
  identity.py       Ed25519 地址、指纹、identicon
  mnemonic.py       BIP39 中文词表 + HKDF 派生
  vanity.py         本地靓号搜索
  keystore.py       Argon2id + XChaCha20-Poly1305，自动锁定
  events.py         事件格式、签名、严格校验、内嵌父帖
  store.py          SQLite 缓存池/收藏池、墓碑、淘汰
  filters.py        黑名单/关键词/签名过滤列表/AI 钩子
  sync.py           WebSocket 客户端、限速转播器
  node.py           身份 + 存储 + 过滤 + 同步的组合
cli/                命令行（forum init/post/reply/delete/pull/...）
server/             FastAPI，本地 API + 托管静态前端
web/                原生 HTML/CSS/JS，Material Design 3
relay/              WebSocket 中继（存转 + 中继发现）
android/            Android 客户端（Kotlin + Compose，包名 com.quantstrato.folio）
.github/workflows/  Python 测试 + Android 签名 APK 构建
scripts/demo.py     1 中继 + 3 节点一键演示
scripts/check_relay.py  本机检查公网中继 TCP/WebSocket 连通性
scripts/upload.py   通过 SSH 上传项目并打印启动命令
start.sh            服务器上一键创建 venv、装依赖并启动 Web
tests/              分阶段 pytest
```

---

## 安装

要求 Python 3.11+、Linux。Arch：

```bash
sudo pacman -S python python-pip
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .          # 可选：安装后可直接用 forum 命令
```

其他发行版同理（`python3-venv` / `python3-pip`）。依赖只有：
PyNaCl、argon2-cffi、FastAPI、uvicorn、websockets、pytest。

不安装 `-e .` 也能直接跑：所有入口都是 `python -m ...`，只要当前目录在 `PYTHONPATH`。
`pip install -e .` 会保留仓库路径，因此 `web/` 静态资源仍可被找到；如果打包成 wheel 安装，需要额外把 `web/` 复制到安装目录（MVP 默认从仓库运行）。

---

## 快速开始

默认中继是 `ws://56.10.14.116:7700`，客户端可以直接启动。若这台公网服务器还没跑中继，先在服务器上：

```bash
python -m relay --public --port 7700 --db ~/forum-relay.db --public-ip 56.10.14.116
```

它会打印：

```text
relay listening on 0.0.0.0:7700
public relay: ws://56.10.14.116:7700
```

在服务器安全组/防火墙放行 **TCP 7700**。

本地创建身份并启动 Web：

```bash
python -m cli init                 # 显示一次助记词，请离线抄写
python -m cli --serve --port 8765  # 只启动服务、输出日志
```

也可以本地起中继做离线测试：

```bash
python -m relay --port 7700 --db ~/.forum/relay.db
python -m cli settings --relay ws://127.0.0.1:7700
```

或者直接进入交互式 CLI（默认模式）：

```bash
python -m cli
forum> /status
forum> /post 你好
forum> /serve 8765      # 关闭 CLI，切换成 Web 服务
```

`--serve` 不会进入交互模式，只打印启动信息和 uvicorn 日志；CLI 模式随之关闭。

`--serve` 或 `forum serve` 会打印带随机访问令牌的地址，例如：

```
http://127.0.0.1:8765/?token=...
```

用浏览器打开该地址。令牌只在本机有效；页面加载后会把令牌从地址栏移除，只放在 `sessionStorage` 中。

> 私钥、种子和助记词只在后端内存/keystore 中出现。浏览器只会拿到公钥、地址、签名后的事件和一次性创建响应里的助记词。

---

## 一键演示（1 中继 + 3 节点）

```bash
python scripts/demo.py
```

脚本会：

- 在 `.demo/` 下创建 A/B/C 三个独立数据目录，各起一个本地 Web 节点（随机端口）
- 起一个随机端口的中继
- 先显示“1/1 个中继在线 · 3 个节点在线”
- 自动执行：A 发帖 → B 拉取 → A 查看保活 → B 回复 → A 拉取看到内嵌父帖 → A 删除 → B 刷新后帖子消失、回复标注“已被删除” → C 拉取并验证墓碑拒收
- 打印三个带 token 的节点链接，保持运行，`Ctrl+C` 结束

脚本化验证可加 `--exit-after 3`。

交互 CLI 内可用 `/status`、`/network` 查看当前网络；`/serve 8765` 会关闭 CLI 并切换为纯 Web 服务日志。

---

## 公网中继与中继互相发现

在公网服务器上：

```bash
python -m relay --public --port 7700 --db ~/forum-relay.db \
  --public-ip 56.10.14.116
# 或安装后：
forum relay --public --port 7700 --db ~/forum-relay.db --public-ip 56.10.14.116
```

- `--public` 绑定 `0.0.0.0`，启动时自动检测公网 IP；检测失败时用 `--public-ip`。
- 启动后打印 `ws://56.10.14.116:7700`，把它发给其他节点即可。
- 其他中继接入同一张网：
  ```bash
  python -m relay --public --port 7700 --db ~/forum-relay.db \
    --public-ip 另一台IP --peer ws://56.10.14.116:7700
  ```
- 中继每 45 秒与已知中继交换 `relays` 列表；新中继会从任意一个种子中继扩散到全网。
- 客户端拉取时会自动向中继请求 `relays`，保存到本地 `known_relays`；也可以：
  ```bash
  forum discover
  forum network
  ```
  Web 顶部网络面板有“发现中继”按钮。
- 默认客户端中继已经是 `ws://56.10.14.116:7700`，不需要额外配置。

公网中继目前没有鉴权/限流，只适合 MVP 测试；至少要用云安全组只放行 7700，并尽快加 TLS 反向代理（`wss://`）和滥用防护。

中继只保存**保护数据**，默认 30 天，可用 `--protected-ttl` 调整；普通事件一律不落盘。保护接口默认在 `7701`（WS 端口 + 1），可用 `--protect-port 0` 关闭，`--protect-key <密钥>` 可要求保护密钥（不设置则任何人都可提交保护）。例如：

```bash
python -m relay --public --port 7700 --db ~/forum-relay.db --public-ip 56.10.14.116 --protected-ttl 2592000
```

它是「牵线人」，不是数据库：普通内容在各节点本地 SQLite 持久化，节点之间直接交换；中继上只有保护数据和节点名录。云安全组需要放行 `7700`（WS）与 `7701`（保护接口）。

---

## 多账号

**Web**：点顶栏身份胶囊，打开“切换账号”。每个账号是 `~/.forum/accounts/<名字>/` 下独立的一套身份、缓存和设置；新建账号会自动生成 `acct-xxxxx` 名称并直接进入初始化页面，**不需要输入账号名**。新建/初始化页面顶部有“返回原账号”按钮，可随时回到原账号，原账号数据不受影响。锁屏也提供“切换账号”和“新建账号”按钮。

**CLI**：

```bash
python -m cli --account work status
python -m cli --account work post --title "标题" "正文"
python -m cli --account work --serve --port 8766
```

`--home` 仍可用；`--account` 是 `~/.forum/accounts/<名字>` 的快捷方式。账号名只允许字母、数字、`_`、`-`。

## 我的 / 置顶 / 保护

- 侧边栏和移动端底部导航都有“我的”，里面是自己的个人主页、头像工坊、保护服务列表和本地帖子。
- 任意头像都可以点开对方的个人主页，能看到本地缓存内容、关注/取关和备注。
- 置顶会广播 kind 8/9 事件；其他节点收到后会在本地把对应内容标记为置顶。
- “保护”会向 `http://host:port/protect` 发送 `{"event": <完整事件>, "key": "..."}`。guard 服务端还没实现；你可以先用 `56.10.14.116:7700` 试，接口打通后再扩展。
- 保护服务器和密钥在“我的 → 保护服务”里配置，可以添加多个。

---

## 上传到自己的服务器

```bash
python scripts/upload.py
```

只需要按提示输入三样：

1. 服务器 IP
2. SSH 用户（Lightsail 的 Ubuntu 实例填 `ubuntu`，默认就是 `ubuntu`）
3. 私钥路径（绝对、`~/`、相对路径都行；脚本会自动在 `~/Downloads`、`~/文档` 里找 `LightsailDefaultKey*.pem`）

上传完成后会直接打印一个路径和一条启动命令，例如：

```text
路径：ubuntu@203.0.113.10:/home/ubuntu/forum-mvp

启动（复制这一条）：
  ssh -i ~/Downloads/LightsailDefaultKey-ap-southeast-1.pem -p 22 ubuntu@203.0.113.10 \
    'cd "$HOME"/forum-mvp && bash start.sh'
```

`start.sh` 会自动创建 `.venv`、安装依赖并启动 `python -m cli --serve --port 8765`。需要 root 时，脚本也会打印：

```bash
ssh -i 密钥 ubuntu@服务器
cd /home/ubuntu/forum-mvp
sudo -i
cd /home/ubuntu/forum-mvp
bash start.sh
```

一般不需要 root；只有要装系统包或绑低端口时才用。服务固定只监听 `127.0.0.1`，从本机浏览器访问需要 SSH 隧道（脚本也会打印）：

```bash
ssh -i 密钥 -L 8765:127.0.0.1:8765 ubuntu@203.0.113.10
```

然后打开服务日志里打印的带 token 地址。

### 防火墙与连通性检查

上传脚本会在最后从**本机**做一次 TCP 检查；也可以单独运行：

```bash
python scripts/check_relay.py 56.10.14.116 7700
```

- `TCP 不可达`：先确认服务器上中继在跑：
  ```bash
  sudo ss -ltnp | grep :7700
  python -m relay --public --port 7700 --db ~/forum-relay.db --public-ip 56.10.14.116
  ```
- Ubuntu 本机防火墙：
  ```bash
  sudo ufw status
  sudo ufw allow 7700/tcp
  ```
- Lightsail：控制台 → 实例 → Networking → IPv4 Firewall → 添加 **Custom TCP 7700**，来源 `0.0.0.0/0`。
- 端口开放但握手不是 `101`：7700 上跑的不是这个中继。

公网 `ws://` 是明文；检查通过后客户端应显示“1/1 中继在线”。

非交互用法：

```bash
python scripts/upload.py --server 203.0.113.10 --user ubuntu \
  --key ~/Downloads/LightsailDefaultKey-ap-southeast-1.pem
```

**只部署中继服务端**（推荐用于公网服务器；与桌面端代码隔离）：

```bash
python scripts/upload.py --relay-only --server 56.10.14.116 --user ubuntu \
  --key ~/Downloads/LightsailDefaultKey-ap-southeast-1.pem
```

`--relay-only` 只上传 `relay/` 加上事件校验所需的 4 个 `core` 模块，依赖只有
PyNaCl + websockets（`relay/requirements.txt`）；启动命令是
`RELAY_PORT=7700 PROTECT_PORT=7701 bash relay/start.sh`。中继数据库
`relay.db` 不在上传包里，重复上传不会清数据；旧库缺新列时中继启动会自动
重建 presence/holders/relays 临时表（protected 保护数据不受影响）。

> `upload.py` 使用 `BatchMode=yes`，不会用密码登录；请确保私钥确实能登录该用户。密钥只在本地使用，不会上传到服务器。

---

## Android 客户端

`android/` 是一个原生 Kotlin + Jetpack Compose 客户端，包名固定为 **`com.quantstrato.folio`**：

- 默认中继：`ws://56.10.14.116:7700`，可在设置里改。
- 首次打开自动生成 Ed25519 身份，seed 用 Android Keystore 的 AES-GCM 包裹；不实现助记词导出（清数据会丢身份，属于当前 MVP 限制）。
- 功能：拉取、发主帖（标题 30 字）、回复（内嵌父帖）、详情页、删除自己的帖子、在线节点数、发现中继、底部“我的”页、头像工坊、置顶广播、关注、备注、保护请求。
- 不包含：多账号切换、本地过滤、收藏、靓号、资料/举报、离线缓存。它是“第二台设备”的轻客户端。

### 在 GitHub Actions 构建（不在本地编译）

先把项目推到 GitHub 的 `folio` 仓库，然后一次性写入签名 Secrets：

```bash
REPO=<你的GitHub用户名>/folio

# 一次性写入四个签名 Secret
bash scripts/setup_github_secrets.sh --repo "$REPO"
```

如果本机没有 `gh`：Arch 上先刷新软件包索引再安装（404 是镜像索引过期，不是仓库坏了）：

```bash
sudo pacman -Sy github-cli
```

也可以不装 `gh`，用脚本打印四个值，在 GitHub 网页手动添加：

```bash
bash scripts/setup_github_secrets.sh --print --repo "$REPO"
# 仓库 → Settings → Secrets and variables → Actions → New repository secret
```

脚本会使用 `.secrets/folio-release.p12` 写入四个 Secret：`ANDROID_KEYSTORE_B64`、`ANDROID_KEYSTORE_PASSWORD`、`ANDROID_KEY_ALIAS`、`ANDROID_KEY_PASSWORD`。**`.secrets/` 已被 `.gitignore` 排除，绝对不要提交。**

构建：

```bash
REPO=<你的GitHub用户名>/folio

# 手动触发
gh workflow run android-release.yml --repo "$REPO"
gh run watch --repo "$REPO"
gh run download --name folio-release-apk --repo "$REPO"

# 或打 tag 自动触发
git tag v0.1.0
git push origin v0.1.0
```

APK 在 artifact 里：`folio-release-apk/app-release.apk`。

同一个 `.secrets/folio-release.p12` 会用于每次构建，所以新 APK 与旧版签名一致，可以直接覆盖安装升级；首次安装仍需卸载其他签名版本。

> 没有 `.secrets` 时工作流会明确失败，不会生成“每次都换签名的 APK”。签名文件和密码只在本地/GitHub Secrets，不进入仓库。

## 发布到 GitHub

仓库已经准备好：

- `.github/workflows/python-tests.yml`：push/PR 自动跑 pytest（3.11 / 3.13）
- `.github/workflows/android-release.yml`：手动触发或 `v*` tag 构建签名 release APK
- `.gitignore`：排除 `.venv`、`.secrets`、Android 构建产物、数据库和缓存
- `LICENSE`：MIT

```bash
REPO=<你的GitHub用户名>/folio

git init
git add .
git commit -m "forum MVP: public relay, discovery, Android client"
git branch -M main
git remote add origin "git@github.com:${REPO}.git"
git push -u origin main

# Android 签名 secrets（只需一次）
bash scripts/setup_github_secrets.sh --repo "$REPO"

# 手动构建
gh workflow run android-release.yml --repo "$REPO"
gh run watch --repo "$REPO"
gh run download --name folio-release-apk --repo "$REPO"
```

APK 产物在 `app-release.apk`。同一个签名密钥保证后续版本可以覆盖安装。

---

## 命令行

所有命令都可以加 `--home <目录>`（默认 `~/.forum`，也可用 `FORUM_HOME`）。

| 命令 | 说明 |
| --- | --- |
| `forum` | 进入交互 CLI（默认）；`/help` 查看斜杠命令，Tab 补全 |
| `forum --serve [--port 8765]` | 不进入 CLI，直接启动 Web 服务并只输出日志 |
| `forum network [--json]` | 可服务中继数与近 90 秒在线节点数 |
| `forum discover` | 向当前中继发现其他中继并保存到本地 |
| `forum init [--words 12/24]` | 创建身份，显示一次助记词 |
| `forum keygen --suffix ab --max-seconds 60` | 本地搜索靓号；会先显示预计耗时 |
| `forum import --mnemonic-stdin` | 用助记词恢复 |
| `forum post "文字"` | 发主帖（`-` 表示从 stdin 读） |
| `forum reply <event_id> "文字"` | 回复，自动内嵌直接父帖 |
| `forum delete <event_id>` | 发布删除墓碑（只能删自己的） |
| `forum pull --n 20` | 从中继随机拉取 |
| `forum refresh --n 20` | 清空缓存池后重新拉取 |
| `forum pin <event_id>` / `--off` | 收藏 / 取消收藏 |
| `forum feed [--json]` | 查看本地时间线 |
| `forum status [--json]` | 身份、缓存、中继状态 |
| `forum keepalive [event_id...]` | 查看被多少节点声明持有（估算） |
| `forum follow <地址>` | 关注（缓存淘汰时更晚被清理） |
| `forum settings --cache-events 200 --relay ws://...` | 修改设置 |
| `forum serve --port 8765` | 启动 Web（仅 127.0.0.1） |
| `forum relay --port 7700` | 启动中继 |
| `forum relay --public --public-ip 56.10.14.116` | 公网中继模式，打印公网 `ws://` 地址 |

脚本里用 `--password-stdin` 从标准输入读密码，避免交互提示；密码不会出现在进程参数里。

---

## 设计要点

### 事件

```json
{"id":"<sha256 hex>","pubkey":"<ed25519 hex>","created_at":1700000000,
 "kind":1,"tags":[],"content":"...","sig":"<hex>"}
```

- `id = sha256(JSON([0, pubkey, created_at, kind, tags, content]))`，JSON 使用紧凑、非 ASCII 转义关闭的规范化序列化。
- `sig = Ed25519_sign(id 的 32 字节摘要)`。
- 任何来源的事件（中继、拉取、内嵌父帖、本地文件）都必须通过 `verify_event()`：字段类型、长度、总大小、id、签名、kind 专属规则，失败即丢弃。
- kind：`1` 主帖、`2` 回复（`tags` 中 `["parent", <完整父事件 JSON>]`，`["e", <更早祖先 id>]`）、`5` 删除墓碑、`6` 举报、`7` 资料声明、`8` 置顶广播、`9` 取消置顶广播。
- **标题规则**：kind 1 必须携带且只携带一个 `["title", "…"]` 标签，标题 1–30 字符；超过 30 字或缺失会被中继、Python 客户端和 Android 客户端统一拒绝。列表只显示标题，正文在详情页。
- **置顶规则**：kind 8/9 引用目标事件 id，只有原作者的置顶会被本地标记为有效；该事件会通过中继广播给其他节点。
- 单条内容默认上限 5000 字符（节点可配到 20000），单事件总大小上限 200 KB，标签字符串上限 100 KB，嵌套深度上限 8。中继按协议硬上限 20000 接收，节点仍按自己的配置校验和过滤。
- 回复只内嵌直接父帖，更早祖先只记 id。父帖自身若也是回复，它的父帖是它签名内容的一部分，无法在不破坏签名的情况下裁掉。

### 身份

- 地址 = 32 字节公钥的**小写无填充 base32**（52 字符）；指纹 = 地址后 8 位；头像 = `sha256(pubkey)` 生成的 5×5 对称 identicon SVG。
- 助记词是 BIP39 中文简体词表（2048 词），12/24 词只编码熵和 BIP39 校验和。另支持**双字词模式**：用 128 个常用汉字两两成对生成 2048 个双字词，位流与 BIP39 完全一致；12 词即 24 个连续汉字，正好对应 12 格备份卡（每格 2 字）。导入时自动识别：24/48 个连续汉字、或 12/24 个空格分隔的双字词均可。
- 与标准 BIP39 不同：**不跑 PBKDF2**，而是 `HKDF-SHA256(entropy)` 派生 32 字节 Ed25519 seed。这样靓号可以每秒尝试数万个候选，同时助记词仍能精确恢复。
- keystore：密码**可选**。设密码时用 Argon2id（默认 64 MB / 3 轮 / 4 并行）+ XChaCha20-Poly1305 加密；留空则不加密，种子以 base64 存在 0600 文件里（`/api/status` 返回 `encrypted` 字段，锁屏会相应显示或隐藏密码框）。解锁后的种子只在内存，设了密码才支持自动锁定；无密码身份锁定后可直接“解锁”。
- 靓号只改变地址外观，**不防冒充**；请核对完整地址或指纹。

### 靓号搜索排障

后缀只允许 base32 字符（`a-z` 和 `2-7`；0/1/8/9 不存在）。**重要：地址末位只能是 `a` 或 `q`**——
52 字符 base32 里最后一个字符只携带 1 bit 数据（其余 4 bit 是填充零），取值只有索引 0（a）或
16（q）。以其他字符结尾的后缀（如 `67c`）在数学上不可能命中，搜索会直接拒绝并提示；请把后缀
改成以 a 或 q 结尾（如 `67a` / `67q`），期望尝试次数为 `2 × 32^(n-1)`：2 位后缀约 64 次，
3 位约 2048 次，4 位约 6.5 万次。

```bash
# 直接在终端验证搜索功能与本机速率（独立于 Web）：
python -c "from core.vanity import generate_vanity; r=generate_vanity('67a', max_seconds=120); print(r['attempts'], round(r['elapsed'],1), r['address'])"
```

- 速率正常（数千次/秒）但仍超时 → 换更短后缀即可，属运气波动。
- 速率异常低（几百次/秒）→ 检查 CPU 负载/省电模式。
- Web 端报“这个账号已有身份”→ 搜靓号只发生在**没有身份的新账号**上；先切换/新建账号。

### 存储与淘汰

SQLite 两个池：

- `cache`：滚动覆盖，受条数和 MB 双上限约束。淘汰顺序：**其他人最旧 → 关注的人 → 自己发的/收藏永不淘汰**。
- `pin`：收藏后永久保留，永久参与转播，除非用户取消或作者删除。

`refresh` 清空 cache 池（保留自己的帖子和收藏），然后重新拉取。

### 删除与墓碑

- kind 5 墓碑只引用目标 id。只有**目标事件的作者**签名的墓碑才有效。
- 收到墓碑时：先校验；如果本地有原文且作者匹配，写入永久墓碑、删除本地副本（包括收藏），并拒绝以后同 id 的事件。
- 如果本地还没有原文：墓碑先以 `pending` 保存，**不隐藏任何东西**；等原文到达时再按作者校验，匹配则立即拒收。
- 回复本身保留；界面读取内嵌父帖时检查墓碑，显示“已被删除”。
- 墓碑是请求，不是强制删除：其他节点可以忽略，已经截图/转发的内容也无法收回。

### 过滤（存储与转播之前）

顺序：墓碑 → pubkey 黑名单 → 关键词 → 用户订阅的签名过滤列表 → 可选的 AI 分类器。

- 命中即**不写库、不转播**，只记日志计数。
- 过滤列表是签名 JSON：

```json
{"type":"forum.filterlist","version":1,"name":"spam","issuer":"<pubkey>",
 "created_at":1700000000,"keywords":["..."],"pubkeys":["..."],"sig":"..."}
```

签名覆盖除 `sig` 外的规范化 JSON 的 sha256 摘要。客户端只接受签名有效的列表，可同时信任多个签发者。

- AI 过滤默认关闭；`core.filters.AIFilter` 只提供可插拔 `classifier` 与按内容哈希的 SQLite 缓存，不内置任何外部 API 调用，API key 存在本机 config（0600）。
- 墓碑绕过内容过滤，否则被拉黑/关键词命中的作者将无法删除自己的内容。

### 网络

- 中继：WebSocket JSON；`event` 发布、`req` 条件订阅、`pull` 随机 N 条、`hold`/`holders` 持有计数。中继校验 id/签名/大小，但不做内容判断。
- 节点拉取：先 `verify_event`，再过滤，再入库；新入库的事件进入后台队列，按 `rebroadcast_per_sec` 限速、按 id 去重后转播。
- 保活：节点入库后向中继声明 `hold`；作者查询中继得到“多少个不同 node_id 声明持有”。**这是估算，可被伪造，不是共识**，界面明确标注“仅供参考”。
- 在线节点：每个节点每 30 秒向中继发一次 presence 心跳；中继统计最近 90 秒内出现过的不同 `peer_id`。`peer_id = <账号地址>@<设备ID>`，设备 ID 是本机随机生成的 8 位字母数字串，保存在 `~/.forum/device_id` 或 Android 本地偏好里。这样同一公网 IP、同一 NAT、同一账号的多台设备也能分别计数。Web 顶部有网络芯片（例如“3 节点”），点开可看每个中继的在线节点、事件数和延迟；CLI 用 `forum network` 或 `/network` 查看。计数包含本机，且中继无法验证心跳归属，因此仍是**估算**。
- 可服务中继：并发探测配置里的每个中继（`stats` 请求，2.5 秒超时），成功响应的计入“可服务中继”。网络面板里同时展示总数与每个中继的状态。
- 支持 `ws://` 与 `wss://`；`ws://` 是明文，本项目/局域网测试可用，公网长期运行建议用 TLS 反向代理换成 `wss://`。

---

## 安全边界

- Web 服务固定绑定 `127.0.0.1`，不提供 `0.0.0.0` 开关。
- 所有 `/api/*` 需要随机访问令牌（`X-Forum-Token`）；写操作还需要会话 CSRF token（`X-CSRF-Token` + SameSite=Strict cookie），并校验 Origin / `Sec-Fetch-Site`。
- 令牌文件 `~/.forum/server_token` 权限 0600；uvicorn access log 关闭，避免带 token 的 URL 进日志。
- 请求体上限 120 KB；所有字段有长度/格式校验；事件有总大小上限。
- 浏览器端不使用 `localStorage` 存令牌；不渲染用户提供的 HTML/URL 头像，只渲染服务端生成的 identicon。
- 日志不打印私钥、种子、助记词、密码；CLI 的助记词输出是用户显式要求的终端输出，`keygen` 默认不打印。
- 内容本身是公开明文：中继和每个节点都能看到。这里没有端到端加密。

---

## 测试

```bash
python -m pytest -q
```

覆盖（对应交付要求）：

- 签名校验、篡改内容/公钥/签名被拒
- 伪造事件被中继和节点拒绝
- 他人无法删除别人的帖子（墓碑签名者校验）
- 墓碑删除本地副本、阻止同 id 再次入库
- 删除父帖后回复仍在、内嵌父帖标记为已删除
- 缓存淘汰顺序：他人最旧 → 关注者；自己/收藏不淘汰；按 MB 限制
- 关键词/黑名单/签名过滤列表在**入库前**生效，且不进入转播队列
- 助记词 12/24 往返、校验和、keystore 错密码/篡改/自动锁定
- API 令牌、CSRF、Origin、私钥不泄露、静态目录穿越
- 中继 presence 心跳、`stats`、在线节点计数
- CLI init/post/pin/delete/keygen/import、默认交互模式与斜杠命令帮助
- 上传脚本的绝对/相对密钥路径解析、打包排除、dry-run 启动命令

Web 端到端演示见 `scripts/demo.py`。

---

## 已知限制

- **靓号不防冒充**：后缀是外观，攻击者可生成相似地址；核对完整地址/指纹。
- **删除只是请求**：墓碑只在遵守协议的节点上生效；已复制的内容无法收回，中继也不会强制删除。
- **保活只是估算**：持有声明可伪造，且只统计当前中继看到的节点。
- **在线节点也是估算**：依赖节点每 30 秒发心跳，中继只统计最近 90 秒的 `node_id`；可伪造，多中继时顶部数字取第一个在线中继，明细里分别列出。
- **上传脚本假设密钥登录**：使用 `BatchMode=yes`，不支持交互输入 SSH 密码；远端需要 `python3`、`tar` 和可解压的 `~/` 或目标目录权限。
- **助记词只显示一次**：创建后若未抄写就刷新页面，无法再从 keystore 导出（keystore 只存加密种子）；请先备份。
- **刷新保留自己的帖子**：规格要求清空缓存池，实现上保留 `is_own`，避免用户把自己刚发的内容刷掉；其他内容全部清空。
- **内嵌父帖会膨胀**：回复完整内嵌直接父帖，深链会接近 200 KB 上限；超限时拒绝发布，不做递归裁剪（裁剪会破坏父帖签名）。
- **AI 过滤是接口而非成品**：没有默认模型调用，需要自行注入 classifier；缓存只按文本哈希。
- **过滤是本地策略**：不会让其他节点删除内容，也不影响中继继续存转。
- **中继无鉴权/无限流**：仅限本机演示；暴露公网前必须加认证、限流和滥用防护。中继默认按协议硬上限 20000 字符接收，节点可用更小的 `max_content_chars` 自行收紧。
- **前端未做浏览器自动化回归**：本项目只对 HTML/CSS/JS 做了静态结构和语法校验，并在真实 API 上跑通流程；没有 Playwright/截图级视觉回归。Material Design 3 的 token、组件和响应式布局按规范手写，仍建议在目标浏览器里过一遍。
- **单中继保活**：多中继只用于拉取聚合，持有计数不跨中继合并；拉取也只面向中继，没有节点间直接 gossip。
- **SQLite 单写者**：适合单用户本地节点，不是高并发服务器。
- **没有管理服务**：kind 6/7 格式已定义，举报和资料声明只做签名/格式校验；昵称头像绑定、过滤列表签发留给未来的管理服务。
- **Web UI 无分页/搜索**：时间线最多 50 条，过滤列表只能导入不能删除。
- **前端无构建工具**：原生 JS/CSS，Material Design 3 token 手写；复杂交互（虚拟列表、离线 PWA）未做。

---

## 本轮未完成 / 需要确认的接口

这一版先把“公网中继 + 中继发现 + 标题协议 + Android 可构建安装包”打通；下面三项还需要具体协议/交互确认，已留好扩展点但**没有假装完成**：

- **多账号切换**：数据层天然支持不同 `--home` 目录，但 Web/Android 还没有账号选择器。需要决定账号是“同一密钥多设备”还是“多套独立密钥”，以及是否共享缓存。
- **保护服务器**：详情页有“保护”入口，但 guard 服务器的接口未定义（`POST /protect`？要不要带私钥签名？付费/免费如何返回？）。目前不会伪造一个上传请求。
- **头像工坊**：当前头像已经是 `sha256(pubkey)` 生成的确定性色块，天然唯一；但“尺寸/调色板/计算耗时/靓号联动”涉及把头像参数写进身份或资料事件，需要先定协议。
- Android 客户端同样未包含多账号、保护和头像工坊；它当前是发帖/回复/详情/删除/中继发现的轻客户端。

如果这三项按上面的假设继续，我可以直接接 Web + Android；保护服务器建议先给一个最小 API 约定。

---

- Python 3.13（也兼容 3.11+）
- Linux x86_64
- PyNaCl 1.6、argon2-cffi 25、FastAPI 0.165、uvicorn 0.54、websockets 17、pytest 9

前端为原生 HTML/CSS/JS，无构建步骤；Material Design 3 使用 baseline light/dark 色彩角色、typescale、shape、elevation 与 state layer，响应式支持 bottom navigation / rail 两种布局。
