import ctypes
from ctypes import wintypes


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def primary_rect():
    """返回主显示器的 (x, y, w, h)。"""
    MONITOR_DEFAULTTOPRIMARY = 1
    hmon = ctypes.windll.user32.MonitorFromPoint(wintypes.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY)
    if not hmon:
        hmon = ctypes.windll.user32.MonitorFromWindow(0, MONITOR_DEFAULTTOPRIMARY)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        r = mi.rcMonitor
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    w = ctypes.windll.user32.GetSystemMetrics(0)
    h = ctypes.windll.user32.GetSystemMetrics(1)
    return 0, 0, w, h


def move_to_primary(hwnd, w=None, h=None, topmost=True):
    x, y, pw, ph = primary_rect()
    flags = 0x0004 | 0x0010 | 0x0040      # NOZORDER | NOACTIVATE | SHOWWINDOW
    ctypes.windll.user32.SetWindowPos(hwnd, -1 if topmost else 0, x, y,
                                      w or pw, h or ph, flags)
    return (x, y, w or pw, h or ph)


if __name__ == '__main__':
    print('primary:', primary_rect())
