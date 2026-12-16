"""A única porta do serviço: login por senha e, só depois dele, a tela do Chrome.

O VNC e a porta de depuração do Chrome escutam em 127.0.0.1, dentro do
contêiner. Sem TELA_SENHA com 12 caracteres ou mais, nada abre. Login por
cookie, e não por Basic Auth, porque o Safari do iPhone não manda a Basic Auth
na conexão da tela (WebSocket).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

SENHA = os.environ.get("TELA_SENHA", "").strip()
ABERTO = len(SENHA) >= 12 and not SENHA.upper().startswith("TROQUE")
CHAVE = hashlib.sha256(SENHA.encode() + secrets.token_bytes(32)).digest()
NOVNC = "/usr/share/novnc"
COOKIE = "tela"
VALIDADE_S = 12 * 3600
TENTATIVAS, JANELA_S = 5, 600
erros: dict[str, list[float]] = {}

PAGINA = """<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Coletor</title><style>body{{font:17px system-ui;background:#0b1f3a;color:#fff;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{width:min(320px,86vw)}}input,button{{width:100%;box-sizing:border-box;font:inherit;padding:14px;border-radius:10px;border:0;margin-top:12px}}
button{{background:#e91c32;color:#fff;font-weight:600}}</style><form method="post" action="/entrar"><h1>Tela do coletor</h1><p>{aviso}</p>
<input type="password" name="senha" aria-label="Senha" autocomplete="current-password" required autofocus><button>Entrar</button></form></html>"""


def assinar(prazo: int) -> str:
    return f"{prazo}.{hmac.new(CHAVE, str(prazo).encode(), hashlib.sha256).hexdigest()}"


def logado(req: web.Request) -> bool:
    if not ABERTO:
        return False
    valor = req.cookies.get(COOKIE, "")
    prazo = valor.split(".", 1)[0]
    return prazo.isdigit() and int(prazo) > time.time() and hmac.compare_digest(valor, assinar(int(prazo)))


def de_quem(req: web.Request) -> str:
    # O último endereço é o que o proxy do EasyPanel anotou; os anteriores vêm do visitante.
    return (req.headers.get("X-Forwarded-For", "").split(",")[-1].strip()) or (req.remote or "?")


@web.middleware
async def guarda(req: web.Request, handler):
    if req.path == "/saude":
        return await handler(req)
    if not ABERTO:
        return web.Response(status=503, text="Tela desligada: falta a senha (TELA_SENHA, 12 caracteres ou mais).")
    if req.path != "/entrar" and not logado(req):
        raise web.HTTPFound("/entrar") if req.method == "GET" and not req.path.endswith("/ws") else web.HTTPForbidden()
    resp = await handler(req)
    if not resp.prepared:
        resp.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"})
    return resp


async def formulario(_: web.Request) -> web.Response:
    return web.Response(text=PAGINA.format(aviso="Digite a senha."), content_type="text/html")


async def entrar(req: web.Request) -> web.Response:
    quem, agora = de_quem(req), time.time()
    recentes = [t for t in erros.get(quem, []) if agora - t < JANELA_S]
    if len(recentes) >= TENTATIVAS:
        return web.Response(status=429, text=PAGINA.format(aviso="Muitas tentativas. Espere 10 minutos."), content_type="text/html")
    senha = str((await req.post()).get("senha", ""))
    if not hmac.compare_digest(senha.encode(), SENHA.encode()):
        if len(erros) > 5000:
            erros.clear()
        erros[quem] = [*recentes, agora]
        await asyncio.sleep(1)
        return web.Response(status=401, text=PAGINA.format(aviso="Senha errada."), content_type="text/html")
    erros.pop(quem, None)
    resp = web.HTTPFound("/")
    resp.set_cookie(COOKIE, assinar(int(agora) + VALIDADE_S), max_age=VALIDADE_S, httponly=True, secure=True, samesite="Strict", path="/")
    return resp


async def inicio(_: web.Request) -> web.Response:
    raise web.HTTPFound("/tela/vnc.html?autoconnect=1&reconnect=1&resize=scale&path=tela/ws")


async def tela(req: web.Request) -> web.StreamResponse:
    if urlparse(req.headers.get("Origin", "")).netloc != req.host:
        raise web.HTTPForbidden()
    ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0, heartbeat=25)
    await ws.prepare(req)
    leitor, escritor = await asyncio.open_connection("127.0.0.1", 5900)

    async def da_tela() -> None:
        while dados := await leitor.read(65536):
            await ws.send_bytes(dados)
        await ws.close()

    tarefa = asyncio.create_task(da_tela())
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                escritor.write(msg.data)
                await escritor.drain()
    finally:
        tarefa.cancel()
        escritor.close()
    return ws


async def saude(_: web.Request) -> web.Response:
    return web.Response(text="ok")


def app() -> web.Application:
    a = web.Application(middlewares=[guarda], client_max_size=4096)
    a.router.add_get("/saude", saude)
    a.router.add_get("/entrar", formulario)
    a.router.add_post("/entrar", entrar)
    a.router.add_get("/", inicio)
    a.router.add_get("/tela/ws", tela)
    a.router.add_static("/tela/", NOVNC)
    return a


if __name__ == "__main__":
    print(f"[portao] tela {'protegida por senha' if ABERTO else 'DESLIGADA: falta TELA_SENHA'}", flush=True)
    web.run_app(app(), host="0.0.0.0", port=8080, print=None, access_log=None)
