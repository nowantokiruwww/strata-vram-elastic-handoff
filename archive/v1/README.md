# 第一版分享包（历史归档）

本目录的 [`original/`](original/) 保存原作者 **小鸽鸽的哥哥** 第一版分享包 `strata-multigpu-vram-elastic-share.zip` 的 9 个成员文件，逐字节未改动。压缩包本身的 SHA-256 为：

```text
7a8493edb76cb0f1e385a2832216226bc5541da4820e93311a2485af8b01d45d
```

成员文件校验值见 [`SHA256SUMS`](SHA256SUMS)。

## 这是什么版本

第一版是**固定阈值原型**：ComfyUI 收到 `/prompt` 时，`qwen4_handoff.py` 向 Strata 发 `{"reserve_mib": 13000}`，对两张卡同时设置相同目标；队列空闲 2 秒后调用 `/free`，再用 `{"reserve_mib": null}` 恢复。它没有按工作流估算每卡需求，也不传 `device`。

原作者之后提供了[最新版方法稿](../../docs/strata-multigpu-vram-elastic.md)，其中明确写到固定 13000 的旧写法已废弃、按卡按需让出与显式恢复成为新方案。因此这里的内容只用于：

- 追溯第一版设计与原始日志；
- 了解最新版为什么要改成按卡估算；
- 为未来重构、测试与对比提供基线。

**不要把本目录的脚本当作最新版直接部署。** 原始 `original/README.md` 与 `original/strata-multigpu-vram-elastic.md` 保留的是第一版当时的说明，其中部分说法已被最新版取代。

## 文件清单

| 文件 | 类型 | 说明 |
|---|---|---|
| `original/qwen4_handoff.py` | 作者原创代码 | 131 行初版 ComfyUI 侧 handoff 模块，包内唯一可执行代码；标准库实现 |
| `original/q4iq4.json` | 作者环境 profile | 双 RTX 2080 Ti / Qwen4 的脱敏配置；`api_key` 已是 `<REDACTED>`，路径是作者测试机路径 |
| `original/strata-model@.service` | 作者环境单元 | systemd user 服务示例 |
| `original/strata-multigpu-vram-elastic.md` | 作者原创文档 | 第一版方法稿 |
| `original/README.md` | 作者原创文档 | 第一版分享包入口 |
| `original/engine-vram.log` | 日志摘录 | 174 行引擎 VRAM 相关记录 |
| `original/serve-vram.log` | 日志摘录 | 155 行服务端 VRAM 记录 |
| `original/strata-VRAM_ELASTIC.md` | 上游参考文档 | 与上游提交 `4f07a6b...` 的 `docs/VRAM_ELASTIC.md` 逐字节一致 |
| `original/strata-MULTI_GPU.md` | 上游参考文档 | 与上游同提交的 `docs/MULTI_GPU.md` 逐字节一致 |

## 已知边界（发布整理时核对）

- **缺少引擎与服务端源码**：没有 Strata 的 C++/CUDA 改动文件、编译产物、完整服务端或 ComfyUI `server.py` 接入补丁；不能把第一版包当成完整可构建仓库。
- **目标值不是达成值**：`engine-vram.log` 最后一轮写入请求 `13000 MiB`，同一行实测 `CUDA0 5979 MiB free now`，并注明缓存已到最小尺寸。不能用该记录证明每卡实际腾出了 13 GiB，也不能推断 GPU1 的实际值。
- **初版脚本缺少结果校验**：`before_prompt()` 丢弃 `/v1/vram` 的返回体，只以 HTTP 是否抛错判定成功；没有核对每卡 `free_mib` 或缓存是否满额。
- **清理不是可靠事务**：`_comfy_free()` 吞掉异常后仍继续等待与恢复；恢复失败只打印，不会重试；`_pending` 在向 Strata 发请求之后才递增，且在 `_active` 分支直接早退。这些正是最新版方法稿声称已修复的竞态/恢复问题。
- **日志只是摘录**：不包含完整 ComfyUI `/free` 与生图记录，无法独立验证第一版文档中的生图耗时或“Qwen4 全程可答”。
- **上游文档的站内链接未打包**：`original/strata-MULTI_GPU.md`、`original/strata-VRAM_ELASTIC.md` 保留原文，其中的相对链接（如 `AMD_HIP.md`、`DETAILS.md`）指向上游仓库其他文件，本归档没有整仓拷贝；需要时请到 [上游对应提交](https://github.com/Niko1221/Strata/tree/4f07a6b1821ddb9f367ed113d68341d7761b1ceb/docs) 查阅。

最新版的改进说明与仍缺的材料见[开源发布方案](../../docs/OPEN_SOURCE_PLAN.md)。
