"""Prova o tamanho mínimo com uma foto de verdade, pelas funções do coletor (16/12/2026).

    python testar_minimo.py            baixa, filtra e põe no catálogo; o coletor ligado entrega
    python testar_minimo.py --enviar   também entrega agora, e registra no log do coletor

A foto é do Federal Reserve, em domínio público, com 1024x683: acima do mínimo
novo (1000x560) e abaixo do antigo (1200x800).
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
from pathlib import Path

import httpx

import coletor_chrome as cc
from reuters_images import MIN_HEIGHT, MIN_WIDTH, Candidata, validar_imagem

URL = "https://www.federalreserve.gov/photogallery/files/DSC_4310-pw.jpg"
PAUTA = "Christopher Waller"
FOTO = Candidata.model_construct(
    fonte="federalreserve", url_imagem=URL, url_download=URL, tipo_pagina="galeria",
    url_materia="https://www.federalreserve.gov/photogallery.htm", credito="Federal Reserve",
    titulo_materia="Governor Christopher Waller at the 2026 National College Fed Challenge Finals",
    legenda="On November 20, 2026, Governor Waller delivered welcoming remarks at the 2026 National College Fed Challenge Finals.",
)


def menor(dados: bytes) -> bytes:
    from PIL import Image

    saida = io.BytesIO()
    Image.open(io.BytesIO(dados)).convert("RGB").resize((990, 660)).save(saida, "JPEG", quality=95)
    return saida.getvalue()


def main() -> None:
    raiz = Path(os.environ["ACERVO_PATH"])
    r = httpx.get(URL, headers={"User-Agent": "eua.journal/1.0"}, timeout=60)
    r.raise_for_status()
    print(f"minimo {MIN_WIDTH}x{MIN_HEIGHT} | foto {validar_imagem(r.content)} | reduzida {validar_imagem(menor(r.content))}")
    catalogo = cc.Catalogo(raiz)
    salvou = asyncio.run(cc.processar_candidata(None, cc.PastaPauta(raiz, PAUTA), catalogo, FOTO, dados=r.content))
    print(f"FILTRO: {'passou' if salvou else 'nao salvou'} | hash {FOTO.hash_url}")
    if "--enviar" not in sys.argv:
        return
    segredo = cc.ler_segredo(cc.PADRAO_SEGREDO)
    cc.configurar_log(raiz, segredo)
    registro = next(x for x in catalogo.registros if x["hash_url"] == FOTO.hash_url)
    enviadas, recusadas = cc._carregar_set(raiz / "_enviadas.json"), cc._carregar_set(raiz / "_recusadas.json")
    with httpx.Client(timeout=120) as cliente:
        print("ENTREGA:", cc.enviar_registro(cliente, raiz, cc.SERVIDOR_PADRAO, segredo, registro, enviadas, recusadas, True))
    cc._salvar_set(raiz / "_enviadas.json", enviadas)


if __name__ == "__main__":
    main()
