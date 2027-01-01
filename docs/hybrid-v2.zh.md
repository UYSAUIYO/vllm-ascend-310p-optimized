# 昇腾 310P 双芯混合推理 V2

2027-01-01 整理。此版本以 [上游提交 376de00](https://github.com/JiaSalixYe/vllm-ascend-310p/commit/376de0028c0652f4f9918956f2c795269ae7296a) 为基线，保留提交历史、许可证和第三方声明。权重、镜像、编译产物和部署现场的原始日志均由使用方单独管理。

## 主要改动

- [TP2 执行路径](../vllm_ascend/_310p/models/qwen4_exp/)支持按上下文长度选择计算图、复用 QSA 槽位和归约草稿候选。另包含 [Ascend C 内核](../csrc/) 的卷积、GDN、MoE 和预填充优化。
- [PLE 查表](../vllm_ascend/models/qwen4_exp/ple_embedding.py)让预填充和解码共享 CPU 行缓存。[直接读取](../vllm_ascend/_310p/models/qwen4_exp/ple_ssd.c)使用 Linux AIO 和 O_DIRECT，按 4 KiB 块合并读取，按原顺序还原 BF16 数据。不会为节省读取量跳过需要的行。
- [启动脚本](../scripts/serve.sh)可为 OpenCode 启用自动工具选择、`qwen3_coder` 工具解析器和 `qwen3` 推理解析器。

## 启用双芯 SSD 配置

以下示例适用于 Linux、两颗 310P3、Qwen4-35B-A3B W8A8 和 release 镜像。先按[部署指南](deployment.md)准备依赖，并将 `MODEL_DIR` 指向 SSD 上已校验的权重目录。在仓库根目录的同一个 Bash 终端执行。

```bash
export QWEN4_IMAGE=release QWEN4_TP=2 QWEN4_PATH=tp2 QWEN4_PREFILL=p96
export QWEN4_HYBRID=1 QWEN4_HYBRID_CONTEXT=393216 QWEN4_SHORT_GRAPH=1
export QWEN4_QSA_SHARED_SLOTS=1 QWEN4_QSA_BUCKETS=16384,131072
export QWEN4_TP2_DRAFT_REDUCE=1 QWEN4_GDN_TAIL=1 QWEN4_HC_PARTIAL=0
export QWEN4_PLE_LOOKUP=direct QWEN4_PLE_INDICES=exact QWEN4_PLE_CACHE_MIB=256
export QWEN4_AUTO_TOOLS=1
./scripts/prepare.sh "${MODEL_DIR:?请先设置权重目录}"
./scripts/serve.sh "$MODEL_DIR" --check
```

预检通过且两颗芯片空闲后，执行 `./scripts/serve.sh "$MODEL_DIR"`。接口默认位于 `http://127.0.0.1:8000/v1`，模型名为 `qwen4`。工具解析只决定请求和响应的格式，客户端仍需自行管理工具执行权限。

每个推理进程的 CPU 行缓存预算为 256 MiB。直接查表依赖服务镜像内的 GCC 和支持直接读取的文件系统。日志中的 `PLE_SSD_READY` 表示已初始化，`PLE_SSD_FALLBACK` 表示回退到普通分片读取。若环境不支持，可在下次启动前设置 `QWEN4_PLE_LOOKUP=window`。显存不足时可尝试 `QWEN4_HYBRID_CONTEXT=262144`。

## 验证范围

2026-12-31 在 ARM64 双 310P3 上使用上述配置。21 个权重分片的 SHA-256 校验通过。CPU 合成行检查覆盖 8,193 个不同行号、缓存命中和错误回退。服务启动后，OpenCode Build 单次发送 `hi`，主请求输入 6,527 tokens。服务端首次生成 token 用时约 11.04 秒，CLI 在 29.87 秒收到正文事件，30.20 秒退出。这是一次冷请求记录，无法推算稳态速度或精度。未据此验证完整的工具调用回传，也未重新评测所有硬件组合。

发布时对照源副本核对代码、脚本、测试及配置，并对照 `configs/overlay.sha256` 和 `configs/kernels.sha256` 检查提交内容。未在发布过程中重新启动模型或发起推理。

## 实测方法与分阶段结果

2027-01-01 更新。[中文 README](../README.zh.md) 和 [英文 README](../README.md) 引用 2026-12-31 的同机记录，补充了上游出处与致谢。下文区分各轮对照，避免把多次独立测量的增幅相加。此次只复核已有数据，未重跑模型。

### 计时方法

Qwen4-35B-A3B W8A8 在 ARM64 双 310P3 上使用 release 镜像、TP2、P96、MTP K=1。每次只发一个流式请求，关闭前缀缓存，设置 `temperature=0`、`seed=310`、`reasoning_effort=off`。输入与输出长度采用接口返回的 token 计数。

- [测速脚本](../scripts/internal/bench_hybrid.py)从发送请求开始计时。TTFT 截止到首个非空流式文本片段，端到端耗时截止到流结束。每条请求的解码速度为 `(输出 token 数 − 1) / (端到端耗时 − TTFT)`。
- [对比脚本](../scripts/internal/compare_hybrid.py)检查混合版各场景的输入长度、输出长度和输出文本摘要，分别剔除每版每组的首个请求。三个指标各取中位数，再按 `(新版 / 旧版 − 1) × 100%` 计算变化。表中数值最后舍入，用显示值复算可能相差 0.1 个百分点。

### 原版与混合版 V2 的短文数据

两次独立测试均要求用中文介绍长江，输入 46 个 token，输出 256 个 token。原版取长文和算术请求后的 3 次短文复测，首字分别为 1.154、1.165、1.221 秒。V2 排除启动后首条 36.073 秒的请求，保留随后 4.278、0.426、0.430 秒的全部样本。README 中的 0.430 秒是中位数，首次访问和个别复测可能明显更慢。

原版汇总记录给出的中位数为 1.165 秒、27.60 tok/s、10.444 秒。V2 使用逐条记录复算，中位数约为 0.429518 秒、31.915125 tok/s、8.440193 秒。两轮配置的上下文预算分别为 256K 和 384K，未隔离单个算子的贡献。

### 从 256K 优化版到 384K 混合版 V1

这轮的对照组已包含第一批内核优化。两版各记录 18 条请求，按场景剔除首条。每个场景各复测 3 次，14,922 个输入 token 的场景仅复测 1 次。

| 输入 / 输出 token | 256K 优化版 → V1 解码（tok/s） | 解码变化 | 首字延迟（秒） | 端到端耗时（秒） |
|---|---:|---:|---:|---:|
| 46 / 256 | 27.91 → 31.03 | +11.20% | 0.449 → 0.460 | 9.591 → 8.673 |
| 54 / 384 | 29.99 → 33.50 | +11.69% | 0.704 → 0.458 | 13.465 → 11.890 |
| 1,449 / 384 | 28.57 → 32.02 | +12.08% | 2.823 → 2.196 | 16.219 → 14.157 |
| 1,899 / 384 | 28.91 → 29.19 | +0.94% | 3.363 → 2.747 | 16.609 → 15.870 |
| 14,922 / 6 | 22.94 → 20.26 | −11.70% | 17.425 → 34.783 | 17.643 → 35.030 |

最后一行只有 5 个解码间隔。它与 README 中持续生成 256 个 token 的长文任务使用不同提示和输出长度，不能直接比较。V1 另一次长文检索输入 393,184 个 token，预留 32 个输出位置，实际生成 7 个 token。未验证生成到最后一个位置。

### 384K 混合版 V1 与 V2

README 第二张表使用另一批 15 对请求。两版均设置 `QWEN4_PLE_CACHE_MIB=64`、`QWEN4_PLE_LOOKUP=prefetch`、`QWEN4_AUTO_TOOLS=0`。V2 同时启用 `QWEN4_QSA_SHARED_SLOTS=1`、`QWEN4_QSA_BUCKETS=16384,131072` 和 `QWEN4_TP2_DRAFT_REDUCE=1`。在 14,936 个输入 token 上，V2 的两次复测首字为 24.373 和 17.265 秒，波动较大。

两版在 72 个对照请求上的生成 token ID 和返回的 Top logprobs 均一致。另 5 道长文题两版均只有 3 道通过严格判分。保留已有输出也会保留已有错误。

### SSD 切换后的单次启动

| 权重加载 | 机械盘 | SSD | 耗时变化 |
|---|---:|---:|---:|
| 第一轮 | 308.60 秒 | 73.73 秒 | −76.11% |
| 第二轮 | 319.01 秒 | 44.04 秒 | −86.19% |
| 合计 | 627.61 秒 | 117.77 秒 | −81.24% |

启动日志中的两次 `Loading weights took` 相加得到总加载时间，不含服务初始化和图编译。切换 SSD 时，PLE 查表从预读改为直接读取，每进程缓存从 64 MiB 增至 256 MiB。两次启动的文件缓存状态未统一。此前的 OpenCode 请求被中断，缺少完整耗时，因而只记录[切换后的单次问候](#验证范围)。
