"""API interna para enfileirar pautas e consultar fotos já coletadas."""

import fcntl
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from hmac import compare_digest

import diagnostico
from apify_reuters import foto_e_da_pauta
from fila import Fila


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

        def receber_foto(self) -> None:
            """Uma foto coletada fora do servidor (o script do Mac), com o registro dela.

            Corpo: os bytes do JPG. Cabeçalho X-Registro: o registro do catálogo em
            JSON, base64. A foto passa pela mesma validação e deduplicação da coleta.
            """
            import base64, hashlib
            from reuters_images import Catalogo, PastaPauta, RegistroCatalogo, validar_imagem
            try:
                tamanho = int(self.headers.get("Content-Length", "0"))
                if tamanho < 1 or tamanho > 40 * 1024 * 1024:
                    raise ValueError("tamanho")
                reg = json.loads(base64.b64decode(self.headers.get("X-Registro", "")))
                dados = self.rfile.read(tamanho)
                if not isinstance(reg.get("hash_url"), str) or len(reg["hash_url"]) != 16:
                    raise ValueError("hash_url")
            except (ValueError, TypeError, KeyError):
                self.json(400, {"error": "pedido inválido"})
                return
            ok, w, h, _fmt, motivo = validar_imagem(dados)
            if not ok:
                self.json(422, {"error": f"imagem recusada: {motivo}"})
                return
            catalogo = Catalogo(raiz)
            sha1 = hashlib.sha1(dados).hexdigest()
            if catalogo.ja_baixada(reg["hash_url"]) or sha1 in catalogo.sha1s:
                self.json(200, {"ok": True, "duplicada": True})
                return
            pasta = PastaPauta(raiz, str(reg.get("pauta") or "mac"))
            nome = pasta.nome_livre(Path(str(reg.get("nome_arquivo") or "foto")).stem.split("__" + reg["hash_url"][:4])[0][:120],
                                    reg["hash_url"], "jpg")
            reg.update({"caminho_relativo": f"{pasta.slug}/{nome}", "nome_arquivo": nome, "sha1": sha1,
                        "largura": w, "altura": h, "resolucao": f"{w}x{h}",
                        "tamanho_kb": round(len(dados) / 1024, 1), "pauta": pasta.pauta})
            registro = RegistroCatalogo(**{k: v for k, v in reg.items() if k in RegistroCatalogo.model_fields})
            pasta.salvar(dados, nome, registro)
            catalogo.registrar(registro)
            print(f"[upload] {nome} ({len(dados) / 1024:.0f} KB)", flush=True)
            self.json(200, {"ok": True, "duplicada": False, "caminho": registro.caminho_relativo})

        def corpo_json(self, limite: int = 65536) -> dict | None:
            try:
                tamanho = int(self.headers.get("Content-Length", "0"))
                if tamanho < 1 or tamanho > limite:
                    raise ValueError("tamanho")
                dados = json.loads(self.rfile.read(tamanho))
                if not isinstance(dados, dict):
                    raise ValueError("objeto")
                return dados
            except (ValueError, TypeError):
                self.json(400, {"error": "pedido inválido"})
                return None

        def banco_do_termo(self, termo: str) -> dict:
            """Nível 2: o que o banco já tem para o termo, exato e de reserva."""
            catalogo = self.catalogo()
            def bate(r):
                return foto_e_da_pauta(termo, r.get("legenda_completa") or "", r.get("titulo_materia") or "")
            exatas = [r for r in catalogo if r.get("pauta") == termo and bate(r)]
            reserva = [r for r in catalogo if r.get("pauta") != termo and bate(r)]
            todas = sorted(exatas + reserva, key=lambda r: r.get("data_coleta") or "", reverse=True)
            return {"exatas": len(exatas), "reserva": len(reserva),
                    "mais_recente": todas[0].get("data_coleta") if todas else None}

        def rota_fila(self, metodo: str) -> None:
            fila = Fila(raiz)
            if metodo == "GET":
                self.json(200, {"pendentes": fila.pendentes(self.headers.get("X-Coletor"))})
                return
            pedido = self.corpo_json()
            if pedido is None:
                return
            termos = pedido.get("termos")
            if not isinstance(termos, list) or not all(isinstance(t, dict) for t in termos):
                self.json(400, {"error": "termos inválido"})
                return
            self.json(200, {"ok": True, "novos": fila.enfileirar(termos[:200])})

        def rota_estado(self) -> None:
            pedido = self.corpo_json()
            if pedido is None:
                return
            termo = str(pedido.get("termo") or "").strip()
            motivo = pedido.get("motivo")
            if not termo or not Fila(raiz).relatar(termo, str(pedido.get("estado") or ""), int(pedido.get("fotos") or 0),
                                                   str(motivo)[:500] if motivo else None, self.headers.get("X-Coletor")):
                self.json(400, {"error": "termo ou estado inválido"})
                return
            self.json(200, {"ok": True})

        def rota_niveis(self, termo: str) -> None:
            from apify_reuters import ESTADO, _hoje
            from reuters_images import _ler_json
            estado = Fila(raiz).estado(termo)
            apify = _ler_json(raiz / ESTADO, {"dia": "", "itens": 0})
            gasto = apify.get("itens", 0) if apify.get("dia") == _hoje() else 0
            teto = max(0, int(os.environ.get("APIFY_ITENS_POR_DIA") or "10"))
            self.json(200, {
                "termo": termo,
                "nivel1_coletor": {**estado["coletor"], "pauta": estado.get("pauta")},
                "nivel2_banco": self.banco_do_termo(termo),
                "nivel3_apify": {"configurado": bool(os.environ.get("APIFY_TOKEN")), "gasto_hoje": gasto,
                                 "teto": teto, "disponivel": bool(os.environ.get("APIFY_TOKEN")) and gasto < teto},
            })

        def rota_apify(self) -> None:
            import asyncio
            from apify_reuters import apify_sob_demanda
            pedido = self.corpo_json()
            if pedido is None:
                return
            termo = str(pedido.get("termo") or "").strip()
            if not termo or len(termo) > 300 or "\n" in termo:
                self.json(400, {"error": "termo inválido"})
                return
            resultado = asyncio.run(apify_sob_demanda(raiz, termo, int(pedido.get("quantos") or 3)))
            self.json(200, resultado)

        def do_POST(self) -> None:
            if not self.autorizado():
                return
            caminho_post = urlparse(self.path).path
            if caminho_post == "/fila":
                self.rota_fila("POST")
                return
            if caminho_post == "/fila/estado":
                self.rota_estado()
                return
            if caminho_post == "/apify":
                self.rota_apify()
                return
            if caminho_post == "/rede":
                from teste_de_rede import testar_rede
                self.json(200, {"resultados": testar_rede()})
                return
            if caminho_post == "/upload":
                self.receber_foto()
                return
            if caminho_post != "/search":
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
                          if r.get("pauta") == pauta and r.get("hash_url") not in excluir
                          and foto_e_da_pauta(pauta, r.get("legenda_completa") or "", r.get("titulo_materia") or "")]
            reserva = False
            if not candidatos:
                # O banco como reserva (03/12/2026): sem foto desta pauta, qualquer foto
                # do catálogo cuja legenda ou título traga todas as palavras dela.
                candidatos = [r for r in self.catalogo()
                              if r.get("hash_url") not in excluir
                              and foto_e_da_pauta(pauta, r.get("legenda_completa") or "", r.get("titulo_materia") or "")]
                reserva = bool(candidatos)
            candidatos.sort(key=lambda r: r.get("data_coleta") or "", reverse=True)
            self.json(200, {"images": candidatos[:20], "pending": not bool(candidatos) or reserva,
                            "reserva": reserva})

        def do_GET(self) -> None:
            if not self.autorizado():
                return
            url = urlparse(self.path)
            caminho = url.path
            if caminho == "/fila":
                self.rota_fila("GET")
                return
            if caminho == "/niveis":
                from urllib.parse import parse_qs
                termo = (parse_qs(url.query).get("termo") or [""])[0].strip()
                if not termo or len(termo) > 300:
                    self.json(400, {"error": "termo inválido"})
                    return
                self.rota_niveis(termo)
                return
            if caminho == "/status":
                arquivo = raiz / "queries.txt"
                catalogo = self.catalogo()
                self.json(200, {
                    "versao": diagnostico.VERSAO,
                    "inicio": diagnostico.INICIO,
                    "acervo": str(raiz),
                    "queries": arquivo.read_text().splitlines()[-50:] if arquivo.exists() else [],
                    "catalogo": {"total": len(catalogo),
                                 "ultimas": [{k: r.get(k) for k in ("hash_url", "pauta", "titulo_materia", "data_coleta")}
                                             for r in sorted(catalogo, key=lambda r: r.get("data_coleta") or "")[-10:]]},
                    "rede": diagnostico.REDE,
                    "log": diagnostico.ultimas_linhas(),
                })
                return
            if caminho == "/catalogo":
                campos = ("hash_url", "pauta", "titulo_materia", "legenda_completa", "credito",
                          "url_materia", "data_coleta", "largura", "altura", "nome_arquivo", "fonte")
                lista = sorted(self.catalogo(), key=lambda r: r.get("data_coleta") or "", reverse=True)
                self.json(200, {"total": len(lista), "imagens": [{k: r.get(k) for k in campos} for r in lista]})
                return
            miniatura = caminho.startswith("/thumbs/")
            if not (caminho.startswith("/images/") or miniatura):
                self.send_error(404)
                return
            identificador = caminho.removeprefix("/thumbs/" if miniatura else "/images/")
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
            if miniatura:
                # Miniatura de 480 px para a galeria do painel, guardada em .thumbs/.
                cache = raiz / ".thumbs" / f"{identificador}.jpg"
                if not cache.is_file():
                    from PIL import Image
                    cache.parent.mkdir(exist_ok=True)
                    with Image.open(arquivo) as img:
                        img = img.convert("RGB")
                        img.thumbnail((480, 480))
                        img.save(cache, "JPEG", quality=80)
                arquivo = cache
            dados = arquivo.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(dados)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(dados)

    return ThreadingHTTPServer(("0.0.0.0", porta), Handler)
