# 03 — 图捕获（`NPUGraph`/ACLGraph）、长上下文 Decode 与通信布局

> 适用场景：Eager 调度开销占比高、图捕获命中率异常、`NPUGraph` 首次重放冷罚、长上下文自回归 Decode 退化、多卡通信或显存碎片瓶颈。

## 1. 图模式前置核查与调度参数
- **先核查命中率再开图**：开启全图编译或 Graph Capture 前，先读容器内 `vllm_ascend` 图编译与队列约束，核查实际序列长度分布与默认捕获档位命中率。**纯 Prefill / 长上下文 Pooling 请求若档位命中率为 `0%`，开启 `PIECEWISE` 图捕获会拆碎子图并增加调度开销；盲目放大 capture sizes 则因大批量向上 padding 浪费算力**。务必保留一键回退 Eager 的环境变量开关。
- **单步 Pooling 调度参数**：按单变量实测关闭 `enable_chunked_prefill`（避免长请求切块削弱 `PrefillNoCache` 直通）、设置 `VLLM_NO_USAGE_STATS=1` 消除后台 `cpuinfo` 线程告警，并在较小值（如 `1`）与较高并发争用区间之间实测 `OMP_NUM_THREADS` 甜点。
- **启动期全覆盖预热**：存在多图循环前向、首次冷编译尖刺或长尾尺寸时，在服务就绪（`/health`）前使用覆盖典型文本长度与高分辨率多图（含中小并发）的样本完成全桶预热。

## 2. Monolithic `FULL` `NPUGraph` 与去冷重放
- **整图捕获**：序列长度可控或可按 Cube 对齐分桶且命中率高时，采用单张无切分 `FULL` `NPUGraph` 按对齐网格自上而下共享同一 `graph_pool_handle()` 捕获；分桶尺寸须同机实测，避开特定硬件 Cube 分块低效悬崖。
- **消除首次重放冷罚**：**图捕获完成后，立即在预热期执行一次 `g.replay(); torch.npu.synchronize()`**，消除 CANN 首次重放时的隐式初始化/冷编译尖刺。

## 3. 自回归 Decode 整图捕获（含多卡图内通信）
针对多层自回归 Decode 中 Python/ACL 逐层派发开销大的场景，将完整 Decode 步捕获进 `torch.npu.NPUGraph` / `ACLGraph`：
- **静态设备缓冲**：预分配固定形状与地址的设备端张量（如 `pos_buf`、静态 KV Cache `[B, Hkv, max_len, D]`、静态 Attention Mask）。
- **图安全原地更新**：用 `cache.index_copy_(dim, pos_buf, k)` 替代动态切片赋值（如 `cache[:, :, pos:pos+1] = k`），确保跨次重放张量指针与形状恒定。
- **图内集合通信**：多卡场景下，若当前 CANN 版本支持图内 AIV 通信扩展，可设置 `HCCL_OP_EXPANSION_MODE=AIV`，并在 capture stream 上先完成通信 warmup 再进入 `with torch.npu.graph(g):`。

## 4. 长上下文增量缓存与拷贝避坑
- **O(1) 增量衍生状态**：长上下文（如稀疏注意力索引块、压缩 `block_keys`）中，仅对新增 token/块做增量池化、Norm 与 RoPE 更新并写入静态缓存，将每步 Decode 索引准备从 $O(L)$ 降至 $O(1)$。
- **警惕非连续 KV 切片隐式拷贝**：对静态 KV Cache 做变长切片（如 `cache[:, :, :kv_len, :]`）在部分算子下会触发隐藏的多 GB 连续化拷贝；优先向目标核传入物理步长或 `actual_seq_len` 参数实现零拷贝直读。

## 5. 通信切换、内存布局与显存池治理
- **图内通信后端动态切换**：小张量下 LCCL 占优而图内较大矩阵乘后 HCCL 更优，可根据 `torch.npu.is_current_stream_capturing()` 状态动态收紧 LCCL 的最大字节阈值。
- **选择性 `FRACTAL_NZ`（format 29）**：仅对大尺寸无 bias 线性投影层（如 `gate_up_proj`、`down_proj`、`qkv_proj`）转换为 `FRACTAL_NZ`；保留 `out_proj`/`o_proj` 及带 bias 的 ViT/Head 线性层为 ND。
- **真序列并行（SP）与持久 Scratch 池**：长序列下按模块实测拐点启用“异步 AllGather/P2P（`dist.batch_isend_irecv`）+ 本地计算重叠 + `npu_mm_reduce_scatter_base(..., comm_mode="aiv")`”；预分配持久化 scratch 张量池，消除 `NPUCachingAllocator` 碎片引发的延迟抖动与 OOM。
