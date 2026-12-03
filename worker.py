"""Processa as pautas do acervo periodicamente, retomando o progresso salvo."""

import asyncio
import os
import shutil
import time
from pathlib import Path

from reuters_images import run_images


def main() -> None:
    raiz = Path(os.environ.get("ACERVO_PATH") or "/Volumes/Lucas HD2/BIMG/reuter")
    arquivo = raiz / "queries.txt"
    intervalo = int(os.environ.get("INTERVALO_SEGUNDOS") or "60")
    if intervalo < 1:
        raise ValueError("INTERVALO_SEGUNDOS deve ser positivo")
    if not raiz.is_dir():
        raise RuntimeError(f"Diretório do acervo ausente: {raiz}")
    if not arquivo.exists():
        shutil.copyfile(Path(__file__).with_name("queries.txt"), arquivo)
        print(f"[worker] queries.txt inicial criado em {arquivo}", flush=True)
    print(f"[worker] acervo={raiz} intervalo={intervalo}s", flush=True)
    while True:
        try:
            codigo = asyncio.run(run_images(arquivo, headless=True, fonte="reuters"))
            print(f"[worker] ciclo encerrado, código={codigo}", flush=True)
        except Exception as exc:
            print(f"[worker] falha no ciclo: {exc!r}", flush=True)
        time.sleep(intervalo)


if __name__ == "__main__":
    main()
