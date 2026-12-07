#!/usr/bin/env python
"""frame_shell_fast.py —— 优化版插帧壳

优化点（相对 v1）:
  1. 半分辨率跑光流（960x540），插帧结果再上采样 -> RIFE 19.6ms -> 6.6ms/次
  2. 颜色转换/缩放全在 GPU 上做，CPU 不碰像素
  3. 张量 contiguous，避免每帧重复整理
  4. 三帧一次性回传 + pinned 内存 + non_blocking
  5. 显示用 pygame.image.frombuffer，跳过 make_surface/smoothscale

用法: python frame_shell_fast.py [--mult 3] [--cap 60] [--overlay] [--no-present]
"""
import argparse, ctypes, queue, sys, threading, time
from ctypes import wintypes

import numpy as np
import cv2
import os, sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitor_util import move_to_primary, primary_rect
import torch as T
import torch.nn.functional as F

# RIFE 代码目录：优先环境变量 RIFE_DIR，其次脚本同级的 ./rife
RIFE_DIR = os.environ.get('RIFE_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'rife')
if not os.path.isdir(RIFE_DIR):
    raise SystemExit('RIFE code dir not found. Set env RIFE_DIR to the comfyui-frame-interpolation root.')
sys.path.insert(0, RIFE_DIR)


def find_hwnd():
    user32 = ctypes.windll.user32
    hits = []
    Proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, b, n + 1)
            if ('VIctory' in b.value or 'Americas' in b.value) and user32.IsWindowVisible(hwnd):
                r = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(r))
                if r.right > 320:
                    hits.append((int(hwnd), r.right, r.bottom))
        return True

    user32.EnumWindows(Proc(cb), 0)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mult', type=int, default=3)
    ap.add_argument('--cap', type=float, default=60.0)
    ap.add_argument('--overlay', action='store_true')
    ap.add_argument('--no-present', action='store_true')
    ap.add_argument('--seconds', type=float, default=0)
    ap.add_argument('--out-w', type=int, default=0)
    ap.add_argument('--out-h', type=int, default=0)
    ap.add_argument('--sr', action='store_true', help='GPU 超分: bicubic 上采样 + RCAS 锐化')
    ap.add_argument('--rcas', type=float, default=0.6)
    ap.add_argument('--sharpen', type=float, default=0.35)
    ap.add_argument('--fill4k', type=int, default=0, help='铺满目标宽度,如 3840')
    ap.add_argument('--scaled', action='store_true', help='SDL GPU 缩放到全屏(铺满4K)')
    ap.add_argument('--flow-scale', type=float, default=0.5, help='光流计算分辨率比例')
    args = ap.parse_args()

    hits = find_hwnd()
    if not hits:
        print('没找到游戏窗口')
        return
    hwnd, W, H = hits[0]
    OW = args.out_w or W
    OH = args.out_h or H
    print(f'窗口 {hwnd}  {W}x{H}', flush=True)

    from vfi_models.rife.rife_arch import IFNet
    model = IFNet('4.7').to('cuda:0').eval()
    weight = os.environ.get('RIFE_WEIGHT') or os.path.join(RIFE_DIR, 'ckpts', 'rife', 'rife47.pth')
    if not os.path.isfile(weight):
        raise SystemExit('RIFE weight not found. Set env RIFE_WEIGHT to rife47.pth.')
    sd = T.load(weight,
                map_location='cpu', weights_only=False)
    sd = sd.get('state_dict', sd)
    model.load_state_dict({k.replace('module.', ''): v for k, v in sd.items()}, strict=False)
    print('RIFE 4.7 已加载', flush=True)

    # 光流分辨率固定上限 960 宽，避免窗口变大导致成本暴涨
    fw = min(int(W * args.flow_scale), 960) // 2 * 2
    fh = int(round(fw * H / W)) // 2 * 2

    from windows_capture import WindowsCapture
    q = queue.Queue(maxsize=2)
    cap = WindowsCapture(window_hwnd=hwnd, cursor_capture=False, draw_border=False)

    @cap.event
    def on_frame_arrived(frame, control):
        try:
            if q.full():
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
            q.put_nowait(np.ascontiguousarray(frame.frame_buffer))
        except Exception:
            pass

    @cap.event
    def on_closed():
        pass

    threading.Thread(target=cap.start, daemon=True).start()
    time.sleep(1.0)

    screen = None
    if not args.no_present:
        import pygame
        pygame.init()
        if args.overlay:
            ctypes.windll.user32.SetProcessDPIAware()
            if args.fill4k:
                OW = ctypes.windll.user32.GetSystemMetrics(0)
                OH = ctypes.windll.user32.GetSystemMetrics(1)
                print(f'铺满模式 {OW}x{OH}', flush=True)
            pygame.display.set_mode((OW, OH), 0)
            screen = pygame.display.get_surface()
            h = pygame.display.get_wm_info()['window']
            GWL_EXSTYLE = -20
            style = 0x20 | 0x08000000 | 0x8   # TRANSPARENT|NOACTIVATE|TOPMOST (no LAYERED)
            cur = ctypes.windll.user32.GetWindowLongW(h, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(h, GWL_EXSTYLE, cur | style)
            
            if args.scaled:
                # 全屏缩放模式：不要改尺寸，只置顶
                ctypes.windll.user32.SetWindowPos(h, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
            else:
                ctypes.windll.user32.SetWindowPos(h, -1, 0, 0, OW, OH, 0x0010 | 0x0001)
            px, py, pw, ph = primary_rect()
            move_to_primary(h, OW, OH, topmost=True)
            print(f'定位到主显示器 {px},{py} {OW}x{OH}', flush=True)
            ctypes.windll.user32.ShowWindow(h, 5)          # SW_SHOW
            pygame.display.flip()
            print('覆盖层：点击穿透、不抢焦点', flush=True)
        else:
            if True:
                import ctypes as _c2
                _c2.windll.user32.SetProcessDPIAware()
                dw = _c2.windll.user32.GetSystemMetrics(0)
                dh = _c2.windll.user32.GetSystemMetrics(1)
                screen = pygame.display.set_mode((dw, dh), 0)
                OW, OH = dw, dh
            else:
                screen = pygame.display.set_mode((OW, OH), 0)

    dev = 'cuda:0'
    pin = T.empty((3, OH, OW, 3), dtype=T.uint8, pin_memory=True)
    prev_half = None
    mult = 1
    ticks = []
    fin = fout = 0
    t0 = time.perf_counter()

    def prep(raw):
        # BGRA uint8 (H,W,4) -> float NCHW RGB, 全在 GPU
        t = T.from_numpy(raw).to(dev, non_blocking=True)
        rgb = t[..., :3].flip(-1)                 # BGRA -> RGB
        nchw = rgb.permute(2, 0, 1).unsqueeze(0).float().div_(255.0).contiguous()
        half = F.interpolate(nchw, size=(fh, fw), mode='bilinear', align_corners=False)
        return nchw, half

    try:
        while True:
            if screen:
                import pygame
                for e in pygame.event.get():
                    if e.type == pygame.QUIT:
                        raise KeyboardInterrupt
                    if e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE:
                        raise KeyboardInterrupt
            try:
                raw = q.get(timeout=0.2)
            except queue.Empty:
                continue

            if raw.shape[1] != W or raw.shape[0] != H:
                W, H = raw.shape[1], raw.shape[0]
                fw = min(int(W * args.flow_scale), 960) // 2 * 2
                fh = int(round(fw * H / W)) // 2 * 2
                print(f'capture size now {W}x{H}, flow {fw}x{fh}', flush=True)

            cur_full, cur_half = prep(raw)
            ticks.append(time.perf_counter())
            if len(ticks) > 8:
                ticks.pop(0)
            if len(ticks) >= 4:
                span = ticks[-1] - ticks[0]
                inf = (len(ticks) - 1) / span if span > 0 else 0
                mult = max(1, min(args.mult, int(round(args.cap / inf)) if inf > 0.5 else args.mult))

            if prev_half is None:
                cur_out0 = cur_full if (OW, OH) == (W, H) else F.interpolate(cur_full, size=(OH, OW), mode='bilinear', align_corners=False)
                out_frames = [cur_out0]
            else:
                mids = []
                with T.inference_mode():
                    for i in range(1, mult):
                        m = model(prev_half, cur_half, i / float(mult), [16, 8, 4, 2, 1], training=False)
                        mids.append(F.interpolate(m, size=(OH, OW), mode='bilinear', align_corners=False))
                cur_out = cur_full if (OW, OH) == (W, H) else F.interpolate(cur_full, size=(OH, OW), mode='bilinear', align_corners=False)
                out_frames = mids + [cur_out]

            n = len(out_frames)
            if n > pin.shape[0]:
                pin = T.empty((n, OH, OW, 3), dtype=T.uint8, pin_memory=True)
            if args.sr:
                up = []
                for f in out_frames:
                    big = F.interpolate(f, size=(OH, OW), mode='bicubic', align_corners=False)
                    if args.rcas > 0:
                        # RCAS 思路：对高频做自适应锐化
                        lap = big - F.avg_pool2d(F.pad(big, (1,1,1,1), mode='replicate'), 3, stride=1)
                        big = (big + args.rcas * lap).clamp_(0, 1)
                    up.append(big)
                out_frames = up
            batch = T.cat(out_frames, 0).clamp_(0, 1).mul_(255).to(T.uint8).permute(0, 2, 3, 1).contiguous()
            pin[:n].copy_(batch, non_blocking=True)
            T.cuda.synchronize()
            npb = pin[:n].numpy()

            if screen:
                import pygame
                for i in range(n):
                    frame = npb[i]
                    if args.sharpen > 0:
                        # 在 1080p 上锐化，成本远低于 4K
                        blur = cv2.GaussianBlur(frame, (0, 0), 0.8)
                        frame = cv2.addWeighted(frame, 1.0 + args.sharpen, blur, -args.sharpen, 0)
                    surf = pygame.image.frombuffer(np.ascontiguousarray(frame), (frame.shape[1], frame.shape[0]), 'RGB')
                    if (OW, OH) != (frame.shape[1], frame.shape[0]):
                        surf = pygame.transform.scale(surf, (OW, OH))

                    screen.blit(surf, (0, 0))
                    pygame.display.flip()

            prev_half = cur_half
            fin += 1
            fout += n
            now = time.perf_counter()
            if now - t0 >= 2.0:
                print(f'输入 {fin/(now-t0):5.1f} fps -> 输出 {fout/(now-t0):5.1f} fps  (mult {mult})', flush=True)
                fin = fout = 0
                t0 = now
            if args.seconds and (now - t0 > args.seconds):
                break
    except KeyboardInterrupt:
        pass
    finally:
        import pygame
        pygame.quit()
        print('退出', flush=True)


if __name__ == '__main__':
    main()
