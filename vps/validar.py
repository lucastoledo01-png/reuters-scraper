"""Confere cada fonte uma vez, devagar, sem mandar nada para a plataforma.

    python vps/validar.py ap cnbc cspan
    python vps/validar.py reuters            uma seção, uma matéria e as fotos dela
    python vps/validar.py reuters --url URL  uma matéria escolhida, para comparar com o Mac
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.async_api import async_playwright

import ap_cnbc
import coletor_chrome as cc
import cspan
import noticias_reuters
import videos_site
from coletor_vps import Abas, Diario, abrir, ligar_a_guarda, novo_acervo
from fontes import Guarda

LINKS = "() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)"


async def video(page, guarda, site: str) -> str:
    async def ab(pg, url, ao_captcha=None):
        return await abrir(guarda, pg, url)

    if await ab(page, videos_site.PAGINAS[site][0]) is None:
        return "a página de vídeos não abriu"
    links = videos_site.videos_do_dia(site, await page.evaluate(LINKS))
    if not links:
        return "abriu, e não há vídeo do dia na página"
    dados, midia = await videos_site._abrir_video(page, ab, links[0])
    if not dados:
        return f"{len(links)} vídeos na lista; o primeiro não abriu"
    titulo = (dados.get("titulo") or "")[:60]
    if site == "cspan":
        clip = await cspan.baixar_clip(page, dados["conteudo"])
        return f"{len(links)} vídeos; baixou {titulo!r}: {len(clip['video']) // 1024} KB, {clip['altura']}p, legenda {'sim' if clip['legenda'] else 'não'}"
    if site == "ap":
        endereco = dados.get("conteudo") if ap_cnbc.ID_JW.match(dados.get("conteudo") or "") else None
    elif site == "cnbc":
        endereco = ap_cnbc.video_da_cnbc(await page.content(), dados.get("conteudo") or "")
    else:
        endereco = videos_site._escolher_video(site, dados, midia)
    if not endereco:
        return f"{len(links)} vídeos; {titulo!r} sem endereço de vídeo"
    import httpx

    r = httpx.get(endereco, headers={"Range": "bytes=0-99999"}, timeout=30, follow_redirects=True)
    return f"{len(links)} vídeos; {titulo!r}: o arquivo respondeu {r.status_code}, {len(r.content)} bytes"


async def reuters(page, guarda, raiz: Path, url: str | None) -> str:
    if not url:
        if await abrir(guarda, page, noticias_reuters.SECOES[1]) is None:
            return "a seção não abriu"
        materias = noticias_reuters.links_do_dia(await page.evaluate(LINKS))
        if not materias:
            return "a seção abriu, sem matéria do dia"
        url = materias[0]
        await asyncio.sleep(8)
    html = await abrir(guarda, page, url)
    if html is None:
        return f"a matéria não abriu: {url}"
    texto = await noticias_reuters._materia(page)
    cands, titulo, _ = cc.extrair_imagens_pagina(html, url, "validacao")
    print(f"matéria {url}\n  {titulo[:90]!r}, {len(texto.get('texto', ''))} caracteres, {len(cands)} imagem(ns)")
    acervo, pasta, n = novo_acervo(raiz), cc.PastaPauta(raiz, "validacao"), 0
    for cand in cands[:3]:
        dados = await cc.baixar_bytes_chrome(page, cand.url_download, referer=url)
        if dados and await cc.processar_candidata(None, pasta, acervo["catalogo"], cand, dados=dados):
            n += 1
            r = acervo["catalogo"].registros[-1]
            print(f"  foto {r.get('largura')}x{r.get('altura')} {len(dados) // 1024} KB hash {r['hash_url'][:12]} {r.get('credito', '')[:40]}")
    return f"{n} foto(s) baixada(s) de {len(cands)}"


async def main() -> None:
    args = sys.argv[1:]
    url = args[args.index("--url") + 1] if "--url" in args else None
    sites = [a for a in args if a in ("ap", "cnbc", "cspan", "reuters", "reuters_videos")]
    raiz = Path(tempfile.mkdtemp(prefix="validar-"))
    os.environ["ACERVO_PATH"] = str(raiz)
    guarda = Guarda(raiz, lambda t: print("aviso:", t), Diario(raiz))
    ligar_a_guarda(guarda)
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(os.environ.get("COLETOR_CDP", "http://127.0.0.1:9333"))
        abas = Abas(browser.contexts[0])
        for site in sites:
            fonte = site.split("_")[0]
            page = await abas.pegar(fonte)
            try:
                r = await (reuters(page, guarda, raiz, url) if site == "reuters" else video(page, guarda, fonte))
            except Exception as exc:
                r = f"falhou: {type(exc).__name__}: {str(exc)[:200]}"
            print(f"RESULTADO {site}: {r}", flush=True)
            await abas.fechar(fonte, guarda)


if __name__ == "__main__":
    asyncio.run(main())
