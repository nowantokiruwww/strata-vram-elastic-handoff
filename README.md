# Strata × ComfyUI：多卡显存按需让出与归还

> **原作者：小鸽鸽的哥哥**  
> 本仓库由 GitHub 用户 [@nowantokiruwww](https://github.com/nowantokiruwww) 受作者委托代发。方法、设计与实测记录均来自原作者；发布者仅做公开托管，不主张原创署名。

这套方法让本地 LLM 与本地图像模型在**双 RTX 2080 Ti（22 GiB/卡）**上分时共用显存：Strata 运行 Qwen4-35B-A3B，ComfyUI 运行 MOSS-Image / Qwen-Image 2.1 Turbo。最新版由 ComfyUI 在每次 `POST /prompt` 前按工作流估算各卡需求，只向空闲不足的物理卡请求让出专家缓存；队列空闲后卸载生图模型，再把显存归还给 Strata。

## 阅读入口

| 文件 | 内容 |
|---|---|
| [方法与思路（最新版 Markdown）](docs/strata-multigpu-vram-elastic.md) | 主文档：分段专家缓存、按卡按需让出、物理卡号映射、恢复流程、竞态修复、接口约定、实测与排查清单 |
| [可视化讲解（HTML）](docs/strata-vram-elastic.html) | 单文件、无外部依赖的交互式图解，可直接在浏览器打开；[GitHub Pages 预览](https://nowantokiruwww.github.io/strata-vram-elastic-handoff/) |

两份原始附件按字节原样保存在 [`docs/`](docs/)；[`docs/index.html`](docs/index.html) 是 HTML 的逐字节副本，仅用于 GitHub Pages 默认首页。

## 本次更新的要点

- **按卡按需，而非双卡固定阈值**：从“两卡各让出 13000 MiB”改为只给当前空闲不足的卡发送 `POST /v1/vram {"reserve_mib": N, "device": k}`。13000 MiB 只保留为未知工作流的兜底值。
- **按工作流估算**：结合模型文件磁盘大小、`CLIPLoaderMultiGPU.device`、输出分辨率对应的 decode 缓冲，以及 MOSS-Image 编辑带参考图时的参考 K/V 需求，再加统一余量，计算每卡 reserve。
- **设备号换算**：ComfyUI 的逻辑卡号与引擎的物理卡号不同，发送请求前做映射。
- **可靠归还**：队列空闲且复查通过后调用 `/free`，等待 worker 消费，再逐卡显式恢复为 `512`；不再使用 `null + device` 的组合。
- **竞态修复**：待处理计数在请求让出前递增；monitor 在 grace 等待后复查队列；每次 `before_prompt` 按当前空闲重新计算计划。

## 发布范围与限制

本次收到的更新包 `strata-method-html.zip` **只包含两份文件**：一份 Markdown 方法文档与一份 HTML 可视化讲解。因此本仓库是**方法说明与可视化讲解的公开快照，不是可直接运行的魔改发行包**。仓库不包含：

- Strata 的 C++/CUDA 引擎改动或编译产物；
- 新版 `qwen4_handoff.py`、ComfyUI `server.py` 或完整服务端实现；
- 模型权重、安装程序、日志原件或录屏视频。

文档中出现的 `/home/chen/...` 是原作者测试机的路径，仅用于说明当时的部署位置，不能视为本仓库内存在的文件。文中的耗时、显存与连跑成功率均为**作者在其测试环境的实测记录**，代发时未独立复现。

## 许可

本仓库中的原创文档与示例以 [MIT License](LICENSE) 发布，版权归原作者 **小鸽鸽的哥哥**（2026）。Strata 本身是其上游项目 [Niko1221/Strata](https://github.com/Niko1221/Strata) 的作品，上游项目及其名称、商标不因本仓库的托管而改变归属。
