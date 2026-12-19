# Strata 多卡显存自动分配给生图模型 · 分享包

本包汇总了「Strata（Qwen4）与 ComfyUI 共用双 RTX 2080 Ti 时，如何自动让出/恢复显存」这一套方案的
全部相关文件。主文档见 `strata-multigpu-vram-elastic.md`。

## 包内文件

| 文件 | 说明 |
|---|---|
| `strata-multigpu-vram-elastic.md` | **主文档**：原理、引擎改动、配置、接口约定、实测数据、排查清单 |
| `qwen4_handoff.py` | ComfyUI 侧自动化模块：每次 `/prompt` 前让出显存、队列空闲后恢复 |
| `q4iq4.json` | 本机 Strata profile（已把 `api_key` 替换为 `<REDACTED>`） |
| `strata-model@.service` | systemd user 服务单元 |
| `strata-VRAM_ELASTIC.md` | 上游文档：`POST /v1/vram` 的行为与返回 |
| `strata-MULTI_GPU.md` | 上游文档：多卡 / layer split 与按卡让出显存 |
| `engine-vram.log` | 引擎日志摘录（仅 VRAM 相关行） |
| `serve-vram.log` | 服务日志摘录（仅 VRAM / handoff 相关行） |
| `qwen4_handoff.py` 的接入点 | 见 `strata-multigpu-vram-elastic.md` 第 3.2 节（ComfyUI `POST /prompt` 中调用 `before_prompt()`） |

## 快速复现要点

1. Strata 引擎用 main 分支构建（0.1.83+），启动参数含 `--vram-elastic`，profile 里 `"vram_elastic": true`。
2. `qwen4_handoff.py` 放到 `ComfyUI/` 下，在 `server.py` 的 `POST /prompt` 里调用
   `qwen4_handoff.before_prompt()` / `prompt_queued()`。
3. 让出量由 `RESERVE_MIB`（本机 13000 MiB）控制；恢复用 `{"reserve_mib": null}`。

> 注意：`q4iq4.json` 里的 `api_key` 已脱敏，直接复用请替换成自己的 key。
