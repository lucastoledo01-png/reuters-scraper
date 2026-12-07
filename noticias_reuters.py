"""As notícias da Reuters para a triagem do eua.journal (07/12/2026).

O servidor do eua.journal não abre a Reuters (401, sem RSS), e o dono quer a
Reuters na frente de todas as fontes. O coletor já tem o Chrome de quem
produz o dia aberto na Reuters para buscar fotos; esta parte usa a mesma aba
para ler as seções de EUA, negócios e mercados, abrir as matérias do dia e
mandar título, resumo e texto para /api/admin/acervo-worker/noticias.

Roda uma vez quando o coletor começa e de novo a cada INTERVALO_S enquanto ele
estiver aberto. Falha aqui nunca para a coleta de fotos.
"""
from __future__ import annotations

import json
import random
import re
import socket
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

import httpx

SECOES = [
    "https://www.reuters.com/world/us/",
    "https://www.reuters.com/business/",
    "https://www.reuters.com/markets/us/",
]
MAX_MATERIAS = 15
INTERVALO_S = 3 * 60 * 60
PAUSA_ENTRE_MATERIAS = (4.0, 9.0)
DATA_NO_CAMINHO = re.compile(r"-(\d{4})-(\d{2})-(\d{2})/?$")

AbrirPagina = Callable[..., Awaitable[Optional[str]]]

# Arquivos na pasta local que o conector do Claude Desktop lê e escreve.
PEDIDO = "_ler_noticias_agora"
ESTADO = "_noticias_estado.json"
PID = "_coletor_fila.pid"


def gravar_estado(raiz: Path, **campos) -> None:
    campos["quando"] = datetime.now(timezone.utc).isoformat()
    (raiz / ESTADO).write_text(json.dumps(campos, ensure_ascii=False))


def pedido_pendente(raiz: Path) -> bool:
    """O conector pediu uma leitura agora; o pedido é consumido aqui."""
    arquivo = raiz / PEDIDO
    if not arquivo.exists():
        return False
    try:
        arquivo.unlink()
    except OSError:
        pass
    return True


def _data_do_link(url: str) -> Optional[datetime]:
    m = DATA_NO_CAMINHO.search(url.split("?")[0])
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
    except ValueError:
        return None


def links_do_dia(urls: list[str], agora: Optional[datetime] = None) -> list[str]:
    """Matérias com a data de hoje ou de ontem no caminho, sem repetir."""
    agora = agora or datetime.now(timezone.utc)
    desde = (agora - timedelta(days=1)).date()
    saida: list[str] = []
    for u in urls:
        if not u.startswith("https://www.reuters.com/"):
            continue
        limpo = u.split("?")[0].split("#")[0]
        d = _data_do_link(limpo)
        if d and d.date() >= desde and limpo not in saida:
            saida.append(limpo)
    return saida


def _carregar(caminho: Path) -> set[str]:
    try:
        return set(json.loads(caminho.read_text()))
    except Exception:
        return set()


def _salvar(caminho: Path, valores: set[str]) -> None:
    # Guarda só as últimas 500, que cobrem bem mais de dois dias.
    caminho.write_text(json.dumps(sorted(valores)[-500:]))


async def _links_da_pagina(page) -> list[str]:
    return await page.evaluate("() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)")


async def _materia(page) -> dict:
    return await page.evaluate(
        """() => {
            const meta = (n) => (document.querySelector(`meta[name="${n}"], meta[property="${n}"]`) || {}).content || '';
            let ps = Array.from(document.querySelectorAll('[data-testid^="paragraph-"]'));
            if (!ps.length) ps = Array.from(document.querySelectorAll('article p'));
            const h1 = document.querySelector('h1');
            return {
                title: (h1 && h1.innerText) || meta('og:title'),
                summary: meta('og:description') || meta('description'),
                published_at: meta('article:published_time'),
                texto: ps.map(p => p.innerText.trim()).filter(Boolean).join('\\n\\n'),
            };
        }"""
    )


async def coletar_noticias(page, abrir: AbrirPagina, raiz: Path, servidor: str, segredo: str) -> int:
    """Lê as seções, abre as matérias novas e envia. Devolve quantas o servidor gravou."""
    gravar_estado(raiz, estado="lendo")
    try:
        gravadas, enviadas_agora = await _coletar(page, abrir, raiz, servidor, segredo)
    except Exception as exc:
        gravar_estado(raiz, estado="erro", motivo=f"{type(exc).__name__}: {exc}"[:300])
        raise
    gravar_estado(raiz, estado="pronto", enviadas=enviadas_agora, gravadas=gravadas)
    return gravadas


async def _coletar(page, abrir: AbrirPagina, raiz: Path, servidor: str, segredo: str) -> tuple[int, int]:
    estado = raiz / "_noticias_enviadas.json"
    enviadas = _carregar(estado)
    por_secao: list[list[str]] = []
    vistas: set[str] = set(enviadas)
    for secao in SECOES:
        html = await abrir(page, secao)
        if html is None:
            print(f"[noticias] não abriu {secao}")
            continue
        novas = [u for u in links_do_dia(await _links_da_pagina(page)) if u not in vistas]
        vistas.update(novas)
        por_secao.append(novas)
    # Uma de cada seção por vez, para EUA não ocupar as 15 vagas sozinha.
    candidatas: list[str] = []
    for i in range(max((len(l) for l in por_secao), default=0)):
        candidatas.extend(l[i] for l in por_secao if i < len(l))

    itens: list[dict] = []
    for url in candidatas[:MAX_MATERIAS]:
        await asyncio.sleep(random.uniform(*PAUSA_ENTRE_MATERIAS))
        html = await abrir(page, url)
        if html is None:
            continue
        dados = await _materia(page)
        if not dados.get("published_at"):
            d = _data_do_link(url)
            dados["published_at"] = (d + timedelta(hours=12)).isoformat() if d else ""
        dados["url"] = url
        itens.append(dados)
        print(f"  [noticias] {dados.get('title', '')[:80]!r} ({len(dados.get('texto', ''))} caracteres)")

    if not itens:
        print("[noticias] nada novo na Reuters")
        return 0, 0

    # O servidor confere a janela de 45 dias antes de gravar e leva um minuto ou mais.
    with httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0)) as client:
        resp = client.post(
            f"{servidor.rstrip('/')}/api/admin/acervo-worker/noticias",
            headers={"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()},
            json={"itens": itens},
        )
        resp.raise_for_status()
        corpo = resp.json()
    for it in itens:
        enviadas.add(it["url"])
    _salvar(estado, enviadas)
    print(f"[noticias] enviadas {len(itens)}, gravadas {corpo.get('gravadas')}, já existiam {corpo.get('ja_existiam')}, recusadas {len(corpo.get('recusadas') or [])}")
    return int(corpo.get("gravadas") or 0), len(itens)
