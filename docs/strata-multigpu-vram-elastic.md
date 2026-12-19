# Strata 多卡显存自动分配给生图模型 · 方法与思路（最新版）

> 适用：双 RTX 2080 Ti（22 GiB/卡，`nvidia-smi` 编号 GPU0 / GPU1），Strata 跑 Qwen4-35B-A3B
> （`q4iq4` profile，layer split），生图用 ComfyUI（MOSS-Image / Qwen-Image 2.1 Turbo）。
> 一句话：**给引擎打开 `--vram-elastic`（专家缓存分段、按卡可调），由 ComfyUI 在每次
> `POST /prompt` 前按卡估算显存需求、只向不够的卡要出显存，队列空闲后再归还。**

---

## 1. 为什么需要它

Qwen4 的显存里有一大块 **expert cache**（专家缓存）。原来它是**一整块 `cudaMalloc`**：

- 不释放 → 生图模型放不下（每卡只剩 6–7 GiB）；
- 释放 → Qwen4 没了缓存，回答变慢。

`--vram-elastic`（issue #533 / #1034）把 expert cache 改成 **512 MiB 的分段**
（`vram_segment_mib`，默认 512、最小 64），于是可以在请求之间 **`cuMemUnmap` 末尾几段**、
再把空闲显存留给别人；需要时 `cuMemMap` 回来。

**本机踩过的坑**：最初的 `--vram-elastic` 是**单卡限定**（layer split 下引擎直接把它关掉，
日志 `--vram-elastic is off: ...`）。换 **main 分支构建**（0.1.83+，`-DSTRATA_GEOMETRY=q4_lite`，
sm_75）后才有**按卡（per-GPU）的 elastic**：每张卡独立分段 cache，
`VRAM <reserve_mib> <device>` 可以只动某一张卡。

---

## 2. 引擎侧改动（`engine/src/program/generate.cpp`、`engine/src/core/expert_cache.cpp`）

1. **分段分配**：`ExpertCache::segmented()` / `set_segment_bytes()`，缓存由若干 512 MiB 段组成。
2. **只动末尾段**：shrink 时 `cuMemUnmap` 末尾的段，对应槽位的专家变成 **CPU miss**
   （与任何不在缓存里的专家一样）；prompt 路径的借用槽位跟着缩，chunk 自动降档
   （4096 → 1024）。
3. **grow 原样放回**：按 `(residency index, slot)` 把专家放回原槽位；自适应层先拿回来时
   用该层最常路由的缺失专家顶上。
4. **多卡**：每个 stage 一个 cache，组成 `vram_targets`（`idx=0` 是 CUDA0，之后是各 stage）。
5. **`VRAM` 命令语法**：`VRAM [reserve_mib|- [device]]` — 裸命令 = 每卡恢复启动 reserve；
   `-` 表示“这张卡的启动 reserve”；**数字在第一位是 reserve**（`VRAM 1` 是所有卡 1 MiB，
   不是设备 1）；layer split 下每卡自己的启动 reserve：主卡 `--vram-reserve-mib`、
   后续卡 `--vram-reserve-later-mib`。
6. **保护**：shrink 不低于下限（128 slot + 256 token chunk）；有 prompt loan/batch 在跑时拒绝。

服务端：`Engine.vram(reserve_mib, device=None)` 拼 `VRAM <n> [<dev>]`，解析
`cards=0:mapped:free|1:...` 成 `per_device`；`POST /v1/vram` 的 `device`（旧字段 `gpu`）
语义是“只动指定卡”，不带则所有卡。`vram_reserve` 只在内存，服务重启会忘。

---

## 3. 本机落地配置

### 3.1 Strata profile（`/home/chen/.local/state/strata/launch/q4iq4.json`）

```jsonc
{
  "vram_elastic": true,
  "args": ["...", "--vram-reserve-mib", "512", "--kv", "int8",
           "--kv-resident", "524288", "--vram-elastic"],
  "gpu": [0, 1],
  "gpu_roles": { "0": "helper", "1": "main" },
  "gpu_order": "as_given"
}
```

- 引擎：`/home/chen/build/strata-main-q4/strata`（main 0.1.83，`-DSTRATA_GEOMETRY=q4_lite`，sm_75）
- 服务：`systemd --user` 的 `strata-model@q4iq4.service`，端口 8080
- 日志：`/home/chen/strata-serve.log`、`/home/chen/.local/state/strata/launch/q4iq4.elastic.engine.log`

### 3.2 ComfyUI 侧自动化（`/home/chen/ComfyUI/qwen4_handoff.py`）

入口：`/home/chen/ComfyUI/server.py` 的 `POST /prompt` 里
`await asyncio.to_thread(qwen4_handoff.before_prompt, prompt)`。

**按卡按需**（已不是固定 13000）：

1. **估算需求**（`_workflow_estimate`）：
   - 读工作流里 `unet_name` / `clip_name` / `vae_name` 等文件在 `models/` 下的**磁盘大小**；
   - 文本编码器按 `CLIPLoaderMultiGPU.device`（`cuda:1`→GPU0）归卡，生成器/VAE 归 cuda:0；
   - `EmptyLatentImage` 宽高算 decode 缓冲（默认 576×1024，2K 也支持）；
   - **MOSS-Image 编辑**：`TextEncodeMOSSImageEdit` 带参考图时，生成卡上会预计算
     42 层参考 K/V（1MP 参考实测 **4016 MiB**）→ 计入生成卡需求；
   - 统一 + `MARGIN_MIB`（900 MiB）。
2. **决策**（`_plan_reserves`）：`cuMemGetInfo` 读每卡**真实空闲**；
   `当前空闲 >= 需求` → **不发请求**；否则 `reserve = ceil(需求 / 512) × 512` 作为
   **绝对下限**发给该卡：`POST /v1/vram {"reserve_mib": N, "device": 物理卡号}`。
3. **设备号映射**（`_physical_dev`）：ComfyUI 以 `CUDA_VISIBLE_DEVICES=1,0` 启动
   （逻辑 0 = 物理 GPU1 = 生成卡），而 `/v1/vram` 的 `device` 是**物理号** → 换算后再发；
   `_restore_all` 同样换算。
4. **恢复**：队列空闲 2 s（`IDLE_GRACE_S`）→ `POST /free` 卸载生图模型 → 等 5 s →
   每卡回 `--vram-reserve-mib`（512）——**不带 `null`**（server 拒绝 `null + device`）。
5. **竞态修复**：`_pending += 1` 在 `_ask` **之前**；monitor 的 grace 睡眠后**复查 `/queue`**；
   `before_prompt` 每次都按当前空闲**重算 plan**（不再因为 `_active` 早退）。
6. 权重里 `RESERVE_MIB = 13000` 已废弃，只作为未知工作流的兜底（`FALLBACK_RESERVE_MIB`）。

---

## 4. 实测（双 RTX 2080 Ti）

### 4.1 固定 13000 时（旧）

```
VRAM 13000 MiB kept free on each card: the expert caches hold 3150 of 9618 slots
  (5.00 of 15.26 GiB), CUDA0 12973 MiB free now, prompt chunk 1024, in 19 ms
VRAM 512 MiB kept free on each card: the expert caches hold 9618 of 9618 slots ...
```

| 阶段 | 每卡 reserve | 缓存槽位（两卡） | 缓存占用 | 耗时 |
|---|---:|---:|---:|---:|
| 平时 | 512 MiB | 9618 / 9618 | 15.27 GiB | — |
| 固定让出 | 13000 MiB | 3150 / 9618 | 5.00 GiB | 19 ms |
| 恢复 | 512 MiB | 9618 / 9618 | 15.27 GiB | ~1 s |

### 4.2 按需让出（新）

Qwen-Image 2.1 Turbo 768×768 一次：**只向 GPU0 要 2048 MiB**，GPU1 不动，Qwen4 缓存
9618 槽不动，出图 **12–13 s**；结束回 512。相对旧写法（每卡 13000 × 2 卡 = 26 GiB 预留）
省下约 24 GiB 的专家缓存。

MOSS-Image 编辑（带参考图，1MP）：生成卡要算 4016 MiB 参考 KV → 需求显著更高，
按需把 reserve 提到 10752 MiB（物理 GPU1 侧）等；修复后 A/B 连跑 **8/8 成功**。

### 4.3 对照表

| 项目 | 旧固定 | 新按需 |
|---|---:|---:|
| 让出量 | 13000 × 2 卡 | 按卡：只给缺的卡 |
| Qwen4 缓存 | 9618 → 3150 槽 | 9618 / 9618 不动（本次） |
| 恢复 | `null` | 每卡 512（显式） |
| 出图 | 15.2 s | 12–13 s |

---

## 5. 接口约定（给自动化用）

```
POST /v1/vram
Content-Type: application/json
Authorization: Bearer <api_key>

{"reserve_mib": 4096, "device": 1}   # 只动 device 1（引擎物理号）
{"reserve_mib": 4096, "gpu": 1}      # PR #2522 旧字段名
{"reserve_mib": 0}                   # 所有卡
{"reserve_mib": null}                # 所有卡恢复启动 reserve（不能带 device）
```

- `reserve_mib`：**调用后该卡要保留的空闲下发下限**（整张卡的空闲，不只看 Strata）。
  **不能与 `device` 一起传 `null`**（server 400 `device needs an explicit reserve_mib to free`）。
- `device`：引擎自己的编号（物理号），不带 = 每张卡一起动。
- 状态码：200 成功（含部分成功）；400 参数错/引擎拒绝；403 Origin；415 Content-Type；
  409 `model_busy`（有请求在跑）；503 引擎挂。
- **部分成功也是 200**：比对 `vram_free_mib >= reserve` 和
  `expert_cache_mib == expert_cache_full_mib`。
- 常见拒绝原因（400，引擎不退出）：没开 `--vram-elastic`、`--peer-device`、
  batch 正在解码、prompt loan 未回、low-RAM 模式。

---

## 6. 排查清单

1. `--vram-elastic` 没生效：看引擎日志 `--vram-elastic is off: ...`。
2. layer split 下不按卡：引擎版本不对（要 main 0.1.83+）。
3. `/v1/vram` 返回 400 “one NVIDIA GPU”：旧版单卡提示。
4. 画图 OOM：看 `[qwen4-handoff] per-card reserve: {...}` 是否打出来、
   reserve 是否覆盖了需求（参考 KV 算没算）。
5. `null + device` 400：改成显式数值（512）。
6. 连跑 / 偶发 OOM：确认 `_pending += 1` 在 ask 之前、monitor 复查 `/queue`。

---

## 7. 相关文件

| 用途 | 路径 |
|---|---|
| 引擎源码（main） | `/home/chen/src/Strata-4f07a6b1821ddb9f367ed113d68341d7761b1ceb/engine/` |
| 引擎核心改动 | `engine/src/program/generate.cpp`、`engine/src/core/expert_cache.cpp` |
| 服务端 | `terminal/serve/server.py`（`Engine.vram`、`POST /v1/vram`） |
| 官方文档 | `docs/VRAM_ELASTIC.md`、`docs/MULTI_GPU.md` |
| 本机 profile | `/home/chen/.local/state/strata/launch/q4iq4.json` |
| ComfyUI handoff | `/home/chen/ComfyUI/qwen4_handoff.py`、`server.py` |
| 日志 | `/home/chen/strata-serve.log`、`.../q4iq4.elastic.engine.log` |
| 视频工程 | `/home/chen/Documents/deepseek-harness/default-workspace/strata-video/` |
| 视频 | `strata-vram-elastic.mp4` + `strata-vram-elastic-player.html` |
| TTS 脚本 | `/home/chen/tools/qwen3-tts/tts.py`（Qwen3-TTS，serena） |
| A/B 记录 | `moss-turbo-handoff.md`（含 4 处 handoff 修复） |

---

## 8. 一句话复述

> 引擎用 `--vram-elastic` 把专家缓存拆成 512 MiB 段（main 0.1.83+ 支持 layer split 按卡）；
> ComfyUI 每次 `POST /prompt` 调 `qwen4_handoff` 按工作流估算每卡需求（含参考图 KV），
> 只对当前空闲不足的卡发 `{"reserve_mib": ceil(需求/512)*512, "device": 物理号}`；
> 队列空闲 2 s 后 `/free` 卸载并让每卡回到 512。固定 13000 的老写法已废弃。
