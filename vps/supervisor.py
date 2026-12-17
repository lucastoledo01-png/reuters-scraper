"""Liga a tela virtual, o Chrome, o acesso remoto e o coletor, e os mantém de pé.

Uma instância só por perfil: a trava em /dados segura a segunda (o EasyPanel
pode subir a nova versão antes de derrubar a antiga). Processo que cai volta
com espera crescente, e depois de cair demais fica parado, com o motivo no log,
em vez de girar em falso.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

DADOS = Path(os.environ.get("COLETOR_DADOS", "/dados"))
PERFIL = DADOS / "chrome_perfil"
ACERVO = DADOS / "acervo"
CDP = 9333
TELA = ":99"
QUEDAS_SEGUIDAS = 6
DIAS_DE_LOG = 7
DIAS_DA_FOTO_ENTREGUE = 2


def log(texto: str) -> None:
    print(f"[supervisor] {time.strftime('%d/%m %H:%M:%S')} {texto}", flush=True)


class Processo:
    def __init__(self, nome: str, comando: list[str], env: dict[str, str] | None = None, espera: float = 0.0, calado: bool = False):
        self.nome, self.comando, self.espera = nome, comando, espera
        self.env = {**os.environ, "DISPLAY": TELA, **(env or {})}
        self.saida = subprocess.DEVNULL if calado else None
        self.proc: subprocess.Popen | None = None
        self.inicio = 0.0
        self.quedas = 0
        self.proximo = 0.0
        self.desistiu = False

    def ligar(self) -> None:
        log(f"ligando {self.nome}")
        self.proc = subprocess.Popen(self.comando, env=self.env, start_new_session=True, stdout=self.saida, stderr=self.saida)
        self.inicio = time.monotonic()
        if self.espera:
            time.sleep(self.espera)

    def conferir(self) -> None:
        if self.desistiu:
            return
        if self.proc is None:
            if time.monotonic() >= self.proximo:
                self.ligar()
            return
        codigo = self.proc.poll()
        if codigo is None:
            if self.quedas and time.monotonic() - self.inicio > 600:
                self.quedas = 0
            return
        self.proc = None
        self.quedas += 1
        if self.quedas >= QUEDAS_SEGUIDAS:
            self.desistiu = True
            log(f"{self.nome} caiu {self.quedas} vezes seguidas (código {codigo}): fica parado até alguém reiniciar o serviço")
            return
        pausa = min(300, 5 * 2 ** (self.quedas - 1))
        self.proximo = time.monotonic() + pausa
        log(f"{self.nome} caiu (código {codigo}); volta em {pausa} s")

    def desligar(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)


def pegar_a_trava():
    arquivo = (DADOS / ".perfil-em-uso").open("w")
    avisou = False
    while True:
        try:
            fcntl.flock(arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return arquivo
        except OSError:
            if not avisou:
                log("outra instância está com o perfil do Chrome; espero ela sair")
                avisou = True
            time.sleep(2)


def limpar() -> None:
    """Só apaga a foto que a plataforma confirmou, depois de 2 dias, e log velho."""
    import json

    agora = time.time()
    for arq in (ACERVO / "logs").glob("*.log"):
        if agora - arq.stat().st_mtime > DIAS_DE_LOG * 86400:
            arq.unlink(missing_ok=True)
    try:
        enviadas = set(json.loads((ACERVO / "_enviadas.json").read_text()))
        catalogo = json.loads((ACERVO / "catalogo_geral.json").read_text())
    except (OSError, ValueError):
        return
    n = 0
    for r in catalogo if isinstance(catalogo, list) else []:
        rel = r.get("caminho_relativo")
        if r.get("hash_url") not in enviadas or not rel:
            continue
        foto = (ACERVO / rel).resolve()
        if ACERVO.resolve() in foto.parents and foto.is_file() and agora - foto.stat().st_mtime > DIAS_DA_FOTO_ENTREGUE * 86400:
            foto.unlink()
            n += 1
    if n:
        log(f"limpeza: {n} foto(s) já entregues saíram do disco")


def main() -> None:
    for pasta in (PERFIL, ACERVO, ACERVO / "logs"):
        pasta.mkdir(parents=True, exist_ok=True)
    trava = pegar_a_trava()  # noqa: F841, a referência mantém a trava
    for nome in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        (PERFIL / nome).unlink(missing_ok=True)

    processos = [
        Processo("tela", ["Xvfb", TELA, "-screen", "0", "1280x900x24", "-nolisten", "tcp"], espera=1.5),
        Processo("janelas", ["openbox"]),
        Processo("chrome", [
            "dbus-run-session", "--", "google-chrome-stable",
            f"--remote-debugging-port={CDP}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={PERFIL}",
            "--no-first-run", "--no-default-browser-check", "--start-maximized",
            # O contêiner não tem permissão para o sandbox do Chrome, e o /dev/shm tem 64 MB.
            "--no-sandbox", "--disable-dev-shm-usage",
            # A página anterior guardada na memória somou 3 GB numa rodada da AP (16/12/2026).
            "--disable-features=BackForwardCache",
            # Uma extensão de VPN gratuita no perfil fazia o Chrome sair por um IP
            # compartilhado, e a AP passou a responder 403 (16/12/2026). Ela continua
            # instalada; tirar esta linha a religa.
            "--disable-extensions",
            "about:blank",
        ], espera=4, calado=True),
        Processo("vnc", ["x11vnc", "-display", TELA, "-localhost", "-rfbport", "5900", "-nopw", "-forever", "-shared", "-quiet", "-noxdamage"], espera=1),
        Processo("portao", [sys.executable, "/app/vps/portao.py"]),
    ]
    modo = os.environ.get("COLETOR_MODO", "parado").strip().lower()
    if modo == "fila":
        processos.append(Processo("coletor", [sys.executable, "/app/vps/coletor_vps.py"], env={
            "ACERVO_PATH": str(ACERVO), "COLETOR_CDP": f"http://127.0.0.1:{CDP}",
        }))
    log(f"modo do coletor: {modo}; disco livre {shutil.disk_usage(DADOS).free // 2**30} GB")

    parar = {"sim": False}
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: parar.update(sim=True))
    proxima_limpeza = 0.0
    while not parar["sim"]:
        for p in processos:
            p.conferir()
        if time.monotonic() >= proxima_limpeza:
            proxima_limpeza = time.monotonic() + 3600
            try:
                limpar()
            except Exception as exc:
                log(f"limpeza falhou: {exc}")
        time.sleep(1)
    log("encerrando")
    for p in reversed(processos):
        p.desligar()


if __name__ == "__main__":
    main()
