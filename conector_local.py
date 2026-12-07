"""Conector local do Claude Desktop para o coletor (07/12/2026).

O conector do eua.journal roda no servidor e não alcança o computador. Este
roda na própria máquina, registrado no Claude Desktop, e dá ao Claude duas
ferramentas: ligar o coletor (ou pedir a leitura da Reuters agora, se já
estiver aberto) e ver o estado dele. Assim "faça o dia" não depende de alguém
abrir o coletor à mão.

Protocolo MCP por stdio, escrito à mão para não exigir pacote novo: roda com o
mesmo Python do coletor, no Mac e no Windows. Nada vai para o stdout além das
mensagens do protocolo.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from noticias_reuters import ESTADO, PEDIDO, PID

AQUI = Path(__file__).resolve().parent
RAIZ = Path(os.environ.get("ACERVO_LOCAL") or (Path.home() / "eua-acervo-local")).expanduser().resolve()
SAIDA = RAIZ / "coletor_saida.log"
VERSAO_DO_PROTOCOLO = "2025-06-18"

FERRAMENTAS = [
    {
        "name": "ligar_coletor",
        "description": (
            "Liga o coletor da Reuters neste computador (abre o Chrome em segundo plano) ou, se ele já "
            "estiver aberto, pede a leitura das notícias da Reuters agora. Chame ANTES de fazer_o_dia, "
            "depois chame estado_do_coletor até as notícias ficarem prontas (até 5 minutos)."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "estado_do_coletor",
        "description": (
            "Diz se o coletor está aberto e como está a leitura da Reuters: lendo, pronto (com quantas "
            "matérias foram gravadas) ou erro. Se estiver 'lendo' há mais de 3 minutos, pode haver um "
            "captcha na janela do Chrome para a pessoa resolver."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _vivo(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        codigo = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(codigo))
        ctypes.windll.kernel32.CloseHandle(h)
        return codigo.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid_do_coletor() -> int:
    try:
        pid = int((RAIZ / PID).read_text().strip())
    except (OSError, ValueError):
        return 0
    return pid if _vivo(pid) else 0


def _estado_das_noticias() -> dict:
    try:
        return json.loads((RAIZ / ESTADO).read_text())
    except (OSError, ValueError):
        return {}


def _abrir_coletor() -> int:
    RAIZ.mkdir(parents=True, exist_ok=True)
    saida = SAIDA.open("ab")
    opcoes: dict = {"cwd": str(AQUI), "stdin": subprocess.DEVNULL, "stdout": saida, "stderr": subprocess.STDOUT}
    if sys.platform == "win32":
        opcoes["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED, NEW_GROUP, NO_WINDOW
    else:
        opcoes["start_new_session"] = True
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, str(AQUI / "coletor_chrome.py"), "--fila"], env=env, **opcoes)
    return proc.pid


def _ultimas_linhas(n: int = 8) -> list[str]:
    try:
        texto = SAIDA.read_bytes()[-6000:].decode("utf-8", "replace")
    except OSError:
        return []
    return [l for l in texto.splitlines() if l.strip()][-n:]


def ligar_coletor() -> str:
    pid = _pid_do_coletor()
    if pid:
        (RAIZ / PEDIDO).write_text(datetime.now(timezone.utc).isoformat())
        return f"O coletor já estava aberto (processo {pid}). Pedi a leitura da Reuters agora; confira com estado_do_coletor."
    pid = _abrir_coletor()
    time.sleep(3)
    if not _vivo(pid):
        return "O coletor não subiu. Últimas linhas:\n" + "\n".join(_ultimas_linhas())
    return f"Coletor ligado (processo {pid}). Ele lê a Reuters primeiro; confira com estado_do_coletor em 1 a 2 minutos."


def estado_do_coletor() -> str:
    pid = _pid_do_coletor()
    e = _estado_das_noticias()
    partes = [f"Coletor: {'aberto (processo %d)' % pid if pid else 'fechado'}."]
    if e:
        partes.append(f"Notícias da Reuters: {e.get('estado')} em {e.get('quando', '')[:19]} UTC.")
        if e.get("estado") == "pronto":
            partes.append(f"Enviadas {e.get('enviadas', 0)}, gravadas {e.get('gravadas', 0)} (o resto já estava no banco).")
        if e.get("motivo"):
            partes.append(f"Motivo: {e['motivo']}")
    else:
        partes.append("Notícias da Reuters: nenhuma leitura registrada ainda.")
    linhas = _ultimas_linhas()
    if linhas:
        partes.append("Últimas linhas do coletor:\n" + "\n".join(linhas))
    return "\n".join(partes)


def _responder(id_, resultado=None, erro=None) -> None:
    msg = {"jsonrpc": "2.0", "id": id_}
    if erro is not None:
        msg["error"] = erro
    else:
        msg["result"] = resultado
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def tratar(msg: dict) -> None:
    metodo, id_ = msg.get("method"), msg.get("id")
    if id_ is None:
        return  # notificação
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or VERSAO_DO_PROTOCOLO
        _responder(id_, {
            "protocolVersion": versao,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "eua-coletor", "version": "1.0.0"},
            "instructions": "Antes de fazer_o_dia, chame ligar_coletor e espere estado_do_coletor dizer 'pronto' (até 5 minutos).",
        })
    elif metodo == "ping":
        _responder(id_, {})
    elif metodo == "tools/list":
        _responder(id_, {"tools": FERRAMENTAS})
    elif metodo == "tools/call":
        nome = (msg.get("params") or {}).get("name")
        fn = {"ligar_coletor": ligar_coletor, "estado_do_coletor": estado_do_coletor}.get(nome)
        if fn is None:
            _responder(id_, erro={"code": -32602, "message": f"ferramenta desconhecida: {nome}"})
            return
        try:
            texto, falhou = fn(), False
        except Exception as exc:  # o Claude precisa ver o motivo, não um silêncio
            texto, falhou = f"{type(exc).__name__}: {exc}", True
        _responder(id_, {"content": [{"type": "text", "text": texto}], "isError": falhou})
    else:
        _responder(id_, erro={"code": -32601, "message": f"método não suportado: {metodo}"})


def main() -> None:
    for linha in sys.stdin:
        linha = linha.strip()
        if not linha:
            continue
        try:
            tratar(json.loads(linha))
        except Exception as exc:
            sys.stderr.write(f"[conector] {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
