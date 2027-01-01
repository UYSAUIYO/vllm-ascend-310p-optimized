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
