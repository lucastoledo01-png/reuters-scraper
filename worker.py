"""Processa as pautas do acervo periodicamente, retomando o progresso salvo."""

import asyncio
import os
import shutil
import time
import threading
from pathlib import Path

import diagnostico

diagnostico.espelhar_saida()

from reuters_images import run_images
from apify_reuters import run_apify
from acervo_api import criar_servidor
from teste_de_rede import testar_rede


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
    token = os.environ.get("ACERVO_API_TOKEN", "")
    if token:
        servidor = criar_servidor(raiz, token, int(os.environ.get("ACERVO_API_PORT", "80")))
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        print(f"[worker] API interna ativa (versao {diagnostico.VERSAO})", flush=True)
    else:
        print("[worker] API desativada: ACERVO_API_TOKEN ausente", flush=True)
    print(f"[worker] acervo={raiz} intervalo={intervalo}s", flush=True)
    try:
        testar_rede()
    except Exception as exc:
        print(f"[rede] teste nao rodou: {exc!r}", flush=True)
    while True:
        try:
            # Desde 03/12/2026 o Apify é o nível 3, chamado pelo Claude na hora (POST /apify).
            # O laço automático só roda com APIFY_AUTOMATICO=1.
            if os.environ.get("APIFY_AUTOMATICO") == "1":
                novas = asyncio.run(run_apify(arquivo, raiz))
                print(f"[worker] apify: {novas} foto(s) nova(s)", flush=True)
            # A coleta direta no reuters.com esbarra no DataDome pela VPS; so com COLETA_DIRETA=1.
            if os.environ.get("COLETA_DIRETA") == "1":
                codigo = asyncio.run(run_images(arquivo, headless=True, fonte="reuters"))
                print(f"[worker] ciclo direto encerrado, código={codigo}", flush=True)
        except Exception as exc:
            print(f"[worker] falha no ciclo: {exc!r}", flush=True)
        time.sleep(intervalo)


if __name__ == "__main__":
    main()
