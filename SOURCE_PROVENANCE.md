# 材料来源与范围

`Codex_Client/` 是原工作区已有的 OpenAI Codex CLI 源码快照，按上游 LICENSE 与 NOTICE 保留；它不是本项目作者开发的 Agent 产品。原副本没有 Git 元数据，因此提交版本仍为 UNKNOWN，不补写提交号。源码引用和行号只针对这份快照。

`proxy-console/proxy_debug_file_v4.py` 来自已有的本地代理采集脚本。本次发布副本增加可配置的网络代理、导入保护和离线测试，并修复已验证的响应拼接问题；原始文件保持不变，变更与运行边界见该目录 README。

`proxy-console/console.html` 来源于 `logs_v4/20260917_052045/console.html`，采集端元数据为 WindowsTerminal / codex_python_sdk 0.154.0。它是已有真实 WebSocket 记录的脱敏发布副本，不是本次新跑的模型实验。原页面虽然标题写着 V3，所在日志目录及采集脚本均为 V4；发布版明确标注版本与来源。

样本保留 14 个文本帧的顺序、方向与请求/响应结构。两条 `response.create` 均为 `generate=false`，两条 `response.completed` 的 `output` 均为空，不构成完整工具任务或天气案例。脱敏范围、原文件哈希与发布文件哈希记录在 `proxy-console/sample-manifest.json`，生成方法为 `publish_sample.py`。原始私有日志不进入 Git。

原有材料包括源码分析、教学案例、双语言 JSONL 解析器与时间线查看页面。人工示例、上游 UI 回放、miniAgent 真实模型记录和源码事实分别标注；它们不能替代 Codex 的真实工具调用记录。工程测试与浏览器渲染通过也不代表模型任务成功。
