"""Os clips da C-SPAN para os Reels do eua.journal (09/12/2026).

Decisão do dono: a C-SPAN entra ao lado da Reuters. Ela publica clips curtos
recortados das coletivas, discursos e audiências do dia, em 720p, com a
legenda em inglês com tempo. O CDN dela (c-spanvideo.org) responde 403 a quem
pede de fora do player, então o vídeo é baixado aqui, pelo `fetch` da própria
aba do Chrome, e sobe para a plataforma em /api/admin/acervo-worker/videos/arquivo.

A C-SPAN serve vídeo e áudio separados (CMAF): cada um é UM arquivo, e a
playlist só aponta pedaços dele. Baixar o arquivo inteiro dá o vídeo inteiro.
A legenda vem em pedaços .cmft com o WebVTT em texto dentro.
"""
from __future__ import annotations

import base64
import re
from typing import Optional
from urllib.parse import urljoin

ID_DO_CLIP = re.compile(r"https://www\.c-span\.org/clip/[^/]+/[^/]+/(\d+)")
# A plataforma aceita até 360 s; a folga é da junção do áudio com o vídeo.
SEGUNDOS_MAXIMOS = 350


class ClipComprido(RuntimeError):
    """Passou do teto: não adianta abrir de novo na próxima rodada."""

_BAIXAR = """async (u) => {
  const x = await fetch(u);
  const b = new Uint8Array(await x.arrayBuffer());
  let s = '';
  for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode.apply(null, b.subarray(i, i + 32768));
  return [x.status, btoa(s)];
}"""


def clips_da_pagina(urls: list[str]) -> list[str]:
    """Os endereços de clip, sem repetir e sem o que vem depois do id."""
    saida: list[str] = []
    for u in urls:
        m = ID_DO_CLIP.match(u.split("?")[0].split("#")[0])
        if m and m.group(0) not in saida:
            saida.append(m.group(0))
    return saida


def id_do_clip(url: str) -> Optional[str]:
    m = ID_DO_CLIP.match(url)
    return m.group(1) if m else None


def _atributos(linha: str) -> dict:
    return {k: v.strip('"') for k, v in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', linha)}


def ler_mestre(texto: str, base: str) -> Optional[dict]:
    """A variante de maior resolução, o áudio do grupo dela e a faixa de legenda."""
    linhas = texto.splitlines()
    variantes, audios, legendas = [], {}, {}
    for i, l in enumerate(linhas):
        if l.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(linhas):
            a = _atributos(l)
            altura = int((a.get("RESOLUTION", "0x0").split("x") + ["0"])[1] or 0)
            variantes.append((altura, int(a.get("BANDWIDTH", "0") or 0), urljoin(base, linhas[i + 1].strip()), a.get("AUDIO"), a.get("SUBTITLES")))
        elif l.startswith("#EXT-X-MEDIA:"):
            a = _atributos(l)
            if a.get("TYPE") == "AUDIO" and a.get("URI"):
                audios.setdefault(a.get("GROUP-ID"), urljoin(base, a["URI"]))
            elif a.get("TYPE") == "SUBTITLES" and a.get("URI"):
                legendas.setdefault(a.get("GROUP-ID"), urljoin(base, a["URI"]))
    if not variantes:
        return None
    altura, _, video, grupo_audio, grupo_legenda = max(variantes, key=lambda v: (v[0], v[1]))
    return {"altura": altura, "video": video, "audio": audios.get(grupo_audio), "legenda": legendas.get(grupo_legenda)}


def ler_playlist(texto: str, base: str) -> tuple[Optional[str], float, list[str]]:
    """O arquivo inteiro (EXT-X-MAP), a duração e os pedaços (para a legenda)."""
    mapa = re.search(r'#EXT-X-MAP:URI="([^"]+)"', texto)
    duracao = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", texto))
    pedacos = [urljoin(base, l.strip()) for l in texto.splitlines() if l.strip() and not l.startswith("#")]
    return (urljoin(base, mapa.group(1)) if mapa else None), duracao, list(dict.fromkeys(pedacos))


def vtt_dos_pedacos(pedacos: list[bytes]) -> str:
    """O WebVTT que mora dentro dos pedaços .cmft, num arquivo só."""
    blocos: list[str] = []
    for p in pedacos:
        i = p.find(b"WEBVTT")
        if i < 0:
            continue
        texto = p[i:].split(b"\x00")[0].decode("utf-8", "replace")
        corpo = texto.split("\n", 1)[1] if "\n" in texto else ""
        blocos.append(corpo.strip())
    corpo = "\n\n".join(b for b in blocos if b)
    return f"WEBVTT\n\n{corpo}\n" if corpo else ""


async def _baixar(page, url: str) -> bytes:
    status, b64 = await page.evaluate(_BAIXAR, url)
    if status != 200:
        raise RuntimeError(f"{status} em {url}")
    return base64.b64decode(b64)


async def baixar_clip(page, mestre_url: str) -> dict:
    """Baixa pela aba do Chrome: vídeo, áudio e legenda. Recusa clip longo antes de baixar o vídeo."""
    mestre = ler_mestre((await _baixar(page, mestre_url)).decode(), mestre_url)
    if not mestre:
        raise RuntimeError("playlist sem variante de vídeo")
    arquivo_video, duracao, _ = ler_playlist((await _baixar(page, mestre["video"])).decode(), mestre["video"])
    if not arquivo_video:
        raise RuntimeError("playlist de vídeo sem arquivo inteiro (EXT-X-MAP)")
    if duracao > SEGUNDOS_MAXIMOS:
        raise ClipComprido(f"clip de {round(duracao)} s, acima de {SEGUNDOS_MAXIMOS}")
    saida = {"segundos": round(duracao, 1), "altura": mestre["altura"], "video": await _baixar(page, arquivo_video), "audio": None, "legenda": ""}
    if mestre["audio"]:
        arquivo_audio, _, _ = ler_playlist((await _baixar(page, mestre["audio"])).decode(), mestre["audio"])
        if arquivo_audio:
            saida["audio"] = await _baixar(page, arquivo_audio)
    if mestre["legenda"]:
        try:
            _, _, pedacos = ler_playlist((await _baixar(page, mestre["legenda"])).decode(), mestre["legenda"])
            saida["legenda"] = vtt_dos_pedacos([await _baixar(page, p) for p in pedacos[:30]])
        except Exception as e:
            print(f"  [videos] cspan: legenda não baixou ({e})")
    return saida
