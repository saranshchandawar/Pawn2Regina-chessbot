#!/usr/bin/env python3
"""
Peak memory of the bot process during real games (Windows), via the official referee.

The kit's validate.py can't measure memory on Windows, so this asks Windows for the
bot process's peak working set (RAM actually used) and peak private bytes (memory it
committed) after every move. The arena limit is 256 MB; we aim for < 150 MB.

  python tools/memtest.py                  # my_bot self-play, 1 s/move, 2 games
  python tools/memtest.py --time 1.0 --games 2 --vs level2
"""

import argparse
import ctypes
import random
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

from core.bot_runner import BotProcess  # noqa: E402
from core.positions import pick_positions  # noqa: E402
from core.referee import play_game  # noqa: E402


class PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]


kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
kernel32.Process32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]


def descendants(pid):
    """pid plus all its child processes (a venv's python.exe is a launcher that starts
    the real interpreter as a child, so the bot's memory lives in the child)."""
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    parent_of = {}
    try:
        e = PROCESSENTRY32()
        e.dwSize = ctypes.sizeof(e)
        ok = kernel32.Process32First(snap, ctypes.byref(e))
        while ok:
            parent_of[e.th32ProcessID] = e.th32ParentProcessID
            ok = kernel32.Process32Next(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(snap)
    family = {pid}
    grew = True
    while grew:
        new = {p for p, par in parent_of.items() if par in family} - family
        family |= new
        grew = bool(new)
    return family


def peak_mb(pid):
    h = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not h:
        return 0.0, 0.0
    try:
        c = PMC()
        c.cb = ctypes.sizeof(c)
        psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb)
        return c.PeakWorkingSetSize / 2 ** 20, c.PeakPagefileUsage / 2 ** 20
    finally:
        kernel32.CloseHandle(h)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", default=str(KIT / "my_bot"))
    ap.add_argument("--vs", default=None, help="opponent bot path (default: the same bot)")
    ap.add_argument("--time", type=float, default=1.0)
    ap.add_argument("--games", type=int, default=2)
    args = ap.parse_args()
    opp = args.vs or args.bot
    for pid in pick_positions(args.games, random.randrange(10 ** 9)):
        me = BotProcess(args.bot, name="me", stderr=subprocess.DEVNULL)
        other = BotProcess(opp, name="opp", stderr=subprocess.DEVNULL)
        peak = [0.0, 0.0]

        family = []

        def on_move(board, move, secs):
            if not family:
                family.extend(descendants(me.proc.pid))
            for p in family:                         # the largest process is the real interpreter
                ws, priv = peak_mb(p)
                peak[0], peak[1] = max(peak[0], ws), max(peak[1], priv)

        r = play_game(me, other, pid, args.time, on_move=on_move)
        print(f"position {pid}: {r.result} {r.reason}, {r.plies} plies: peak working set {peak[0]:.0f} MB, "
              f"peak private {peak[1]:.0f} MB")


if __name__ == "__main__":
    main()
