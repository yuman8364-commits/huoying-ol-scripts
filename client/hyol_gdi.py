"""Shared Windows DIB lifecycle. Importing this module acquires no resources."""
from __future__ import annotations

import ctypes
import time

import numpy as np

from hyol_opencv import native_cv2 as cv2


class GDISurface:
    error = RuntimeError
    init_error = '局部截图设备初始化失败'
    bind_error = '局部截图设备绑定失败'
    copy_error = '局部截图失败'

    class Header(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('width', ctypes.c_int32),
                    ('height', ctypes.c_int32), ('planes', ctypes.c_uint16),
                    ('bpp', ctypes.c_uint16), ('compression', ctypes.c_uint32),
                    ('image_size', ctypes.c_uint32), ('xppm', ctypes.c_int32),
                    ('yppm', ctypes.c_int32), ('colors', ctypes.c_uint32), ('important', ctypes.c_uint32)]

    def __init__(self, bounds):
        self.bounds = bounds
        self.width, self.height = bounds[2]-bounds[0], bounds[3]-bounds[1]
        self.screen = self.memory = self.bitmap = self.previous = None
        self.user, self.gdi = ctypes.windll.user32, ctypes.windll.gdi32
        self.user.GetDC.argtypes, self.user.GetDC.restype = [ctypes.c_void_p], ctypes.c_void_p
        self.user.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        self.gdi.CreateCompatibleDC.restype = ctypes.c_void_p
        self.gdi.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.POINTER(self.Header), ctypes.c_uint,
                                             ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint]
        self.gdi.CreateDIBSection.restype = ctypes.c_void_p
        self.gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.gdi.SelectObject.restype = ctypes.c_void_p
        self.gdi.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
        self.gdi.BitBlt.restype = ctypes.c_int
        self.gdi.DeleteObject.argtypes = self.gdi.DeleteDC.argtypes = [ctypes.c_void_p]
        try:
            self.screen = self.user.GetDC(None)
            self.memory = self.gdi.CreateCompatibleDC(self.screen)
            bits = ctypes.c_void_p()
            header = self.Header(ctypes.sizeof(self.Header), self.width, -self.height, 1, 32, 0,
                                 self.width*self.height*4, 0, 0, 0, 0)
            self.bitmap = self.gdi.CreateDIBSection(self.screen, ctypes.byref(header), 0,
                                                   ctypes.byref(bits), None, 0)
            if not (self.screen and self.memory and self.bitmap and bits.value):
                raise self.error(self.init_error)
            self.previous = self.gdi.SelectObject(self.memory, self.bitmap)
            if not self.previous or self.previous == ctypes.c_void_p(-1).value:
                self.previous = None
                raise self.error(self.bind_error)
            self.pixels = (ctypes.c_uint8 * (self.width * self.height * 4)).from_address(bits.value)
            self._bgra = np.ctypeslib.as_array(self.pixels).reshape(self.height, self.width, 4)
        except BaseException:
            self.close()
            raise

    def _capture(self, *, dtype, include_conversion):
        began = time.perf_counter()
        ok = self.gdi.BitBlt(self.memory, 0, 0, self.width, self.height, self.screen,
                              self.bounds[0], self.bounds[1], 0x00CC0020)
        copied = time.perf_counter()
        if not ok:
            raise self.error(self.copy_error)
        # Detach the RGB snapshot before another copy overwrites the shared DIB.
        rgb = (cv2.cvtColor(self._bgra, cv2.COLOR_BGRA2RGB) if cv2 is not None
               else self._bgra[:, :, 2::-1].copy()).astype(dtype, copy=False)
        # Midpoint estimates the sampling time. Only the standalone client
        # includes conversion time in its historical latency measurement.
        end = time.perf_counter() if include_conversion else copied
        return rgb, (began + copied) / 2, end - began

    def close(self):
        self._bgra = self.pixels = None
        if self.memory and self.previous:
            self.gdi.SelectObject(self.memory, self.previous)
            self.previous = None
        if self.bitmap:
            self.gdi.DeleteObject(self.bitmap)
            self.bitmap = None
        if self.memory:
            self.gdi.DeleteDC(self.memory)
            self.memory = None
        if self.screen:
            self.user.ReleaseDC(None, self.screen)
            self.screen = None
