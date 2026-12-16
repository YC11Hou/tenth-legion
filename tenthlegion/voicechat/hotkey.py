# SPDX-License-Identifier: MIT
"""Global push-to-talk key for the Mac listener (listener.py, trigger "hotkey"): Carbon RegisterEventHotKey via ctypes.

The system hot key service delivers both key-down and key-up to the registering process, needs no Accessibility or
Input Monitoring grant, and only sees this one key chord (it is not a keyboard tap). run must own the main thread.
"""
import ctypes
import struct

MODS = {"cmd": 0x100, "command": 0x100, "shift": 0x200, "option": 0x800, "alt": 0x800, "opt": 0x800,
        "ctrl": 0x1000, "control": 0x1000}
KEYS = {**dict(zip("asdfhgzxcv", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])), "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
        "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
        "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46, "space": 49,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
        "f10": 109, "f11": 103, "f12": 111}
PRESSED, RELEASED = 5, 6


class HotkeyError(RuntimeError):
    pass


def parse(spec):
    """'ctrl+option+j' -> (key code, Carbon modifier mask). macOS refuses chords without cmd or ctrl, so require one."""
    parts = [p.strip().lower() for p in str(spec).replace("-", "+").split("+") if p.strip()]
    if not parts or parts[-1] not in KEYS or any(p not in MODS for p in parts[:-1]):
        raise HotkeyError(f"bad hotkey {spec!r}: modifiers {sorted(set(MODS))} + one of {sorted(KEYS)}")
    mods = 0
    for p in parts[:-1]:
        mods |= MODS[p]
    if not mods & (MODS["cmd"] | MODS["ctrl"]) and not parts[-1].startswith("f"):
        raise HotkeyError(f"hotkey {spec!r} needs cmd or ctrl (macOS rejects option/shift-only chords)")
    return KEYS[parts[-1]], mods


def _fourcc(s):
    return struct.unpack(">I", s.encode())[0]


class _Spec(ctypes.Structure):
    _fields_ = [("cls", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class _HotKeyID(ctypes.Structure):
    _fields_ = [("sig", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_UPP = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


def _carbon():
    c = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    c.GetApplicationEventTarget.restype = ctypes.c_void_p
    c.GetEventKind.restype, c.GetEventKind.argtypes = ctypes.c_uint32, [ctypes.c_void_p]
    c.InstallEventHandler.argtypes = [ctypes.c_void_p, _UPP, ctypes.c_ulong, ctypes.POINTER(_Spec), ctypes.c_void_p,
                                      ctypes.c_void_p]
    c.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _HotKeyID, ctypes.c_void_p, ctypes.c_uint32,
                                      ctypes.POINTER(ctypes.c_void_p)]
    c.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
    return c


class Hotkey:
    """Calls on_press / on_release from the main thread's Carbon event loop."""

    def __init__(self, spec, on_press, on_release):
        self.code, self.mods = parse(spec)
        self.spec, self.on_press, self.on_release = spec, on_press, on_release
        self.c, self.ref, self._upp = _carbon(), ctypes.c_void_p(), None

    def register(self):
        target = self.c.GetApplicationEventTarget()
        self._upp = _UPP(self._event)               # keep a reference: Carbon holds only the raw pointer
        specs = (_Spec * 2)(_Spec(_fourcc("keyb"), PRESSED), _Spec(_fourcc("keyb"), RELEASED))
        if self.c.InstallEventHandler(target, self._upp, 2, specs, None, None):
            raise HotkeyError("InstallEventHandler failed")
        st = self.c.RegisterEventHotKey(self.code, self.mods, _HotKeyID(_fourcc("JRVS"), 1), target, 0,
                                        ctypes.byref(self.ref))
        if st:
            raise HotkeyError(f"hotkey {self.spec!r} is taken by another app or refused by macOS (OSStatus {st})")
        return self

    def unregister(self):
        if self.ref:
            self.c.UnregisterEventHotKey(self.ref)
            self.ref = ctypes.c_void_p()

    def _event(self, _call, event, _data):
        kind = self.c.GetEventKind(event)
        (self.on_press if kind == PRESSED else self.on_release)()
        return 0

    def run(self):
        """Blocks in the Carbon application event loop until the process ends."""
        self.c.RunApplicationEventLoop()
