[English](#english) | [中文](#中文)

# English

A Chinese-language ComfyUI custom node pack for video generation with the MiniMax H3 model. Built around the "three-pass" workflow — high-definition video even on a 6 GB GPU.

Includes multi-segment continuation, Director Studio, the AI Producer Hub, pin-frame drift control, VRAM management, plus text and subtitle tools.

## Support the Author

If this pack saves you time, buying the author a coffee is always appreciated — entirely optional, and it unlocks nothing extra.

The codes below are **donation QR codes**; the WeChat QR code in "Contact & Updates" is for adding friends — they are different.

<table>
  <tr>
    <td align="center">WeChat Pay<br><a href="assets/wechat-reward.png"><img src="assets/wechat-reward.png" width="200" alt="WeChat Pay"></a></td>
    <td align="center">Alipay<br><a href="assets/alipay-reward.jpg"><img src="assets/alipay-reward.jpg" width="200" alt="Alipay"></a></td>
  </tr>
</table>

## Installation

1. Put this repository into `ComfyUI/custom_nodes/ComfyUI-Banzhang-All`.
2. **Fully restart ComfyUI** (refreshing the web page is not enough). If files under `js/` were changed, press `Ctrl+F5` as well.
3. Python dependencies: see `requirements.txt`.

## UI Preview

**H3 Director Studio + Desk + Media Rack**: multi-segment continuation, final-film monitor, script editing and reference asset management in one workflow.

<a href="assets/three-panels.png"><img src="assets/three-panels.png" width="560" alt="H3 Director Studio, Desk and Media Rack"></a>

**Tela three-pass engine**: a compact control room for model and LoRA assets, sampling, Sigmas, VRAM budget and live render status.

<a href="assets/tela-engine.png"><img src="assets/tela-engine.png" width="560" alt="Tela three-pass engine"></a>

**Omni Model Loader**: UNet, CLIP, video VAE and audio VAE loading in one node, with automatic compatibility routing.

<a href="assets/omni-model-loader.png"><img src="assets/omni-model-loader.png" width="560" alt="Omni Model Loader"></a>

## External Components & Licenses

- **Model mirrors**: the author keeps all models required by this pack in one place, ready to download:
  - Quark: [https://pan.quark.cn/s/4bd220ad63e9?pwd=KeEu](https://pan.quark.cn/s/4bd220ad63e9?pwd=KeEu) (extraction code: KeEu).
  - Baidu: [https://pan.baidu.com/s/17F-PEl8t8tm-oNg6WLkqhQ?pwd=6666](https://pan.baidu.com/s/17F-PEl8t8tm-oNg6WLkqhQ?pwd=6666) (extraction code: 6666).
- **ComfyUI-H3-Motion-Context** (GPLv3): Director Studio's latent-continuation math, tensor slicing and grid checks depend on it. A copy ships in `_h3mc/` under its own `LICENSE`; replace it with an upstream update if needed.
- **MiniMax H3 model weights** (MiniMax H3 Community License, with territory and revenue restrictions), **NVIDIA VFX / DLSS / Topaz proprietary engines and binaries**, and **fonts** are not distributed with this repository; obtain them under their own licenses. Related nodes stay inactive without those engines.

## License

This repository is released under **GPL-3.0-or-later**; see `LICENSE` for the full text.

Sources and licenses of bundled third-party components are listed in `NOTICE.md`; upstream `LICENSE` / `NOTICE` files are kept inside each vendored directory.

## Commercial Use

This repository is provided under GPL-3.0-or-later; GPL-compliant use needs no further contact.

**Content you create with this pack is yours to monetize** — short dramas, ads, music videos, commissions, platform revenue. Such videos, images and audio are your own works, not bound by the GPL: **no extra license, no payment required**. The GPL governs how the code is distributed, not how the output is used.

The only case needing a separate agreement: bundling the code (or a modified version) **into your own closed-source software or product for distribution or sale** while keeping changes private. Reach the author via GitHub Issues or the WeChat QR code below.

Note: model weights carry their own license — the MiniMax H3 Community License has territory and revenue thresholds; confirm before commercial use. Third-party components listed in `NOTICE.md` (notably `_h3mc/`, GPLv3) are outside this authorization and keep their own terms.

## Ready-made Workflows

Three ready-to-use workflows live in [`workflows/`](workflows/) — download a JSON and drag it into ComfyUI: a standard three-pass flow, a Tela three-pass engine flow, and an ACE Music one-click flow.

## Changelog

### v2.2.6 — 2026-12-22

- Fixed: **cross-project prompt leakage** — switching projects no longer carries over the previous script; compile payload and one-pass fingerprint now use only current-segment fields.
- Updated: **H3 Ultimate Upscale Pro** — rebalanced panel layout and removed the de-smear option and model selector from both Pro and legacy upscale nodes.
- Added: **Desk clear-script button** — top bar clears the current segment prompt and global tone after a 3-second confirmation.
- Fixed: **multi-segment playback** — whole-film prewarm now works from background threads, with atomic preview replacement and copy-on-write fallback on Windows.
- Fixed: **concurrent render crash** — atomic video archiving prevents PyAV crashes when several stages write the same MP4; frontend no longer hangs on lost backend connections.

### v2.2.5 — 2026-12-21

- New: **per-stage live film collection** — each finished segment is archived to the timeline and monitor immediately, with the stage indicator updating live.
- Fixed: **Upscale Pro stage orchestration** — disabling pass 1 while enabling pass 2/3 no longer fails archive-stage resolution; `BanZhang_MMH3_UpscalePro` is now recognized by decode and ticket logic.
- Updated: **README UI previews** — added Tela engine, Omni Model Loader and a combined Director Studio / Desk / Media Rack screenshot; removed five outdated preview images.

### v2.2.4 — 2026-12-21

- New: **RTX multi-stage refinement** — 1–3 GPU stages with VRAM-aware loading, parallel streaming and H.264 preview output.
- New: **H3 Ultimate Upscale Pro** — combines custom Sigmas, upscale parameters and rendering in one node; fixes temporal-core and denoise handling issues.
- New: **Omni Model Loader** — UNet, CLIP, video/audio VAE and checkpoint loaders in one node.
- New: **WebGL2 video color grader** — real-time preview, 3D LUTs, film grain and backend color rendering.
- Updated: **Director Studio, Desk, Media Rack and Tail Ref** with white/dark themes, layout fixes and performance improvements.
- Improved: **Tela v0.5.25** — native two-stage latent upscale, continuation bridges, auto memory release, cache/seed fixes and engine preflight checks.
- Fixed: **project isolation**, cross-project preview leftovers, queue bypass handling and global `dmad_renoise` sampler registration.
- Updated: standard three-pass and Tela workflows to the 1221 versions.

### v2.2.3 — 2026-12-18

- New: **Tela live sampling preview** — Director Studio now shows real-time Tela preview frames while keeping console output and logs clean.
- Improved: **automatic full-film push** carries the main-render elapsed time into the downstream video-merge node.
- Updated: **Media Rack** reference states, independent reference-audio trim duration and versioned same-name previews.
- Fixed: **Tail Ref** stale restore records after script edits or manual image replacement; opening-composition slot conflicts now respect the 9-image limit.
- Updated: the Quark model-mirror link.

### 2026-12-15

- New: **H3 acceleration profiles** — persists per-GPU / precision / 8K-sequence-bucket benchmark results so restarts and prompt tweaks no longer re-run online trials.
- New: **diffusion step cache** — skips safe intermediate steps only when global, per-frame and local feature differences stay within limits; falls back to a full run for fast motion.
- New: **temporal core** — H3 17n+5 grid math, latent motion scoring with adaptive 1x–4x chunking and norm-preserving latent unsharp mask.
- New: **Tela optimizer strategies** (auto / smart / speed / VRAM) and updated acceleration, VAE decode, upscale and media-rack front-ends.

### 2026-12-13

- New: **smart H3 VRAM planning** — budgets by the actual sequence length of the current forward pass, with a live VRAM status panel; the legacy fixed-tier mode stays available.
- Updated: **Tela engine** adds quantization options (int8 / bf16 / w4a8 / w4a4 / nvfp4), upscaler choices, window blending modes and reference-token / reference-cache controls.
- Improved: SelfLift and SLA memory handling, queue alignment and painter-video front-end.

### 2026-12-12

- New: **Tela three-pass engine** (config + execution nodes) with LoRA compatibility and an H3 weight-stream / prefetch policy for faster loading.
- New: **GPU media resize** and **H3 2D latent upscale** (from LBH-123-AI / Comfyui_Minimax_h3_latent_Upscaler).
- Ready-made workflows: replaced with three updated JSON files in `workflows/` — standard three-pass, Tela three-pass engine and ACE Music one-click flow.
- Updated: Director Studio, media rack, audio lane, lyrics input, shop cut and queue alignment front-end.
- Removed: the Christmas snow overlay and its assets (seasonal).

### 2026-12-09

- New: **Christmas desktop snow** (Apache-2.0, by Xiaotang / Renly1994) — optional festive overlay, with its own LICENSE / NOTICE.
- Improved: **Director Studio** video take matching — picks the right take by comparing the local output against archived films, avoiding wrong-version edits.
- Updated: video snapshot, smart snap, VRAM monitor and project sync front-end.
- Removed: an obsolete `_h3mc/example_workflows` sample JSON.

### 2026-12-08

- New: a ready-made three-pass workflow in `workflows/` (`minimax h3-三采-1202.json`). All future workflow files will live in this folder.
- 新增：成品三采工作流 `workflows/minimax h3-三采-1202.json`；以后工作流统一放这个目录。

### 2026-12-05 (2)

- Improved: **face repair** — optional H3 CLIP input for a dedicated single-face prompt, avoiding complex scene prompts interfering with close-ups (falls back to the upstream positive condition when not connected).
- Added: **SAM3.1 face-tracking cache** — persists lightweight metadata and compressed low-res masks so parameter tweaks skip re-detection; automatic LRU cleanup.
- Added: **scoped lossless H3 VAE encode acceleration** and VRAM cleanup — active only inside the encoder session, auto-falls back for unknown VAEs.
- Fixed: **MoGe normals** — built-in normal estimation/render replaces a private upstream function; no longer fails to register on older ComfyUI builds.

### 2026-12-05

- New: **H3 multi-character swap** — single-person direct output plus multi-character normal/skeleton guidance, with native SAM3 tracking; merged from ComfyUI-BanZhang-H3-MultiSwap.
- New: **Workflow Monitor** — an all-in-one dashboard for the whole workflow.
- New: compact **LoRA quantization support** — int8 row-wise and NF4 group-wise dequantization for the in-house loader.
- Added: LoRA INT8 loader updates, shot slicer, facefix, VAE decode, upscale, RIFE and RTX VFX improvements; Director Studio front-end and ripple/shot/clip board updates.
- Removed: the legacy hot-reload module and its front-end file.

### 2026-11-30

- New: **smart shot slicer & seamless merge** — single-frame shot-cut detection, segments aligned to the MiniMax-H3 17n+5 frame grid, chunked downscaling to avoid memory spikes.
- Improved: **video tools** — streaming batch decode/encode with uint8 output, async preview refresh, GPU-side latent diff; legacy workflows keep their old behavior.
- Updated: Director Studio, ripple clip, video clip and related nodes.
- Added: GPU comparison helper in core.

### 2026-11-28

- New: **Plato's Key** text-encoder projection — projects a small native CLIP into H3's 5120-dim space; the result plugs straight into H3's CLIP input.
- New: **H3 character swap** all-in-one node and legacy-audio node.
- New: **MOGE chunked** depth estimation and a route-split node.
- Improved: face restoration can take an upstream H3 AV latent; the fixed output is re-encoded and repacked into an AV latent for direct second-pass input (no extra encoding when not connected).
- Improved: face crop mode auto-detects camera motion (static / pan / zoom) per shot; pause-and-confirm state is respected.
- Updated: producer H3 templates, SLA attention patch, selflift memory handling.

### 2026-11-23

- New: **Depth Pro 2** all-in-one node — image/video to depth map, metric depth, colored preview and optional point cloud export.
- New: **H3 reference-conditioning** toolset — AV pack, reference condition, replace-sample, load-video, prompt enhancer, mask blockify / overlay preview.
- New: **subject redraw** crop / uncrop nodes and a shared redraw planner (SAM3-based face detection with static / constant-size / zoom-follow crop modes).
- Reworked: face restoration pipeline split into detection, frames, render and preview modules.
- Repo layout: README screenshots and QR codes moved into `assets/`; release root is now code and config only.

### 2026-11-17

- New: **HD Reseed** — a five-in-one second-pass node: pixel upscale + video/audio VAE encode + AV concat + reference conditioning, with width/height/frames computed internally (no more hand-matching sizes between the condition side and the latent side).
- Reworked to a pure img2img route: dropped CLIP / prompt refit / ref2video calls — second-pass stage time 4m14s → ~1m40s, and the 15 GB Qwen text encoder is no longer loaded.
- Denoise 0.9 → 0.6 (adjustable: 0.3 = polish, 0.7+ = heavy redraw).
- New nodes: HD reseed, Order Anchor, Sigma+LoRA combo, and compatibility aliases.
- Refactor: 59 node modules moved into `nodes/` (one file per node) and 36 shared library modules into `core/`; the package root `__init__.py` now registers everything via `from .nodes import`.
- Director Studio: asset lookup / reference-image reading / Media Rack slot merging now share one code path with the Image Studio; the "full film" output hands downstream video merging a disk path via comfy_api (no re-encode).
- Video Tools: unified ffmpeg lookup (system PATH / bundled / auto-download cache) — no manual ffmpeg install needed.

### 2026-11-15

- Fixed: RelayVSR nodes failing to register on setups without OpenCV (e.g. Comfy-Desktop). Optional third-party imports are now forbidden at module top level in the algorithm layer, enforced by a self-test gate.
- Removed: RelayVSR graphic and text-edge protection, which caused over-sharpening. Frames now go from the model straight to the encoder with no pixel post-processing.
- Added: compatibility aliases for retired nodes so older workflow templates open without missing-node prompts, plus an order-anchor node for multi-pass H3 workflows.

### 2026-11-14

- Refactor: 59 node modules moved into nodes/; shared libraries into core/; root Python files reduced from 115 to 19.
- Docs: AGENTS.md is now the single source of truth; four references to non-existent docs files removed; a placement rule for new .py files added.
- Packaging: release whitelist now includes nodes/; verified by a full three-pass H3 workflow with three MP4 outputs.

### 2026-11-13

- New: H3 Image image-model support in the Image Studio — video-latent static-frame channel layout (24ch, 5-dim with T=1). The prompt-rewrite path needs an external text model (same mechanism as the Desk).
- Asset pool identity migrated from alias to content hash (SQLite schema v5, idempotent self-check with automatic backfill and rebuild).
- Media Rack fallback: when no Desk is on the canvas, the Image Studio now reads the prompts fed by the Media Rack.
- Media Rack drag-sort and reference feeding improvements; new hash selftest for the asset pool.

### v2.1.1 — 2026-11-12

- First public release: 100 nodes.
- Fixed: `core/` subpackage was missing from the release, which made 6 CGlide nodes (Director Studio, Media Rack, Desk, Tail Ref, Join, Legacy Director) fail to load as a group.
- Release integrity: a relative-import completeness check now blocks any release that is missing referenced modules or directories.
- Retired 7 node groups: Topaz Starlight, H3 Clip Archive, Veda sparse attention, H3 Tweaks, Universal Slider, Ignore Groups, Color Picker.
- RelayVSR: downstream-consumer detection — errors are only raised when a downstream node actually consumes the output.
- Model mirror on Quark netdisk added to the README.

## Contact & Updates

- Bilibili: [Banzhang captain](https://space.bilibili.com/15838129?spm_id_from=333.788.0.0)
- WeChat: scan the QR code below to add the author as a friend.

<a href="assets/wechat-qr.png"><img src="assets/wechat-qr.png" width="285" alt="WeChat QR"></a>

## Feedback

Please open a GitHub Issue and include your ComfyUI version plus the last lines of the terminal log.

---

# 中文

一个面向 MiniMax H3 视频模型视频生成的 ComfyUI 中文插件。主打三采工作流，6GB 显存也能跑高清视频。

内置多段续写、导演台、AI 制片中枢、钉帧漂移控制、显存管理、文本与字幕工具。

## 支持一下

如果这套节点省了时间，欢迎请作者喝杯咖啡。完全自愿，与功能无关。

下面是**打赏码**；后文「⚠️💗有问题进群讨论」里的微信二维码用于加好友，两者不同。

<table>
  <tr>
    <td align="center">微信支付<br><a href="assets/wechat-reward.png"><img src="assets/wechat-reward.png" width="200" alt="微信支付"></a></td>
    <td align="center">支付宝<br><a href="assets/alipay-reward.jpg"><img src="assets/alipay-reward.jpg" width="200" alt="支付宝"></a></td>
  </tr>
</table>

## 安装

1. 把本仓库放到 `ComfyUI/custom_nodes/ComfyUI-Banzhang-All`。
2. **完全重启 ComfyUI**（只刷新网页不生效）。改过 `js/` 里的文件再加 `Ctrl+F5`。
3. Python 依赖见 `requirements.txt`。

## 界面预览

**H3 导演台 ＋ 文案台 ＋ 媒体架**：多段续写、成片监视、分段文案编辑与参考素材管理在同一条工作流里。

<a href="assets/three-panels.png"><img src="assets/three-panels.png" width="560" alt="H3 导演台、文案台与媒体架"></a>

**Tela 三采引擎**：模型与 LoRA 资产、采样、Sigma 曲线、显存预算与实时渲染状态集中在一个紧凑面板。

<a href="assets/tela-engine.png"><img src="assets/tela-engine.png" width="560" alt="Tela 三采引擎"></a>

**万能模型中枢**：UNet、CLIP、视频 VAE 与音频 VAE 四路加载集中在一个节点，并自动识别与路由。

<a href="assets/omni-model-loader.png"><img src="assets/omni-model-loader.png" width="560" alt="万能模型中枢"></a>

## 外部组件与许可说明

- **模型网盘**：作者已把本插件所需的全部模型汇总在网盘，直接下载即可：
  - 夸克：[https://pan.quark.cn/s/4bd220ad63e9?pwd=KeEu](https://pan.quark.cn/s/4bd220ad63e9?pwd=KeEu)（提取码 KeEu）。
  - 百度：[https://pan.baidu.com/s/17F-PEl8t8tm-oNg6WLkqhQ?pwd=6666](https://pan.baidu.com/s/17F-PEl8t8tm-oNg6WLkqhQ?pwd=6666)（提取码 6666）。
- **ComfyUI-H3-Motion-Context**（GPLv3）：导演台的潜空间续写算术、钉帧切片、栅格校对依赖它。仓库内 `_h3mc/` 已随包内置一份实现，遵循其自带 `LICENSE`；如需上游更新可自行替换。
- **MiniMax H3 模型权重**（MiniMax H3 Community License，含地域与营收门槛限制）、**NVIDIA VFX / DLSS / Topaz 专有引擎与二进制**、**字体**：不随本仓库分发，需按各自许可自行获取；相关节点未装引擎时不会生效。

## 许可

本仓库整体采用 **GPL-3.0-or-later**，全文见 `LICENSE`。

第三方组件的来源与各自许可见 `NOTICE.md`；各 vendor 目录内也保留了上游原始 `LICENSE` / `NOTICE`。

## 商业授权

本仓库按 GPL-3.0-or-later 提供，符合 GPL 的使用无需另行联系。

**用本插件做出来的内容可以随便赚钱**：短剧、广告、MV、接单、平台投稿变现 —— 生成的视频／图片／音频属于你的作品，不受 GPL 约束，**无需另行授权，也无需付费**。GPL 约束的是代码的分发，不是作品的使用。

需要单独商议的只有一种情况：把插件代码（或改动版）**打包进自己的闭源软件／产品对外分发或销售**，且不愿公开改动。这种可通过 GitHub Issues 或下方微信联系作者。

注意：模型权重有独立许可，MiniMax H3 Community License 含地域与营收门槛等限制，商用前请自行确认；`NOTICE.md` 所列第三方组件（尤其 `_h3mc/`，GPLv3）也不在可授权范围内，仍须遵守各自许可。

## 成品工作流

[`workflows/`](workflows/) 目录提供三个成品工作流，下载 JSON 直接拖进 ComfyUI 即可使用：标准三采、Tela 三采引擎、ACE Music 一键流。

## 更新日志

### v2.2.6 — 2026-12-22

- 修复：**跨工程提示词串词** —— 切换工程不再带走旧文案；编译提交与一采指纹只认当前段字段。
- 更新：**H3 终极放大 Pro** —— 面板重排消除左下留白；Pro 与旧放大节点移除去拖影参数与模型选择。
- 新增：**文案台清空提示词按钮** —— 顶栏二次确认后清空当前段提示词与片子级基调。
- 修复：**多段监视器播放** —— 整片预热改为线程安全投递，预览原子替换，Windows 占用时自动写时复制。
- 修复：**并发渲染崩溃** —— 阶段成片原子归档，避免多阶段同时写同名 MP4 触发 PyAV 崩溃；前端断连不再假死。

### v2.2.5 — 2026-12-21

- 新增：**逐阶实时收片** —— 每段成片落盘后立即进时间轴与监视器，阶段状态灯同步刷新。
- 修复：**终极放大 Pro 阶段编排** —— 关一采开二采／三采不再报存档档位判定失败；`BanZhang_MMH3_UpscalePro` 已纳入解码与票据识别。
- 更新：**README 界面预览** —— 新增 Tela 引擎、万能模型中枢与导演台／文案台／媒体架三栏总览图，移除五张旧预览图。

### v2.2.4 — 2026-12-21

- 新增：**RTX 多级精修** —— 1–3 步 GPU 流水线，按显存自动装载、并行流式处理与 H.264 预览输出。
- 新增：**H3 终极放大 Pro** —— 自定义 Sigmas、放大参数与渲染三合一，修复时间核心与去噪判定等问题。
- 新增：**万能模型中枢** —— UNet、CLIP、视频/音频 VAE 与 Checkpoint 五合一加载。
- 新增：**WebGL2 视频实时调色台** —— 实时预览、3D LUT、胶片颗粒与后端调色渲染。
- 更新：**导演台、文案台、媒体架、参照图替换** —— 白瓷/暗室双主题、布局修复与性能优化。
- 改进：**Tela v0.5.25** —— 原生两阶段潜空间放大、续拍桥接、运行后自动释放、缓存与种子修复、启动前体检。
- 修复：**工程隔离**、跨工程画面残留、队列旁路穿透与 `dmad_renoise` 全局采样器注册。
- 更新：标准三采与 Tela 工作流至 1221 版。

### v2.2.3 — 2026-12-18

- 新增：**Tela 实时采样预览** —— 三采运行时可把实时预览帧送到导演台监视器，控制台与日志保持干净。
- 改进：**自动推送整片**会把主渲染累计耗时带入下游视频合并节点。
- 更新：**媒体架**引用状态、参考音频独立截取时长与同名预览版本管理。
- 修复：**参照图替换**在文案编辑或手动换图后仍被旧记录覆盖的问题；开场构图建栏冲突遵守 9 图限制。
- 更新：夸克模型网盘链接。

### 2026-12-15

- 新增：**H3 加速档位持久化** —— 按显卡／精度／8K 序列分桶记录本机实测耗时与误差，换提示词、改帧数或重启后不再重复在线试算。
- 新增：**扩散步缓存** —— 仅当中步特征变化（全局／逐帧／局部）都在阈值内才跳过，快动作立即回退完整运行，避免拖影。
- 新增：**时间核心** —— H3 17n+5 栅格算术、零解码潜空间运动打分与自适应 1x–4x 分块、保范数潜空间非锐化。
- 新增：**Tela 优化策略**（自动／智能／速度优先／显存优先）；加速、VAE 解码、放大与媒体架前端同步更新。

### 2026-12-13

- 新增：**H3 智能显存规划** —— 按当前前向的真实序列长度分配显存预算，配实时显存状态面板；旧版固定档模式保留。
- 更新：**Tela 引擎**新增量化选项（int8／bf16／w4a8／w4a4／nvfp4）、超分选择、窗口混合模式、参考 token／参考缓存控制。
- 优化：SelfLift 与 SLA 显存处理、队列对齐、painter-video 前端。

### 2026-12-12

- 新增：**Tela 三采引擎**（配置＋执行两个节点），带 LoRA 兼容与 H3 权重流／预取策略，加快模型装载。
- 新增：**GPU 媒体缩放**与 **H3 2D 潜空间放大**（来源 LBH-123-AI / Comfyui_Minimax_h3_latent_Upscaler）。
- 成品工作流：换成三个更新版 JSON，放 `workflows/` —— 标准三采、Tela 三采引擎、ACE Music 一键流。
- 更新：导演台、媒体架、音频轨、歌词输入、闪剪与队列对齐前端。
- 移除：圣诞飘雪装饰及其资源（节日性）。

### 2026-12-09

- 新增：**圣诞桌面飘雪**（Apache-2.0，作者小唐 / Renly1994）——可选节日装饰，自带 LICENSE / NOTICE。
- 优化：**导演台**视频版本匹配——用本机输出与归档成片逐字节比对认版本，避免改错版本。
- 更新：视频快照、智能吸附、显存监视器、工程同步前端。
- 移除：过期的 `_h3mc/example_workflows` 示例 JSON。

### 2026-12-08

- 新增：成品三采工作流 `workflows/minimax h3-三采-1202.json`；以后工作流统一放这个目录。
- New: a ready-made three-pass workflow in `workflows/` (`minimax h3-三采-1202.json`). All future workflow files will live in this folder.

### 2026-12-05（二）

- 优化：**人脸修复** —— 新增可选 H3 CLIP 输入，接上后自动启用专用单脸修复提示词，避免导演台复杂场景词干扰特写；不接则复用上游正条件。
- 新增：**SAM3.1 人脸追踪缓存** —— 持久化轻量元数据与压缩低分辨率掩码，调参重跑秒过检测，自动 LRU 清理。
- 新增：**作用域内 H3 VAE 无损编码加速**与显存水位清理 —— 仅在编码会话内生效，未知 VAE 自动回退原生路径。
- 修复：**MoGe 法线计算** —— 内置法线估算/渲染替代上游私有函数，旧版 ComfyUI 不再注册失败。

### 2026-12-05

- 新增：**H3 多角色替换** —— 单人直出＋多角色法线/骨骼引导，接入原生 SAM3 追踪；合并自 ComfyUI-BanZhang-H3-MultiSwap。
- 新增：**工作流全景总控台**节点，统一查看整条工作流状态。
- 新增：**紧凑量化 LoRA 支持** —— 自家加载器支持 int8 逐行与 NF4 逐组反量化。
- 更新：LoRA INT8 加载器、镜头切片、人脸修复、VAE 解码、放大、RIFE 与 RTX 视频特效；导演台前端、涟漪/镜头/分镜轨同步更新。
- 移除：旧热重载模块及其前端文件。

### 2026-11-30

- 新增：**智能分镜切片 & 分镜无缝合并** —— 单帧级精准切镜检测、分段对齐 MiniMax-H3 的 17n+5 帧网格、分块缩放防内存暴涨。
- 改进：**视频工具**流式分块解码/编码、uint8 批输出、异步预览刷新、GPU 侧计算潜空间变化量；旧工作流行为保持不变。
- 更新：导演台、涟漪切片、视频剪辑等相关节点。
- 新增：core 里的 GPU 对比辅助模块。

### 2026-11-28

- 新增：**Plato's Key** 文本编码器投影 —— 把原生加载的小编码器投进 H3 的 5120 维空间，输出可直接接 H3 的 CLIP。
- 新增：**H3 角色替换**一体机节点、旧版音频节点。
- 新增：**MOGE 分块**深度估计、路由拆分节点。
- 改进：人脸修复可接一采／上游的 H3 AV 潜空间；修好脸的画面重新编码并与原音频打包成 AV 潜空间，可直接连二采；不接时零额外编码开销。
- 改进：人脸裁剪模式按每个镜头内的人脸位移与缩放自动择优（静止／平移／推拉）；暂停确认阶段修改的勾选状态以确认结果为准。
- 更新：制片中枢 H3 模板、SLA 注意力补丁、SelfLift 显存处理。

### 2026-11-23

- 新增：**深度估计 Pro2** 一体化节点 —— 图片/视频 → 深度图、米制深度、着色预览与可选点云导出。
- 新增：**H3 参考条件**工具组 —— AV 打包、参考条件、替换采样、加载视频、提示词增强、遮罩分块／叠加预览。
- 新增：**主体重绘**裁剪／还原节点与共用重绘规划器（基于 SAM3 的人脸检测，支持静止大框／恒尺寸跟随／变焦跟随三种裁剪模式）。
- 重构：人脸修复流程拆分为检测、逐帧、渲染、预览四个模块。
- 仓库整理：README 截图与二维码归入 `assets/`，发布层根目录只留代码与配置。

### 2026-11-17

- 新增：**HD 重播种** —— 二采五合一节点：像素放大＋视频/音频 VAE 编码＋AV 拼接＋参考条件收进一个节点；宽/高/帧数内部统一计算，不再手抄条件端与潜空间端的尺寸。
- 改为纯 img2img 路线：砍掉 CLIP／修复提示词／ref2video 调用——二采阶段耗时 4分14秒 → 约1分40秒，不再装载 15GB 的 Qwen 文本编码器。
- 重绘幅度 0.9 → 0.6（可调：0.3 = 抛光，0.7 以上 = 大幅重画）。
- 新增节点：HD 重播种、顺序锚、Sigma+LoRA 组合、兼容别名。
- 重构：59 个节点模块归位 `nodes/`（一节点一文件），36 个共用库模块归位 `core/`；包根 `__init__.py` 统一 `from .nodes import` 注册。
- 导演台：素材定位／参考图读取／媒体架槽位合并与 Qwen 编辑台共用同一份口径；「整片」输出口通过 comfy_api 把磁盘路径交给下游视频合并，不再重编码。
- 视频工具：ffmpeg 查找统一（系统 PATH／插件自带／首次自动下载缓存），拿到插件包不用再自己装 ffmpeg。

### 2026-11-15

- 修复：未安装 opencv 的环境（如 Comfy-Desktop）里 RelayVSR 三个节点整组不注册；算法层顶层禁止可选第三方依赖，并加了自检闸门。
- 移除：RelayVSR 字幕/台标图形区保护（反馈锐化过重）；现在模型出帧直接进编码器，不做像素后处理。
- 新增：已注销节点的兼容别名，旧模板打开不再弹「节点缺失」；三采工作流用的「🔗 顺序锚」节点。

### 2026-11-14

- 重构：59 个节点归位到 nodes/，共用库集中到 core/，根目录 Python 文件从 115 个降到 19 个。
- 文档：AGENTS.md 升格为唯一事实源，注销 4 个从未存在的 docs 文档引用，新增 .py 归位约定。
- 发布：发布层白名单加入 nodes/；已用完整三采工作流验证（三个 mp4 均出片）。

### 2026-11-13

- 新增：图像编辑台支持 H3 Image 图像模型 —— 视频潜空间静态帧通道（24 通道、5 维含 T=1）；提示词改写需外接独立文本模型（同文案台机制）。
- 素材池身份从 alias 迁移到内容哈希（数据库 schema v5，幂等自检，自动补填与重建）。
- 媒体架兜底：画布上没有文案台时，图像编辑台改读媒体架喂入的提示词。
- 媒体架拖拽排序与引用喂入优化；素材池新增哈希自测。

### v2.1.1 — 2026-11-12

- 首次公开版本：100 个节点。
- 修复：发布包缺 `core/` 子包，导致导演台、媒体架、文案台、参照图替换、续接合成、经典版导演台整组加载失败。
- 发布完整性：新增相对导入完整性检查，缺被引用的模块/目录会拒绝发布。
- 注销 7 组节点：Topaz 星光、H3 续拍存档、Veda 稀疏注意力、H3 画面微调、万能滑条、忽略多组、取色器。
- RelayVSR：新增下游消费检测，仅在下游真的接线时才报错。
- README 增加模型网盘链接。

## ⚠️💗有问题进群讨论

- B 站主页：[班长captain](https://space.bilibili.com/15838129?spm_id_from=333.788.0.0)
- 微信：点开下方二维码放大后扫码

<a href="assets/wechat-qr.png"><img src="assets/wechat-qr.png" width="285" alt="微信二维码"></a>

## 问题反馈

请用 GitHub Issues，提交时附上 ComfyUI 版本与终端最后几行报错。
