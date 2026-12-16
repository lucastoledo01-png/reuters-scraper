"""O que fazer quando uma fonte não abre, uma fonte sem parar as outras.

Cinco casos, e cada um tem a sua resposta:

- captcha: pausa a fonte, deixa a aba aberta no desafio e espera uma pessoa.
- recusa (403, ou o aviso de acesso restrito): pausa a fonte. Nada tenta de novo
  sozinho; volta quando alguém abre a fonte com sucesso na tela remota.
- ritmo (429): pausa pelo Retry-After, ou 15 min dobrando a cada vez.
- rede: três tentativas com espera crescente, e só então falha.
- extração: a página abriu e não tem o que se procura. Cinco seguidas avisam que
  o layout mudou, sem pausar.

A pausa fica em disco: reiniciar o serviço não zera a espera.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

HOSTS = {"reuters.com": "reuters", "duckduckgo.com": "busca", "apnews.com": "ap", "cnbc.com": "cnbc", "c-span.org": "cspan"}
RITMO_INICIAL_S, RITMO_MAXIMO_S = 15 * 60, 6 * 3600
EXTRACOES_VAZIAS = 5
RESTRITO = ("access is temporarily restricted", "you have been blocked", "access denied")
DESAFIO = ("captcha-delivery.com", "verify you are human", "are you a robot", "pardon our interruption")


class FontePausada(Exception):
    def __init__(self, fonte: str, tipo: str):
        super().__init__(f"{fonte}: {tipo}")
        self.fonte, self.tipo = fonte, tipo


def fonte_de(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return next((nome for h, nome in HOSTS.items() if host == h or host.endswith("." + h)), host or "?")


def classificar(status: Optional[int], html: str, titulo: str, url: str) -> Optional[str]:
    """None quando a página serve; senão captcha, recusa, ritmo ou login."""
    baixo = (html or "").lower()
    visivel = f"{(titulo or '').lower()}\n{baixo[:8000]}"
    if "/account/sign-in" in url.lower():
        return "login"
    tem_desafio = any(m in visivel for m in DESAFIO) or (
        "datadome" in baixo and len(re.sub(r"<[^>]+>", " ", baixo).strip()) < 1000
    )
    if tem_desafio:
        # `t=bv` é o DataDome dizendo que barrou: não há desafio para resolver.
        barrado = re.search(r"[?&;]t=bv\b|['\"]t['\"]\s*:\s*['\"]bv['\"]", baixo)
        return "recusa" if barrado or any(m in visivel for m in RESTRITO) else "captcha"
    if status == 429:
        return "ritmo"
    if any(m in visivel for m in RESTRITO) or status in (401, 403):
        return "recusa"
    return None


def segundos_do_retry_after(valor: Optional[str]) -> Optional[int]:
    if not valor:
        return None
    if valor.strip().isdigit():
        return min(int(valor), RITMO_MAXIMO_S)
    try:
        from email.utils import parsedate_to_datetime

        return max(0, min(int(parsedate_to_datetime(valor).timestamp() - time.time()), RITMO_MAXIMO_S))
    except (TypeError, ValueError):
        return None


MENSAGEM = {
    "captcha": "pede uma verificação. Abra a tela do coletor e resolva; a fila volta sozinha.",
    "recusa": "recusou o acesso do servidor. Parei de tentar nessa fonte; as outras seguem.",
    "login": "pediu login. Abra a tela do coletor e entre; a fila volta sozinha.",
    "ritmo": "pediu para ir mais devagar. Volto sozinho depois da espera.",
}


class Guarda:
    def __init__(self, raiz: Path, avisar: Callable[[str], None], registrar: Callable[..., None] = lambda *_a, **_k: None,
                 agora: Callable[[], float] = time.time):
        self.caminho = raiz / "_fontes.json"
        self.avisar, self.registrar, self.agora = avisar, registrar, agora
        self.vazias: dict[str, int] = {}
        try:
            self.estado: dict[str, dict] = json.loads(self.caminho.read_text())
        except (OSError, ValueError):
            self.estado = {}

    def _salvar(self) -> None:
        tmp = self.caminho.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.estado, ensure_ascii=False, indent=1))
        os.replace(tmp, self.caminho)

    def pausa(self, fonte: str) -> Optional[dict]:
        p = self.estado.get(fonte, {}).get("pausa")
        if p and p["tipo"] == "ritmo" and self.agora() >= p["ate"]:
            self.liberar(fonte, "a espera terminou", avisa=False)
            return None
        return p

    def pode(self, fonte: str) -> bool:
        return self.pausa(fonte) is None

    def pausar(self, fonte: str, tipo: str, url: str, status: Optional[int], retry_after: Optional[int] = None) -> None:
        e = self.estado.setdefault(fonte, {})
        if e.get("pausa"):
            return
        pausa = {"tipo": tipo, "desde": self.agora(), "url": url, "status": status}
        if tipo == "ritmo":
            e["ritmos"] = e.get("ritmos", 0) + 1
            espera = retry_after or min(RITMO_INICIAL_S * 2 ** (e["ritmos"] - 1), RITMO_MAXIMO_S)
            pausa["ate"] = self.agora() + espera
        e["pausa"] = pausa
        self._salvar()
        self.registrar("pausa", fonte=fonte, tipo=tipo, status=status, url=url)
        # Um aviso por incidente: enquanto a pausa existir, nada mais é mandado.
        self.avisar(f"Coletor: {fonte} {MENSAGEM.get(tipo, tipo)}")

    def liberar(self, fonte: str, como: str, avisa: bool = True) -> None:
        e = self.estado.get(fonte, {})
        pausa = e.pop("pausa", None)
        if not pausa:
            return
        self._salvar()
        minutos = round((self.agora() - pausa["desde"]) / 60)
        self.registrar("retomada", fonte=fonte, tipo=pausa["tipo"], minutos=minutos, como=como)
        if avisa:
            self.avisar(f"Coletor: {fonte} voltou depois de {minutos} min. A fila continua de onde parou.")

    def abriu(self, fonte: str) -> None:
        if self.estado.get(fonte, {}).pop("ritmos", None):
            self._salvar()

    def extraiu(self, fonte: str, achou: bool) -> None:
        self.vazias[fonte] = 0 if achou else self.vazias.get(fonte, 0) + 1
        if self.vazias[fonte] == EXTRACOES_VAZIAS:
            self.registrar("extracao_vazia", fonte=fonte, seguidas=EXTRACOES_VAZIAS)
            self.avisar(f"Coletor: {fonte} abre, mas {EXTRACOES_VAZIAS} páginas seguidas vieram sem conteúdo. O site pode ter mudado de layout.")
