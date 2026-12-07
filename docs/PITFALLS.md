# 踩过的坑

按遇到顺序记录。每一条都花过实际调试时间，希望对做类似东西的人有用。

---

## 1. PowerShell 脚本被当成 ANSI 读，`param(` 失效

**现象**：`赋值表达式无效` 或 `Missing closing '}'`，报错位置指向 `param` 块里的参数行。

**原因**：`.ps1` 存成 UTF-8 **无 BOM**，PowerShell 5.1 按系统 ANSI（简中 GBK）解码，中文字符变成乱码字节，其中的引号/反斜杠会撑破语法结构。

**更隐蔽的一层**：如果文件头被写了**两个** BOM（`EF BB BF` 出现两次），PowerShell 会把第二个当成非法字符，`param(` 整体失效，参数列表被当成普通语句 → `赋值表达式无效`。

**修法**：纯 ASCII 脚本不加 BOM；含中文的加**恰好一个** BOM。

---

## 2. `.bat` 里的中文被 cmd 当成命令

**现象**：`'戏原生' 不是内部或外部命令`。

**原因**：`.bat` 是 UTF-8，`chcp 65001` 之前 cmd 已经按 ANSI 读过了；且 cmd 对 LF 换行的 bat 会切错行。

**修法**：bat 内容全用 ASCII；文件必须 CRLF。

---

## 3. 用命令行参数传反斜杠路径，`\a` 变成响铃符

**现象**：脚本报找不到 `D:\work\pply_tuning.ps1`（路径里少了个 `a`）。

**原因**：多层转义（bash → PowerShell → Python 字符串 → 文件写入），`\a` 被解释成 `0x07`。

**修法**：不要层层拼路径字符串。PowerShell 里用 `Join-Path $PSScriptRoot 'x.ps1'`；Python 里用 `chr(92)` 或 `os.path.join` 构造。

---

## 4. 失败的写入会把文件截断成 0 字节

**现象**：脚本静默什么都不做，文件大小只剩 3 字节。

**原因**：`open(p, 'wb').write(expr)` —— `open` 先执行（截断文件），`expr` 再抛异常，文件就空了。

**修法**：先算出内容再打开写；或写临时文件后 `os.replace`。

---

## 5. GDI 截图抓不到分层窗口（假警报）

**现象**：用 `CopyFromScreen` 截图，看不到覆盖层，以为壳没工作。但计数器显示它在以 40–60 fps 输出。

**原因**：硬/软件分层窗口（`WS_EX_LAYERED`）不进入 BitBlt 的截屏路径。

**修法**：验证时用 Windows Graphics Capture 抓**壳自己的窗口**，而不是截屏。

---

## 6. `WS_EX_LAYERED` 不加 alpha = 整窗全透明

**现象**：窗口存在、尺寸正确、`IsWindowVisible` 为真，但屏幕上什么都没有。

**原因**：加了 `WS_EX_LAYERED` 却从没调用 `SetLayeredWindowAttributes`，默认 alpha 为 0。

**修法**：要么补 `SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)`，要么干脆不用 LAYERED —— 点击穿透只需要 `WS_EX_TRANSPARENT`。

---

## 7. 窗口开到了虚拟显示器上

**现象**：pygame 窗口创建成功，`get_wm_info()` 能拿到句柄，但物理屏上看不到。

**原因**：机器上有虚拟显示器（远程桌面、模拟器），`pygame.display.get_num_displays()` 返回 2 个且都是 3840×2160。SDL 可能选到虚拟屏。

**修法**：`MonitorFromPoint(POINT(0,0), MONITOR_DEFAULTTOPRIMARY)` + `GetMonitorInfoW` 拿到主屏矩形，再 `SetWindowPos` 把窗口搬过去。

---

## 8. Windows 拒绝非前台程序抢焦点

**现象**：`SetForegroundWindow` 返回成功但 `GetForegroundWindow()` 不匹配；`SendInput` / `SendKeys` / `PostMessage(WM_KEYDOWN)` 都不生效，游戏收不到按键。

**原因**：Windows 的前台锁定（foreground lock）。非前台进程不能抢焦点，`AttachThreadInput` 也只能在特定条件下绕过。

**修法**：没有可靠的程序化解法。要么让用户点一下目标窗口，要么用真实 HID 设备/驱动层注入。

---

## 9. 抓桌面会把覆盖层自己抓进去

**现象**：第一版用 dxcam 抓桌面，覆盖层一开就出现「画中画无限递归」。

**原因**：抓的是屏幕内容，而覆盖层就在屏幕上。

**修法**：改用**按窗口句柄**抓取（Windows Graphics Capture），抓的是那个窗口自己的呈现内容，与屏幕上谁盖在上面无关。

---

## 10. 抓到的帧尺寸会变，张量拼接炸掉

**现象**：`Sizes of tensors must match except in dimension 1. Expected 2112 but got 2119`。

**原因**：窗口尺寸变化时 WGC 输出的帧宽高跟着变；两帧尺寸不同就无法 `torch.cat`。

**修法**：以首帧锁定目标尺寸，后续帧统一 resize；注意**不要**因为尺寸变化去重建窗口（SDL 会报 `failed to create renderer`）。

---

## 11. 光流分辨率跟着窗口涨，成本失控

**现象**：同样的参数，某次运行只有 4.9 fps 输入。

**原因**：抓到的窗口从 1906×1073 变成 2858×1609，`flow_scale=0.5` 于是从 953 宽变成 1429 宽，RIFE 成本接近 4 倍。

**修法**：光流分辨率与窗口尺寸解耦，设一个绝对上限（本项目取 960 宽），窗口再大也不增加推理成本。

---

## 12. `gdigrab` + NVENC 必定失败

**现象**：`Could not open encoder before EOF`，错误码 -22。

**原因**：gdigrab 输出 BGR0，颜色转换路径送不进 NVENC。

**修法**：改用 `ddagrab`（DXGI Desktop Duplication）+ 显式 `hwdownload,format=bgra,format=nv12`。

---

## 13. `scale_list` 少给一层就崩

**现象**：`IndexError`，位置在 RIFE 的 `forward`。

**原因**：该实现要求完整的五层金字塔。

**修法**：始终传 `[16, 8, 4, 2, 1]`，靠降分辨率来控制成本，而不是砍层数。
