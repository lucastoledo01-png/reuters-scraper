"""Trava exclusiva de arquivo para processos no Windows e em sistemas POSIX."""

from contextlib import contextmanager
from pathlib import Path
import sys
from typing import Iterator


@contextmanager
def trava_exclusiva(caminho: Path) -> Iterator[None]:
    with caminho.open("a+b") as arquivo:
        if sys.platform == "win32":
            import msvcrt

            arquivo.seek(0, 2)
            if arquivo.tell() == 0:
                arquivo.write(b"\0")
                arquivo.flush()
            arquivo.seek(0)
            msvcrt.locking(arquivo.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                arquivo.seek(0)
                msvcrt.locking(arquivo.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(arquivo, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(arquivo, fcntl.LOCK_UN)
