# pubx 项目记忆

## 项目
去中心化文字论坛 MVP（Python/Linux），四阶段已完成：身份与事件、存储与过滤、中继与同步、MD3 Web + CLI。

## 技术约定
- Python 3.11+；依赖：PyNaCl、argon2-cffi、FastAPI、uvicorn、websockets、pytest。
- `core/` 不依赖 Web；`server/` 只做本地 API + 静态托管，绑定 127.0.0.1。
- 事件签名：`id = sha256(canonical [0,pubkey,created_at,kind,tags,content])`，Ed25519 签 id 摘要。
- 助记词：BIP39 中文词表 + HKDF-SHA256（刻意不用 PBKDF2，为了靓号速度）。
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


## 注意
- 刷新缓存保留自己的帖子与收藏；墓碑在原文未到时先 pending，不隐藏。
- 过滤在存储/转播前；墓碑绕过内容过滤。
- 保活计数来自中继 holder 声明，可伪造，仅估算。
- 前端未做真实浏览器截图回归（当前环境无浏览器）。
