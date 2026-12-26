"""Limits for a server that strangers can reach, so one of them cannot fill it up."""
from __future__ import annotations

import os
import shutil
import threading
import time

SIGNUPS_PER_HOUR = 5        # new accounts from one network address, when anyone may sign up
MB = 1024 * 1024


class SignupRate:
    def __init__(self):
        self._times: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def take(self, caller: str) -> float | None:
        """Reserve one sign-up for this address; None when it has had its share for the hour."""
        now = time.time()
        with self._lock:
            recent = [t for t in self._times.get(caller, []) if now - t < 3600]
            self._times[caller] = recent
            if len(recent) >= SIGNUPS_PER_HOUR:
                return None
            recent.append(now)
            return now

    def give_back(self, caller: str, stamp: float) -> None:
        with self._lock:
            if stamp in self._times.get(caller, []):
                self._times[caller].remove(stamp)


def folder_bytes(folder: str) -> int:
    total = 0
    for base, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def storage_problem(settings, root: str, owner: str, incoming: int = 0, new_repo: bool = False) -> str | None:
    """Why this account may not store more, or None."""
    folder = os.path.join(root, owner)
    if new_repo:
        try:
            count = sum(os.path.isdir(os.path.join(folder, name)) for name in os.listdir(folder))
        except OSError:
            count = 0
        if count >= settings.account_repos:
            return f"one account can have {settings.account_repos} repositories on this server; delete one first"
    if folder_bytes(folder) + incoming > settings.account_mb * MB:
        return f"one account can store {settings.account_mb} MB on this server, and this would go over it"
    there = root
    while not os.path.exists(there) and os.path.dirname(there) != there:
        there = os.path.dirname(there)
    if shutil.disk_usage(there).free - incoming < settings.min_free_mb * MB:
        return "this server is low on disk space, so it is not taking new data"
    return None
