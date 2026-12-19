# Strata × ComfyUI：多卡显存按需让出与归还

> **原作者：小鸽鸽的哥哥**
>
> 本仓库由 GitHub 用户 [@nowantokiruwww](https://github.com/nowantokiruwww) 受作者委托代发。方法、设计、代码与实测记录均来自原作者；发布者不主张原创署名，仅负责公开托管、归档整理与发布说明。

这套方法让本地 LLM 与本地图像模型在 **双 RTX 2080 Ti（22 GiB/卡）** 上分时共用显存：Strata 运行 Qwen4-35B-A3B，ComfyUI 运行 MOSS-Image / Qwen-Image 2.1 Turbo。最新版方案由 ComfyUI 在每次 `POST /prompt` 前按工作流估算各卡需求，只向空闲不足的物理卡请求让出专家缓存；队列空闲后卸载生图模型，再把缓存映射回来。

> **发布状态：最新版设计文档 + 第一版参考原型。**
>
> 最新版的方法稿与 HTML 图解已公开；第一版的完整分享包已原样归档。**最新版提到的按卡估算实现、ComfyUI 接入补丁，以及引擎侧的本地改动（如有）或确切上游构建来源尚未随包提供**，所以本仓库目前不是“最新版一键可运行发行包”。详见下方[发布范围](#发布范围与验证状态)与[开源发布方案](docs/OPEN_SOURCE_PLAN.md)。

## 阅读入口

| 入口 | 内容 | 状态 |
|---|---|---|
| [方法与思路（最新版 Markdown）](docs/strata-multigpu-vram-elastic.md) | 主文档：分段专家缓存、按卡按需让出、物理卡号映射、恢复流程、竞态修复、接口约定、实测与排查清单 | 作者提供，原文 |
| [可视化讲解（HTML）](docs/strata-vram-elastic.html) · [在线预览](https://nowantokiruwww.github.io/strata-vram-elastic-handoff/) | 单文件、无外部依赖的交互式图解，可离线在浏览器打开 | 作者提供，原文 |
| [第一版分享包归档](archive/v1/README.md) | 初版方法稿、131 行 `qwen4_handoff.py`、脱敏 profile、systemd 单元、日志摘录、上游参考文档 | 作者提供，原文归档 |
| [开源发布方案](docs/OPEN_SOURCE_PLAN.md) | 两版资产盘点、版本差异、尚缺的实现、分阶段开源路线、验收标准与安全清单 | 代发者根据两版材料整理，供作者与贡献者使用 |
| [第三方说明](THIRD_PARTY_NOTICES.md) · [变更记录](CHANGELOG.md) | 上游 Strata 归属、许可证边界与仓库快照记录 | 发布说明 |

## 两版有什么区别

第一版是**固定阈值原型**：所有 `/prompt` 到来时，向 Strata 发 `{"reserve_mib": 13000}`，对两张卡同时设置相同目标；队列空闲 2 秒后调用 ComfyUI `/free`，再用 `{"reserve_mib": null}` 恢复。它验证了“ComfyUI 自动触发 Strata 专家缓存伸缩”这条链路，但不知道每张卡实际缺多少显存，也没有区分物理卡。

最新版方法稿把自动化改成**按卡按需**：

- 从工作流里的模型文件、文本编码器所在卡、输出分辨率对应的 decode 缓冲，以及 MOSS-Image 编辑参考图的 K/V 需求，估算每卡峰值并加统一余量。
- 读取每卡真实空闲，只向当前空闲不足的物理卡发送 `{"reserve_mib": ceil(需求/512)×512, "device": k}`；固定 `13000` 只保留为未知工作流兜底。
- 在 ComfyUI 逻辑卡号与引擎物理卡号之间换算；恢复时逐卡显式传 `512`，不再使用 `null + device`。
- 文档记录了待处理计数时机、monitor 复查队列、每次重新计算计划等竞态修复，并给出新的实测数字。

完整的逐项对照、证据边界与风险见[开源发布方案](docs/OPEN_SOURCE_PLAN.md)。

## 发布范围与验证状态

本次先后收到两个作者提供的压缩包：

1. **第一版分享包** `strata-multigpu-vram-elastic-share.zip`：9 个文件，已逐字节归档到 [`archive/v1/original/`](archive/v1/original/)。其中唯一可执行代码是初版 `qwen4_handoff.py`；没有 Strata C++/CUDA 引擎源码、完整 `server.py` 或 ComfyUI `server.py` 接入补丁。
2. **最新版方法包** `strata-method-html.zip`：只有方法 Markdown 与 HTML 图解两份文件，已逐字节保存在 [`docs/`](docs/)。它说明了最新版如何工作，但没有附最新版脚本。

因此：

- 第一版代码是**历史参考原型**。它固定预留 13000 MiB、忽略 Strata 响应中的实际达成值，清理失败也缺少可靠重试；日志里同一行显示请求目标 13000 MiB、最终一轮 CUDA0 实际空闲仅 5979 MiB。不要把它当作最新版实现直接部署，更不要据此宣称已成功让出“每卡 13 GiB”。
- 最新版文档里的 2048 MiB、19 ms、12–13 s、MOSS 编辑 8/8 成功等数字是**作者在其测试环境的记录**；代发时没有作者的最新版代码、目标 GPU 或完整日志，未独立复跑。
- 文中的 `/home/chen/...` 是原作者测试机路径，仅作定位线索，不是本仓库中的文件。`q4iq4.json` 的 `api_key` 在作者提供时已替换为 `<REDACTED>`；公开前也已复查归档，未发现真实密钥或私钥。示例把服务绑定到 `0.0.0.0`，实际使用请自行限制网络访问。

如果要把它做成真正可复现的最新版发行包，下一步需要原作者补充最新版 `qwen4_handoff.py`、ComfyUI 接入改动、引擎侧差异（或确认只使用哪个上游提交与构建参数）、样例工作流和可脱敏的原始验证记录。具体验收项已写入[开源发布方案](docs/OPEN_SOURCE_PLAN.md)。

## 许可与署名

- 原作者 **小鸽鸽的哥哥** 的原创文档、第一版代码与示例以 [MIT License](LICENSE) 发布，版权归原作者（2026）。
- 第一版归档中的上游参考文档来自 [Niko1221/Strata](https://github.com/Niko1221/Strata) 提交 `4f07a6b1821ddb9f367ed113d68341d7761b1ceb`，同样采用 MIT；其原版权声明保留在 [上游许可证副本](LICENSES/Strata-upstream-MIT.txt)。
- 本仓库不是 Strata 官方仓库，也不代表上游项目认可或维护本方案；模型权重、ComfyUI 及自定义节点各自遵循其原许可。
