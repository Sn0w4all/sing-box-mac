#!/usr/bin/env python3
"""Serialize user-facing changes to the local proxy stack."""
import fcntl
import os
from pathlib import Path
import sys


def main():
    if len(sys.argv) < 2:
        raise SystemExit("Укажи команду для запуска под блокировкой.")
    directory = Path.home() / ".config/claude-vps"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(directory / ".operation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    os.set_inheritable(lock, True)
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
