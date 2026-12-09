"""Os vídeos da Reuters, C-SPAN, AP e CNBC para os Reels do eua.journal (09/12/2026).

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

import ap_cnbc
import cspan
from urllib.parse import urljoin

PAGINAS = {
    "reuters": ["https://www.reuters.com/video/"],
    # A Bloomberg costura a propaganda no HLS do Google DAI (dai.google.com),
    # mas o player pede antes o ORIGINAL, sem propaganda, no CDN dela
    # (bbgvod-...akamaized.net/.../index.m3u8). É esse que vai (09/12/2026).
    # Desligada por decisão do dono (09/12/2026): o vídeo da Bloomberg é TV de
    # estúdio, quase sempre analista que o público não conhece. A Bloomberg
    # continua como fonte de PAUTA. O código do original sem propaganda fica
    # para religar.
    # "bloomberg": ["https://www.bloomberg.com/video"],
    # C-SPAN (09/12/2026, decisão do dono): os clips curtos do dia, de
    # coletivas, discursos e audiências. O vídeo é baixado pelo Chrome e sobe
    # como arquivo (`cspan.py`).
    "cspan": ["https://www.c-span.org/"],
    # AP e CNBC (09/12/2026, decisão do dono): segunda agência generalista e
    # tecnologia, CEOs e mercado. Vídeo em endereço público (`ap_cnbc.py`).
    "ap": ["https://apnews.com/video"],
    "cnbc": ["https://www.cnbc.com/video/"],
}
ORIGINAL_BLOOMBERG = re.compile(r"https://bbgvod[^\s\"']*?akamaized\.net/[^\s\"']*?\.m3u8")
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
        if site == "ap":
            # O endereço da AP não tem data: ela é conferida na página (`uploadDate`).
            m = ap_cnbc.LINK_AP.match(limpo)
            if m and m.group(0) not in saida:
                saida.append(m.group(0))
            continue
        if site == "cnbc":
            m = ap_cnbc.LINK_CNBC.match(limpo)
            if m and limpo not in saida:
                try:
                    d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
                except ValueError:
                    continue
                if d.date() >= desde:
                    saida.append(limpo)
            continue
        if site == "cspan":
            # O endereço do clip não tem data: ela é conferida na página (`uploadDate`).
            if cspan.ID_DO_CLIP.match(limpo) and limpo not in saida:
                saida.append(cspan.ID_DO_CLIP.match(limpo).group(0))
            continue
        d = _data_do_link(limpo)
        if d and d.date() >= desde and limpo not in saida:
            saida.append(limpo)
    return saida


def legenda_da_reuters(m3u8: str) -> Optional[str]:
    m = PLAYLIST_REUTERS.search(m3u8 or "")
    return f"https://ajo.prod.reuters.tv/v3/caption/en_US/{m.group(1)}" if m else None


def _baixar_texto(url: str) -> str:
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=True) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.text


def original_da_bloomberg(midia: list[str], baixar=None) -> tuple[Optional[str], Optional[str]]:
    """
    O vídeo da Bloomberg sem a propaganda, e a legenda dele (09/12/2026).

    O player só pede o HLS do Google DAI, com a propaganda costurada no começo.
    Na lista de pedaços desse HLS, o conteúdo vem do CDN da Bloomberg
    (bbgvod-...) e a propaganda do Google (googlevideo). A pasta de um pedaço
    do conteúdo tem o `index.m3u8` do original inteiro, que não expira com a
    sessão do DAI. A legenda em inglês vem na faixa `tt-...m3u8` do mesmo
    mestre; o pedaço vazio é o tempo da propaganda, e o outro é a do conteúdo,
    com o tempo contado do começo do conteúdo.
    """
    baixar = baixar or _baixar_texto
    mestre = next((u for u in midia if "dai.google.com" in u and u.endswith("master.m3u8")), None)
    if not mestre:
        return None, None
    try:
        texto = baixar(mestre)
    except Exception:
        return None, None
    variantes = re.findall(r"BANDWIDTH=(\d+)[^\n]*\n(\S+)", texto)
    vtt = None
    m = re.search(r'TYPE=SUBTITLES,URI="([^"]+)"', texto)
    if m:
        try:
            faixa_url = urljoin(mestre, m.group(1))
            faixa = baixar(faixa_url)
            pedacos = [l for l in faixa.splitlines() if l and not l.startswith("#") and "empty.vtt" not in l]
            if pedacos:
                vtt = urljoin(faixa_url, pedacos[-1])
        except Exception:
            vtt = None
    for _, var in sorted(variantes, key=lambda x: -int(x[0])):
        try:
            lista = baixar(urljoin(mestre, var))
        except Exception:
            continue
        pedaco = next((l for l in lista.splitlines() if "bbgvod" in l and not l.startswith("#")), None)
        if pedaco:
            return pedaco.rsplit("/", 1)[0] + "/index.m3u8", vtt
    return None, vtt


def _titulo_limpo(titulo: str) -> str:
    """A Bloomberg põe "Watch " na frente e " - Bloomberg" no fim do título da página."""
    return re.sub(r"\s*-\s*Bloomberg\s*$", "", re.sub(r"^Watch\s+", "", titulo or "")).strip()


def _data_do_endereco(url: str) -> str:
    """A Bloomberg não põe a data no JSON-LD do vídeo; ela vem no endereço."""
    m = DATA_BLOOMBERG.search(url or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T12:00:00Z" if m else ""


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
                    // A C-SPAN guarda o vídeo numa chave "video", sem @type.
                    if (!video && j && j.video && (j.video.contentUrl || j.video.uploadDate)) video = j.video;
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
        if "bloomberg.com" in url:
            # O original sem propaganda só é pedido depois do play, e às vezes depois de 15 s.
            try:
                await page.click("video", timeout=3000)
            except Exception:
                pass
            for _ in range(20):
                if any(ORIGINAL_BLOOMBERG.match(u) or ("dai.google.com" in u and u.endswith("master.m3u8")) for u in midia):
                    break
                await page.wait_for_timeout(1000)
        elif not midia:
            try:
                await page.click("video", timeout=3000)
            except Exception:
                pass
            await page.wait_for_timeout(5000)
        return await _dados_da_pagina(page), midia
    finally:
        page.remove_listener("request", ouvir)


def _escolher_video(site: str, dados: dict, midia: list[str]) -> Optional[str]:
    if site == "bloomberg":
        # Só o original do CDN: o HLS do DAI traz a propaganda costurada e o ffmpeg recusa.
        return next((u for u in midia if ORIGINAL_BLOOMBERG.match(u)), None) or original_da_bloomberg(midia)[0]
    if site == "reuters":
        mestre = next((u for u in midia if PLAYLIST_REUTERS.search(u)), None)
        if mestre:
            return PLAYLIST_REUTERS.search(mestre).group(0)
    conteudo = dados.get("conteudo") or ""
    if conteudo.startswith("https://") and (".m3u8" in conteudo or ".mp4" in conteudo):
        return conteudo
    return next((u for u in midia if "master" in u and ".m3u8" in u), None) or next((u for u in midia if ".m3u8" in u or ".mp4" in u), None)


def _do_dia(publicado: str, agora: Optional[datetime] = None) -> bool:
    try:
        d = datetime.fromisoformat(publicado.replace("Z", "+00:00"))
    except ValueError:
        return False
    agora = agora or datetime.now(timezone.utc)
    return d >= agora - timedelta(hours=36)


async def _item_da_cspan(page, url: str, dados: dict, servidor: str, segredo: str) -> Optional[dict]:
    """Baixa o clip pelo Chrome, sobe o arquivo e devolve o item para /videos."""
    titulo = dados.get("titulo", "")
    if not _do_dia(dados.get("publicado_em", "")):
        print(f"  [videos] cspan: fora das últimas 36 h: {titulo[:70]!r}")
        return None
    mestre = dados.get("conteudo") or ""
    if not (mestre.startswith("https://") and ".m3u8" in mestre):
        print(f"  [videos] cspan: sem endereço de vídeo em {url}")
        return None
    try:
        clip = await cspan.baixar_clip(page, mestre)
    except Exception as e:
        print(f"  [videos] cspan: não baixou {titulo[:60]!r} ({e})")
        return None
    arquivos = {"video": ("video.mp4", clip["video"], "video/mp4")}
    if clip["audio"]:
        arquivos["audio"] = ("audio.mp4", clip["audio"], "audio/mp4")
    with httpx.Client(timeout=httpx.Timeout(300.0, connect=15.0)) as client:
        r = client.post(
            f"{servidor.rstrip('/')}/api/admin/acervo-worker/videos/arquivo",
            headers={"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()},
            data={"chave": f"cspan-{cspan.id_do_clip(url)}"},
            files=arquivos,
        )
    corpo = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if not corpo.get("ok"):
        print(f"  [videos] cspan: a plataforma recusou o arquivo de {titulo[:60]!r} ({r.status_code} {corpo.get('motivo')})")
        return None
    print(f"  [videos] cspan: {titulo[:80]!r} ({clip['segundos']} s, {clip['altura']}p, legenda {'sim' if clip['legenda'] else 'não'})")
    return {
        "site": "cspan",
        "url": url,
        "titulo": titulo,
        "descricao": dados.get("descricao", ""),
        "publicado_em": dados.get("publicado_em", ""),
        "video_url": corpo["video_url"],
        "legenda_texto": clip["legenda"],
        "transcricao": "",
        "segundos": corpo.get("segundos") or clip["segundos"],
    }


async def _item_ap_cnbc(page, site: str, url: str, dados: dict) -> Optional[dict]:
    """AP e CNBC: o vídeo tem endereço público; aqui só se acha o melhor e a legenda."""
    titulo = dados.get("titulo", "")
    if site == "ap" and not _do_dia(dados.get("publicado_em", "")):
        return None
    conteudo = dados.get("conteudo") or ""
    if site == "ap":
        video = conteudo if ap_cnbc.ID_JW.match(conteudo) else None
        legenda_texto = ap_cnbc.legenda_da_ap(video) if video else ""
        legenda_vtt = None
    else:
        video = ap_cnbc.video_da_cnbc(await page.content(), conteudo)
        legenda_texto = ""
        legenda_vtt = ap_cnbc.legenda_da_cnbc(video) if video else None
    if not video:
        print(f"  [videos] {site}: sem vídeo em qualidade de Reel em {url}")
        return None
    print(f"  [videos] {site}: {titulo[:80]!r} (legenda {'sim' if legenda_texto or legenda_vtt else 'não, o worker transcreve'})")
    return {
        "site": site,
        "url": url,
        "titulo": titulo,
        "descricao": dados.get("descricao", ""),
        "publicado_em": dados.get("publicado_em", ""),
        "video_url": video,
        "legenda_vtt": legenda_vtt,
        "legenda_texto": legenda_texto,
        "transcricao": dados.get("transcricao", ""),
        "segundos": _segundos(dados.get("duracao", "")),
    }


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
            if site == "cspan":
                item = await _item_da_cspan(page, url, dados, servidor, segredo)
                if item:
                    itens.append(item)
                continue
            if site in ("ap", "cnbc"):
                item = await _item_ap_cnbc(page, site, url, dados)
                if item:
                    itens.append(item)
                continue
            video = _escolher_video(site, dados, midia)
            if not video:
                print(f"  [videos] {site}: sem endereço de vídeo em {url}")
                continue
            itens.append({
                "site": site,
                "url": url,
                "titulo": _titulo_limpo(dados.get("titulo", "")),
                "descricao": dados.get("descricao", ""),
                "publicado_em": dados.get("publicado_em", "") or _data_do_endereco(url),
                "video_url": video,
                "legenda_vtt": legenda_da_reuters(video) if site == "reuters" else (original_da_bloomberg(midia)[1] if site == "bloomberg" else None),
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
