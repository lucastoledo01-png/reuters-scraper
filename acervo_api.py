"""API interna para enfileirar pautas e consultar fotos já coletadas."""

import fcntl
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from hmac import compare_digest


def criar_servidor(raiz: Path, token: str, porta: int = 80) -> ThreadingHTTPServer:
    if not token:
        raise ValueError("ACERVO_API_TOKEN é obrigatório para ativar a API")

    class Handler(BaseHTTPRequestHandler):
        def autorizado(self) -> bool:
            recebido = self.headers.get("Authorization", "")
            if not compare_digest(recebido, f"Bearer {token}"):
                self.send_error(401)
                return False
            return True

        def json(self, status: int, dados: dict) -> None:
            corpo = json.dumps(dados, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def catalogo(self) -> list[dict]:
            try:
                dados = json.loads((raiz / "catalogo_geral.json").read_text())
                return dados if isinstance(dados, list) else []
            except (OSError, ValueError):
                return []

        def do_POST(self) -> None:
            if not self.autorizado():
                return
            if urlparse(self.path).path != "/search":
                self.send_error(404)
                return
            try:
                tamanho = int(self.headers.get("Content-Length", "0"))
                if tamanho < 1 or tamanho > 16384:
                    raise ValueError("corpo inválido")
                pedido = json.loads(self.rfile.read(tamanho))
                pauta = str(pedido["query"]).strip()
                if not pauta or len(pauta) > 500 or "\n" in pauta or "\r" in pauta:
                    raise ValueError("query inválida")
                excluir = set(pedido.get("exclude", []))
                if not all(isinstance(x, str) for x in excluir):
                    raise ValueError("exclude inválido")
            except (ValueError, KeyError, TypeError):
                self.json(400, {"error": "pedido inválido"})
                return

            arquivo = raiz / "queries.txt"
            with (raiz / ".queries.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                atuais = arquivo.read_text().splitlines() if arquivo.exists() else []
                if pauta not in atuais:
                    with arquivo.open("a") as saida:
                        saida.write(pauta + "\n")
                fcntl.flock(lock, fcntl.LOCK_UN)

            candidatos = [r for r in self.catalogo()
                          if r.get("pauta") == pauta and r.get("hash_url") not in excluir]
            candidatos.sort(key=lambda r: r.get("data_coleta") or "", reverse=True)
            self.json(200, {"images": candidatos[:20], "pending": not bool(candidatos)})

        def do_GET(self) -> None:
            if not self.autorizado():
                return
            caminho = urlparse(self.path).path
            if not caminho.startswith("/images/"):
                self.send_error(404)
                return
            identificador = caminho.removeprefix("/images/")
            if len(identificador) != 16 or any(c not in "0123456789abcdef" for c in identificador):
                self.send_error(404)
                return
            registro = next((r for r in self.catalogo() if r.get("hash_url") == identificador), None)
            if not registro:
                self.send_error(404)
                return
            arquivo = (raiz / registro["caminho_relativo"]).resolve()
            if not arquivo.is_relative_to(raiz.resolve()) or not arquivo.is_file():
                self.send_error(404)
                return
            dados = arquivo.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(dados)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(dados)

    return ThreadingHTTPServer(("0.0.0.0", porta), Handler)
