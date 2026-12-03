"""Files and folders dropped on a Tk window from Explorer (Windows only, no extra package).

Tk has no file drop of its own on Windows. This uses Windows' plain one (DragAcceptFiles, then the
WM_DROPFILES message the window gets), by putting a small handler in front of the window's own.
"""
import ctypes
import sys
from ctypes import wintypes

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

_hooks = []          # (handler, old window procedure): kept alive as long as the program runs


def hook(widget, callback):
    """Call callback([path, ...]) whenever files or folders are dropped on widget (a toplevel works for
    the whole window). Returns False where file drops aren't available.

    callback runs inside Windows' window procedure, in the middle of Tk's own event handling: it must not
    touch Tk (Tkinter can't take a call from there and the program crashes). Hand the paths on instead,
    e.g. put them on a queue the window reads."""
    if sys.platform != "win32":
        return False
    user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = LRESULT
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT]
    shell32.DragFinish.argtypes = [ctypes.c_void_p]
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]

    hwnd = widget.winfo_id()
    old = None

    def proc(hw, msg, wp, lp):
        if msg == WM_DROPFILES:
            paths = []
            for i in range(shell32.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)):
                size = shell32.DragQueryFileW(wp, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(size)
                shell32.DragQueryFileW(wp, i, buf, size)
                paths.append(buf.value)
            shell32.DragFinish(wp)
            callback(paths)
            return 0
        return user32.CallWindowProcW(old, hw, msg, wp, lp)

    handler = WNDPROC(proc)
    old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(handler, ctypes.c_void_p))
    if not old:
        return False
    _hooks.append((handler, old))
    shell32.DragAcceptFiles(hwnd, True)
    return True
