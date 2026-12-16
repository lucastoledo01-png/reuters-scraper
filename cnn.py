"""Os vídeos da CNN para os Reels (16/12/2026, pedido do dono).

A CNN publica a lista das notícias dos últimos dois dias em sitemap/news.xml, com
os vídeos junto, e a página de cada vídeo declara o MP4 em 1080p e a legenda com
tempo. Tudo responde ao agente declarado, dentro do robots.txt e também da VPS,
então aqui não há Chrome nem perfil. Recusa encerra a rodada, sem insistir.
"""
from __future__ import annotations

import html
import json
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx

from videos_site import ENVIADOS, _carregar, _segundos

AGENTE = "eua.journal/1.0"
LISTA = "https://www.cnn.com/sitemap/news.xml"
POR_RODADA = 10
HORAS = 24
MAXIMO_S = 600  # Entrevista inteira: o worker só baixa o começo, e o trecho bom raramente está lá.


def videos_da_lista(xml: str, agora: Optional[datetime] = None) -> list[str]:
    """Páginas de vídeo das últimas 24 horas, a mais nova primeiro."""
    agora = agora or datetime.now(timezone.utc)
    achados: list[tuple[datetime, str]] = []
    for bloco in re.findall(r"<url>(.*?)</url>", xml, re.S):
        url = re.search(r"<loc>\s*(https://www\.cnn\.com/20\d\d/\d\d/\d\d/[^<\s]*/video/[^<\s]+)\s*</loc>", bloco)
        data = re.search(r"<news:publication_date>\s*([^<\s]+)\s*</news:publication_date>", bloco)
        if not url or not data:
            continue
        try:
            d = datetime.fromisoformat(data.group(1).replace("Z", "+00:00"))
        except ValueError:
            continue
        if d.tzinfo and d >= agora - timedelta(hours=HORAS):
            achados.append((d, html.unescape(url.group(1))))
    return list(dict.fromkeys(u for _, u in sorted(achados, reverse=True)))


def item_da_pagina(url: str, pagina: str) -> Optional[dict]:
    """O item para /videos, ou None quando a página não declara um MP4."""
    for bloco in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", pagina, re.S):
        try:
            dados = json.loads(bloco)
        except ValueError:
            continue
        for d in dados if isinstance(dados, list) else [dados]:
            if not isinstance(d, dict) or d.get("@type") != "VideoObject":
                continue
            video = str(d.get("contentUrl") or "")
            if not re.match(r"https://[^\s]+\.mp4$", video):
                continue
            legenda = re.search(r"https://[^\"\s\\]+\.vtt", json.dumps(d))
            return {
                "site": "cnn", "url": url,
                "titulo": html.unescape(str(d.get("name") or d.get("headline") or "")).strip(),
                "descricao": html.unescape(str(d.get("description") or "")).strip(),
                "publicado_em": str(d.get("uploadDate") or ""),
                "video_url": video, "legenda_vtt": legenda.group(0) if legenda else None,
                "legenda_texto": "", "transcricao": "", "segundos": _segundos(str(d.get("duration") or "")),
            }
    return None


def coletar(raiz: Path, servidor: str, segredo: str, enviar: bool = True, pausa_s: float = 4.0) -> int:
    """Lê a lista, abre até dez vídeos novos e envia. Devolve quantos a plataforma gravou."""
    estado = raiz / ENVIADOS
    enviados = _carregar(estado)
    itens: list[dict] = []
    with httpx.Client(headers={"User-Agent": AGENTE}, timeout=30, follow_redirects=True) as c:
        lista = c.get(LISTA)
        lista.raise_for_status()
        novos = [u for u in videos_da_lista(lista.text) if u not in enviados]
        for url in novos[:POR_RODADA]:
            time.sleep(pausa_s)
            r = c.get(url)
            if r.status_code in (401, 403, 429):
                print(f"[cnn] recusou ({r.status_code}): paro esta rodada", flush=True)
                break
            item = item_da_pagina(url, r.text) if r.status_code == 200 else None
            if item and item["titulo"] and (item["segundos"] or 0) <= MAXIMO_S:
                itens.append(item)
                print(f"  [cnn] {item['titulo'][:80]!r} ({item['segundos']} s, legenda {'sim' if item['legenda_vtt'] else 'não'})", flush=True)
            else:
                enviados.add(url)  # Sem MP4 declarado, ou comprido demais: não volta na próxima rodada.
    gravados = 0
    if itens and enviar:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0)) as c:
            r = c.post(f"{servidor.rstrip('/')}/api/admin/acervo-worker/videos",
                       headers={"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()}, json={"itens": itens})
            r.raise_for_status()
            corpo = r.json()
        recusados = corpo.get("recusados") or []
        gravados = int(corpo.get("gravados") or 0)
        enviados.update({i["url"] for i in itens} - {str(x.get("url")) for x in recusados})
        print(f"[cnn] enviados {len(itens)}, gravados {gravados}, já existiam {corpo.get('ja_existiam')}, recusados {recusados[:2]}", flush=True)
    if enviar:
        estado.write_text(json.dumps(sorted(enviados)[-500:]))
    return gravados
