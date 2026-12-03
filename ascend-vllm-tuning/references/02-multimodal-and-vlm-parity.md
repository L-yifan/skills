# 02 — 模型架构核验、VLM 视觉对齐与多模态解码加速

> 适用场景：模型首次迁移上 NPU、出现精度/输出偏差（hidden cosine `< 0.999`）、模板或数据集解析异常、以及多模态图像解码成为队列或延迟瓶颈。

## 1. 架构核验与 Day-1 原生参考对齐
1. **核对真实模型形态**：直接读取 `config.json` 与权重结构，确认任务路径——例如仅需末 token 特征时优先走 `pooling`/`embed` 路径以跳过大词表投影；显式指定 `PoolingParams` 与防错切片，避免误取 `<bos>`。
2. **Day-1 原生余弦快检**：优化启动前，取**单条纯文本**与**单条多图样本**对比推理引擎与原生 `transformers` 参考的末层 hidden cosine 与 logits 最大误差；若 cosine `< 0.999`，优先排查注意力掩码、视觉预处理或模板偏差，勿以未优化引擎基线作唯一精度基准。

## 2. VLM 视觉塔与 HF 一致性 5 项排查清单
一旦 Day-1 快检余弦不达标，按以下顺序逐项定位：
1. **视觉块双向注意力掩码（最高优先级）**：
   - 检查模型配置是否存在视觉双向注意力语义（如 `use_bidirectional_attention == "vision"`）。
   - 核查框架是否在全注意力层意外清除了图像区间标记（`mm_prefix_range`），确保滑动窗口层与全注意力层均对每个图像 `[start, finish]` 区间解除因果遮罩。
2. **动态掩码下的 Prefill 与图模式门控**：
   - 当注意力掩码随请求内图像区间动态变化时，关闭 `enable_chunked_prefill` 保证图像块完整 Prefill，并在包含编码器输入的步进中强制回退 Eager。
3. **图像缩放、色彩与归一化逐比特对齐**：
   - 对比原生 HF `ImageProcessor`，核查 `RGB` 转换、双三次插值算术行为（特别是 `uint8` + `antialias=True`）、纵横比网格取整规则及 `rescale_factor` / `do_normalize` / `mean` / `std`。
4. **Patch 排列、位置 ID 与交错模板**：
   - 核查 `HWC` 与 `CHW` 排列约定、`image_position_ids` 坐标顺序与填充哨兵值；确认对话模板严格保留原始多模态交错顺序与分辨率，且在对齐测试期禁用 prefix caching 与 multimodal processor cache。
5. **ViT 性能与数值兼得优化**：
   - 在 CPU 侧计算 `seq_lens` 消除 `cu_seqlens` D2H 同步；按 `(t, h, w)` 缓存 RoPE 位置编码；以原生 `head_dim` 调用 `npu_rotary_mul` 与融合注意力避免零填充；TP 下 `RowParallel` bias 仅在 `tp_rank == 0` 累加；按总 patch 数分段路由最适融合注意力内核。
   - **异构视觉分桶**：多图并发批处理因分辨率异构退化为逐张循环时，按 `(pixel_values.shape, pixel_position_ids.shape)` 分桶后同构批前向并按原序回填（保留 `0`-diff 单测与原生回退）。

## 3. 输入、模板与数据集解析契约
- **快速模板拼接校验**：若用字符串拼接替代原生 `apply_chat_template` 提速，必须在多种边界输入（空/非空历史状态、单图/多图、系统提示词）下做逐字节一致性校验，不匹配则自动回退原生模板。
- **JSONL 严防误切**：按 `\n` 逐行读取（`for line in f:`），避免 `.splitlines()` 误切正文中的 `\u2028`/`\u2029`。

## 4. 多模态图像解码与 SHM 零拷贝传输

### 4.1 轻量级前端解码与输入旁路（暂不引入 C++ 扩展时）
1. **解码线程池隔离**：JPEG 使用单线程模式（`cv2.setNumThreads(1)`）配合 `cv2.imdecode` + `cv2.split` 转 CHW `uint8`，PNG 使用 `torchvision.io.decode_image(..., RGB)`，异常格式兜底 PIL。
2. **前后端线程配额分离**：推理 Worker 保持 `OMP_NUM_THREADS=1`、`GOMP_SPINCOUNT=0`、`OMP_WAIT_POLICY=PASSIVE` 防核间争抢；前端预处理进程显式恢复多线程（`torch.set_num_threads`）。
3. **输入直通**：前端直接构造 `EngineCoreRequest` 与 `MultiModalFeatureSpec`（轻量化元信息如 `image_hw` 标为 `keep_on_cpu=True`）绕过 `InputProcessor`；或在 Worker 侧直接透传已提取的 `pixel_values`/`grid_thw` 张量（须与原生 HF Processor 输出做逐像素/逐字节一致性校验）。

### 4.2 高吞吐 SIMD/C++ 图像解码与 SHM 环
当大尺寸 PNG/Base64 密集且 Python/OpenCV 仍打满前端 CPU 时：
1. **零拷贝扫描与无 GIL Base64**：用 SIMD `memchr` 快速定位 `data:image` URI，亚微秒级解析 PNG IHDR / JPEG SOF 尺寸；依据 `uname -m` 探测结果选用对应宿主 SIMD 指令（如 ARM64 NEON 或 x86_64 AVX2）在无 GIL 单遍遍历中完成 Base64 解码与 64-bit 内容哈希。
2. **大 PNG 并行解压与波前反滤波**：探测动态 Huffman（`btype=2`）块边界并投递线程池投机解压，用位图追踪跨块反向引用并用 `adler32_combine` 合并校验；反滤波按行条带利用缓存行对齐原子变量实现无全局屏障的对角波前并行，衔接 SIMD 多线程双三次缩放。
3. **JPEG 复用与 SHM 环形缓冲**：通过 `dlopen` 复用系统 `libjpeg`；通过 `/dev/shm` 环形缓冲传递解码后像素（容积由 `os.statvfs("/dev/shm")` 动态限容防 `SIGBUS`）。
4. **同机实测择优**：决定是否启用硬件解码（如 DVPP PNGD）前必须同机实测对比——多核宿主机上 SIMD 并行 PNG 解码常显著快于硬件解码。
