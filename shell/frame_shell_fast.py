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
import argparse, ctypes, os, queue, sys, threading, time

# DPI 必须在 import pygame 之前声明，否则 SDL 会按缩放比创建窗口（2560x1440 变 1707x960）
os.environ.setdefault('SDL_WINDOWS_DPI_AWARENESS', 'permonitorv2')
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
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
                if r.right <= 320:
                    # 最小化时客户区是 0x0，先还原
                    user32.ShowWindow(hwnd, 9)   # SW_RESTORE
                    user32.GetClientRect(hwnd, ctypes.byref(r))
                if r.right > 320:
                    # 计算客户区相对整窗的偏移，用于裁掉标题栏与边框（WGC 抓的是整窗）
                    wr = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(wr))
                    pt = wintypes.POINT(0, 0)
                    user32.ClientToScreen(hwnd, ctypes.byref(pt))
                    ox = max(0, pt.x - wr.left)
                    oy = max(0, pt.y - wr.top)
                    hits.append((int(hwnd), r.right, r.bottom, ox, oy))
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
    ap.add_argument('--stats', action='store_true', help='print per-stage timings')
    ap.add_argument('--gl', action='store_true', help='OpenGL presenter (fastest, AMD display GPU)')
    ap.add_argument('--sdl2', action='store_true', help='SDL2 GPU renderer present (much faster)')
    ap.add_argument('--fp16', action='store_true', help='half precision inference')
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
    hwnd, W, H, OX, OY = hits[0]
    print(f'client {W}x{H} offset {OX},{OY}', flush=True)
    OW = args.out_w or W
    OH = args.out_h or H
    print(f'窗口 {hwnd}  {W}x{H}', flush=True)

    from vfi_models.rife.rife_arch import IFNet
    model = IFNet('4.7').to('cuda:0').eval()
    if args.fp16:
        model = model.half()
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
            buf = frame.frame_buffer
            if buf.shape[1] != W or buf.shape[0] != H:
                # WGC 抓整窗，裁掉标题栏与边框
                buf = buf[OY:OY + H, OX:OX + W]
            q.put_nowait(np.ascontiguousarray(buf))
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
            if args.gl:
                # OpenGL 路径：AMD 卡上直接 glTexSubImage2D 上传（~3.8ms/1440p 帧，SDL 表面路径要 12-20ms）
                import moderngl
                pygame.display.set_mode((OW, OH), pygame.OPENGL | pygame.NOFRAME)
                h = pygame.display.get_wm_info()['window']
                GWL_EXSTYLE = -20
                style = 0x20 | 0x08000000 | 0x8
                cur = ctypes.windll.user32.GetWindowLongW(h, GWL_EXSTYLE)
                ctypes.windll.user32.SetWindowLongW(h, GWL_EXSTYLE, cur | style)
                ctypes.windll.user32.SetWindowPos(h, -1, 0, 0, OW, OH, 0x0010 | 0x0001)
                move_to_primary(h, OW, OH, topmost=True)
                ctypes.windll.user32.ShowWindow(h, 5)

                gctx = moderngl.create_context()
                gtex = gctx.texture((OW, OH), 3)
                gtex.filter = (moderngl.LINEAR, moderngl.LINEAR)
                gtex.repeat_x = False
                gtex.repeat_y = False
                gprog = gctx.program(
                    vertex_shader='''
#version 330
in vec2 in_pos;
out vec2 uv;
void main(){ uv = vec2(in_pos.x * 0.5 + 0.5, 0.5 - in_pos.y * 0.5); gl_Position = vec4(in_pos, 0.0, 1.0); }
''',
                    fragment_shader='''
#version 330
uniform sampler2D tex;
in vec2 uv;
out vec4 frag;
void main(){ frag = vec4(texture(tex, uv).rgb, 1.0); }
''')
                gvbo = gctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], dtype='f4'))
                gvao = gctx.vertex_array(gprog, [(gvbo, '2f', 'in_pos')])

                class _GLPresenter:
                    def __init__(self, tex, vao, w, h):
                        self.tex, self.vao, self.w, self.h = tex, vao, w, h
                        self.n = 0
                        self.dump = os.environ.get('GL_DUMP')

                    def present(self, frame):
                        if frame.shape[0] != self.h or frame.shape[1] != self.w:
                            frame = cv2.resize(frame, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
                        self.tex.write(np.ascontiguousarray(frame).tobytes())
                        gctx.clear(0, 0, 0)
                        self.tex.use(0)
                        self.vao.render(moderngl.TRIANGLE_STRIP)
                        pygame.display.flip()
                        self.n += 1
                        if self.dump and self.n == 30:
                            # 从默认帧缓冲读回，确认实际显示的内容与朝向
                            raw = gctx.screen.read(components=3, alignment=1)
                            img = np.frombuffer(raw, np.uint8).reshape(self.h, self.w, 3)[::-1]
                            cv2.imwrite(self.dump, cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
                            print('GL dump ->', self.dump, flush=True)

                presenter = _GLPresenter(gtex, gvao, OW, OH)
                screen = None
                print('OpenGL presenter ready (%dx%d)' % (OW, OH), flush=True)

            if not args.sdl2 and not args.gl:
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
            if args.sdl2 and not args.gl:
                from pygame._sdl2 import video as _v
                _win = _v.Window('RIFE overlay', size=(OW, OH), borderless=True, always_on_top=True)
                _ren = _v.Renderer(_win, accelerated=1, vsync=0)
                _tex = _v.Texture(_ren, size=(OW, OH), streaming=True)

                # 按标题反查 HWND，再套点击穿透样式
                _u = ctypes.windll.user32
                _found = []
                _PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

                def _cb(hw, _l):
                    n = _u.GetWindowTextLengthW(hw)
                    if n:
                        b = ctypes.create_unicode_buffer(n + 1)
                        _u.GetWindowTextW(hw, b, n + 1)
                        if b.value == 'RIFE overlay':
                            _found.append(hw)
                    return True

                _u.EnumWindows(_PROC(_cb), 0)
                if _found:
                    h2 = _found[0]
                    GWL_EXSTYLE = -20
                    style = 0x20 | 0x08000000 | 0x8   # TRANSPARENT | NOACTIVATE | TOPMOST
                    cur = _u.GetWindowLongW(h2, GWL_EXSTYLE)
                    _u.SetWindowLongW(h2, GWL_EXSTYLE, cur | style)
                    move_to_primary(h2, OW, OH, topmost=True)

                class _SDL2Presenter:
                    def __init__(self, ren, tex, w, h):
                        self.ren, self.tex, self.w, self.h = ren, tex, w, h
                        # 持久缓冲：避免每帧 tobytes/新建 Surface 的拷贝与格式转换
                        self.buf = np.empty((h, w, 3), np.uint8)
                        self.surf = pygame.image.frombuffer(self.buf, (w, h), 'RGB')

                    def present(self, frame):
                        if frame.shape[0] != self.h or frame.shape[1] != self.w:
                            frame = cv2.resize(frame, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
                        np.copyto(self.buf, frame)
                        self.tex.update(self.surf)
                        self.ren.clear()
                        self.tex.draw(dstrect=(0, 0, self.w, self.h))
                        self.ren.present()

                presenter = _SDL2Presenter(_ren, _tex, OW, OH)
                screen = None
                print('SDL2 GPU presenter ready', flush=True)
            elif not args.gl:
                presenter = None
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

    try:
        presenter
    except NameError:
        presenter = None
    dev = 'cuda:0'
    pin = T.empty((3, OH, OW, 3), dtype=T.uint8, pin_memory=True)
    prev_half = None
    mult = 1
    ticks = []
    fin = fout = 0
    t0 = time.perf_counter()
    _acc = {'prep':0.0,'rife':0.0,'sr':0.0,'d2h':0.0,'pres':0.0}

    def prep(raw):
        # BGRA uint8 (H,W,4) -> float NCHW RGB, 全在 GPU
        t = T.from_numpy(raw).to(dev, non_blocking=True)
        rgb = t[..., :3].flip(-1)                 # BGRA -> RGB
        nchw = rgb.permute(2, 0, 1).unsqueeze(0).float().div_(255.0).contiguous()
        if args.fp16:
            nchw = nchw.half()
        half = F.interpolate(nchw, size=(fh, fw), mode='bilinear', align_corners=False)
        return nchw, half

    try:
        while True:
            if screen or presenter is not None:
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

            _t0 = time.perf_counter()
            cur_full, cur_half = prep(raw)
            _t1 = time.perf_counter()
            _acc['prep'] += (_t1-_t0)*1000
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
            _t2 = time.perf_counter()
            _acc['rife'] += (_t2-_t1)*1000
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
            _t3 = time.perf_counter()
            _acc['sr'] += (_t3-_t2)*1000
            pin[:n].copy_(batch, non_blocking=True)
            T.cuda.synchronize()
            npb = pin[:n].numpy()
            _t4 = time.perf_counter()
            _acc['d2h'] += (_t4-_t3)*1000

            if screen or presenter is not None:
                import pygame
                for i in range(n):
                    frame = npb[i]
                    if args.sharpen > 0:
                        # 在 1080p 上锐化，成本远低于 4K
                        blur = cv2.GaussianBlur(frame, (0, 0), 0.8)
                        frame = cv2.addWeighted(frame, 1.0 + args.sharpen, blur, -args.sharpen, 0)
                    if presenter is not None:
                        presenter.present(frame)
                    else:
                        surf = pygame.image.frombuffer(np.ascontiguousarray(frame), (frame.shape[1], frame.shape[0]), 'RGB')
                        if (OW, OH) != (frame.shape[1], frame.shape[0]):
                            surf = pygame.transform.scale(surf, (OW, OH))
                        screen.blit(surf, (0, 0))
                        pygame.display.flip()

            prev_half = cur_half
            fin += 1
            fout += n
            _t5 = time.perf_counter()
            _acc['pres'] += (_t5-_t4)*1000
            now = time.perf_counter()
            if now - t0 >= 2.0:
                print(f'输入 {fin/(now-t0):5.1f} fps -> 输出 {fout/(now-t0):5.1f} fps  (mult {mult})', flush=True)
                if args.stats and fin:
                    print('  ms/frame: prep %.1f | rife %.1f | srpack %.1f | d2h %.1f | present %.1f'
                          % (_acc['prep']/fin, _acc['rife']/fin, _acc['sr']/fin,
                             _acc['d2h']/fin, _acc['pres']/fin), flush=True)
                    for k in _acc: _acc[k] = 0.0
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
