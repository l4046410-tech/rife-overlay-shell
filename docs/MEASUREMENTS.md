# 测量记录

所有数字都在同一台机器、同一存档、同一场景下测得，帧率取游戏窗口标题自报值的若干秒中位数（或壳自报的输出帧率）。

## 测试机

| 项 | 配置 |
|---|---|
| CPU | i5-13600K（6 P-core + 8 E-core，20 逻辑核） |
| 内存 | 64 GB DDR4-3200 |
| 渲染 GPU | AMD Radeon RX 9070 XT 16 GB |
| 插帧 GPU | NVIDIA RTX 4070 12 GB（PCIe 芯片组 x4） |
| 系统 | Windows 11 26xxx |
| 显示器 | 3840×2160 @ 240Hz |

---

## 一、移植层成本拆解（这是整件事的起点）

游戏内实景，每帧 65–146 ms，而 GPU 只忙 9–36 ms：

| 环节 | 耗时 | 说明 |
|---|---|---|
| CPU 准备（preparing） | 42–77 ms | 其中上传拷贝 12–28 ms / 43–140 MB |
| GPU 渲染 | 9–36 ms | 9070 XT 的富余巨大 |
| 回读（copying back） | 28–45 ms | 每帧 17–66 MB |
| GPU 空转等待 | 38–41 ms | 「nothing of ours queued」 |

**结论：瓶颈是移植层每帧近 200 MB 的 CPU 侧搬运，不是显卡。**

线程侧证据：6 秒采样窗口内 102 个活跃线程，合计 64.7 核秒（10.8 核持续工作），最热单线程 85% 占用。提高 `VICTORY_MAP_THREADS` / `LAND_THREADS` / `VIEW_THREADS`（1/4/8 → 6/12/8）**帧率无变化**（15.2 vs 15.0），说明不是线程饥饿，是工作量本身太大。

---

## 二、分辨率对 GPU 时间的影响

| 桌面分辨率 | 游戏内设置 | 控制台模型 | GPU 时间/帧 | 帧率 |
|---|---|---|---|---|
| 3840×2160 | 1920×1080 | series-x | 153 ms | 6–7 fps |
| 3840×2160 | 1920×1080 | **series-s** | **0.6–1.5 ms** | **14–18 fps** |
| 1920×1080 | 1920×1080 | series-x | 21–25 ms | 13–15 fps |

**要点：游戏按窗口尺寸渲染，而窗口尺寸跟桌面分辨率走。`--console series-s` 直接在程序层把内部预算降下来，比改桌面分辨率更有效**（同时省显存、省重开显示器的麻烦）。

---

## 三、插帧管线的分阶段成本

第一版（全分辨率光流 + 逐帧同步 + `make_surface` 显示），每输入帧 144 ms：

| 阶段 | 耗时 |
|---|---|
| 颜色转换 + 缩放（CPU） | 15.7 ms |
| H2D 传输 | 5.2 ms |
| RIFE ×2 次（全分辨率） | 73.7 ms |
| D2H 回传 | 21.4 ms |
| pygame 呈现 | 28.2 ms |

优化后（半分辨率光流 + GPU 内做颜色 + contiguous 张量 + 批量 pinned 回传 + `image.frombuffer`），每帧降到约 74 ms，正好跟上游戏原生 13.5 fps —— 壳不再吃帧。

单项收益：

| 改动 | 效果 |
|---|---|
| 光流从全分辨率降到 960 宽 | 19.6 → 6.6 ms/次 |
| 张量 `contiguous()` + `inference_mode` | 37 → 6.6 ms/次（不连续时 RIFE 会重复整理） |
| 颜色转换搬到 GPU | 15.7 → 0 ms |
| 批量回传 + pinned + `frombuffer` | 49.6 → ~10 ms |

---

## 四、输出分辨率与帧率的取舍

| 输出 | 光流 | 倍率 | 超分 | 输出帧率 |
|---|---|---|---|---|
| 1920×1080 | 476 宽 | 5x | 否 | 55–60 fps |
| 1920×1080 | 960 宽 | 3x | 否 | **38–43 fps** |
| 1920×1080 | 960 宽 | 3x | 是 | 20–25 fps |
| 2560×1440 | 960 宽 | 3x | 是 | 20 fps |
| 3840×2160 | 960 宽 | 3x | 是 | 10–15 fps |

**4K 铺满不划算**：源是 1080p 级时，放大只增加成本不增加细节。

---

## 五、双卡分工验证

游戏在 9070 XT 上渲染，4070 专职插帧/编码：

| 指标 | 4070 侧 |
|---|---|
| GPU 利用率 | 24–51% |
| NVENC 编码器 | 40–45% |
| 显存占用 | 476 MB |
| 产出 | 20 秒 4K H.264，26 MB |

抓屏 + NVENC 必须用 **ddagrab**（DXGI Desktop Duplication）+ `hwdownload,format=bgra,format=nv12`；`gdigrab` 直接接 NVENC 必定失败（`Could not open encoder before EOF`，-22）。

---

## 六、RIFE 推理成本参考（RTX 4070）

| 分辨率 | scale_list | ms/帧 |
|---|---|---|
| 1920×1080 | `[16,8,4,2,1]` | 19.6 |
| 1280×720 | `[16,8,4,2,1]` | 8.7 |
| 960×540 | `[16,8,4,2,1]` | 6.6 |

`scale_list` 少于 5 项会 `IndexError`（该实现要求完整的金字塔）。

---

# 第二轮：从 20 fps 到 41–46 fps（1440p + 超分）

第一轮结在「1440p + 超分只有 20 fps」。用 `--stats` 分阶段计时后，瓶颈完全暴露：

```
prep 7.1 | rife 28.4 | srpack 0.8 | d2h 19.9 | present 97.9   (ms / 每个输入帧)
```

呈现层独占 60%。逐项优化：

| 改动 | present | 输出 |
|---|---|---|
| 基线（pygame blit 1080p） | — | 20 fps |
| 每帧新建 Surface + `tobytes()` | 97.9 ms | 20 fps |
| 持久缓冲 + 复用 Surface | 57 ms | 29.9 fps |
| SDL2 纹理（可跑通但不稳定） | 45–60 ms | 28–31 fps |
| **OpenGL `glTexSubImage2D`** | **12 ms/帧** | **41–46 fps** |

## 为什么 OpenGL 快这么多

| 上传路径 | 1440p 单帧耗时 | 有效带宽 |
|---|---|---|
| SDL2 `Texture.update(Surface)` | 12–20 ms | 0.6–0.9 GB/s |
| `glTexSubImage2D`（RGB8） | **3.8 ms** | **2.9 GB/s** |

SDL2 的 Surface→Texture 路径逐像素做 RGB24→RGBA8888 转换；OpenGL 直接按 RGB8 上传，零转换。

## 其它两项固定收益

- **fp16 推理**：RIFE 28–32 ms → 18–25 ms
- **裁标题栏**：WGC 抓整窗时按 `ClientToScreen` 偏移裁到客户区（每帧一次 13 MB 拷贝，约 2–3 ms，换来画面无边框）

## 最终配置与结果

```
--overlay --gl --fp16 --mult 3 --cap 60 --flow-scale 0.5
--sr --rcas 0.6 --out-w 2560 --out-h 1440
```

```
输入 13.7–15.4 fps -> 输出 41.0–46.2 fps
prep 4.4 | rife 18.3 | srpack 0.5 | d2h 13.7 | present 37.4   (ms, 3 帧合计)
```

## 走不通的岔路（记录备查）

| 尝试 | 结果 |
|---|---|
| mult 5 提高倍率 | 每帧 present 涨到 42 ms，输出反而降到 15 fps |
| 4K 输出 | 上传量 ×4，掉到 14–20 fps，且源只有 1900–2858 宽，拉 4K 不增细节 |
| CUDA↔OpenGL 互操作 | 不可行：GL 上下文在 AMD 卡、CUDA 在 4070，跨厂商无法共享资源 |
| `Texture.update(bytes)` 直传 | pygame 2.6 只接受 Surface，无法绕过 |
| depth=24 纹理 | 报 `no standard masks exist for given bitdepth with alpha` |
