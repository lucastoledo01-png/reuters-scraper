"""O estado do worker legível de fora, sem SSH nem docker (03/12/2026).

O usuário `deploy` da VPS não alcança log de contêiner, e cada diagnóstico
dependia de alguém copiar o log do EasyPanel para o chat. Este módulo guarda as
últimas linhas do log em memória e o resultado do último teste de rede, e a API
interna os devolve em GET /status, com o mesmo token das outras rotas.
"""

import io
import sys
import threading
import time
from collections import deque

VERSAO = "quatro-niveis-1"
INICIO = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
_LINHAS: deque[str] = deque(maxlen=600)
_TRAVA = threading.Lock()
REDE: dict = {"quando": None, "resultados": []}


class _Espelho(io.TextIOBase):
    """Escreve no stdout de verdade e guarda cada linha completa no buffer."""

    def __init__(self, original):
        self.original = original
        self._resto = ""

    def write(self, texto: str) -> int:
        self.original.write(texto)
        with _TRAVA:
            self._resto += texto
            *linhas, self._resto = self._resto.split("\n")
            for linha in linhas:
                _LINHAS.append(f"{time.strftime('%H:%M:%S', time.gmtime())} {linha}")
        return len(texto)

    def flush(self) -> None:
        self.original.flush()


def espelhar_saida() -> None:
    if not isinstance(sys.stdout, _Espelho):
        sys.stdout = _Espelho(sys.stdout)
        sys.stderr = _Espelho(sys.stderr)


def ultimas_linhas(quantas: int = 300) -> list[str]:
    with _TRAVA:
        return list(_LINHAS)[-quantas:]
