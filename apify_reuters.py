"""Coleta das fotos da Reuters pelo Apify (03/12/2026).

A Reuters (DataDome) bloqueia o IP da VPS, então a descoberta das matérias sai
pelo Actor `piotrv1001/reuters-news-scraper`, que busca por palavra-chave e
devolve a foto principal de cada matéria (`thumbnailUrl`). O arquivo da foto
fica no CDN da Arc (cloudfront), fora do reuters.com, e baixa direto da VPS no
tamanho original (3500 a 5500 px medidos).

Custo: US$ 0,015 por item devolvido. O teto diário (`APIFY_ITENS_POR_DIA`,
padrão 10) mantém o uso dentro do crédito grátis de US$ 5 por mês.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from reuters_images import (
    Candidata, Catalogo, PastaPauta, _ascii, _credito_da_legenda, _gravar_json, _ler_json,
    ler_queries, palavras_pauta, processar_candidata,
)


def foto_e_da_pauta(pauta: str, legenda: str, titulo: str) -> bool:
    """A busca da Reuters devolve matéria que cita o termo de passagem (03/12/2026:
    "Formula 1" trouxe a foto do Make America Healthy Again). A foto só entra se a
    LEGENDA dela, ou o título da matéria, trouxer todas as palavras da pauta."""
    palavras = palavras_pauta(pauta)
    if not palavras:
        return True
    texto = _ascii(f"{legenda} {titulo}").lower()
    return all(re.search(rf"\b{re.escape(p)}", texto) for p in palavras)

ACTOR = os.environ.get("APIFY_ACTOR") or "piotrv1001~reuters-news-scraper"
ESTADO = "_apify.json"


def _hoje() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class SemCredito(RuntimeError):
    """O Apify recusou por cota ou pagamento: para o ciclo, o banco segue como reserva."""


async def _buscar(token: str, pauta: str, quantos: int) -> list[dict] | None:
    url = f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items?memory=512&timeout=240"
    corpo = {"searchQueries": [pauta], "categoryUrls": [], "maxItems": quantos, "includeContent": False}
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=20.0)) as c:
        r = await c.post(url, json=corpo, headers={"Authorization": f"Bearer {token}"})
    if r.status_code in (402, 403):
        raise SemCredito(f"HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code not in (200, 201):
        print(f"  [apify] HTTP {r.status_code}: {r.text[:200]} (pauta fica para o próximo ciclo)")
        return None
    dados = r.json()
    return dados if isinstance(dados, list) else []


async def run_apify(queries_file: Path, raiz: Path) -> int:
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token:
        print("[apify] APIFY_TOKEN ausente: coleta pelo Apify desligada")
        return 0
    por_pauta = max(1, int(os.environ.get("APIFY_ITENS_POR_PAUTA") or "3"))
    por_dia = max(0, int(os.environ.get("APIFY_ITENS_POR_DIA") or "10"))

    estado_path = raiz / ESTADO
    estado = _ler_json(estado_path, {"dia": "", "itens": 0, "pautas": {}})
    if estado.get("dia") != _hoje():
        estado["dia"], estado["itens"] = _hoje(), 0

    # A pauta mais nova primeiro: é a que a produção do dia está esperando.
    pautas = [p for p in reversed(ler_queries(queries_file)) if p not in estado["pautas"]]
    catalogo = Catalogo(raiz)
    print(f"[apify] {len(pautas)} pauta(s) nova(s) | gasto hoje {estado['itens']}/{por_dia} item(ns)")
    novas_total = 0
    async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60.0)) as cliente:
        for pauta in pautas:
            resta = por_dia - estado["itens"]
            if resta <= 0:
                print("[apify] teto diário atingido; o resto fica para amanhã")
                break
            quantos = min(por_pauta, resta)
            print(f"\n=== [apify] {pauta}")
            try:
                itens = await _buscar(token, pauta, quantos)
            except SemCredito as exc:
                print(f"[apify] SEM CRÉDITO, coleta parada; a produção usa o banco como reserva. {exc}")
                break
            if itens is None:
                continue
            estado["itens"] += len(itens)
            estado["pautas"][pauta] = {"quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       "itens": len(itens)}
            _gravar_json(estado_path, estado)
            pasta = PastaPauta(raiz, pauta)
            for item in itens:
                foto = item.get("thumbnailUrl")
                if not foto or not item.get("url"):
                    continue
                legenda = item.get("thumbnailCaption") or ""
                if not foto_e_da_pauta(pauta, legenda, item.get("title") or ""):
                    print(f"    [FORA DA PAUTA] {(item.get('title') or '')[:80]}")
                    continue
                cand = Candidata(
                    fonte="reuters", url_imagem=foto, url_download=foto, url_materia=item["url"],
                    titulo_materia=item.get("title"), legenda=legenda,
                    credito=_credito_da_legenda(legenda) or "Reuters", tipo_pagina="materia",
                )
                if await processar_candidata(cliente, pasta, catalogo, cand):
                    novas_total += 1
            print(f"  ✔ {pasta.salvas_agora} foto(s) nova(s) de {len(itens)} matéria(s)")
    print(f"[apify] ciclo: {novas_total} foto(s) nova(s) | catálogo: {len(catalogo.registros)}")
    return novas_total


async def apify_sob_demanda(raiz: Path, termo: str, quantos: int = 3) -> dict:
    """Nível 3 dos quatro (03/12/2026): o Claude chama quando o coletor e o banco
    falharam. Busca, grava no catálogo e devolve as fotos da pauta. Respeita o
    teto diário de APIFY_ITENS_POR_DIA."""
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token:
        return {"ok": False, "motivo": "APIFY_TOKEN ausente no worker", "imagens": []}
    por_dia = max(0, int(os.environ.get("APIFY_ITENS_POR_DIA") or "10"))
    estado_path = raiz / ESTADO
    estado = _ler_json(estado_path, {"dia": "", "itens": 0, "pautas": {}})
    if estado.get("dia") != _hoje():
        estado["dia"], estado["itens"] = _hoje(), 0
    resta = por_dia - estado["itens"]
    if resta <= 0:
        return {"ok": False, "motivo": f"teto diário do Apify atingido ({por_dia} itens)", "imagens": []}
    quantos = max(1, min(quantos, resta, 6))
    try:
        itens = await _buscar(token, termo, quantos)
    except SemCredito as exc:
        return {"ok": False, "motivo": f"Apify sem crédito: {exc}", "imagens": []}
    if itens is None:
        return {"ok": False, "motivo": "Apify falhou nesta chamada", "imagens": []}
    estado["itens"] += len(itens)
    estado["pautas"][termo] = {"quando": datetime.now(timezone.utc).isoformat(timespec="seconds"), "itens": len(itens)}
    _gravar_json(estado_path, estado)
    catalogo = Catalogo(raiz)
    pasta = PastaPauta(raiz, termo)
    hashes: list[str] = []
    async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60.0)) as cliente:
        for item in itens:
            foto = item.get("thumbnailUrl")
            if not foto or not item.get("url"):
                continue
            legenda = item.get("thumbnailCaption") or ""
            if not foto_e_da_pauta(termo, legenda, item.get("title") or ""):
                continue
            cand = Candidata(
                fonte="reuters", url_imagem=foto, url_download=foto, url_materia=item["url"],
                titulo_materia=item.get("title"), legenda=legenda,
                credito=_credito_da_legenda(legenda) or "Reuters", tipo_pagina="materia",
            )
            await processar_candidata(cliente, pasta, catalogo, cand)
            if catalogo.ja_baixada(cand.hash_url):
                hashes.append(cand.hash_url)
    registros = [r for r in Catalogo(raiz).registros if r.get("hash_url") in hashes]
    return {"ok": True, "motivo": None, "gasto_hoje": estado["itens"], "teto": por_dia, "imagens": registros}
