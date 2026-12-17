#!/usr/bin/env python3
"""Coleta fotos em alta da Reuters usando o Google Chrome real no Mac e envia ao eua.journal.

Conecta via CDP (porta de depuracao) a uma janela do Google Chrome real,
faz buscas pelas pautas informadas, abre materias/galerias como navegacao humana,
extrai fotos >= 1000x560 (2400px quando disponivel) com contexto completo
(titulo, legenda, credito, URL), grava em pasta local com metadados EXIF/XMP e
envia as fotos aprovadas no filtro da pauta para o servidor do eua.journal.

Uso:
    python coletor_chrome.py "Donald Trump" "Federal Reserve"
    python coletor_chrome.py --arquivo pautas-mac.txt
    python coletor_chrome.py --arquivo pautas-mac.txt --so-local
    python coletor_chrome.py --so-enviar
    python coletor_chrome.py --fila
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import functools
import json
import logging
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urljoin, urlparse

import httpx
from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Page, async_playwright

from apify_reuters import foto_e_da_pauta
from trava_arquivo import trava_exclusiva
from reuters_images import (
    PAUSA_ENTRE_IMAGENS,
    PAUSA_ENTRE_MATERIAS,
    Catalogo,
    PastaPauta,
    Progresso,
    extrair_imagens_pagina,
    normalizar_url_reuters,
    processar_candidata,
)
import reuters_scraper as rs
import noticias_reuters
import videos_site
import youtube_coletor

print = functools.partial(print, flush=True)

PADRAO_PASTA_LOCAL = Path.home() / "eua-acervo-local"
PADRAO_SEGREDO = Path.home() / "Applications" / "AI Projects" / "Claude" / "csltia" / ".env.easypanel-web"
SERVIDOR_PADRAO = os.environ.get("EUA_SERVIDOR") or "https://euajournal.com"
MAX_UPLOAD_BYTES = 40 * 1024 * 1024
INTERVALO_FILA = 45
LOG = logging.getLogger("coletor")
_SEGREDO_LOG = ""


class _OcultarSegredo(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        texto = record.getMessage()
        if _SEGREDO_LOG:
            texto = texto.replace(_SEGREDO_LOG, "[oculto]")
        record.msg = re.sub(r"(?i)Authorization\s*[:=]\s*Bearer\s+\S+", "[cabecalho oculto]", texto)
        record.args = ()
        return True


def configurar_log(raiz: Path, segredo: Optional[str]) -> Path:
    global _SEGREDO_LOG
    _SEGREDO_LOG = segredo or ""
    pasta = raiz / "logs"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"coletor-{date.today().isoformat()}.log"
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    LOG.addFilter(_OcultarSegredo())
    formato = logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S")
    for handler in (logging.FileHandler(caminho, encoding="utf-8"), logging.StreamHandler(sys.stdout)):
        handler.setFormatter(formato)
        LOG.addHandler(handler)
    return caminho


def registrar_materia(pauta: str, estado: str, novas: int, inicio: float, erro: Optional[str] = None) -> None:
    LOG.info("materia | pauta=%s | estado=%s | fotos_novas=%s | segundos=%.1f%s",
             pauta, estado, novas, time.monotonic() - inicio,
             f" | erro={erro}" if erro else "")


def registrar_erro(pauta: str, exc: Exception) -> str:
    mensagem = f"{type(exc).__name__}: {exc}"
    LOG.error("erro | pauta=%s | %s\n%s", pauta, mensagem, traceback.format_exc())
    return mensagem[:500]


def pauta_esgotada_recente(progresso: Progresso, pauta: str) -> bool:
    valor = progresso.esgotada_em(pauta)
    try:
        return 0 <= (date.today() - date.fromisoformat(valor)).days < 3
    except (TypeError, ValueError):
        return False


def marcar_pauta_esgotada(progresso: Progresso, pauta: str) -> None:
    progresso.marcar_esgotada(pauta, date.today().isoformat())


async def _conteudo_estavel(page: Page, tentativas: int = 4) -> str:
    for tentativa in range(tentativas):
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PlaywrightError:
            pass
        try:
            return await page.content()
        except PlaywrightError as exc:
            if "navigating" not in str(exc).lower() or tentativa == tentativas - 1:
                raise
            await asyncio.sleep(1.5)
    raise RuntimeError("conteudo indisponivel")

QUOTA_NORMAL_IMAGENS = 10
QUOTA_NORMAL_URLS = 20
QUOTA_QUENTE_IMAGENS = 25
QUOTA_QUENTE_URLS = 45

PAUTAS_QUENTES = {
    "donald trump",
    "joe biden",
    "kamala harris",
    "jd vance",
    "marco rubio",
    "jerome powell",
    "federal reserve",
    "white house",
    "supreme court",
    "capitol hill",
    "elon musk",
    "sam altman",
    "jensen huang",
    "nvidia",
    "openai",
    "apple",
    "google",
    "microsoft",
    "tesla",
    "lula",
    "jair bolsonaro",
    "alexandre de moraes",
    "fernando haddad",
    "wall street",
    "stock market",
    "inflation",
    "interest rates",
    "tariffs",
    "immigrants",
    "deportation",
    "u.s.-mexico border",
    "bitcoin",
    "artificial intelligence",
}


def ler_segredo(arquivo: Path) -> str:
    """Le CRON_SECRET da variavel EUA_CRON_SECRET ou do arquivo .env.easypanel-web."""
    env_val = os.environ.get("EUA_CRON_SECRET", "").strip()
    if env_val:
        return env_val
    if not arquivo.is_file():
        sys.exit(f"Arquivo de segredo nao encontrado: {arquivo}")
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        if linha.startswith("CRON_SECRET="):
            valor = linha.split("=", 1)[1].strip().strip('"').strip("'")
            if valor:
                return valor
    sys.exit(f"CRON_SECRET nao encontrado em {arquivo}")


def ler_pautas(pautas_cli: list[str], arquivo: Optional[Path]) -> list[tuple[str, bool]]:
    """Retorna lista de (pauta, eh_quente) sem duplicatas, preservando ordem."""
    itens: list[tuple[str, bool]] = []
    vistos: set[str] = set()

    def adicionar(raw: str, quente_secao: bool = False) -> None:
        limpa = raw.strip()
        if not limpa:
            return
        quente = quente_secao
        if limpa.lower().endswith("[quente]"):
            limpa = limpa[:-8].strip()
            quente = True
        if not limpa:
            return
        if "|" in limpa:
            nome, *outros = [p.strip() for p in limpa.split("|")]
            if not nome:
                return
            APELIDOS[nome.lower()] = [o for o in outros if o]
            limpa = nome
        chave = limpa.lower()
        if chave in PAUTAS_QUENTES:
            quente = True
        if chave not in vistos:
            vistos.add(chave)
            itens.append((limpa, quente))

    for p in pautas_cli:
        adicionar(p)

    alvo = arquivo
    if not itens and alvo is None:
        base = Path(__file__).resolve().parent
        for candidato in (Path("pautas.txt"), base / "pautas.txt", base / "pautas-mac.txt"):
            if candidato.is_file():
                alvo = candidato
                break
    if alvo is not None:
        if not alvo.is_file():
            sys.exit(f"Arquivo de pautas nao encontrado: {alvo}")
        quente_secao = False
        for linha in alvo.read_text(encoding="utf-8").splitlines():
            s = linha.strip()
            if not s:
                continue
            if s.startswith("#"):
                low = s.lower()
                if "temperatura: alta" in low or "temperatura: quente" in low:
                    quente_secao = True
                elif "temperatura: normal" in low:
                    quente_secao = False
                continue
            adicionar(s, quente_secao=quente_secao)
    return itens


def _cdp_ativo(cdp_url: str) -> bool:
    try:
        r = httpx.get(f"{cdp_url.rstrip('/')}/json/version", timeout=2.0)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def _porta_do_perfil(perfil: Path) -> Optional[str]:
    arquivo = perfil / "DevToolsActivePort"
    if not arquivo.is_file():
        return None
    try:
        linhas = arquivo.read_text(encoding="utf-8").splitlines()
        if linhas and linhas[0].strip().isdigit():
            url = f"http://127.0.0.1:{linhas[0].strip()}"
            if _cdp_ativo(url):
                return url
    except OSError:
        pass
    return None


def _porta_livre(preferida: int = 9333) -> int:
    for porta in [preferida, *range(9334, 9360)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", porta)) != 0:
                return porta
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def encontrar_chrome() -> Optional[Path]:
    configurado = os.environ.get("CHROME_PATH")
    if configurado:
        caminho = Path(configurado).expanduser()
        if caminho.is_file():
            return caminho
    if sys.platform == "darwin":
        caminho = Path("/Applications") / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
        if caminho.is_file():
            return caminho
    elif sys.platform == "win32":
        for variavel in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(variavel)
            if base:
                caminho = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
                if caminho.is_file():
                    return caminho
    else:
        for nome in ("google-chrome", "google-chrome-stable", "chromium"):
            encontrado = shutil.which(nome)
            if encontrado:
                return Path(encontrado)
    return None


def garantir_uma_aba(cdp_url: str) -> None:
    """Chrome aberto sem nenhuma janela recusa a conexao do Playwright
    ("Browser context management is not supported"), e o coletor morria na
    partida (06/12/2026). Antes de conectar, abre uma aba em branco se nao
    houver nenhuma."""
    base = cdp_url.rstrip("/")
    try:
        abas = httpx.get(f"{base}/json/list", timeout=5).json()
        if not any(a.get("type") == "page" for a in abas):
            httpx.put(f"{base}/json/new?about:blank", timeout=5)
            time.sleep(1.5)
            print("[chrome] o Chrome do coletor estava sem janela; abri uma aba")
    except Exception as exc:
        print(f"[chrome] nao consegui conferir as abas ({exc}); sigo assim mesmo")


def garantir_chrome_cdp(cdp_url: Optional[str], perfil: Path) -> tuple[str, Optional[subprocess.Popen]]:
    """Conecta a Chrome CDP ja ativo ou abre o Google Chrome real em porta livre."""
    if cdp_url and _cdp_ativo(cdp_url):
        print(f"[chrome] conectado ao Chrome ja aberto em {cdp_url}")
        return cdp_url, None

    url_perfil = _porta_do_perfil(perfil)
    if url_perfil:
        print(f"[chrome] reutilizando janela aberta do perfil em {url_perfil}")
        return url_perfil, None

    chrome_bin = encontrar_chrome()
    if chrome_bin is None:
        sys.exit("Google Chrome nao encontrado. Instale o Google Chrome ou defina CHROME_PATH.")

    porta = _porta_livre(9333)
    alvo_cdp = f"http://127.0.0.1:{porta}"
    perfil.mkdir(parents=True, exist_ok=True)
    print(f"[chrome] abrindo Google Chrome real (perfil: {perfil}, porta CDP: {porta})")
    proc = subprocess.Popen(
        [
            str(chrome_bin),
            f"--remote-debugging-port={porta}",
            f"--user-data-dir={perfil}",
            "--no-first-run",
            "--no-default-browser-check",
            "https://www.reuters.com/",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    limite = time.monotonic() + 25.0
    while time.monotonic() < limite:
        if _cdp_ativo(alvo_cdp):
            return alvo_cdp, proc
        time.sleep(0.4)
    proc.terminate()
    sys.exit(f"Chrome iniciou, mas o CDP nao respondeu em {alvo_cdp}")


def _parece_bloqueio_ou_captcha(html: str, url_atual: str, titulo: str) -> Optional[str]:
    low = (html or "").lower()
    tlow = (titulo or "").lower()
    visivel = f"{tlow}\n{low[:6000]}"
    for marcador in ("captcha-delivery.com", "verify you are human", "are you a robot", "access denied"):
        if marcador in visivel:
            return marcador
    if "datadome" in low and len(re.sub(r"<[^>]+>", " ", low).strip()) < 1000:
        return "datadome"
    if "/account/sign-in" in url_atual.lower():
        return "login"
    return None


async def _pausa_humana(minimo: float = 1.5, maximo: float = 3.2) -> None:
    await asyncio.sleep(random.uniform(minimo, maximo))


async def _rolar_pagina(page: Page) -> None:
    try:
        await page.evaluate("window.scrollBy({top: 450, behavior: 'smooth'})")
        await asyncio.sleep(random.uniform(0.6, 1.1))
        await page.evaluate("window.scrollBy({top: 450, behavior: 'smooth'})")
        await asyncio.sleep(random.uniform(0.5, 0.9))
    except Exception:
        pass


# Quanto o modo lista espera alguém resolver uma verificação, e quanto respira depois de pular.
ESPERA_DO_CAPTCHA_S = 180
PAUSA_DEPOIS_DO_CAPTCHA_S = 120


async def abrir_pagina_chrome(page: Page, url: str, ao_captcha=None) -> Optional[str]:
    """Abre a URL na aba do Chrome, espera renderizacao e pausa se houver captcha."""
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    except Exception as exc:
        registrar_erro(url, exc)
        print(f"    [erro] falha ao abrir {url}: {exc}")
        return None
    await _pausa_humana(2.0, 3.6)
    await _rolar_pagina(page)
    for tentativa in range(2):
        html = await _conteudo_estavel(page)
        titulo = await page.title()
        problema = _parece_bloqueio_ou_captcha(html, page.url, titulo)
        if not problema:
            return html
        if ao_captcha is not None:
            return await ao_captcha(page, problema)
        if tentativa == 0:
            # Modo lista (04/12/2026): esperava ENTER para sempre, e a lista de 744
            # pautas parou à 00:13 numa verificação que ninguém viu. Agora espera
            # até 3 minutos alguém resolver na janela; sem isso, pula a matéria,
            # respira 2 minutos para o site esfriar e segue a lista.
            rs._alerta(
                f"VERIFICACAO NECESSARIA ({problema}) em {page.url}\n"
                f"  Resolva na janela do Chrome em até {ESPERA_DO_CAPTCHA_S // 60} minutos; sem isso a matéria é pulada."
            )
            limite = time.monotonic() + ESPERA_DO_CAPTCHA_S
            while time.monotonic() < limite:
                await asyncio.sleep(3)
                html = await _conteudo_estavel(page)
                if not _parece_bloqueio_ou_captcha(html, page.url, await page.title()):
                    print("    [captcha] resolvido, seguindo")
                    return html
            print(f"    [captcha] ninguém resolveu em {ESPERA_DO_CAPTCHA_S // 60} min: pulo {url} e espero {PAUSA_DEPOIS_DO_CAPTCHA_S // 60} min")
            LOG.info("captcha | pulada | %s", url)
            await asyncio.sleep(PAUSA_DEPOIS_DO_CAPTCHA_S)
            return None
        print(f"    [bloqueado] {problema} persistiu em {url}")
        return None
    return None


async def _extrair_links_reuters_da_pagina(page: Page, pauta: Optional[str] = None) -> list[str]:
    links: list[dict] = await page.evaluate(
        """() => {
            const area = document.querySelector(
                '[data-testid="mainline"], #links, main'
            ) || document.body;
            const links = Array.from(area.querySelectorAll('a[href]')).map(
                a => ({url: a.href || a.getAttribute('href') || '', titulo: a.innerText || a.getAttribute('title') || ''})
            );
            if (links.length > 0) return links;
            return Array.from(document.querySelectorAll('a[href]')).map(
                a => ({url: a.href || a.getAttribute('href') || '', titulo: a.innerText || a.getAttribute('title') || ''})
            );
        }"""
    )
    urls: list[str] = []
    palavras = palavras_relevantes(pauta) if pauta else set()
    for link in links:
        u = normalizar_url_reuters(link["url"])
        termos_resultado = set(re.findall(r"[a-z0-9]+", normalizar_texto(f'{link["titulo"]} {u or ""}')))
        if palavras and not palavras.intersection(termos_resultado):
            continue
        if u and u not in urls:
            urls.append(u)
    return urls


def normalizar_texto(valor: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", valor.lower()) if not unicodedata.combining(c))


_PALAVRAS_VAZIAS = {"the", "and", "of", "for", "new", "day", "eve", "de", "da", "do", "dos", "das"}


def palavras_relevantes(termo: str) -> set[str]:
    """As palavras do termo que identificam o link. Antes eram só as de 4 letras
    ou mais, e "Xi Jinping" virava só "jinping", que a manchete da Reuters quase
    nunca escreve ("Xi says..."): a pauta saía com zero matérias (06/12/2026)."""
    palavras = re.findall(r"[a-z0-9]+", normalizar_texto(termo))
    return {p for p in palavras if len(p) >= 2 and p not in _PALAVRAS_VAZIAS}


# Outros nomes com que a Reuters escreve a pauta (07/12/2026). "Mercado Livre"
# sai como "Mercado Libre" em toda legenda, e a pauta ficava com zero fotos. Na
# lista de pautas, o apelido vem depois de uma barra: "Mercado Livre | Mercado Libre".
APELIDOS_FIXOS: dict[str, list[str]] = {
    "mercado livre": ["Mercado Libre"],
}
APELIDOS: dict[str, list[str]] = {}


def nomes_da_pauta(pauta: str) -> list[str]:
    """A pauta e os apelidos dela, sem repetir, a pauta primeiro."""
    nomes = [pauta]
    for extra in APELIDOS_FIXOS.get(normalizar_texto(pauta), []) + APELIDOS.get(pauta.lower(), []):
        if extra and extra.lower() not in {n.lower() for n in nomes}:
            nomes.append(extra)
    return nomes


def foto_e_da_pauta_ou_apelido(pauta: str, legenda: str, titulo: str) -> bool:
    return any(foto_e_da_pauta(n, legenda, titulo) for n in nomes_da_pauta(pauta))


def nota_do_titulo(url: str, nomes: list[str]) -> int:
    """2 quando o endereço (que traz a manchete) tem o nome inteiro, 1 quando tem
    parte dele, 0 quando não cita. Matéria com o nome na manchete quase sempre
    abre com a foto da pessoa; a que só cita no corpo abre com outra coisa
    (07/12/2026: as 5 matérias do Caiado abertas eram da Enel e de minerais)."""
    termos = set(re.findall(r"[a-z0-9]+", normalizar_texto(url)))
    melhor = 0
    for nome in nomes:
        palavras = palavras_relevantes(nome)
        if not palavras:
            continue
        if palavras <= termos:
            return 2
        if any(len(p) >= 4 and p in termos for p in palavras):
            melhor = 1
    return melhor


def ordenar_pelo_titulo(urls: list[str], nomes: list[str]) -> list[str]:
    """Galeria primeiro, depois a matéria com o nome na manchete; a ordem da busca desempata."""
    return sorted(urls, key=lambda u: ("/pictures/" not in u, -nota_do_titulo(u, nomes)))


async def _carregar_mais_resultados_ddg(page: Page, desejado: int, atuais: list[str], pauta: Optional[str] = None) -> list[str]:
    """Tenta carregar mais resultados no DuckDuckGo clicando em More results."""
    urls = list(atuais)
    for _ in range(2):
        if len(urls) >= desejado:
            break
        clicou = await page.evaluate(
            """() => {
                const alvo = document.querySelector('#more-results, button[id*="more" i]');
                if (!alvo) return false;
                alvo.scrollIntoView({behavior: 'smooth', block: 'center'});
                alvo.click();
                return true;
            }"""
        )
        if not clicou:
            break
        await _pausa_humana(2.0, 3.2)
        for u in await _extrair_links_reuters_da_pagina(page, pauta):
            if u not in urls:
                urls.append(u)
    return urls


BUSCA_DO_SITE = "https://www.reuters.com/site-search/?query={q}&sort=newest&offset={offset}"
PAGINAS_DA_BUSCA_DO_SITE = 3


async def _buscar_no_site_da_reuters(page: Page, pauta: str, limite: int, ao_captcha=None) -> list[str]:
    """A busca da própria Reuters, da mais nova para a mais antiga (06/12/2026).

    O DuckDuckGo com site:reuters.com devolvia poucas páginas, e nenhuma para
    nomes grandes: Xi Jinping e Vitalik Buterin saíam com zero matérias; pela
    busca do site, 19 e 6, sem captcha. Quem confere se a foto é da pauta
    continua sendo a legenda, então aqui não há filtro de palavra.
    """
    urls: list[str] = []
    for pagina in range(PAGINAS_DA_BUSCA_DO_SITE):
        if len(urls) >= limite:
            break
        endereco = BUSCA_DO_SITE.format(q=quote(pauta).replace("%20", "+"), offset=pagina * 20)
        html = await abrir_pagina_chrome(page, endereco, ao_captcha=ao_captcha)
        if html is None:
            break
        try:
            await page.wait_for_selector('a[href*="-20"]', timeout=7000)
        except Exception:
            pass
        antes = len(urls)
        for u in await _extrair_links_reuters_da_pagina(page, None):
            if u not in urls:
                urls.append(u)
        if len(urls) == antes:
            break
        await _pausa_humana(1.5, 2.8)
    return urls


async def buscar_urls_chrome(page: Page, pauta: str, limite: int, modo_fila: bool = False, ao_captcha=None) -> list[str]:
    """Busca galerias (/pictures/) primeiro e depois materias da pauta usando o Chrome real."""
    galerias: list[str] = []
    materias: list[str] = []

    nomes = nomes_da_pauta(pauta)
    for nome in nomes:
        for u in await _buscar_no_site_da_reuters(page, nome, limite, ao_captcha=ao_captcha):
            if "/pictures/" in u:
                if u not in galerias:
                    galerias.append(u)
            elif u not in materias:
                materias.append(u)

    for eh_galeria, consulta in (
        (True, f"site:reuters.com/pictures/ {pauta}"),
        (False, f"site:reuters.com {pauta}"),
    ):
        consulta_ddg = f"https://duckduckgo.com/?q={quote(consulta)}"
        html_ddg = await abrir_pagina_chrome(page, consulta_ddg, ao_captcha=ao_captcha)
        if html_ddg is None:
            continue
        try:
            await page.wait_for_selector('a[href*="reuters.com"]', timeout=7000)
        except Exception:
            pass
        encontradas = await _extrair_links_reuters_da_pagina(page, pauta)
        if eh_galeria and len(encontradas) < min(limite, 15):
            encontradas = await _carregar_mais_resultados_ddg(page, limite, encontradas, pauta)
        for u in encontradas:
            if "/pictures/" in u:
                if u not in galerias:
                    galerias.append(u)
            elif u not in materias:
                materias.append(u)
        await _pausa_humana(1.5, 2.8)

    resultado = ordenar_pelo_titulo(galerias + materias, nomes)[:limite]
    n_gal = sum("/pictures/" in u for u in resultado)
    print(f"  [chrome busca] {len(resultado)} URL(s): {n_gal} galeria(s) + {len(resultado) - n_gal} materia(s)")
    return resultado


async def baixar_bytes_chrome(page: Page, url: str, referer: str) -> Optional[bytes]:
    """Baixa imagem em alta usando o proprio Chrome (fetch na pagina ou request do contexto)."""
    url = urljoin(page.url, url)
    host_pagina = (urlparse(page.url).hostname or "").lower()
    host_img = (urlparse(url).hostname or "").lower()

    for tentativa in (1, 2):
        if host_pagina and host_pagina == host_img:
            try:
                b64 = await page.evaluate(
                    """async (targetUrl) => {
                        const r = await fetch(targetUrl, { credentials: 'include' });
                        if (!r.ok) return null;
                        const ct = (r.headers.get('content-type') || '').toLowerCase();
                        if (!ct.startsWith('image/')) return null;
                        const buf = await r.arrayBuffer();
                        const bytes = new Uint8Array(buf);
                        let bin = '';
                        for (let i = 0; i < bytes.length; i += 0x8000) {
                            bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
                        }
                        return btoa(bin);
                    }""",
                    url,
                )
                if b64:
                    return base64.b64decode(b64)
            except Exception:
                pass
        try:
            resp = await page.context.request.get(url, headers={"Referer": referer}, timeout=60_000)
            ct = (resp.headers.get("content-type") or "").lower()
            if resp.ok and ct.startswith("image/"):
                return await resp.body()
        except Exception:
            pass
        await asyncio.sleep(2.0 * tentativa)
    print(f"    [falha download] {url[:110]}")
    return None


def _carregar_set(caminho: Path) -> set[str]:
    if not caminho.is_file():
        return set()
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        return set(dados) if isinstance(dados, list) else set()
    except (OSError, ValueError):
        return set()


def _salvar_set(caminho: Path, valores: set[str]) -> None:
    trava_path = caminho.with_name(f".{caminho.name}.lock")
    with trava_exclusiva(trava_path):
        valores.update(_carregar_set(caminho))
        temporario = caminho.with_name(caminho.name + ".tmp")
        temporario.write_text(json.dumps(sorted(valores), indent=2), encoding="utf-8")
        os.replace(temporario, caminho)


def enviar_registro(
    client: httpx.Client,
    raiz: Path,
    servidor: str,
    segredo: str,
    reg: dict,
    enviadas: set[str],
    recusadas: set[str],
    filtrar: bool,
) -> str:
    """Envia um registro do catalogo ao servidor conforme contrato /api/admin/acervo-worker/enviar."""
    hash_url = reg.get("hash_url") or ""
    nome = reg.get("nome_arquivo") or hash_url
    if not hash_url or hash_url in enviadas or hash_url in recusadas:
        return "ja_processada"
    if filtrar and not foto_e_da_pauta_ou_apelido(
        reg.get("pauta") or "",
        reg.get("legenda_completa") or "",
        reg.get("titulo_materia") or "",
    ):
        return "fora_da_pauta"
    arquivo = raiz / str(reg.get("caminho_relativo") or "")
    if not arquivo.is_file():
        return "ausente"
    dados = arquivo.read_bytes()
    if len(dados) < 1 or len(dados) > MAX_UPLOAD_BYTES:
        print(f"  [recusada: tamanho fora do limite (1B..40MB)] {nome}")
        recusadas.add(hash_url)
        return "recusada"

    payload_reg = {
        "hash_url": hash_url,
        "pauta": reg.get("pauta") or "",
        "titulo_materia": reg.get("titulo_materia") or "",
        "legenda_completa": reg.get("legenda_completa") or "",
        "credito": reg.get("credito") or "",
        "url_materia": reg.get("url_materia") or "",
        "url_imagem": reg.get("url_imagem") or "",
        "nome_arquivo": nome,
        "fonte": reg.get("fonte") or "reuters",
        "largura": reg.get("largura") or 0,
        "altura": reg.get("altura") or 0,
        "data_coleta": reg.get("data_coleta") or "",
    }
    cab = base64.b64encode(json.dumps(payload_reg, ensure_ascii=False).encode("utf-8")).decode("ascii")
    resp = client.post(
        f"{servidor.rstrip('/')}/api/admin/acervo-worker/enviar",
        content=dados,
        headers={
            "Authorization": f"Bearer {segredo}",
            "Content-Type": "image/jpeg",
            "X-Registro": cab,
            "X-Coletor": socket.gethostname(),
        },
    )
    if resp.status_code == 401:
        raise PermissionError("segredo invalido (HTTP 401)")
    if resp.status_code == 422:
        motivo = resp.text[:180]
        try:
            body = resp.json()
            motivo = body.get("worker", {}).get("error") or body.get("motivo") or motivo
        except Exception:
            pass
        print(f"  [recusada: {motivo}] {nome}")
        recusadas.add(hash_url)
        return "recusada"
    if resp.status_code != 200:
        print(f"  [erro HTTP {resp.status_code}] {nome}")
        return "erro"

    duplicada = False
    try:
        duplicada = bool(resp.json().get("worker", {}).get("duplicada"))
    except Exception:
        pass
    enviadas.add(hash_url)
    if duplicada:
        LOG.info("envio | pauta=%s | estado=duplicada | arquivo=%s", reg.get("pauta") or "", nome)
        print(f"  [duplicada] {nome}")
        return "duplicada"
    LOG.info("envio | pauta=%s | estado=subiu | arquivo=%s", reg.get("pauta") or "", nome)
    print(f"  [subiu] {nome}")
    return "subiu"


def enviar_pendentes(raiz: Path, servidor: str, segredo: str, filtrar: bool) -> None:
    """Envia fotos do catalogo local que ainda nao foram enviadas ao servidor."""
    cat_path = raiz / "catalogo_geral.json"
    if not cat_path.is_file():
        return
    try:
        catalogo = json.loads(cat_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(catalogo, list) or not catalogo:
        return

    env_path = raiz / "_enviadas.json"
    rec_path = raiz / "_recusadas.json"
    enviadas = _carregar_set(env_path)
    recusadas = _carregar_set(rec_path)

    pendentes = [r for r in catalogo if isinstance(r, dict) and r.get("hash_url") not in enviadas and r.get("hash_url") not in recusadas]
    if not pendentes:
        return

    print(f"\n[envio] verificando {len(pendentes)} foto(s) pendente(s) no catalogo local...")
    cont = {"subiu": 0, "duplicada": 0, "recusada": 0, "fora_da_pauta": 0}
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0)) as client:
        for reg in pendentes:
            status = enviar_registro(client, raiz, servidor, segredo, reg, enviadas, recusadas, filtrar)
            if status in cont:
                cont[status] += 1
            _salvar_set(env_path, enviadas)
            _salvar_set(rec_path, recusadas)
    print(
        f"[envio] subiram={cont['subiu']} | duplicadas={cont['duplicada']} | "
        f"recusadas={cont['recusada']} | fora_da_pauta={cont['fora_da_pauta']}"
    )


class CaptchaPendente(Exception):
    pass


class AcessoBloqueado(Exception):
    pass


# Pauta em "coletando" sem notícia há mais que isso foi largada por um coletor
# que fechou no meio (notebook fechado, Chrome encerrado): volta a ser coletada.
COLETANDO_LARGADA_MIN = 10


def _pode_coletar(item: dict) -> bool:
    estado = item.get("estado")
    if estado == "pendente":
        return True
    if estado != "coletando":
        return False
    try:
        atualizada = datetime.fromisoformat(str(item.get("atualizada") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if atualizada.tzinfo is None:
        atualizada = atualizada.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - atualizada > timedelta(minutes=COLETANDO_LARGADA_MIN)


class FilaRemota:
    """Consulta a fila em thread própria; GET periódico também é o sinal de vida."""

    def __init__(self, servidor: str, segredo: str):
        self.base = servidor.rstrip("/")
        self.headers = {"Authorization": f"Bearer {segredo}", "X-Coletor": socket.gethostname()}
        self.pendentes: list[dict] = []
        self.lock = threading.Lock()
        self.parar = threading.Event()
        self.thread = threading.Thread(target=self._consultar, daemon=True, name="sinal-de-vida-fila")

    def iniciar(self) -> None:
        self.thread.start()

    def fechar(self) -> None:
        self.parar.set()
        self.thread.join(timeout=2)

    def _consultar(self) -> None:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
            while not self.parar.is_set():
                try:
                    resp = client.get(f"{self.base}/api/admin/acervo-worker/fila", headers=self.headers)
                    resp.raise_for_status()
                    dados = resp.json()
                    pendentes = dados.get("pendentes", [])
                    if not isinstance(pendentes, list):
                        raise ValueError("resposta da fila sem lista de pendentes")
                    with self.lock:
                        self.pendentes = [p for p in pendentes if isinstance(p, dict) and _pode_coletar(p) and isinstance(p.get("termo"), str)]
                except Exception as exc:
                    registrar_erro("fila", exc)
                    print(f"[fila] falha ao consultar: {type(exc).__name__}: {exc}")
                self.parar.wait(INTERVALO_FILA)

    def proximas(self) -> list[dict]:
        with self.lock:
            return list(self.pendentes)

    def retirar(self, termo: str) -> None:
        with self.lock:
            self.pendentes = [p for p in self.pendentes if p.get("termo") != termo]

    def estado(self, termo: str, estado: str, fotos: int = 0, motivo: Optional[str] = None) -> None:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
            resp = client.post(
                f"{self.base}/api/admin/acervo-worker/fila/estado",
                headers=self.headers,
                json={"termo": termo, "estado": estado, "fotos": fotos, "motivo": motivo},
            )
            resp.raise_for_status()


async def coletar_fila(raiz: Path, cdp_url: Optional[str], perfil: Path, max_urls: Optional[int],
                       filtrar: bool, servidor: str, segredo: str, noticias: bool = True) -> None:
    fila = FilaRemota(servidor, segredo)
    # O conector do Claude Desktop sabe que o coletor está aberto por este arquivo.
    pid_path = raiz / noticias_reuters.PID
    pid_path.write_text(str(os.getpid()))
    catalogo = Catalogo(raiz)
    progresso = Progresso(raiz)
    env_path, rec_path = raiz / "_enviadas.json", raiz / "_recusadas.json"
    enviadas, recusadas = _carregar_set(env_path), _carregar_set(rec_path)
    print(f"[fila] conectado como {socket.gethostname()}, lendo a cada 45 s")
    LOG.info("[fila] conectado como %s, lendo a cada 45 s", socket.gethostname())
    fila.iniciar()
    try:
        cdp_ativo, proc = garantir_chrome_cdp(cdp_url, perfil)
        garantir_uma_aba(cdp_ativo)
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0)) as upload_client:
            async with async_playwright() as p:
                browser: Browser = await p.chromium.connect_over_cdp(cdp_ativo)
                context: BrowserContext = browser.contexts[0] if browser.contexts else await browser.new_context()
                page: Page = await context.new_page()
                try:
                    paginas_abertas = 0
                    # O que ESTE coletor acabou de fazer não volta pela regra da pauta largada.
                    feitas_agora: dict[str, float] = {}
                    # As notícias da Reuters (07/12/2026): ao começar e a cada 3 horas.
                    proximas_noticias = 0.0 if noticias else float("inf")
                    proximo_youtube = 0.0
                    # Com o Chrome fechado, cada página falharia na hora e o laço giraria em falso (16/12/2026).
                    while browser.is_connected():
                        if noticias and noticias_reuters.pedido_pendente(raiz):
                            proximas_noticias = 0.0
                        if time.monotonic() >= proximas_noticias:
                            proximas_noticias = time.monotonic() + noticias_reuters.INTERVALO_S
                            try:
                                print("[noticias] lendo a Reuters")
                                await noticias_reuters.coletar_noticias(page, abrir_pagina_chrome, raiz, servidor, segredo)
                            except Exception as exc:
                                registrar_erro("noticias", exc)
                                print(f"[noticias] falhou, sigo com as fotos: {type(exc).__name__}: {exc}")
                            # Os vídeos do site (09/12/2026): junto com as notícias, antes das fotos.
                            try:
                                print("[videos] lendo os vídeos da Reuters e da Bloomberg")
                                await videos_site.coletar_videos(page, abrir_pagina_chrome, raiz, servidor, segredo)
                            except Exception as exc:
                                registrar_erro("videos", exc)
                                print(f"[videos] falhou, sigo com as fotos: {type(exc).__name__}: {exc}")
                        # Os vídeos do YouTube que a VPS não baixa (11/12/2026): a cada 3 minutos.
                        if time.monotonic() >= proximo_youtube:
                            proximo_youtube = time.monotonic() + 180
                            try:
                                await asyncio.to_thread(youtube_coletor.consertar_youtube, raiz, servidor, segredo)
                            except Exception as exc:
                                registrar_erro("youtube", exc)
                                print(f"[youtube] falhou, sigo: {type(exc).__name__}: {exc}")
                        pendentes = [p for p in fila.proximas()
                                     if time.monotonic() - feitas_agora.get(p["termo"], -1e9) > COLETANDO_LARGADA_MIN * 60 * 2]
                        if not pendentes:
                            await asyncio.sleep(1)
                            continue
                        for item in pendentes:
                            # O pedido de notícias do Claude passa na frente da fila de fotos (07/12/2026).
                            if not browser.is_connected() or (noticias and noticias_reuters.pedido_pendente(raiz)):
                                break
                            termo = item["termo"]
                            fila.retirar(termo)
                            feitas_agora[termo] = time.monotonic()
                            inicio = time.monotonic()
                            fotos = 0
                            estado, motivo = "sem_resultado", None

                            async def ao_captcha(pagina: Page, problema: str) -> Optional[str]:
                                if problema in ("access denied", "login"):
                                    raise AcessoBloqueado(problema)
                                await asyncio.to_thread(fila.estado, termo, "captcha", fotos, problema)
                                print(f"[fila] CAPTCHA em {termo}: resolva na janela do Chrome (até 3 minutos).")
                                limite = time.monotonic() + 180
                                while time.monotonic() < limite:
                                    await asyncio.sleep(3)
                                    html = await _conteudo_estavel(pagina)
                                    atual = _parece_bloqueio_ou_captcha(html, pagina.url, await pagina.title())
                                    if not atual:
                                        await asyncio.to_thread(fila.estado, termo, "coletando", fotos)
                                        return html
                                raise CaptchaPendente(problema)

                            try:
                                await asyncio.to_thread(fila.estado, termo, "coletando", 0)
                                LOG.info("[fila] %s | coletando", termo)
                                pasta = PastaPauta(raiz, termo)
                                ja_existentes = sum(1 for r in catalogo.registros if r.get("pauta") == termo)
                                if ja_existentes >= QUOTA_NORMAL_IMAGENS:
                                    estado, fotos = "ok", ja_existentes
                                else:
                                    limite_fila = max_urls or QUOTA_NORMAL_URLS
                                    urls = await buscar_urls_chrome(page, termo, limite_fila * 3,
                                                                   modo_fila=True, ao_captcha=ao_captcha)
                                    urls = [u for u in urls if not progresso.concluida(u)][:limite_fila]
                                    seguidos_sem_foto = 0
                                    houve_erro_pagina = False
                                    for url in urls:
                                        if pasta.salvas_agora + ja_existentes >= QUOTA_NORMAL_IMAGENS or seguidos_sem_foto >= 8:
                                            break
                                        if progresso.concluida(url):
                                            seguidos_sem_foto += 1
                                            continue
                                        inicio_materia = time.monotonic()
                                        antes = pasta.salvas_agora
                                        estado_materia = "erro"
                                        try:
                                            if paginas_abertas:
                                                await asyncio.sleep(random.uniform(*PAUSA_ENTRE_MATERIAS))
                                            print(f"  -> {url}")
                                            html = await abrir_pagina_chrome(page, url, ao_captcha=ao_captcha)
                                            paginas_abertas += 1
                                            if html is None:
                                                progresso.marcar(url, termo, completa=False, novas=0, status="erro")
                                                houve_erro_pagina = True
                                                seguidos_sem_foto += 1
                                                continue
                                            cands, titulo, tipo = extrair_imagens_pagina(html, url, termo)
                                            print(f"    {tipo}: {titulo[:80]!r} ({len(cands)} imagem(ns))")
                                            completa = True
                                            for cand in cands:
                                                if pasta.salvas_agora + ja_existentes >= QUOTA_NORMAL_IMAGENS:
                                                    completa = False
                                                    break
                                                if catalogo.ja_baixada(cand.hash_url):
                                                    continue
                                                if filtrar and not foto_e_da_pauta_ou_apelido(termo, cand.legenda or "", cand.titulo_materia or ""):
                                                    continue
                                                if not cand.url_download:
                                                    continue
                                                dados = await baixar_bytes_chrome(page, cand.url_download, referer=url)
                                                if dados is None:
                                                    continue
                                                if await processar_candidata(None, pasta, catalogo, cand, dados=dados):
                                                    fotos = pasta.salvas_agora
                                                    try:
                                                        enviar_registro(upload_client, raiz, servidor, segredo,
                                                                        catalogo.registros[-1], enviadas, recusadas, filtrar)
                                                    finally:
                                                        _salvar_set(env_path, enviadas)
                                                        _salvar_set(rec_path, recusadas)
                                                    await asyncio.sleep(random.uniform(*PAUSA_ENTRE_IMAGENS))
                                            novas = pasta.salvas_agora - antes
                                            seguidos_sem_foto = 0 if novas else seguidos_sem_foto + 1
                                            estado_materia = "ok" if novas else "sem_imagens"
                                            progresso.marcar(url, termo, completa=completa, novas=novas, status=estado_materia)
                                        except CaptchaPendente:
                                            estado_materia = "captcha"
                                            raise
                                        except AcessoBloqueado:
                                            estado_materia = "bloqueado"
                                            raise
                                        except Exception as exc:
                                            estado_materia = "erro"
                                            houve_erro_pagina = True
                                            motivo = registrar_erro(termo, exc)
                                            print(f"  [erro] {url}: {motivo}")
                                            progresso.marcar(url, termo, completa=False,
                                                            novas=pasta.salvas_agora - antes, status="erro")
                                            seguidos_sem_foto += 1
                                        finally:
                                            registrar_materia(termo, estado_materia, pasta.salvas_agora - antes, inicio_materia)
                                    if pasta.salvas_agora + ja_existentes < QUOTA_NORMAL_IMAGENS and not houve_erro_pagina:
                                        marcar_pauta_esgotada(progresso, termo)
                                    estado = "ok" if fotos else ("erro" if motivo else "sem_resultado")
                                    if estado == "ok":
                                        motivo = None
                            except CaptchaPendente as exc:
                                estado, motivo = "captcha", str(exc)
                            except AcessoBloqueado as exc:
                                estado, motivo = "bloqueado", str(exc)
                            except Exception as exc:
                                estado, motivo = "erro", registrar_erro(termo, exc)
                            try:
                                await asyncio.to_thread(fila.estado, termo, estado, fotos, motivo)
                            except Exception as exc:
                                registrar_erro(termo, exc)
                                print(f"[fila] falha ao relatar {termo}: {type(exc).__name__}: {exc}")
                            LOG.info("[fila] %s | %s | %s foto(s) | %.1fs", termo, estado, fotos, time.monotonic() - inicio)
                            print(f"[fila] {termo} | {estado} | {fotos} foto(s) | {time.monotonic() - inicio:.1f}s")
                    LOG.error("[chrome] a janela fechou; saio para ser religado")
                    raise SystemExit(3)
                finally:
                    if browser.is_connected():
                        await page.close()
                    if proc is not None:
                        print("[chrome] janela mantida para preservar a sessao; feche quando terminar.")
    finally:
        fila.fechar()
        try:
            pid_path.unlink()
        except OSError:
            pass


async def coletar_com_chrome(
    raiz: Path,
    pautas: list[tuple[str, bool]],
    cdp_url: Optional[str],
    perfil: Path,
    max_urls: Optional[int],
    max_imagens: Optional[int],
    max_imagens_quentes: int,
    filtrar: bool,
    servidor: Optional[str],
    segredo: Optional[str],
) -> None:
    catalogo = Catalogo(raiz)
    progresso = Progresso(raiz)
    env_path = raiz / "_enviadas.json"
    rec_path = raiz / "_recusadas.json"
    enviadas = _carregar_set(env_path)
    recusadas = _carregar_set(rec_path)

    cdp_ativo, proc = garantir_chrome_cdp(cdp_url, perfil)
    garantir_uma_aba(cdp_ativo)
    upload_client = httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0)) if (servidor and segredo) else None

    async with async_playwright() as p:
        browser: Browser = await p.chromium.connect_over_cdp(cdp_ativo)
        context: BrowserContext = browser.contexts[0] if browser.contexts else await browser.new_context()
        page: Page = await context.new_page()
        try:
            paginas_abertas = 0
            for idx, (pauta, eh_quente) in enumerate(pautas, 1):
                pasta = PastaPauta(raiz, pauta)
                ja_existentes = sum(1 for r in catalogo.registros if r.get("pauta") == pauta)
                alvo_imgs = max_imagens if max_imagens is not None else (max_imagens_quentes if eh_quente else QUOTA_NORMAL_IMAGENS)
                alvo_urls = max_urls if max_urls is not None else (QUOTA_QUENTE_URLS if eh_quente else QUOTA_NORMAL_URLS)
                etiqueta = "quente" if eh_quente else "normal"
                print(f"\n=== [{idx}/{len(pautas)}] {pauta} ({etiqueta}, meta={alvo_imgs} fotos, ja={ja_existentes}) -> {pasta.dir}")
                if ja_existentes >= alvo_imgs:
                    print(f"  [meta atingida] ja existem {ja_existentes}/{alvo_imgs} fotos no catalogo local")
                    continue
                if pauta_esgotada_recente(progresso, pauta):
                    print(f"  [pauta esgotada] pulando {pauta} por 3 dias")
                    continue

                # Aba ou Chrome fechado (06/12/2026): a rodada seguia, cada busca
                # falhava na hora com TargetClosedError, voltava vazia, e as 57
                # pautas restantes eram marcadas "esgotadas por 3 dias" em 1 minuto.
                if page.is_closed():
                    if not browser.is_connected():
                        print("\n[chrome] o Chrome do coletor fechou. Parei aqui; abra o atalho de novo para continuar.")
                        break
                    try:
                        page = await context.new_page()
                        print("  [chrome] a aba do coletor tinha fechado; abri outra")
                    except Exception as exc:
                        print(f"\n[chrome] nao consegui abrir outra aba ({exc}). Parei aqui; abra o atalho de novo.")
                        break

                if pauta.startswith(("http://", "https://")):
                    urls = [normalizar_url_reuters(pauta) or pauta]
                else:
                    try:
                        # Pede o triplo e corta depois de tirar as já abertas (07/12/2026):
                        # o Caiado achou 11, 6 já tinham sido abertas e sobraram só 5.
                        urls = await buscar_urls_chrome(page, pauta, alvo_urls * 3)
                    except Exception as exc:
                        registrar_erro(pauta, exc)
                        print(f"  [erro] busca de {pauta}: {exc}")
                        continue
                if not urls and (page.is_closed() or not browser.is_connected()):
                    print(f"  [chrome] a busca de {pauta} caiu com o Chrome fechado; nao marco como esgotada")
                    continue
                pendentes = [u for u in urls if not progresso.concluida(u)][:alvo_urls]
                if len(pendentes) < len(urls):
                    print(f"  [progresso] {len(urls) - len(pendentes)} URL(s) ja processada(s) antes")

                faltam = alvo_imgs - ja_existentes
                houve_erro_pagina = False
                for url in pendentes:
                    if pasta.salvas_agora >= faltam:
                        break
                    inicio_materia = time.monotonic()
                    antes = pasta.salvas_agora
                    estado_materia = "erro"
                    try:
                        if paginas_abertas:
                            espera = random.uniform(*PAUSA_ENTRE_MATERIAS)
                            print(f"  ... aguardando {espera:.0f}s")
                            await asyncio.sleep(espera)
                        print(f"  -> {url}")
                        html = await abrir_pagina_chrome(page, url)
                        paginas_abertas += 1
                        if html is None:
                            progresso.marcar(url, pauta, completa=False, novas=0, status="erro")
                            houve_erro_pagina = True
                            continue
                        cands, titulo, tipo = extrair_imagens_pagina(html, url, pauta)
                        print(f"    {tipo}: {titulo[:80]!r} ({len(cands)} imagem(ns))")
                        completa = True
                        for cand in cands:
                            if pasta.salvas_agora >= faltam:
                                completa = False
                                break
                            if catalogo.ja_baixada(cand.hash_url):
                                print(f"    [ja no catalogo] {cand.hash_url}")
                                continue
                            if filtrar and not foto_e_da_pauta_ou_apelido(pauta, cand.legenda or "", cand.titulo_materia or ""):
                                continue
                            if not cand.url_download:
                                continue
                            dados = await baixar_bytes_chrome(page, cand.url_download, referer=url)
                            if dados is None:
                                continue
                            salvou = await processar_candidata(None, pasta, catalogo, cand, dados=dados)
                            if salvou:
                                if upload_client and servidor and segredo and catalogo.registros:
                                    enviar_registro(
                                        upload_client, raiz, servidor, segredo,
                                        catalogo.registros[-1], enviadas, recusadas, filtrar,
                                    )
                                    _salvar_set(env_path, enviadas)
                                    _salvar_set(rec_path, recusadas)
                                await asyncio.sleep(random.uniform(*PAUSA_ENTRE_IMAGENS))
                        estado_materia = "ok" if pasta.salvas_agora > antes else "sem_imagens"
                        progresso.marcar(url, pauta, completa=completa,
                                        novas=pasta.salvas_agora - antes, status=estado_materia)
                    except Exception as exc:
                        estado_materia = "erro"
                        houve_erro_pagina = True
                        motivo = registrar_erro(pauta, exc)
                        print(f"  [erro] {url}: {motivo}")
                        progresso.marcar(url, pauta, completa=False,
                                        novas=pasta.salvas_agora - antes, status="erro")
                    finally:
                        registrar_materia(pauta, estado_materia, pasta.salvas_agora - antes, inicio_materia)
                if pasta.salvas_agora + ja_existentes < alvo_imgs and not houve_erro_pagina:
                    marcar_pauta_esgotada(progresso, pauta)
                print(f"  [ok] +{pasta.salvas_agora} foto(s) nova(s) em {pasta.slug}/ (total={ja_existentes + pasta.salvas_agora})")
        finally:
            try:
                await page.close()
            except Exception:
                pass
            if upload_client is not None:
                upload_client.close()
            if proc is not None:
                print("[chrome] janela aberta pelo coletor mantida para preservar a sessao; feche quando terminar.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Coleta fotos Reuters usando o Chrome real e envia ao eua.journal.")
    ap.add_argument("pautas", nargs="*", help="Pautas em ingles (ex.: 'Donald Trump' 'Federal Reserve').")
    ap.add_argument("--arquivo", type=Path, help="Arquivo com uma pauta por linha.")
    ap.add_argument("--fila", action="store_true", help="Coleta continuamente as pautas aprovadas na plataforma.")
    ap.add_argument("--pasta", type=Path, default=Path(os.environ.get("ACERVO_LOCAL") or PADRAO_PASTA_LOCAL))
    ap.add_argument("--cdp-url", default=None, help="Endereco CDP opcional (se omitido, detecta ou abre em porta livre).")
    ap.add_argument("--perfil", type=Path, help="Diretorio de perfil do Chrome se precisar abrir instancia com CDP.")
    ap.add_argument("--max-urls", type=int, default=None, help="Limite fixo de URLs por pauta.")
    ap.add_argument("--max-imagens", type=int, default=None, help="Meta fixa de fotos por pauta (sobrepoe temperatura).")
    ap.add_argument("--max-imagens-quentes", type=int, default=QUOTA_QUENTE_IMAGENS, help="Meta de fotos para pautas em alta (padrao: 25).")
    ap.add_argument("--so-local", action="store_true", help="Salva apenas na pasta local sem enviar ao servidor.")
    ap.add_argument("--sem-noticias", action="store_true", help="No modo fila, não lê as notícias da Reuters.")
    ap.add_argument("--so-enviar", action="store_true", help="Nao abre o navegador; apenas envia fotos pendentes.")
    ap.add_argument("--sem-filtro", action="store_true", help="Nao exige todas as palavras da pauta na legenda/titulo.")
    ap.add_argument("--servidor", default=SERVIDOR_PADRAO)
    ap.add_argument("--segredo", type=Path, default=PADRAO_SEGREDO)
    args = ap.parse_args()

    if args.fila and (args.pautas or args.arquivo or args.so_local or args.so_enviar):
        ap.error("--fila nao pode ser combinado com pautas, --arquivo, --so-local ou --so-enviar")

    raiz = args.pasta.expanduser().resolve()
    raiz.mkdir(parents=True, exist_ok=True)
    os.environ["ACERVO_PATH"] = str(raiz)
    perfil = (args.perfil or (raiz / "chrome_perfil")).expanduser().resolve()
    filtrar = not args.sem_filtro

    segredo: Optional[str] = None
    if not args.so_local:
        segredo = ler_segredo(args.segredo.expanduser())
    caminho_log = configurar_log(raiz, segredo)
    print(f"[log] {caminho_log}")

    if args.so_enviar:
        if not segredo:
            sys.exit("Segredo obrigatorio para envio.")
        enviar_pendentes(raiz, args.servidor, segredo, filtrar)
        return

    if args.fila:
        assert segredo is not None
        try:
            asyncio.run(coletar_fila(raiz, args.cdp_url, perfil, args.max_urls, filtrar, args.servidor, segredo,
                                        noticias=not args.sem_noticias))
        except KeyboardInterrupt:
            print("[fila] interrompido pelo usuario")
        return

    pautas = ler_pautas(args.pautas, args.arquivo)
    if not pautas:
        sys.exit('Passe pautas ou --arquivo pautas.txt (ex.: python coletor_chrome.py "Donald Trump")')

    asyncio.run(
        coletar_com_chrome(
            raiz=raiz,
            pautas=pautas,
            cdp_url=args.cdp_url,
            perfil=perfil,
            max_urls=args.max_urls,
            max_imagens=args.max_imagens,
            max_imagens_quentes=args.max_imagens_quentes,
            filtrar=filtrar,
            servidor=None if args.so_local else args.servidor,
            segredo=segredo,
        )
    )
    if not args.so_local and segredo:
        enviar_pendentes(raiz, args.servidor, segredo, filtrar)


if __name__ == "__main__":
    main()
