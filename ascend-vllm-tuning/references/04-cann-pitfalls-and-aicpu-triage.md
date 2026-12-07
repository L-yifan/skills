# 04 — CANN / `torch_npu` 静默回退与数值异常排雷速查表

> 定位：**症状驱动的排雷假说清单**。不同 CANN / `torch_npu` / 驱动版本对算子的支持与修复进度不同，遇到异常时**务必先在当前环境用最小复现脚本确认命中**，再启用对应绕行方案。

## 1. 高频 AiCPU 静默回退与 CANN 坑位速查

| 观测症状 / 报错 | 常见根因假说 | 验证后推荐绕行方案 |
|---|---|---|
| 特定算子出现 **10×–2000× 异常慢点**（如稀疏掩码 `scatter_`） | **`bool.scatter_` 静默回退 AiCPU** | 改为对 `torch.float32` 张量执行 `scatter_`，再比较 `> 0.5` 转 bool，全程留在 AI Core：<br>`mask_f.scatter_(-1, idx, 1.0); mask = mask_f > 0.5` |
| MoE 路由、索引扩展或排序阶段出现长停顿 | **`int64` `argsort` / `repeat_interleave` 回退 AiCPU**，或 Python 逐专家循环 | 优先改用 CANN 原生 MoE 融合链：`npu_moe_token_permute` + `npu_grouped_matmul`（将 `w1/w3` 在 NPU HBM 侧打包为 `w13_t` + `npu_swiglu` 兼省 CPU 冷启）+ `npu_moe_token_unpermute`；非 MoE 排序再考虑转 `float32` 或自定义核 |
| 3D RoPE / 位置索引报 `aclnnMaxDim` 拒 `DT_INT32` 或 `aclnnIndex` 拒 `DT_COMPLEX64` | CANN `op_api` 缺少 `int32` max-dim 与 `complex64` index 核 | 位置索引先转 `int64`，复数 RoPE 改为等价实数交错表 + 单核 `torch_npu.npu_rotary_mul(x, cos, sin, rotary_mode="interleave")` |
| 对 3D MoE 权重 `[E, K, N]` 做 `npu_format_cast(..., 29)`（`FRACTAL_NZ`）进 `npu_grouped_matmul` 出 **`NaN`** | 部分 CANN 版本的 3D `npu_grouped_matmul` 不兼容裸 `FRACTAL_NZ` 转换（且未设 `allow_internal_format=True` 时会静默退回 ND） | 3D `npu_grouped_matmul` 权重保持 `ND` 布局；任何 `FRACTAL_NZ` 尝试必须先跑单算子数值比对再合入 |
| 融合通信算子 `npu_mm_all_reduce_base` (MC2) 报 `EZ1001` | 当前 SoC/CANN 组合不支持该 MC2 形态 | 开工先探活；不支持时改用 `HCCL_OP_EXPANSION_MODE=AIV` + `NPUGraph` 或异步通信重叠 |
| `npu_apply_rotary_pos_emb` 在非 128 维（如 `D=64`）报 `E89999` | 算子对特定 `head_dim` 存在限制 | 改用 `torch_npu.npu_rotary_mul`（传入 `[cos, cos]` / `[-sin, -sin]`）并做数值校验 |
| `torchair` 图编译出现隐蔽数值错乱或动态控制流报错 | 部分 CANN 版本前向一致但复杂/动态子图存在编译缺陷 | 开启任何图编译前先过单样本数值比对；仅在已验证无误的前向子图上启用 |
| 原地批量更新权重后，缓存的衍生权重未刷新导致静默漂移 | **`torch._foreach_copy_` 在 NPU 上可能不递增 `Tensor._version`** | 勿依赖 `Tensor._version` 做权重缓存失效键；改用显式递增值（如步数/epoch 计数器） |
| 标量缩放触发两阶段核（`Mul + Cast`） | **0-d FP32 Tensor × BF16 Tensor** 触发类型提升 | 在每步外侧提取为 Python `float` 标量，触发单核 BF16 `Muls` |
| 线性注意力（如 GDN `64×64`）WY 求逆串行慢或数值发散 | 63 步串行慢；幂零倍增 `(I-D)(I+D²)...` 在 FP32 下易抵消溢出 | 改用无溢出 **Schur 补分块求逆**，或在 `allow_hf32=False` 下执行精确行级前向代换（如 8×8 `solve_tril`） |
| BF16 激活平方 `relu(x).square()` 明显慢于乘加 | **BF16 `Pow` 算子开销显著高于 `Mul`** | 显式改写为 `r = F.relu(x); out = r * r` |
| 找不到 `bishengcc` 或 `ASCConfig.cmake` | 部分 CANN 版本不提供该旧版构建入口 | 直接使用 `$ASCEND_HOME_PATH` 下的 `ascendc.cmake` + `ascendc_library()`（见 `05` 号卡） |

## 2. 框架编译与运行时安全不变式
1. **Dynamo 静态图追踪约束**：所有参与图编译的运行时方法（如 `forward_oot`）严禁出现依赖 Tensor 属性（设备、数值）的控制流分支，仅允许基于静态模块配置属性做条件分支；勿在未初始化引擎配置上下文前测试实例化 `CustomOp`。
2. **AOT 编译缓存隔离（防静默失效）**：框架的图编译磁盘缓存通常只哈希配置与磁盘源码文件，不感知内存中的运行时 monkey-patch。凡启用或变更内存算子补丁，必须在启动脚本中**按补丁标识动态隔离 `VLLM_CACHE_ROOT` / `ASCEND_CACHE_PATH`**，防止命中旧缓存导致补丁静默失效。
3. **幂等、回退与上下文防护**：所有 L2 运行时补丁必须保持幂等、支持环境变量一键回退，并在读取仅在前向阶段有效的上下文状态前做好异常防护。
