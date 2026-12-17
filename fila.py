"""A fila das pautas aprovadas e o estado do coletor (03/12/2026).

Nível 1 dos quatro: o coletor que roda no computador de quem produz o dia lê a
fila, busca as fotos e relata o que aconteceu com cada pauta. O Claude, na
tarefa da foto, lê esse estado e decide na hora se desce para o banco, o Apify
ou o Commons, sem esperar prazo nenhum.
"""

from __future__ import annotations

import fcntl
import json
from datetime import datetime, timezone
from pathlib import Path

ARQUIVO = "_fila.json"
ESTADOS = {"pendente", "coletando", "ok", "sem_resultado", "captcha", "bloqueado", "erro"}
COLETOR_ONLINE_SEGUNDOS = 120
RENOVA_SEGUNDOS = 12 * 3600


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pode_renovar(pauta: dict) -> bool:
    """O termo atendido volta à fila no dia seguinte (17/12/2026): "Trump" ficava "ok" para sempre, sem foto nova."""
    if pauta.get("estado") in ("sem_resultado", "erro"):
        return True
    try:
        idade = datetime.now(timezone.utc) - datetime.fromisoformat(str(pauta.get("atualizada")))
    except ValueError:
        return True
    return idade.total_seconds() > RENOVA_SEGUNDOS


class Fila:
    def __init__(self, raiz: Path):
        self.caminho = raiz / ARQUIVO
        self.trava = raiz / ".fila.lock"

    def _ler(self) -> dict:
        try:
            dados = json.loads(self.caminho.read_text())
            return dados if isinstance(dados, dict) else {}
        except (OSError, ValueError):
            return {}

    def _mudar(self, mudanca) -> dict:
        with self.trava.open("a") as t:
            fcntl.flock(t, fcntl.LOCK_EX)
            dados = self._ler()
            dados.setdefault("pautas", {})
            dados.setdefault("coletor", {})
            mudanca(dados)
            tmp = self.caminho.with_suffix(".tmp")
            tmp.write_text(json.dumps(dados, ensure_ascii=False))
            tmp.replace(self.caminho)
            fcntl.flock(t, fcntl.LOCK_UN)
            return dados

    def enfileirar(self, termos: list[dict]) -> int:
        novos = 0

        def m(d):
            nonlocal novos
            for t in termos:
                termo = str(t.get("termo") or "").strip()
                if not termo or len(termo) > 300:
                    continue
                atual = d["pautas"].get(termo)
                if atual and not _pode_renovar(atual):
                    continue
                d["pautas"][termo] = {"estado": "pendente", "story_id": t.get("story_id"),
                                      "criada": _agora(), "atualizada": _agora(), "fotos": 0, "motivo": None}
                novos += 1
        self._mudar(m)
        return novos

    def pendentes(self, coletor: str | None) -> list[dict]:
        """O que o coletor pega. Ler a fila conta como sinal de vida dele."""
        def m(d):
            d["coletor"] = {"visto": _agora(), "nome": coletor or "coletor"}
        d = self._mudar(m)
        return [{"termo": k, **v} for k, v in d["pautas"].items() if v.get("estado") in ("pendente", "coletando")]

    def relatar(self, termo: str, estado: str, fotos: int = 0, motivo: str | None = None,
                coletor: str | None = None) -> bool:
        if estado not in ESTADOS:
            return False

        def m(d):
            atual = d["pautas"].setdefault(termo, {"criada": _agora(), "story_id": None})
            atual.update({"estado": estado, "fotos": int(fotos or 0), "motivo": motivo, "atualizada": _agora()})
            d["coletor"] = {"visto": _agora(), "nome": coletor or d["coletor"].get("nome") or "coletor"}
        self._mudar(m)
        return True

    def estado(self, termo: str | None = None) -> dict:
        d = self._ler()
        coletor = d.get("coletor") or {}
        online = False
        if coletor.get("visto"):
            idade = (datetime.now(timezone.utc) - datetime.fromisoformat(coletor["visto"])).total_seconds()
            online = idade <= COLETOR_ONLINE_SEGUNDOS
            coletor = {**coletor, "segundos_desde_o_ultimo_sinal": int(idade)}
        saida = {"coletor": {**coletor, "online": online}}
        if termo is not None:
            saida["pauta"] = (d.get("pautas") or {}).get(termo)
        else:
            saida["pautas"] = d.get("pautas") or {}
        return saida
