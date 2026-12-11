"""O vídeo do YouTube que a VPS não baixa (11/12/2026).

O YouTube recusa o IP da VPS ("Sign in to confirm you're not a bot"), mesmo
com cookies. No computador de quem produz o dia o mesmo vídeo baixa, sem
cookies. Este módulo pergunta à plataforma quais candidatos de Reel do YouTube
falharam por isso, baixa os primeiros 240 s de cada um com o yt-dlp, sobe por
/api/admin/acervo-worker/videos/arquivo e devolve o endereço em
/api/admin/acervo-worker/youtube. O worker prepara o MESMO candidato de novo,
agora sem yt-dlp.

A legenda automática do YouTube é tentada à parte: o YouTube devolve 429 com
frequência, e a falha dela não pode derrubar o vídeo. Sem legenda, o worker
transcreve o arquivo com o whisper.
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

import httpx

SEGUNDOS = 240
MAX_TENTATIVAS = 2
REGISTRO = "_youtube_coletor.json"


def _cabecalhos(segredo: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()}


def chave_do_video(url: str) -> str:
    """O id do YouTube, em minúscula e só com letra, número e hífen (a rota exige [a-z0-9-]{3,60})."""
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,20})", url)
    bruto = (m.group(1) if m else re.sub(r"\W", "", url)[-16:]).lower().replace("_", "-")
    return f"yt-{bruto}"[:60]


def _ler_registro(raiz: Path) -> dict[str, int]:
    try:
        return json.loads((raiz / REGISTRO).read_text())
    except Exception:
        return {}


def _salvar_registro(raiz: Path, dados: dict[str, int]) -> None:
    (raiz / REGISTRO).write_text(json.dumps(dados))


def _baixar(url: str, pasta: Path) -> Optional[Path]:
    saida = pasta / "v.%(ext)s"
    r = subprocess.run(
        [
            "yt-dlp", "--no-playlist", "--no-progress", "--max-filesize", "75M",
            "-f", "bv*[ext=mp4][height<=1080]+ba[ext=m4a]/b[ext=mp4][height<=1080]/b",
            "--merge-output-format", "mp4",
            "--download-sections", f"*0-{SEGUNDOS}",
            "-o", str(saida), "--", url,
        ],
        capture_output=True, text=True, timeout=600,
    )
    arquivo = pasta / "v.mp4"
    if r.returncode != 0 or not arquivo.exists():
        print(f"  [youtube] o yt-dlp falhou: {(r.stderr or '').strip().splitlines()[-1:]}")
        return None
    return arquivo


def _legenda(url: str, pasta: Path) -> Optional[str]:
    try:
        subprocess.run(
            [
                "yt-dlp", "--no-playlist", "--skip-download", "--write-subs", "--write-auto-subs",
                "--sub-langs", "en,pt", "--sub-format", "vtt", "-o", str(pasta / "s.%(ext)s"), "--", url,
            ],
            capture_output=True, text=True, timeout=120,
        )
    except Exception:
        return None
    for vtt in sorted(pasta.glob("s.*.vtt")):
        texto = vtt.read_text(errors="ignore")
        if "-->" in texto:
            return texto
    return None


def consertar_um(item: dict, servidor: str, segredo: str) -> bool:
    url, cid = item["url"], item["id"]
    pasta = Path(tempfile.mkdtemp(prefix="yt-coletor-"))
    try:
        arquivo = _baixar(url, pasta)
        if not arquivo:
            return False
        legenda = _legenda(url, pasta)
        base = servidor.rstrip("/")
        with httpx.Client(timeout=httpx.Timeout(300.0, connect=20.0)) as cliente:
            with arquivo.open("rb") as f:
                r = cliente.post(
                    f"{base}/api/admin/acervo-worker/videos/arquivo",
                    headers=_cabecalhos(segredo),
                    data={"chave": chave_do_video(url)},
                    files={"video": ("video.mp4", f, "video/mp4")},
                )
            corpo = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if not corpo.get("ok"):
                print(f"  [youtube] a plataforma recusou o arquivo ({r.status_code} {corpo.get('motivo')})")
                return False
            r2 = cliente.post(
                f"{base}/api/admin/acervo-worker/youtube",
                headers=_cabecalhos(segredo),
                json={"id": cid, "video_url": corpo["video_url"], "legenda_vtt_texto": legenda},
            )
            corpo2 = r2.json() if r2.headers.get("content-type", "").startswith("application/json") else {}
            if not corpo2.get("ok"):
                print(f"  [youtube] a plataforma não aceitou o vídeo ({r2.status_code} {corpo2.get('motivo')})")
                return False
        print(f"  [youtube] {item.get('titulo') or url!s:.70} pronto (legenda {'sim' if legenda else 'não'})")
        return True
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def consertar_youtube(raiz: Path, servidor: str, segredo: str) -> int:
    """Uma rodada: devolve quantos vídeos voltaram para o worker."""
    if not shutil.which("yt-dlp"):
        print("[youtube] yt-dlp não está instalado: brew install yt-dlp")
        return 0
    try:
        r = httpx.get(f"{servidor.rstrip('/')}/api/admin/acervo-worker/youtube", headers=_cabecalhos(segredo), timeout=30)
        itens = r.json().get("itens", []) if r.status_code == 200 else []
    except Exception as exc:
        print(f"[youtube] não li a lista: {type(exc).__name__}: {exc}")
        return 0
    registro = _ler_registro(raiz)
    feitos = 0
    for item in itens:
        if registro.get(item["id"], 0) >= MAX_TENTATIVAS:
            continue
        registro[item["id"]] = registro.get(item["id"], 0) + 1
        _salvar_registro(raiz, registro)
        print(f"[youtube] baixando {item.get('titulo') or item['url']!s:.70}")
        if consertar_um(item, servidor, segredo):
            feitos += 1
        time.sleep(2)
    return feitos
