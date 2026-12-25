# SPDX-License-Identifier: MIT
"""Which other apps are recording from a microphone right now (CoreAudio process objects,
kAudioProcessPropertyIsRunningInput, macOS 14+), via ctypes. The push-to-talk listener asks before it speaks: a busy
mic means a meeting or call is on, so AI Legion answers by notification instead of out of the speakers
(listener.PushToTalk). System listeners that are always on ("Hey Siri", Sound Recognition) do not count.
"""
import ctypes
import os
import struct


def _cc(s):
    return struct.unpack(">I", s.encode())[0]


class _Addr(ctypes.Structure):
    _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]


GLOBAL, SYSTEM = _cc("glob"), 1
SYSTEM_LISTENERS = {"com.apple.CoreSpeech", "com.apple.accessibility.heard", "com.apple.corespeechd"}
_ca = _cf = None


def _libs():
    global _ca, _cf
    if _ca is None:
        _ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        _cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        u32p = ctypes.POINTER(ctypes.c_uint32)
        _ca.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Addr), ctypes.c_uint32,
                                                       ctypes.c_void_p, u32p]
        _ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Addr), ctypes.c_uint32,
                                                   ctypes.c_void_p, u32p, ctypes.c_void_p]
        _cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        _cf.CFRelease.argtypes = [ctypes.c_void_p]
    return _ca, _cf


def _size(obj, sel, scope=GLOBAL):
    n = ctypes.c_uint32()
    st = _libs()[0].AudioObjectGetPropertyDataSize(obj, ctypes.byref(_Addr(sel, scope, 0)), 0, None, ctypes.byref(n))
    return n.value if st == 0 else 0


def _get(obj, sel, out, scope=GLOBAL):
    n = ctypes.c_uint32(ctypes.sizeof(out))
    return _libs()[0].AudioObjectGetPropertyData(obj, ctypes.byref(_Addr(sel, scope, 0)), 0, None, ctypes.byref(n),
                                                 ctypes.byref(out)) == 0


def _string(obj, sel):
    s = ctypes.c_void_p()
    if not _get(obj, sel, s) or not s.value:
        return ""
    buf = ctypes.create_string_buffer(512)
    _libs()[1].CFStringGetCString(s, buf, 512, 0x08000100)
    _libs()[1].CFRelease(s)
    return buf.value.decode("utf-8", "replace")


def recorders():
    """Bundle ids (or pids) of other processes capturing audio input; [] when none or CoreAudio cannot tell."""
    return _running("piri")


def players():
    """The same for processes playing audio (a meeting he is muted in still plays)."""
    return _running("piro")


def _running(sel):
    try:
        n = _size(SYSTEM, _cc("prs#")) // 4
        ids = (ctypes.c_uint32 * n)()
        if not n or not _get(SYSTEM, _cc("prs#"), ids):
            return []
        out = []
        for p in ids:
            pid, on = ctypes.c_int32(), ctypes.c_uint32()
            if _get(p, _cc(sel), on) and on.value and _get(p, _cc("ppid"), pid) and pid.value != os.getpid():
                who = _string(p, _cc("pbid")) or f"pid {pid.value}"
                if who not in SYSTEM_LISTENERS:
                    out.append(who)
        return out
    except OSError:
        return []


def mic_busy():
    return bool(recorders())
