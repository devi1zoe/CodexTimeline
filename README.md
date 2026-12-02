# CodexTimeline：看见 Codex 发出的请求与收到的响应

从一页黑底消息记录开始：**绿色是 Codex → OpenAI，青色是 OpenAI → Codex。** 阅读请求，查看实际发送的输入、工具定义和参数；再对照服务端返回的事件。

**先看 [双向消息页面与运行方法](proxy-console/README.md) · [下载 console.html](https://raw.githubusercontent.com/devi1zoe/CodexTimeline/main/proxy-console/console.html) · [代理脚本](proxy-console/proxy_debug_file_v4.py)**

将 `console.html` 保存到本机，用浏览器直接打开即可；页面自包含，不需要安装依赖或调用模型。GitHub 文件页展示的是 HTML 源码。

![黑底绿青双向消息页面](proxy-console/preview.png)

## 这份记录能说明什么

页面来自 2026-09-17 的真实 WebSocket 抓包，发布前做了脱敏。两条客户端请求、十二条服务端事件，共十四个文本帧。两条请求均为 `generate=false`，完成响应的 `output` 均为空。

它能展示真实请求与服务端事件的结构，**尚未包含完整的工具调用任务，也不是早期天气案例**。页面中的说明和脱敏标记是后来添加的；字段顺序、消息方向和事件先后来自原记录。来源与变更见 [发布清单](proxy-console/sample-manifest.json)。

## 按你想看的内容选择入口

| 想看什么 | 入口 |
| --- | --- |
| 客户端实际发送了什么、服务端返回了什么 | [Proxy Console](proxy-console/README.md)：双向消息页面、采集脚本和离线测试 |
| 本地会话中有哪些消息、工具事件与关联编号 | [Rollout Atlas](codex-rollout-atlas/README.md)：JSONL 导入与时间线查看器 |
| 工具结果如何进入下一次模型输入，审批与压缩在哪里发生 | [源码阅读](codex-rollout-atlas/README.md#source-reading)与[机制参考](codex-rollout-atlas/docs/CODEX_CLI_RESEARCH.md) |

Proxy Console 适合直接读网络消息；Atlas 适合按事件和调用编号整理本地日志。两者的记录来源不同，需要按各自实际保存的字段判断。

Atlas 附带的 11 行测试样例和首页演示是人工编写；课程中的 miniAgent 案例也不代表 Codex 实测。[Codex_Client](Codex_Client/) 保留 OpenAI Codex CLI 源码快照及其许可证，源码解释仅对应该快照。材料范围见 [SOURCE_PROVENANCE.md](SOURCE_PROVENANCE.md)。
