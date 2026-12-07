import os
import time, ctypes, threading, queue, sys
from ctypes import wintypes
import numpy as np, cv2, torch, pygame
RIFE_DIR = os.environ.get('RIFE_DIR', 'rife')
sys.path.insert(0, RIFE_DIR)
from vfi_models.rife.rife_arch import IFNet
import torch as T

# 找窗口
user32 = ctypes.windll.user32
hits = []
Proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
def cb(hwnd, _):
    n = user32.GetWindowTextLengthW(hwnd)
    if n:
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, b, n + 1)
        if 'VIctory' in b.value or 'Americas' in b.value:
            if user32.IsWindowVisible(hwnd):
                hits.append(int(hwnd))
    return True
user32.EnumWindows(Proc(cb), 0)
print('hwnd', hits, flush=True)

# 抓帧（先缓存 30 帧）
from windows_capture import WindowsCapture
q = queue.Queue(maxsize=200)
cap = WindowsCapture(window_hwnd=hits[0], cursor_capture=False, draw_border=False)

@cap.event
def on_frame_arrived(f, c):
    q.put(np.ascontiguousarray(f.frame_buffer))

@cap.event
def on_closed():
    pass

threading.Thread(target=cap.start, daemon=True).start()
frames = []
t0 = time.time()
while len(frames) < 30 and time.time() - t0 < 20:
    try:
        frames.append(q.get(timeout=0.5))
    except queue.Empty:
        pass

print('缓存帧', len(frames), flush=True)
if len(frames) < 4:
    raise SystemExit('帧不够')

model = IFNet('4.7').to('cuda:0').eval()
sd = T.load(os.environ.get('RIFE_WEIGHT', os.path.join(RIFE_DIR, 'ckpts', 'rife', 'rife47.pth')),
            map_location='cpu', weights_only=False)
sd = sd.get('state_dict', sd)
model.load_state_dict({k.replace('module.', ''): v for k, v in sd.items()}, strict=False)

pygame.init()
W, H = 1920, 1080
screen = pygame.display.set_mode((W, H), 0)

def t_of(rgb):
    return T.from_numpy(rgb).to('cuda:0', non_blocking=True).permute(2, 0, 1).unsqueeze(0).float().div_(255.)

acc = dict(conv=0.0, tensor=0.0, rife=0.0, d2h=0.0, present=0.0)
N = 12
for i in range(N):
    raw = frames[(i + 1) % len(frames)]
    a = time.perf_counter()
    rgb = raw[:, :, [2, 1, 0]]
    if rgb.shape[1] != W or rgb.shape[0] != H:
        rgb = cv2.resize(rgb, (W, H), interpolation=cv2.INTER_LINEAR)
    acc['conv'] += time.perf_counter() - a

    a = time.perf_counter()
    t = t_of(rgb)
    T.cuda.synchronize()
    acc['tensor'] += time.perf_counter() - a

    a = time.perf_counter()
    with T.no_grad():
        m1 = model(t, t, 1/3, [16, 8, 4, 2, 1], training=False)
        m2 = model(t, t, 2/3, [16, 8, 4, 2, 1], training=False)
    T.cuda.synchronize()
    acc['rife'] += time.perf_counter() - a

    a = time.perf_counter()
    imgs = []
    for m in (m1, m2):
        arr = m.clamp(0, 1)[0].permute(1, 2, 0).mul(255).byte().cpu().numpy()
        imgs.append(np.ascontiguousarray(arr))
    acc['d2h'] += time.perf_counter() - a

    a = time.perf_counter()
    for img in imgs + [rgb]:
        surf = pygame.surfarray.make_surface(np.transpose(img, (1, 0, 2)))
        screen.blit(surf, (0, 0))
    pygame.display.flip()
    acc['present'] += time.perf_counter() - a

print(f'每帧平均（{N} 次）:', flush=True)
for k, v in acc.items():
    print(f'  {k:8s} {v/N*1000:7.1f} ms')
print(f'  合计     {sum(acc.values())/N*1000:7.1f} ms -> {1/(sum(acc.values())/N):.1f} 输入帧/秒, {3/(sum(acc.values())/N):.1f} 输出帧/秒', flush=True)
