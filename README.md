# EnderLink

A lightweight bidirectional bridge between QQ groups and Minecraft (Bedrock & Java Edition) servers. Group chat and in-game chat, synced in real time.

## 功能特性

- **双端 Minecraft 支持**
  - **MCBE（基岩版）**：内置 WebSocket 服务端（参考 [EnderBridge](https://github.com/Hydrooxzgen/EnderBridge) 协议实现），支持 `/me`（无需 OP）或 `/tellraw` 发送消息，自动执行 UTF-8 字节分片（防止超过 461 字节断连），并在连接后延迟完成握手与 `PlayerMessage` 订阅。
  - **MCJE（Java 版）**：通过 Node.js + `mineflayer` 机器人玩家进入服务器监听聊天，支持离线服与微软正版验证、断线自动重连、超长消息自动分片发送。
- **双协议 QQ 机器人接入**
  - **QQ 官方机器人 API（默认）**：支持 `AppID` + `AppSecret` 鉴权、WSS Gateway 心跳与断线重连，同时支持 **群 `@机器人`（`GROUP_AT_MESSAGE_CREATE`）** 与 **C2C 好友私聊（`C2C_MESSAGE_CREATE`，无需 `@`）**，并自动管理 `msg_id` 被动回复上下文。
  - **OneBot v11**：同时支持 **反向 WebSocket**（兼容 NapCat / Lagrange / LLOneBot）和 **正向 WebSocket**，支持群聊与好友私聊互通，内置 CQ 码与消息段数组解析（图片 / `@` / 表情 / 回复等转为可读文本）。
- **防回环与 QQ 群指令**
  - 内置 `EchoGuard` 防回环缓存与系统消息过滤，避免消息在 MC 与 QQ 之间循环转发。
  - 支持在 QQ 群内发送 `#list`、`#status`、`#help` 查询在线玩家、桥接状态与帮助信息。

---

## 一、环境准备与安装

- **Python** >= 3.10
- **Node.js** >= 18（仅使用 `mc.mode: "je"` 时需要）

### 1. 创建并激活 Python 虚拟环境

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Linux / macOS：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 安装 MCJE 机器人依赖（仅 Java 版需要）

```bash
cd je_bot
npm install
cd ..
```

> 也可在 `config.yaml` 中设置 `mc.je.auto_install: true`，启动时会自动检测并运行 `npm install`。

---

## 二、快速启动流程

1. **生成配置文件**：首次运行 `main.py` 会自动从 `config.example.yaml` 复制生成 `config.yaml` 并退出：

```bash
python main.py
```

2. **编辑 `config.yaml`**：按下方教程配置好 **MC 端（BE 或 JE）** 与 **QQ 端（OneBot v11 或官方机器人）**。

3. **正式启动**：

```bash
python main.py
```

如需指定其他配置文件路径，可使用 `-c`：

```bash
python main.py -c custom_config.yaml
```

---

## 三、Minecraft 端配置教程

### 模式 A：基岩版 MCBE（WebSocket 监听）

在 `config.yaml` 中设置：

```yaml
mc:
  mode: "be"
  be:
    host: "0.0.0.0"
    port: 8800
    send_mode: "me"          # "me" 无需 OP；"tellraw" 需 OP 权限，格式更干净
    handshake_delay: 1.0
    command_timeout: 10.0
    notify_on_connect: true
    server_name: "EnderLink"
```

**游戏内连接步骤**：
1. 先启动 `python main.py`，日志出现 `MCBE WebSocket 服务端已启动: ws://0.0.0.0:8800`。
2. 进入你的基岩版世界/服务器（确保当前世界允许执行命令或启用了 WebSocket 连接权限）。
3. 在游戏聊天框执行：
   ```text
   /connect 127.0.0.1:8800
   ```
   - 若 EnderLink 运行在局域网或云服务器，请将 `127.0.0.1` 替换为对应主机 IP 并放行 TCP `8800` 端口。
   - 默认 `send_mode: "me"` 使用 `/me` 播报 QQ 消息，无需 OP 权限；若希望去掉 `* 玩家名` 前缀，可拥有 OP 后改为 `send_mode: "tellraw"`。

---

### 模式 B：Java 版 MCJE（Mineflayer 机器人玩家）

在 `config.yaml` 中设置：

```yaml
mc:
  mode: "je"
  je:
    host: "127.0.0.1"
    port: 25565
    username: "EnderLinkBot"
    auth: "offline"          # 离线/盗版服填 "offline"；正版验证服填 "microsoft"
    version: ""              # 留空自动识别服务器版本，也可填如 "1.20.4"
    reconnect_delay: 5.0
    exclude_self_from_list: true
    auto_install: false
    node_path: "node"
```

**使用步骤**：
1. 确认已安装依赖：`cd je_bot && npm install`（或开启 `auto_install: true`）。
2. 启动 `python main.py`，机器人会自动加入指定服务器监听公屏聊天。
3. **正版服说明**：若 `auth: "microsoft"`，首次登录时控制台日志会输出微软设备登录链接与一次性验证码，在浏览器完成授权后即可自动缓存凭证进入服务器。
4. 若服务器启用了白名单（`whitelist`），请记得将 `username` 加入白名单。

---

## 四、QQ 端配置教程

### 方案 A：QQ 官方机器人 API（默认，腾讯开放平台）

#### 1. 在腾讯 QQ 开放平台创建机器人
1. 登录 [QQ 开放平台](https://q.qq.com) 并完成开发者认证，进入 **机器人** 管理控制台创建机器人应用。
2. 在 **开发设置** 中获取：
   - `AppID`（机器人 ID）
   - `AppSecret`（机器人密钥，如重置请同步更新配置）
3. **配置 IP 白名单**（关键步骤）：
   - 在开发设置中找到 **IP 白名单**，将运行 EnderLink 所在机器的**公网出口 IP** 添加进去；否则获取 `access_token` 或调用发消息接口会被拦截。
4. **开启群/私聊权限与沙箱配置**：
   - 在权限管理中确认已开通群 `@机器人` 消息以及 **单聊（C2C）** 消息接收与发送权限（默认 `intents: 33554432`，即 `1 << 25`，同时包含群与 C2C 事件）。
   - 如果机器人尚未上线正式发布，需在 **沙箱配置** 中添加测试 QQ 群或测试 QQ 号，同时在 `config.yaml` 中把 `sandbox` 设为 `true`。

#### 2. 填写 `config.yaml`（首次运行建议留空 `group_openids` 与 `user_openids`）

```yaml
qq:
  adapter: "official"        # 默认适配器
  official:
    app_id: "你的AppID"
    app_secret: "你的AppSecret"
    sandbox: true            # 沙箱测试环境设为 true；正式上线设为 false
    group_openids: []        # 首次可留空，用于自动发现群的 group_openid
    user_openids: []         # 首次可留空，用于自动发现私聊用户的 user_openid
    intents: 33554432        # 1 << 25，订阅群 @消息与 C2C 私聊事件
    passive_reply_ttl: 280   # 被动回复上下文有效期（秒）
```

#### 3. 获取并绑定 `group_openid` / `user_openid`
1. 启动 `python main.py`，看到日志输出 `QQ 官方 Gateway 已就绪` 即表示长连接鉴权成功。
2. 触发一次会话：
   - **群聊**：将机器人拉入测试群并发送 `@你的机器人 #status`，日志会输出 `发现新的 QQ 官方群 group_openid: ...`。
   - **私聊**：直接给沙箱机器人发送私聊消息（如 `#status` 或 `你好`，**私聊无需 `@`**），日志会输出 `发现新的 QQ 官方私聊 user_openid: ...`。
3. 将日志中的 `group_openid` / `user_openid` 填入 `config.yaml` 对应列表中并重启，即可锁定互通目标。

> **QQ 官方机器人重要限制说明**：
> - **群聊必须 `@机器人`，私聊无需 `@`**：官方群聊仅推送 `@机器人` 的消息（`GROUP_AT_MESSAGE_CREATE`）；私聊（`C2C_MESSAGE_CREATE`）可直接发送消息触发转发。
> - **被动回复时间窗口限制**：EnderLink 会按群和私聊用户分别缓存最近一次消息产生的 `msg_id`（默认有效期 `passive_reply_ttl: 280` 秒，官方限制通常为 5 分钟内有效）。在窗口期内，MC 侧聊天可通过该 `msg_id` 被动回复；若长时间未触发消息，官方接口将拒绝无 `msg_id` 的主动推送（在群里重新 `@机器人` 或私聊发任意消息即可刷新窗口）。

---

### 方案 B：OneBot v11（兼容 NapCat / Lagrange / LLOneBot）

OneBot v11 可直接接收群内所有普通发言及好友私聊，且支持随时主动向 QQ 推送 MC 消息。

#### 反向 WebSocket（`mode: "reverse_ws"`）

EnderLink 作为服务端等待 NapCat / Lagrange 连入：

```yaml
qq:
  adapter: "onebot_v11"
  onebot_v11:
    mode: "reverse_ws"
    host: "0.0.0.0"
    port: 8080
    path: "/onebot/v11/ws"
    access_token: "可选自定义Token"
    group_ids:
      - 123456789            # 替换为你的 QQ 群号（不用群聊可留空 []）
    user_ids: []             # 允许互通的好友 QQ 号列表，如 [987654321]
```

在 NapCat / Lagrange WebUI 中添加 **WebSocket 客户端（反向 WS）**：
- URL：`ws://127.0.0.1:8080/onebot/v11/ws`（跨主机部署请替换为 EnderLink 所在服务器 IP）
- Token：与 `access_token` 保持一致（未设置则留空）

#### 正向 WebSocket（`mode: "forward_ws"`）

EnderLink 作为客户端主动连接 NapCat / Lagrange：

```yaml
qq:
  adapter: "onebot_v11"
  onebot_v11:
    mode: "forward_ws"
    ws_url: "ws://127.0.0.1:3001"
    access_token: "可选自定义Token"
    group_ids:
      - 123456789
    reconnect_delay: 5.0
```

---

## 五、Bridge 转发配置与 QQ 群内置指令

在 `config.yaml` 的 `bridge` 节点可自定义转发格式与过滤规则：

```yaml
bridge:
  mc_to_qq_format: "[MC] <{sender}> {message}"
  qq_to_mc_format: "[QQ] <{sender}> {message}"
  system_prefix: "[系统]"
  command_prefix: "#"
  ignore_prefixes: []        # 例如 ["/"] 可避免把游戏指令开头消息转到 QQ
  max_message_length: 500
  echo_guard_ttl: 10.0
```

**控制台直接广播**：在交互式终端启动 `python main.py` 后，可直接在命令行输入消息并按回车，程序会自动附带 `[系统]` 前缀同时发送到 MC 与已配置的 QQ 群/私聊（输入 `exit` 或 `quit` 可退出）。

在 QQ 群内或私聊中发送以下指令（若使用官方机器人群聊，需 `@机器人 #list`）：

| 指令 | 说明 |
| --- | --- |
| `#list` | 查询当前 MC 服务器在线人数与玩家列表 |
| `#status` | 查看 EnderLink 运行时长、MC/QQ 连接状态及消息转发统计 |
| `#nick <昵称>` | 绑定/修改你在游戏中的显示昵称（持久化到 `nicknames.json`，发送 `#nick reset` 可清除） |
| `#help` | 显示内置指令帮助 |

---

## 网页图形设置界面 (WebUI)

启动 `python main.py` 后，默认会同时开启本地 HTML 控制面板：

- 访问地址：`http://127.0.0.1:8880`
- 支持在浏览器中查看 MC / QQ 连接状态、转发统计、发送 `[系统]` 广播，以及可视化的修改并保存全部 `config.yaml` 参数（点击 **保存并立即生效** 可直接热重载桥接服务）。
- 可在 `config.yaml` 的 `webui` 节点关闭或修改端口：

```yaml
webui:
  enabled: true
  host: "127.0.0.1"
  port: 8880
  open_browser: false
```

---

## 六、常见问题排查

1. **MCBE 执行 `/connect` 提示无法建立连接**
   - 检查 `mc.be.host` 是否为 `0.0.0.0`，端口是否被防火墙拦截；若是 UWP 版 Windows 基岩版连接本机回环地址 `127.0.0.1`，需确认系统已解除 UWP 本地回环限制（`CheckNetIsolation`）。
2. **MCJE 启动报 `node_modules` 缺失**
   - 进入 `je_bot` 目录运行 `npm install`，或在 `config.yaml` 设置 `mc.je.auto_install: true`。
3. **QQ 官方机器人提示 401 / IP 不在白名单**
   - 检查 `app_id` 与 `app_secret` 是否正确、是否有前后空格，并确认当前机器的公网 IP 已添加到 QQ 开放平台白名单。
4. **QQ 官方机器人无法从 MC 主动发消息到群**
   - 属于腾讯官方 API 的被动回复窗口限制：需在群内先 `@机器人` 触发一次 `GROUP_AT_MESSAGE_CREATE` 刷新 `msg_id` 上下文。若需要无 `@` 全量双向同步，建议使用 OneBot v11 协议方案。

---

## 开发与测试

```bash
python -m pytest -v
```
