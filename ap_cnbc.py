"""Os vídeos da AP e da CNBC para os Reels do eua.journal (09/12/2026).

Decisão do dono: a AP é a segunda agência generalista, para o dia não depender
só da Reuters; a CNBC traz tecnologia, CEOs e mercado. As duas servem o vídeo
em endereço público, que o worker baixa direto:

- AP: o JW Player (cdn.jwplayer.com/manifests/<id>.m3u8, até 1080p). A legenda
  vem da API pública do JW Player, em SRT, com o nome de quem fala; aqui ela
  vira WebVTT e vai em texto.
- CNBC: o MP4 da própria página; o de maior qualidade é o `_MBR_4500` (1080p).
  A legenda `.vtt` dela vem quase sempre vazia, e aí o worker transcreve o áudio.
"""
from __future__ import annotations

import re
from typing import Optional

import httpx

ID_JW = re.compile(r"https://cdn\.jwplayer\.com/manifests/([A-Za-z0-9]{8})\.m3u8")
LINK_AP = re.compile(r"https://apnews\.com/video/[a-z0-9-]+-[0-9a-f]{32}")
LINK_CNBC = re.compile(r"https://www\.cnbc\.com/video/(\d{4})/(\d{2})/(\d{2})/[a-z0-9-]+\.html")
MP4_CNBC = re.compile(r"https://pdl-iphone-cnbc-com\.akamaized\.net/[^\"'\s<>]+?_MBR_(\d+)\.mp4")


def srt_para_vtt(srt: str) -> str:
    """SRT (vírgula nos milésimos) para WebVTT (ponto)."""
    corpo = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", srt.replace("\r\n", "\n").strip())
    return f"WEBVTT\n\n{corpo}\n" if corpo else ""


def legenda_da_ap(video_url: str, cliente: Optional[httpx.Client] = None) -> str:
    """A legenda em inglês do vídeo da AP, em WebVTT, ou vazio."""
    m = ID_JW.match(video_url or "")
    if not m:
        return ""
    c = cliente or httpx.Client(timeout=20.0, follow_redirects=True)
    try:
        dados = c.get(f"https://cdn.jwplayer.com/v2/media/{m.group(1)}").json()
        trilhas = (dados.get("playlist") or [{}])[0].get("tracks") or []
        faixa = next((t for t in trilhas if t.get("kind") == "captions" and t.get("file")), None)
        if not faixa:
            return ""
        texto = c.get(faixa["file"]).text
        return texto if texto.lstrip().startswith("WEBVTT") else srt_para_vtt(texto)
    except Exception:
        return ""
    finally:
        if cliente is None:
            c.close()


def video_da_cnbc(html: str, conteudo: str) -> Optional[str]:
    """O MP4 de maior qualidade que a página cita; sem ele, o da página (pequeno demais para Reel, então nada)."""
    achados = [(int(m.group(1)), m.group(0)) for m in MP4_CNBC.finditer((html or "").replace("\\u002F", "/").replace("\\/", "/"))]
    if achados:
        return max(achados)[1]
    return None


def legenda_da_cnbc(video_url: str, cliente: Optional[httpx.Client] = None) -> Optional[str]:
    """O `.vtt` irmão do MP4, só quando ele tem fala (a CNBC costuma publicar vazio)."""
    if not video_url:
        return None
    vtt = re.sub(r"_MBR_\d+\.mp4$", ".vtt", video_url)
    c = cliente or httpx.Client(timeout=20.0, follow_redirects=True)
    try:
        texto = c.get(vtt).text
        return vtt if "-->" in texto else None
    except Exception:
        return None
    finally:
        if cliente is None:
            c.close()
