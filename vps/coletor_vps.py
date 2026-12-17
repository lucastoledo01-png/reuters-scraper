"""O laço do coletor na VPS (16/12/2026).

Usa as mesmas funções do `coletor_chrome.py`, que o computador continua rodando
sem mudança. O que é daqui: cada fonte tem a própria aba, e a pausa de uma não
para as outras; a pauta interrompida volta para o começo da fila local; e o
Chrome que cai derruba este processo, para o supervisor religar com a conexão
nova em vez de girar em falso (foi o que parou o Mac em 16/12/2026).

`COLETOR_FONTES` escolhe o que roda: reuters_fotos, reuters_noticias,
reuters_videos, ap, cnbc, cspan, cnn. Sem reuters_fotos, a fila de fotos nem é
consultada, e a plataforma não conta este coletor como ligado.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from playwright.async_api import Error as PlaywrightError, async_playwright

import cnn
import coletor_chrome as cc
import noticias_reuters
import videos_site
from fontes import FontePausada, Guarda, classificar, fonte_de, segundos_do_retry_after

TODAS = ("reuters_fotos", "reuters_noticias", "reuters_videos", "ap", "cnbc", "cspan", "cnn")
INTERVALO_S = 3 * 3600
ESPERAS_DE_REDE = (5, 15, 45)
VIDEOS_POR_ABA, VIDEOS_POR_RODADA = 2, 24
EVENTOS_MAX = 3_000_000
PAGINAS_DE_VIDEO = dict(videos_site.PAGINAS)


def avisar(texto: str) -> None:
    print(f"[aviso] {texto}", flush=True)
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", json={"chat_id": chat, "text": texto}, timeout=15)
        if r.status_code != 200:
            print(f"[aviso] o Telegram recusou ({r.status_code})", flush=True)
    except Exception as exc:
        # Só o tipo: a mensagem do httpx traz o endereço, e o token está nele.
        print(f"[aviso] o Telegram não respondeu ({type(exc).__name__})", flush=True)


class Diario:
    def __init__(self, raiz: Path):
        self.caminho = raiz / "eventos.jsonl"

    def __call__(self, evento: str, **campos) -> None:
        if self.caminho.exists() and self.caminho.stat().st_size > EVENTOS_MAX:
            os.replace(self.caminho, self.caminho.with_suffix(".antigo.jsonl"))
        linha = {"quando": datetime.now(timezone.utc).isoformat(timespec="seconds"), "evento": evento, **campos}
        with self.caminho.open("a") as f:
            f.write(json.dumps(linha, ensure_ascii=False) + "\n")
        print(f"[{evento}] {json.dumps(campos, ensure_ascii=False)}", flush=True)


async def ler_quando_assentar(page, status, prazo_s: float = 25.0):
    """O HTML e o problema, depois de a página parar de mudar.

    A verificação da AP passa sozinha em segundos num navegador comum, e o
    primeiro status é 403: julgar na hora parava a fonte à toa (16/12/2026). O
    aviso da Reuters mora num quadro à parte, então ele também é lido.
    """
    fim = time.monotonic() + prazo_s
    while True:
        html = await cc._conteudo_estavel(page)
        quadros = ""
        for f in page.frames[1:]:
            if "captcha" in f.url:
                try:
                    quadros += " " + f.url + " " + await f.inner_text("body", timeout=3000)
                except PlaywrightError:
                    quadros += " " + f.url
        texto = await page.evaluate("() => document.body ? document.body.innerText.length : 0")
        # Página com texto de verdade vale pelo que mostra, e não pelo primeiro status.
        tipo = classificar(200 if texto > 800 else status, quadros + html, await page.title(), page.url)
        if tipo in (None, "ritmo", "login") or time.monotonic() >= fim:
            return html, tipo
        await asyncio.sleep(3)


async def abrir(guarda: Guarda, page, url: str):
    """O HTML da página, ou None com a fonte pausada ou a rede fora."""
    fonte = fonte_de(url)
    if not guarda.pode(fonte):
        return None
    resposta = None
    for espera in (*ESPERAS_DE_REDE, None):
        try:
            resposta = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            break
        except PlaywrightError as exc:
            if "closed" in str(exc).lower() or "crashed" in str(exc).lower():
                raise
            guarda.registrar("rede", fonte=fonte, url=url, erro=str(exc).splitlines()[0][:160], nova_tentativa_s=espera)
            if espera is None:
                return None
            await asyncio.sleep(espera)
    await cc._pausa_humana(2.0, 3.6)
    await cc._rolar_pagina(page)
    status = resposta.status if resposta else None
    html, tipo = await ler_quando_assentar(page, status)
    if tipo is None:
        guarda.abriu(fonte)
        return html
    cabecalhos = resposta.headers if resposta else {}
    guarda.pausar(fonte, tipo, url, status, segundos_do_retry_after(cabecalhos.get("retry-after")))
    return None


# Na AP o endereço do vídeo está no texto da página. Tocar o vídeo e os anúncios
# só gasta memória: duas páginas passaram de 3 GB em 80 segundos (16/12/2026).
SEM_TOCAR = {"ap"}
TOCADOR = re.compile(r"\.(m3u8|mpd|ts|m4s|mp4|webm|aac)(\?|$)|jwpcdn\.com|jwplatform\.com|imasdk\.googleapis|doubleclick\.net|googlesyndication|taboola|amazon-adsystem", re.I)


async def sem_tocar(rota) -> None:
    pedido = rota.request
    if pedido.resource_type == "media" or TOCADOR.search(pedido.url):
        await rota.abort()
    else:
        await rota.continue_()


class Abas:
    """Uma aba por fonte. A aba da fonte pausada fica como está, para a pessoa resolver."""

    def __init__(self, context):
        self.context, self.abas = context, {}

    async def pegar(self, nome: str):
        aba = self.abas.get(nome)
        if aba is None or aba.is_closed():
            aba = self.abas[nome] = await self.context.new_page()
            if nome in SEM_TOCAR:
                await aba.route("**/*", sem_tocar)
        return aba

    async def fechar(self, nome: str, guarda: Guarda) -> None:
        if not guarda.pode(nome):
            return
        aba = self.abas.pop(nome, None)
        if aba and not aba.is_closed():
            await aba.close()


async def vigiar(context, guarda: Guarda) -> None:
    """Vê, sem recarregar nada, se alguém já resolveu a fonte em qualquer aba."""
    for fonte in list(guarda.estado):
        pausa = guarda.pausa(fonte)
        if not pausa or pausa["tipo"] == "ritmo":
            continue
        for aba in context.pages:
            if aba.is_closed() or fonte_de(aba.url) != fonte:
                continue
            try:
                html, titulo = await aba.content(), await aba.title()
                texto = await aba.evaluate("() => document.body ? document.body.innerText.length : 0")
            except PlaywrightError:
                continue
            if texto > 800 and classificar(200, html, titulo, aba.url) is None:
                guarda.liberar(fonte, "resolvido na tela")
                break


class Retomar:
    def __init__(self, raiz: Path):
        self.caminho = raiz / "_retomar.json"
        try:
            self.termos: list[str] = json.loads(self.caminho.read_text())
        except (OSError, ValueError):
            self.termos = []

    def _salvar(self) -> None:
        self.caminho.write_text(json.dumps(self.termos, ensure_ascii=False))

    def guardar(self, termo: str) -> None:
        if termo not in self.termos:
            self.termos.append(termo)
            self._salvar()

    def tirar(self, termo: str) -> None:
        if termo in self.termos:
            self.termos.remove(termo)
            self._salvar()


async def coletar_termo(page, termo: str, raiz: Path, guarda: Guarda, acervo: dict, servidor: str, segredo: str,
                        max_fotos: int = cc.QUOTA_NORMAL_IMAGENS, max_urls: int = cc.QUOTA_NORMAL_URLS) -> int:
    """As fotos novas de uma pauta, entregues uma a uma. Levanta FontePausada se a Reuters parar no meio."""
    catalogo, progresso = acervo["catalogo"], acervo["progresso"]
    pasta = cc.PastaPauta(raiz, termo)
    ja = sum(1 for r in catalogo.registros if r.get("pauta") == termo)
    if ja >= max_fotos:
        return ja
    urls = await cc.buscar_urls_chrome(page, termo, max_urls * 3, modo_fila=True)
    if not guarda.pode("reuters"):
        raise FontePausada("reuters", guarda.pausa("reuters")["tipo"])
    sem_foto = 0
    for url in [u for u in urls if not progresso.concluida(u)][:max_urls]:
        if pasta.salvas_agora + ja >= max_fotos or sem_foto >= 8:
            break
        await asyncio.sleep(random.uniform(*cc.PAUSA_ENTRE_MATERIAS))
        html = await cc.abrir_pagina_chrome(page, url)
        if html is None:
            progresso.marcar(url, termo, completa=False, novas=0, status="erro")
            sem_foto += 1
            continue
        cands, titulo, tipo = cc.extrair_imagens_pagina(html, url, termo)
        print(f"  -> {tipo}: {titulo[:80]!r} ({len(cands)} imagem(ns)) {url}", flush=True)
        guarda.extraiu("reuters", bool(titulo))
        antes, completa = pasta.salvas_agora, True
        for cand in cands:
            if pasta.salvas_agora + ja >= max_fotos:
                completa = False
                break
            if catalogo.ja_baixada(cand.hash_url) or not cand.url_download:
                continue
            if not cc.foto_e_da_pauta_ou_apelido(termo, cand.legenda or "", cand.titulo_materia or ""):
                continue
            dados = await cc.baixar_bytes_chrome(page, cand.url_download, referer=url)
            if dados is None:
                completa = False
                continue
            if await cc.processar_candidata(None, pasta, catalogo, cand, dados=dados):
                if segredo:
                    entregar(catalogo.registros[-1], raiz, guarda, acervo, servidor, segredo)
                await asyncio.sleep(random.uniform(*cc.PAUSA_ENTRE_IMAGENS))
        novas = pasta.salvas_agora - antes
        sem_foto = 0 if novas else sem_foto + 1
        progresso.marcar(url, termo, completa=completa, novas=novas, status="ok" if novas else "sem_imagens")
    return pasta.salvas_agora


def entregar(registro: dict, raiz: Path, guarda: Guarda, acervo: dict, servidor: str, segredo: str) -> None:
    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0)) as cliente:
            r = cc.enviar_registro(cliente, raiz, servidor, segredo, registro, acervo["enviadas"], acervo["recusadas"], True)
    except PermissionError:
        raise
    except Exception as exc:
        # Fica no catálogo sem marca de enviada: `enviar_pendentes` tenta de novo.
        r = f"erro de rede ({type(exc).__name__})"
    cc._salvar_set(raiz / "_enviadas.json", acervo["enviadas"])
    cc._salvar_set(raiz / "_recusadas.json", acervo["recusadas"])
    guarda.registrar("entrega", resultado=r, pauta=registro.get("pauta"), arquivo=registro.get("nome_arquivo"))


def ligar_a_guarda(guarda: Guarda) -> None:
    """As funções do coletor passam a abrir páginas pela guarda; a Reuters parada interrompe a pauta."""

    async def com_interrupcao(page, url, ao_captcha=None):
        html = await abrir(guarda, page, url)
        if html is None and fonte_de(url) == "reuters" and not guarda.pode("reuters"):
            raise FontePausada("reuters", guarda.pausa("reuters")["tipo"])
        return html

    cc.abrir_pagina_chrome = com_interrupcao


def novo_acervo(raiz: Path) -> dict:
    return {
        "catalogo": cc.Catalogo(raiz), "progresso": cc.Progresso(raiz),
        "enviadas": cc._carregar_set(raiz / "_enviadas.json"), "recusadas": cc._carregar_set(raiz / "_recusadas.json"),
    }


async def videos_em_lotes(fonte: str, abas: Abas, guarda: Guarda, abrir_calado, raiz: Path, servidor: str, segredo: str) -> int:
    """Dois vídeos por aba, entregues na hora. O Chrome guarda a memória de uma
    página para a outra na mesma aba, e a lista inteira de uma vez passava de 3 GB."""
    videos_site.PAGINAS, videos_site.MAX_POR_SITE = {fonte: PAGINAS_DE_VIDEO[fonte]}, VIDEOS_POR_ABA
    def abertos() -> set[str]:
        return videos_site._carregar(raiz / videos_site.ENVIADOS) | videos_site._carregar(raiz / videos_site.VISTOS)

    gravados, ja = 0, abertos()
    for _ in range(VIDEOS_POR_RODADA // VIDEOS_POR_ABA):
        gravados += await videos_site.coletar_videos(await abas.pegar(fonte), abrir_calado, raiz, servidor, segredo)
        await abas.fechar(fonte, guarda)
        agora = abertos()
        if agora == ja or not guarda.pode(fonte):
            break
        ja = agora
    return gravados


async def rodar(raiz: Path, cdp: str, servidor: str, segredo: str, ligadas: set[str]) -> None:
    diario = Diario(raiz)
    guarda = Guarda(raiz, avisar, diario)
    ligar_a_guarda(guarda)
    acervo, retomar = novo_acervo(raiz), Retomar(raiz)
    fila = cc.FilaRemota(servidor, segredo) if "reuters_fotos" in ligadas else None
    if fila:
        fila.iniciar()
    proxima = {f: 0.0 for f in ligadas if f != "reuters_fotos"}
    proximo_envio = proximo_resumo = 0.0
    feitas: dict[str, float] = {}
    repetida: dict[str, float] = {}

    async def abrir_calado(page, url, ao_captcha=None):
        # Passar pela página vazia solta a memória do vídeo anterior antes do próximo.
        await page.goto("about:blank")
        return await abrir(guarda, page, url)

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp)
        context = browser.contexts[0]
        abas = Abas(context)
        diario("partida", fontes=sorted(ligadas), abas=len(context.pages))
        while browser.is_connected():
            paradas = {f for f in guarda.estado if not guarda.pode(f)}
            await vigiar(context, guarda)
            for nome in proxima:
                # A fonte que voltou perdeu a rodada dela: repete agora, no máximo uma vez por hora.
                fonte = "reuters" if nome.startswith("reuters") else nome
                if fonte in paradas and guarda.pode(fonte) and time.monotonic() - repetida.get(nome, -1e9) > 3600:
                    repetida[nome] = time.monotonic()
                    proxima[nome] = 0.0
            for nome in sorted(proxima):
                fonte = "reuters" if nome.startswith("reuters") else nome
                if time.monotonic() < proxima[nome] or not guarda.pode(fonte):
                    continue
                proxima[nome] = time.monotonic() + INTERVALO_S
                inicio, n, erro = time.monotonic(), 0, None
                try:
                    if nome == "cnn":
                        # Sem Chrome: a CNN declara lista, arquivo e legenda (`cnn.py`).
                        n = await asyncio.to_thread(cnn.coletar, raiz, servidor, segredo)
                    elif nome == "reuters_noticias":
                        page = await abas.pegar(fonte)
                        n = await noticias_reuters.coletar_noticias(page, abrir_calado, raiz, servidor, segredo)
                    else:
                        n = await videos_em_lotes(fonte, abas, guarda, abrir_calado, raiz, servidor, segredo)
                except Exception as exc:
                    erro = f"{type(exc).__name__}: {exc}"[:200]
                    proxima[nome] = time.monotonic() + 1800
                diario("rodada", fonte=nome, gravados=n, segundos=round(time.monotonic() - inicio), erro=erro)
                await abas.fechar(fonte, guarda)
            if fila and guarda.pode("reuters"):
                novos = [i["termo"] for i in fila.proximas() if time.monotonic() - feitas.get(i["termo"], -1e9) > 1200]
                for termo in [*retomar.termos, *[t for t in novos if t not in retomar.termos]][:1]:
                    await uma_pauta(termo, abas, raiz, guarda, acervo, retomar, fila, feitas, servidor, segredo)
            if time.monotonic() >= proximo_envio:
                proximo_envio = time.monotonic() + 600
                await asyncio.to_thread(cc.enviar_pendentes, raiz, servidor, segredo, True)
            if time.monotonic() >= proximo_resumo:
                proximo_resumo = time.monotonic() + 3600
                diario("resumo", **recursos(), pausadas=[f for f in guarda.estado if not guarda.pode(f)], a_retomar=len(retomar.termos))
            await asyncio.sleep(5)
    raise SystemExit("o Chrome caiu: saio para o supervisor religar")


async def uma_pauta(termo, abas, raiz, guarda, acervo, retomar, fila, feitas, servidor, segredo) -> None:
    feitas[termo] = time.monotonic()
    fila.retirar(termo)
    inicio, fotos, estado, motivo = time.monotonic(), 0, "sem_resultado", None
    try:
        await asyncio.to_thread(fila.estado, termo, "coletando", 0)
        fotos = await coletar_termo(await abas.pegar("reuters"), termo, raiz, guarda, acervo, servidor, segredo)
        estado = "ok" if fotos else "sem_resultado"
        retomar.tirar(termo)
    except FontePausada as exc:
        # A plataforma fica sabendo, e a pauta volta quando a fonte voltar.
        estado, motivo = ("captcha" if exc.tipo in ("captcha", "login") else "bloqueado"), str(exc)
        retomar.guardar(termo)
    except Exception as exc:
        estado, motivo = "erro", cc.registrar_erro(termo, exc)
        retomar.tirar(termo)
    try:
        await asyncio.to_thread(fila.estado, termo, estado, fotos, motivo)
    except Exception as exc:
        cc.registrar_erro(termo, exc)
    guarda.registrar("pauta", termo=termo, estado=estado, fotos=fotos, segundos=round(time.monotonic() - inicio), motivo=motivo)


def recursos() -> dict:
    def ler(caminho: str) -> str:
        try:
            return Path(caminho).read_text().strip()
        except OSError:
            return ""

    memoria = ler("/sys/fs/cgroup/memory.current")
    cpu = dict(l.split() for l in ler("/sys/fs/cgroup/cpu.stat").splitlines() if len(l.split()) == 2)
    processos = ler("/sys/fs/cgroup/pids.current")
    return {
        "memoria_mb": int(memoria) // 2**20 if memoria.isdigit() else None,
        "cpu_s": int(cpu.get("usage_usec", 0)) // 1_000_000,
        "processos": int(processos) if processos.isdigit() else None,
    }


def main() -> None:
    raiz = Path(os.environ["ACERVO_PATH"])
    pedidas = {f.strip() for f in os.environ.get("COLETOR_FONTES", ",".join(TODAS)).split(",") if f.strip()}
    estranhas = pedidas - set(TODAS)
    if estranhas:
        sys.exit(f"COLETOR_FONTES com nome desconhecido: {sorted(estranhas)}")
    segredo = cc.ler_segredo(Path("/nao-existe"))
    cc.configurar_log(raiz, segredo)
    asyncio.run(rodar(raiz, os.environ.get("COLETOR_CDP", "http://127.0.0.1:9333"), cc.SERVIDOR_PADRAO, segredo, pedidas))


if __name__ == "__main__":
    main()
