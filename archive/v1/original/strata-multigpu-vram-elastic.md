# Strata 多卡显存自动分配（给生图模型让显存）方法总结

> 适用环境：本机双 RTX 2080 Ti（每卡 22 GiB，`nvidia-smi` 编号 GPU0 / GPU1），
> Strata 跑 Qwen4-35B-A3B（`q4iq4` profile，layer split），生图用 ComfyUI（`MOSS` / `Qwen-Image`）。
> 结论一句话：**给 Strata 引擎打开 `--vram-elastic`（专家缓存分段、按卡可调），
> 由 ComfyUI 在每次 `/prompt` 前后自动调用 `POST /v1/vram` 让出显存、再还回去。**

---

## 1. 为什么需要这套机制

生图模型（MOSS / Qwen-Image）与 Qwen4 共用两张卡，而 Qwen4 的显存里有一大块是 **expert cache**
（专家缓存，约 8 GiB/卡）。原来这块是**一整块 `cudaMalloc`**，只能整块分配/整块释放：

- 不释放 → 生图模型放不下（每卡只剩 7 GiB 左右）；
- 释放 → Qwen4 自己也没了专家缓存，回答变慢甚至不可用。

Strata 的 `--vram-elastic`（issue #533 / #1034）把 expert cache 改成**按 512 MiB 分段**
（`vram_segment_mib`，默认 512，最小 64），于是可以在请求之间把**最后几段** `cuMemUnmap` 掉、
再把空闲显存留给别的程序；需要时再 `cuMemMap` 回来。

**关键前提（本机踩过的坑）**：最早的 `--vram-elastic` 是**单卡限定**的，layer split 下引擎直接
把它关掉（日志 `--vram-elastic is off: ...`）。本机通过把 Strata 换到 **main 分支构建**
（0.1.83，`-DSTRATA_GEOMETRY=q4_lite`）拿到了**按卡（per-GPU）的 elastic**：
每张卡各自有一份分段 cache，`VRAM <reserve_mib> <device>` 可以只动某一张卡。

---

## 2. 引擎侧：做了什么、改了什么

### 2.1 两条路径

| 版本 | 行为 |
|---|---|
| 旧（PR #2522 / 0.1.58 之前的思路） | 只支持单卡；layer split 下 `--vram-elastic` 被自动关闭，`POST /v1/vram` 返回 400 |
| 现在（main，0.1.83） | layer split 下每张卡有独立分段 cache；`POST /v1/vram` 带 `gpu`/`device` 时只动那张卡，不带则所有卡一起动 |

> 记录：PR #2522（`[Engine] #533: elastic VRAM per GPU of a layer split`）当时是 open 状态，
> 本机先编了 PR 分支的 engine，运行时测试失败；后来发现 **per-GPU elastic 已经包含在 main 里**，
> 于是改用 main 重新构建，成功。

### 2.2 引擎内部改动的要点（`src/program/generate.cpp`、`src/core/expert_cache.cpp`）

1. **分段分配**：`ExpertCache` 增加 `segmented()` / `set_segment_bytes()`，缓存由若干 512 MiB 段组成，
   不再是一个大块。
2. **每条命令只动缓存的“最后几段”**：shrink 时 `cuMemUnmap` 末尾的段；对应槽位里的专家变成
   **CPU miss**（和任何不在缓存里的专家一样，走 CPU 计算，答案只会因为缓存变小而略有差异）。
3. **prompt 路径让位**：prompt path 的“借用的槽位”会跟着缩到剩余空间内，chunk 会自动降档
   （例如 4096 → 1024）。
4. **grow 时原样还原**：把段映射回来，并按 `(residency index, slot)` 记录把专家放回原槽位；
   如果自适应层已经把它拿回来，就用该层最常路由的缺失专家顶上。
5. **多卡**：`stages` 里每个 stage 一个 cache，组成 `vram_targets` 列表：
   `idx=0` 是 CUDA0，后面依次是各 stage（`--split-device` 的编号）。
6. **`VRAM` 命令语法**：`VRAM [reserve_mib|- [device]]`
   - `VRAM`（裸命令）= 恢复每张卡各自的启动 reserve；
   - `VRAM - 1` 里的 `-` 表示“启动时的 reserve”，**数字在第一位就是 reserve**，
     所以 `VRAM 1` 是“所有卡 reserve=1 MiB”，不是“设备 1”；
   - layer split 下每张卡自己的启动 reserve 是：主卡 `--vram-reserve-mib`，后续卡 `--vram-reserve-later-mib`。
7. **保护性检查**：shrink 不能低于下限（128 slots + 最小 prompt chunk 的 256 token 缓冲）；
   有 prompt 的 loan 处于借出状态、或 batch slot 正在解码时拒绝（`VRAM: not while batch slots are decoding`）。

### 2.3 服务端（`serve/server.py`）的对应改动

- `Engine.vram(reserve_mib, device=None)`：拼 `VRAM <n> [<dev>]`，解析引擎回传的
  `cards=0:mapped:free|1:mapped:free` 成 `per_device` 字典。
- `POST /v1/vram` 增加可选字段 `gpu`（PR #2522 的字段名）→ 新版 server 用 `device`；
  两者语义一致：**只动指定卡**，不带则所有卡。
- `vram_reserve` 只存在内存里；服务重启会忘掉上次的 reserve。

---

## 3. 本机落地配置（实际生效的）

### 3.1 Strata 启动 profile

`/home/chen/.local/state/strata/launch/q4iq4.json` 里加了：

```jsonc
{
  "vram_elastic": true,          // 对应引擎参数 --vram-elastic
  "args": [
    "...",
    "--vram-reserve-mib", "512",
    "--kv", "int8",
    "--kv-resident", "524288",   // 512K 常驻上下文
    "--vram-elastic"             // 引擎侧 flag
  ],
  "gpu": [0, 1],
  "gpu_roles": { "0": "helper", "1": "main" },
  "gpu_order": "as_given"
}
```

- 引擎 exe：`/home/chen/build/strata-main-q4/strata`（main 0.1.83，`-DSTRATA_GEOMETRY=q4_lite`，sm_75）。
- 服务：`systemd --user` 的 `strata-model@q4iq4.service`，端口 8080，
  日志 `/home/chen/strata-serve.log` + `/home/chen/.local/state/strata/launch/q4iq4.elastic.engine.log`。

### 3.2 ComfyUI 侧自动化

**文件**：`/home/chen/ComfyUI/qwen4_handoff.py`，入口在 `/home/chen/ComfyUI/server.py`
的 `POST /prompt` 里（`await asyncio.to_thread(qwen4_handoff.before_prompt)`）。

流程：

```
POST /prompt 到达
  └─ before_prompt()
       ├─ 若 Qwen4 未在 elastic 状态 → 跳过
       ├─ POST /v1/vram {"reserve_mib": 13000}   ← 两张卡一起，各留 13 GiB
       └─ 记录 _active / _pending
  └─ 任务入队 → prompt_queued()
后台 monitor 线程（0.5 s 轮询）
  ├─ 队列为空 → 等 2 s 宽限（避免两个 prompt 之间来回抖动）
  ├─ POST ComfyUI /free {"unload_models": true, "free_memory": true}
  ├─ sleep 5 s（等 ComfyUI worker 消费 /free 标记）
  └─ POST /v1/vram {"reserve_mib": null}      ← 恢复 512 MiB reserve，cache 长回来
```

关键常量：`RESERVE_MIB = 13000`、`IDLE_GRACE_S = 2.0`、监控轮询 0.5 s、
恢复前的 `sleep 5 s`。

> 也就是说：**所有**进入 ComfyUI `/prompt` 的请求（UI、API、skill、其他会话）都会触发让出，
> 不再局限于某个 skill；任务完成后自动卸载 ComfyUI 模型并让 Qwen4 缓存长回去。

---

## 4. 实测数据（本机）

### 4.1 显存让出与恢复（引擎日志原样）

```
VRAM 13000 MiB kept free on each card: the expert caches hold 2520 of 9618 slots
  (4.00 of 15.26 GiB over 2 cache(s)), CUDA0 5979 MiB free now, prompt chunk 1024, in 19 ms
  (a cache keeps its smallest size: the prompt path's buffers)

VRAM 512 MiB kept free on each card: the expert caches hold 9618 of 9618 slots
  (15.27 of 15.26 GiB over 2 cache(s)), CUDA0 8493 MiB free now, prompt chunk 4096, in 1064 ms
```

| 阶段 | 每卡 reserve | 缓存槽位（两卡合计） | 缓存占用 | 耗时 |
|---|---:|---:|---:|---:|
| 平时（满缓存） | 512 MiB | 9618 / 9618 | 15.27 GiB | — |
| 生图时让出 | 13000 MiB | 2520 / 9618 | 4.00 GiB | **19 ms** |
| 画完恢复 | 512 MiB | 9618 / 9618 | 15.27 GiB | **1064 ms** |

- 让出是**瞬时**的（19 ms），恢复约 1 s；期间 Qwen4 仍能回答，只是那部分专家走 CPU，decode 变慢。
- 单次掉槽位后（`expert_slots` 从 9618 → 2520），prompt chunk 自动 4096 → 1024。

### 4.2 当前状态快照（`/v1/status`）

```json
"vram": {
  "reserve_mib": 512,
  "expert_slots": 9618, "expert_slots_full": 9618,
  "expert_cache_mib": 15632, "expert_cache_full_mib": 15629,
  "vram_free_mib": 8493, "prompt_chunk": 4096,
  "cards": "0:7332:8493|1:8300:6724",
  "per_device": {
    "0": {"mapped_mib": 7332, "free_mib": 8493},
    "1": {"mapped_mib": 8300, "free_mib": 6724}
  }
}
```

（`cards` 格式：`设备号:mapped_mib:free_mib`，每张卡都是 `cudaMemGetInfo` 实测值。）

### 4.3 生图实测

- MOSS（文本编码器 Qwen3.5-9B w4a8 在 GPU0、生成器 + VAE 在 GPU1）+ Qwen4 512K 常驻，
  由 handoff 自动让出/恢复，跑通。
- 冷启动（加载文本编码器 + 生成器 + 25 步）**169.63 s**；热启动 **44 s** 左右。
- 4 组 MOSS 编辑 / 图生图全部成功（约 90 s/次），Qwen4 期间保持 active。

---

## 5. 接口约定（给自动化用）

### 5.1 请求

```
POST /v1/vram
Content-Type: application/json
X-API-Key / Authorization: Bearer <api_key>        # 和其他 /v1 路由一样

{"reserve_mib": 13000}                 # 所有卡
{"reserve_mib": 4096, "device": 1}     # 只动 CUDA device 1（新版字段名）
{"reserve_mib": 4096, "gpu": 1}        # PR #2522 的字段名（旧版 server）
{"reserve_mib": null}                  # 所有卡恢复各自启动 reserve
```

- `reserve_mib`：**调用后想留空的显存 MiB 数**（统计的是整张卡的空闲，不只看 Strata）。
  传 `null` = 回到 `--vram-reserve-mib`；传 `0` = 不留。
- `device` / `gpu`：可选，**引擎自己的编号**（主卡是 0）。不带 = 每张卡一起动。
  `device` 必须配合显式 `reserve_mib`，`null` + `device` 会 400。
- 状态码：200 成功（含“部分成功”）；400 参数错或引擎拒绝（引擎继续活着）；403 Origin 不信任；
  415 Content-Type 不对；409 `model_busy`（有请求在跑/排队，最多等 300 s）；503 引擎挂了或 120 s 没响应。
- **部分成功也是 200**：要看回包里的 `vram_free_mib` 是否 ≥ 你请求的 reserve，
  以及 `expert_cache_mib` 和 `expert_cache_full_mib` 是否相等。

### 5.2 常见拒绝原因（400，引擎不退出）

- `VRAM needs an engine started with --vram-elastic`（没开 flag）
- `VRAM: not with the resident low-RAM mode`
- `VRAM: not with --peer-device`
- `VRAM: not while batch slots are decoding`
- `VRAM: a prompt's loan is still out`

### 5.3 注意事项

- **部分成功**：shrink 有下限（128 slots + 256 token chunk 缓冲），到下限时仍返回 200，
  但 `vram_free_mib` 会小于 reserve；段是整块归还的，所以实际空闲可能比 reserve 少最多一个段（512 MiB）。
- **grow 可能在驱动不给显存时停在较小尺寸**，仍是 200，原因只写在引擎/服务窗口日志里。
- **reserve 只在内存里**：服务重启会忘；model unload 后重新 load 会重新应用上次的 reserve。
- **不要自己乱调**：让出/恢复由 ComfyUI 的 handoff 串行化，直接并发打 `/v1/vram` 会撞 409。

---

## 6. 排查清单

1. **`--vram-elastic` 没生效？** 看引擎日志有没有 `--vram-elastic is off: ...`；
   常见原因：不是 `--serve` 引擎、有 `--peer-device`、有 helper cache 在别的卡、段大小 < 64 MiB、HIP。
2. **layer split 下 per-GPU 不生效？** 确认 engine 是 main 构建（0.1.83+），不是旧 PR 分支。
3. **`/v1/vram` 返回 400 "one NVIDIA GPU"**：那是旧版单卡提示，说明引擎版本不对。
4. **画图时 OOM / 请求 409**：看 `qwen4_handoff` 是否真的调用了（`[qwen4-handoff]` 前缀日志）、
   `RESERVE_MIB` 是否够（13000 是本机实测值）。
5. **`{"reserve_mib": null, "gpu": 1}` 变成 `VRAM 1`**：老 bug——数字在第一位会被当成 reserve；
   新版用 `VRAM - 1` 表达“这张卡回到启动 reserve”。
6. **显存还是不够**：reserve 要大于生图模型峰值 + 一个段（512 MiB）；
   本机 13000 MiB 是在“两卡各留 13G、生图模型峰值约 10–15G”之间取的折中。

---

## 7. 相关文件索引

| 用途 | 路径 |
|---|---|
| 引擎源码（main） | `/home/chen/src/Strata-4f07a6b1821ddb9f367ed113d68341d7761b1ceb/engine/` |
| 引擎核心改动 | `engine/src/program/generate.cpp`（`VRAM` 命令、`vram_targets`）、`engine/src/core/expert_cache.cpp`（分段） |
| 服务端 VRAM 接口 | `terminal/serve/server.py`（`Engine.vram`、`POST /v1/vram`）、`terminal/serve/test_vram.py` |
| 官方文档 | `docs/VRAM_ELASTIC.md`、`docs/MULTI_GPU.md` |
| 本机 Qwen4 profile | `/home/chen/.local/state/strata/launch/q4iq4.json` |
| ComfyUI handoff 模块 | `/home/chen/ComfyUI/qwen4_handoff.py` |
| ComfyUI 入口改动 | `/home/chen/ComfyUI/server.py`（`POST /prompt`） |
| 引擎/服务日志 | `/home/chen/strata-serve.log`、`/home/chen/.local/state/strata/launch/q4iq4.elastic.engine.log` |
| PR 参考 diff | `/home/chen/src/pr2522.diff` |

---

## 8. 一句话复述

> 让 Strata 用分段专家缓存（`--vram-elastic`，main 0.1.83 起支持 layer split 下按卡），
> 在 ComfyUI 每次 `POST /prompt` 时自动 `POST /v1/vram {"reserve_mib": 13000}` 让出两张卡各 13 GiB，
> 队列空闲 2 s 后 `/free` 卸载生图模型并 `{"reserve_mib": null}` 把 Qwen4 的缓存长回 9618 槽；
> 让出 19 ms、恢复约 1 s，Qwen4 全程可用，只是让出期间走 CPU 专家、decode 变慢。
