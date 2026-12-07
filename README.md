# rife-overlay-shell

在 Windows 上给**任意窗口化 3D 游戏**套一层壳：抓帧 → RIFE 光流插帧 → 点击穿透覆盖层呈现，可选 GPU 超分。

写它的起因是一个移植到 PC 的主机游戏只能跑 14–18 fps，而显卡有 90% 时间在空转 —— 瓶颈在移植层的 CPU 搬运，不在 GPU、也不在 CPU 算力。既然算力有富余，就把富余的算力（另一张空闲显卡）拿来做插帧。

**这个仓库只包含我自己写的连接层代码和测量记录。插帧模型、超分算法、游戏运行时全部是第三方的，见下方「依赖与归属」。**

---

## 它做什么

```
游戏窗口（窗口化/无边框）
   │  Windows Graphics Capture（按窗口句柄抓取，不抓桌面 → 不会回授）
   ▼
GPU：光流计算降到固定 960 宽 → RIFE 4.7 插帧（N 倍）
   │
GPU：可选 bicubic 上采样 + RCAS 边缘锐化
   ▼
点击穿透、不抢焦点的置顶覆盖层
（键鼠输入照常落到下面的游戏窗口）
```

实测（RTX 4070 跑插帧，RX 9070 XT 跑游戏 + 呈现）：

| 配置 | 输入 | 输出 | 备注 |
|---|---|---|---|
| 1440p + 超分 + 3x（OpenGL 呈现） | 13–15 fps | **41–46 fps** | 当前最优 |
| 1440p + 超分 + 3x（SDL2 呈现） | 10 fps | 28–31 fps | 呈现层拖后腿 |
| 1080p + 超分 + 3x（OpenGL 呈现） | — | 约 60 fps（上限封顶） | 1440p 的降级选项 |
| 1080p 无超分 + 3x（旧 pygame 呈现） | 13.3 fps | 38–43 fps | 早期版本 |

**呈现方式决定上限**：同一套插帧计算，只把呈现从 SDL2 纹理换成 OpenGL `glTexSubImage2D`，1440p 输出就从 28 fps 涨到 41–46 fps。

---

## 命令行

```bash
# 推荐：1440p，3 倍插帧，GPU 超分，OpenGL 呈现
python shell/frame_shell_fast.py --overlay --gl --fp16 \
    --mult 3 --cap 60 --flow-scale 0.5 --sr --rcas 0.6 \
    --out-w 2560 --out-h 1440

# 加 --stats 打印每阶段耗时
python shell/frame_shell_fast.py --overlay --gl --fp16 --stats \
    --mult 3 --sr --out-w 2560 --out-h 1440
```

| 参数 | 作用 |
|---|---|
| `--gl` | OpenGL 呈现（最快，推荐） |
| `--sdl2` | SDL2 纹理呈现（兼容性兜底，慢约 30%） |
| `--fp16` | 半精度推理，RIFE 快约 40% |
| `--mult N` | 目标插帧倍率（实际会按 `--cap` 自适应） |
| `--sr --rcas 0.6` | bicubic 上采样 + RCAS 锐化 |
| `--flow-scale 0.5` | 光流分辨率比例（上限 960 宽） |
| `--stats` | 每 2 秒打印 prep/rife/srpack/d2h/present 耗时 |

---

## 我自己写的部分（697 行，MIT）

| 文件 | 行数 | 内容 |
|---|---|---|
| `shell/frame_shell_fast.py` | 433 | 主程序：WGC 抓帧、光流降采样、RIFE 推理调度、批量回传、GPU 超分、覆盖层呈现、自适应倍率 |
| `shell/monitor_util.py` | 37 | 主显示器定位（多显示器/虚拟显示器环境下窗口开错屏的修复） |
| `bench/bench_shell.py` | 104 | 分阶段计时工具，用来定位每个环节的真实成本 |
| `scripts/start_with_shell.ps1` | 65 | 五步编排：设分辨率 → 起游戏 → 等窗口 → CPU 调优 → 挂壳 |
| `scripts/play_template.bat` | 66 | 游戏启动参数模板（28 项环境变量，含注释） |
| `scripts/apply_tuning.ps1` | 40 | P-core 绑核 + 进程优先级 + 关闭电源节流 |
| `scripts/setres.ps1` | 18 | 改目标程序配置文件里的分辨率 |

技术点里**属于我**的关键实现：

- **按窗口句柄抓取**（`windows-capture`）而不是抓桌面 —— 否则覆盖层自己会被抓进去形成回授
- **光流分辨率与窗口尺寸解耦**，固定上限 960 宽 —— 窗口变大不会让推理成本暴涨（这是吞吐拐点）
- **点击穿透覆盖层**：`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOPMOST`，不加 `WS_EX_LAYERED`（加了必须配 `SetLayeredWindowAttributes`，否则整窗全透明）
- **主显示器强制定位**：`MonitorFromPoint` + `SetWindowPos`，否则窗口会开到虚拟显示器上
- **张量 `contiguous()` + `inference_mode`**：修正 RIFE 单次 19.6 ms → 37 ms 的性能损失
- **批量回传 + pinned 内存**：三帧一次 D2H，而不是逐帧同步
- **OpenGL 呈现路径**：`glTexSubImage2D` 直接上传，1440p 单帧 3.8 ms；SDL2 的 Surface→Texture 路径要 12–20 ms（它在做逐像素 RGB24→RGBA8888 转换）
- **半精度推理**：模型和输入都转 fp16，RIFE 从约 32 ms 降到 18–25 ms
- **纹理上下翻转**：GL 纹理原点在左下，着色器里 `uv.y = 0.5 - pos.y*0.5`
- **采样器必须显式绑定**：`tex.use(0)`，否则整屏黑
- **裁掉标题栏**：WGC 抓的是整窗（含标题栏和边框），用 `ClientToScreen` 与 `GetWindowRect` 的差值裁到客户区
- **DPI 虚拟化**：进程未声明 DPI 感知时，`GetWindowRect` 返回缩放后的坐标（2560×1440 会读成 1707×960），别被这个数字骗了

---

## 依赖与归属（全部第三方，我一行没改）

| 组件 | 作者 / 项目 | 许可 | 在本仓库里 |
|---|---|---|---|
| RIFE 4.7 模型与网络结构 | hzwer/RIFE，经 `comfyui-frame-interpolation` 打包 | MIT | **不包含**，需自行安装 |
| `windows-capture` | NiiightmareXD/windows-capture | MIT | 不包含（pip 安装） |
| PyTorch / CUDA | Meta / NVIDIA | BSD 类 | 不包含 |
| pygame (SDL2) | pygame / SDL | LGPL / zlib | 不包含 |
| OpenCV | OpenCV | Apache-2.0 | 不包含 |
| FidelityFX FSR 4.1.2 | AMD | MIT | **不包含**（超分路径可选） |
| Magpie | Blinue/Magpie | MIT | 不包含，仅在文档中作为替代方案提及 |
| 游戏运行时（VIctory 系 fork） | Marvisak / cool_fox 等 | GPL-3.0 | **不包含**，仅记录编译与调参经验 |

**本仓库不含任何游戏文件、不含游戏本体、不含可执行运行时、不提供下载渠道。**

---

## 环境要求

- Windows 10 1809+ / Windows 11（WGC 依赖）
- Python 3.10+，`pip install torch windows-capture pygame opencv-python numpy`
- NVIDIA GPU（跑 RIFE，CUDA）+ 任意 GPU（跑游戏）
- RIFE 权重：`rife47.pth`，放到 `--model` 指定的路径

## 用法

```bash
# 1) 游戏先以窗口化/无边框跑起来
# 2) 挂壳
python shell/frame_shell_fast.py --overlay --mult 3 --cap 60 \
    --flow-scale 0.5 --out-w 1920 --out-h 1080 --sharpen 0.2
```

常用参数：

| 参数 | 说明 |
|---|---|
| `--mult N` | 最大插帧倍数（实际会按 `--cap` 自动下调） |
| `--cap 60` | 输出帧率上限 |
| `--flow-scale 0.5` | 光流分辨率比例，上限 960 宽 |
| `--out-w/--out-h` | 输出分辨率 |
| `--sr --rcas 0.6` | 开启 GPU 超分（bicubic + RCAS） |
| `--fill4k 3840` | 铺满 4K（代价高，见 `docs/MEASUREMENTS.md`） |
| `--overlay` | 点击穿透覆盖层模式 |
| `--no-present` | 只跑管线不出画面，用来量吞吐 |

按 `Esc` 退出壳。

---

## 已知限制（诚实版）

1. **Python 胶水层本身就是瓶颈**。每帧要跨 Python → CUDA → pinned → numpy → pygame 四个边界，实测 90–140 ms。RIFE 本身只要 6.6–19.6 ms，大部分时间花在胶水上。
2. **4K 铺满不划算**。源如果是 1080p，拉到 4K 只增加成本不增加细节：40 fps → 15 fps，画面还更软。
3. **真·超分做不到实时**。ESRGAN 类模型单帧几十毫秒，4K/60 不现实；这里的 `--sr` 是 bicubic + RCAS，属于「清晰化」不是「生成细节」。
4. **覆盖层截图抓不到**。GDI 的 `CopyFromScreen` 不抓分层窗口，验证要用 WGC 抓壳自己的窗口。

要真正解决性能，得把这条管线换成 C++/CUDA（TensorRT 跑 RIFE + CUDA-D3D 互操作直接上屏），估算能把 90 ms 压到 20 ms 级。本仓库没做这件事。

## 替代方案

如果你的目标只是「让游戏看起来更清楚 + 更流畅」，成熟方案可能比这个壳更合适：

- **[Magpie](https://github.com/Blinue/Magpie)** —— 原生 C++ 上采样器，支持 FSR / FSRCNNX / CuNNy / Anime4K / CAS，开销极低。**没有帧生成**。
- **AMD AFMF 2** —— 驱动级帧生成，Adrenalin 里按游戏开开关，不依赖游戏支持。
- **Lossless Scaling** —— 付费，LSFG 3 插帧效果最好。

---

## 法律与免责

- 本仓库**不含**任何游戏内容，也不提供获取渠道。
- 代码按「测试时对抗的是一个需要自备正版拷贝的移植版本」编写，使用者需自行确保对目标软件拥有合法授权。
- 所有第三方组件的权利归各自作者，使用前请阅读其许可证。
- 作者不对使用本代码产生的任何后果负责。

## 许可

本仓库中我编写的代码采用 MIT 许可，见 `LICENSE`。
