# Proxy Console：直接看双向消息

**[下载 console.html](https://raw.githubusercontent.com/devi1zoe/CodexTimeline/main/proxy-console/console.html)，保存后用浏览器打开。** 页面自包含，无需启动服务。绿色是 Codex 发出的消息，青色是 OpenAI 返回的消息。浏览器的查找功能可以搜索 `response.create`、`generate`、`response.completed`。

![页面预览](preview.png)

## 先读这一份记录

这份样本来自 2026-09-17 的已有 WebSocket 抓包。采集端为 WindowsTerminal / codex_python_sdk 0.154.0；原目录名为 `logs_v4/20260917_052045`。原 HTML 标题沿用了 V3 字样，实际来自 V4 脚本。

按页面顺序读：

1. 找到绿色 `response.create`。可查看模型名、输入结构、工具定义、`stream` 与 `generate` 等字段。开发者上下文和身份标识在公开副本中已脱敏。
2. 接着看青色的额度事件、响应元数据、`response.created`、`response.in_progress`、计时事件与 `response.completed`。额度及不透明标识已脱敏，事件类型与顺序保留。
3. 两条请求的 `generate` 都是 `false`，两个完成响应的 `output` 都是 `[]`。记录显示请求与服务端事件发生过，但没有生成出的工具调用或最终答案。

全页共 14 个文本帧：2 个客户端请求、12 个服务端事件。**它不是天气案例，也不能证明完整工具任务成功。** 原始消息的字节数标签是脱敏前的长度，不是公开文本长度；页面说明属于后来添加的导读。详情见 [sample-manifest.json](sample-manifest.json)。

## 自己启动采集脚本

Python 3.10+，从本目录运行：

```bash
python -m venv .venv
# Linux / macOS
source .venv/bin/activate
# Windows PowerShell 使用：.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python proxy_debug_file_v4.py
```

默认监听 `127.0.0.1:8787`，向 `chatgpt.com` 转发同一路径，直接联网。若你的机器需要本地网络代理，在启动脚本的终端设置：

```bash
# Linux / macOS
export CODEX_CAPTURE_NETWORK_PROXY=http://127.0.0.1:7890
```

```powershell
# Windows PowerShell
$env:CODEX_CAPTURE_NETWORK_PROXY = 'http://127.0.0.1:7890'
```

其他可选变量为 `CODEX_CAPTURE_LISTEN_HOST`、`CODEX_CAPTURE_LISTEN_PORT` 和 `CODEX_CAPTURE_LOG_ROOT`。默认日志根目录是脚本旁的 `logs_v4/`，每次启动创建独立批次目录。

代理启动后，还需要让你所用的 Codex 客户端把请求发到它。对于仓库附带源码中使用内置 OpenAI provider、且已通过 ChatGPT 登录的 CLI，对应的一次性配置为：

```bash
codex -c 'openai_base_url="http://127.0.0.1:8787/backend-api/codex"'
```

此命令依据随包源码的 [openai_base_url 配置](../Codex_Client/codex-rs/core/src/config/mod.rs)与 [provider URL 选择](../Codex_Client/codex-rs/model-provider-info/src/lib.rs)核对，**本次未实连 OpenAI 验证**。不同客户端版本可能采用不同配置；启动代理本身不会改变客户端地址。这个脚本也没有配置 API-key `/v1` 上游。

出现 `BRIDGE OPEN` 和双向文本帧后，在终端打印的批次目录中打开 `console.html`。只见到 HTTP 事件时，不应期待 WebSocket 文本文件。

## 保存了哪些内容

| 文件 | 内容 |
| --- | --- |
| `console.html` / `console_ansi.log` | 黑底绿青页面 / 带 ANSI 颜色的文本 |
| `websocket_text_raw.jsonl` | 按观察顺序追加的双向 WebSocket 文本帧，保留原始 payload |
| `requests/` / `responses_raw/` | 按连接与帧序号保存的请求和响应 |
| `responses_readable/` | 将返回事件汇总为便于阅读的文本与 JSON |
| `meta/` / `events.log` | 连接摘要、帧计数、转发状态等 |

脚本会保留请求中的完整上下文，**新采集的日志不会自动脱敏**。默认日志目录已加入 `.gitignore`；若自定义目录，需自行确保私人日志不会进入提交。二进制帧只转发并统计，不保存内容；普通 HTTP 只转发，不生成消息正文页面。可读汇总是辅助视图，核对证据应回看原始文本帧。

## 发布副本的变更与验证

原始本地脚本和 HTML 均未修改。发布脚本取消固定的 `127.0.0.1:7890` 网络代理，加入环境变量和 `main` 入口；修复响应 ID 缺省时的文本归属、reasoning/text 分类及完成后的状态清理，并修正 HTTP 头处理与握手错误记录。页面继续使用原有黑底绿青样式。

公开 HTML 由 [publish_sample.py](publish_sample.py) 从原件生成；清单记录哈希与脱敏字段。该发布工具针对这一份历史样本，不应被视为任意日志的自动隐私审查工具。

运行离线测试：

```bash
python -m unittest discover -s tests -v
```

测试使用本机假上游核对双向 WebSocket 转发、原文落盘、HTML 转义、HTTP 流式转发及响应拼接，不使用真实凭据或外部模型。本次 5 项测试通过，浏览器离线打开无页面错误或外部请求，记录见 [validation.json](validation.json)。测试通过仅说明这些工程行为已验证；不会把已有空输出样本变成一次完成的模型任务。

需要按工具编号查看本地事件时，返回 [Rollout Atlas](../codex-rollout-atlas/README.md)。
