"""Os vídeos da Reuters e da Bloomberg para os Reels do eua.journal (09/12/2026).

Decisão do dono: o vídeo vem do site, junto com o texto que o acompanha, e o
YouTube vira reserva. O servidor não abre esses sites; o Chrome de quem produz
o dia abre. Esta parte usa a mesma aba do coletor para ler a página de vídeos,
abrir os vídeos do dia e mandar para /api/admin/acervo-worker/videos o
endereço do HLS, a legenda com tempo e a transcrição da página.

Roda junto com as notícias (ao começar e a cada 3 horas). Falha aqui nunca
para a coleta de fotos.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx

PAGINAS = {
    "reuters": ["https://www.reuters.com/video/"],
    # A Bloomberg entra quando a propaganda costurada no começo do vídeo (Google
    # DAI, segmentos "dclk_video_ads") for cortada: hoje o HLS dela não baixa
    # limpo. O site abre e a lista sai; só o vídeo não.
    # "bloomberg": ["https://www.bloomberg.com/video"],
}
MAX_POR_SITE = 25  # 09/12/2026: 80% do dia é Reel de vídeo; 10 por dia rendia uns 4 na linha
PAUSA = (4.0, 8.0)
ENVIADOS = "_videos_enviados.json"
ID_REUTERS = re.compile(r"/video/watch/(idRW\d{4}(\d{2})(\d{2})(\d{4})RP\d)")
DATA_BLOOMBERG = re.compile(r"/news/videos/(\d{4})-(\d{2})-(\d{2})/")
PLAYLIST_REUTERS = re.compile(r"https://ajo\.prod\.reuters\.tv/v3/playlist/(\d+)/master\.m3u8")


def _data_do_link(url: str) -> Optional[datetime]:
    m = ID_REUTERS.search(url)
    if m:
        dia, mes, ano = int(m.group(2)), int(m.group(3)), int(m.group(4))
    else:
        m = DATA_BLOOMBERG.search(url)
        if not m:
            return None
        ano, mes, dia = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime(ano, mes, dia, tzinfo=timezone.utc)
    except ValueError:
        return None


def videos_do_dia(site: str, urls: list[str], agora: Optional[datetime] = None) -> list[str]:
    """Páginas de vídeo com a data de hoje ou de ontem no endereço, sem repetir."""
    agora = agora or datetime.now(timezone.utc)
    desde = (agora - timedelta(days=1)).date()
    saida: list[str] = []
    for u in urls:
        limpo = u.split("?")[0].split("#")[0]
        if site == "reuters" and not ID_REUTERS.search(limpo):
            continue
        if site == "bloomberg" and not DATA_BLOOMBERG.search(limpo):
            continue
        d = _data_do_link(limpo)
        if d and d.date() >= desde and limpo not in saida:
            saida.append(limpo)
    return saida


def legenda_da_reuters(m3u8: str) -> Optional[str]:
    m = PLAYLIST_REUTERS.search(m3u8 or "")
    return f"https://ajo.prod.reuters.tv/v3/caption/en_US/{m.group(1)}" if m else None


def _segundos(iso: str) -> Optional[float]:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", iso or "")
    if not m or not any(m.groups()):
        return None
    h, mi, s = (float(x) if x else 0.0 for x in m.groups())
    return round(h * 3600 + mi * 60 + s, 1)


def _carregar(caminho: Path) -> set[str]:
    try:
        return set(json.loads(caminho.read_text()))
    except Exception:
        return set()


async def _dados_da_pagina(page) -> dict:
    return await page.evaluate(
        """() => {
            const meta = (n) => (document.querySelector(`meta[name="${n}"], meta[property="${n}"]`) || {}).content || '';
            let video = null;
            for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
                try {
                    const j = JSON.parse(s.textContent);
                    const lista = Array.isArray(j) ? j : (j['@graph'] || [j]);
                    for (const x of lista) if (x && x['@type'] === 'VideoObject') { video = x; break; }
                } catch (e) {}
                if (video) break;
            }
            const v = video || {};
            const tag = document.querySelector('video');
            return {
                titulo: v.name || meta('og:title') || document.title,
                descricao: v.description || meta('og:description') || meta('description'),
                publicado_em: v.uploadDate || meta('article:published_time') || '',
                duracao: v.duration || '',
                transcricao: v.transcript || '',
                conteudo: v.contentUrl || (tag && (tag.currentSrc || tag.src)) || '',
            };
        }"""
    )


async def _abrir_video(page, abrir, url: str) -> tuple[Optional[dict], list[str]]:
    midia: list[str] = []

    def ouvir(req):
        u = req.url
        if (".m3u8" in u or ".mp4" in u) and "videoplayback" not in u and "ping" not in u:
            midia.append(u)

    page.on("request", ouvir)
    try:
        html = await abrir(page, url)
        if html is None:
            return None, midia
        await page.wait_for_timeout(4000)
        if not midia:
            try:
                await page.click("video", timeout=3000)
            except Exception:
                pass
            await page.wait_for_timeout(5000)
        return await _dados_da_pagina(page), midia
    finally:
        page.remove_listener("request", ouvir)


def _escolher_video(site: str, dados: dict, midia: list[str]) -> Optional[str]:
    if site == "reuters":
        mestre = next((u for u in midia if PLAYLIST_REUTERS.search(u)), None)
        if mestre:
            return PLAYLIST_REUTERS.search(mestre).group(0)
    conteudo = dados.get("conteudo") or ""
    if conteudo.startswith("https://") and (".m3u8" in conteudo or ".mp4" in conteudo):
        return conteudo
    return next((u for u in midia if "master" in u and ".m3u8" in u), None) or next((u for u in midia if ".m3u8" in u or ".mp4" in u), None)


async def coletar_videos(page, abrir, raiz: Path, servidor: str, segredo: str) -> int:
    """Lê a página de vídeos de cada site, abre os do dia e envia. Devolve quantos o servidor gravou."""
    estado = raiz / ENVIADOS
    enviados = _carregar(estado)
    itens: list[dict] = []
    for site, paginas in PAGINAS.items():
        links: list[str] = []
        for pagina in paginas:
            html = await abrir(page, pagina)
            if html is None:
                print(f"[videos] não abriu {pagina} (bloqueio ou verificação de robô: resolva no Chrome e peça de novo)")
                continue
            hrefs = await page.evaluate("() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)")
            links += [u for u in videos_do_dia(site, hrefs) if u not in enviados and u not in links]
        for url in links[:MAX_POR_SITE]:
            await asyncio.sleep(random.uniform(*PAUSA))
            dados, midia = await _abrir_video(page, abrir, url)
            if not dados:
                continue
            video = _escolher_video(site, dados, midia)
            if not video:
                print(f"  [videos] {site}: sem endereço de vídeo em {url}")
                continue
            itens.append({
                "site": site,
                "url": url,
                "titulo": dados.get("titulo", ""),
                "descricao": dados.get("descricao", ""),
                "publicado_em": dados.get("publicado_em", ""),
                "video_url": video,
                "legenda_vtt": legenda_da_reuters(video) if site == "reuters" else None,
                "transcricao": dados.get("transcricao", ""),
                "segundos": _segundos(dados.get("duracao", "")),
            })
            print(f"  [videos] {site}: {dados.get('titulo', '')[:80]!r}")

    if not itens:
        print("[videos] nada novo nos sites")
        return 0
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
        resp = client.post(
            f"{servidor.rstrip('/')}/api/admin/acervo-worker/videos",
            headers={"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()},
            json={"itens": itens},
        )
        resp.raise_for_status()
        corpo = resp.json()
    enviados.update(it["url"] for it in itens)
    estado.write_text(json.dumps(sorted(enviados)[-500:]))
    print(f"[videos] enviados {len(itens)}, gravados {corpo.get('gravados')}, já existiam {corpo.get('ja_existiam')}, recusados {len(corpo.get('recusados') or [])}")
    return int(corpo.get("gravados") or 0)
