#!/usr/bin/env python3
"""
Reuters + Reuters Connect scraper (crawl4ai 0.9.x)

Uso:
    python reuters_scraper.py --login                    # login manual no Reuters Connect (1x)
    python reuters_scraper.py URL [URL ...]              # scraping de URLs avulsas
    python reuters_scraper.py --file urls.txt            # scraping a partir de arquivo
    python reuters_scraper.py --file urls.txt --headless # após validar que funciona
    python reuters_scraper.py --images                   # coletor de pautas (reuters.com) → HD externo
    python reuters_scraper.py --images --queries pautas.txt --resolver-captcha

Saída: um .json por artigo em ./output/
Sessão: cookies/tokens persistidos em ./reuters_session/
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from crawl4ai import (
    AsyncWebCrawler,
    BrowserConfig,
    CacheMode,
    CrawlerRunConfig,
    DefaultMarkdownGenerator,
    PruningContentFilterLXML,
    UndetectedAdapter,
)
from crawl4ai.async_crawler_strategy import AsyncPlaywrightCrawlerStrategy

# ─────────────────────────────────────────────────────────────────────────────
# Caminhos e constantes
# ─────────────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
SESSION_DIR = Path(os.environ["ACERVO_PATH"]) / "reuters_session" if os.environ.get("ACERVO_PATH") else BASE_DIR / "reuters_session"
COOKIES_BACKUP = SESSION_DIR / "storage_state.json"  # backup explícito de cookies (ver --login)
OUTPUT_DIR = BASE_DIR / "output"

CONNECT_HOME = "https://www.reutersconnect.com/"

# Marcadores de bloqueio anti-bot (procurados no texto visível / título / html)
BLOCK_MARKERS = ("datadome", "access denied", "captcha", "captcha-delivery.com",
                 "are you a robot", "verify you are human")
# Marcadores de tela de login (Reuters Connect)
LOGIN_MARKERS = ("sign in", "log in", "login")
LOGIN_URL_HINTS = ("login", "signin", "sign-in", "auth", "sso", "oauth", "identity")


# ─────────────────────────────────────────────────────────────────────────────
# Modelo de saída (Pydantic) — garante JSON limpo e consistente
# ─────────────────────────────────────────────────────────────────────────────
class Artigo(BaseModel):
    fonte: Literal["reuters", "reuters_connect"]
    titulo: Optional[str] = None
    data_publicacao: Optional[str] = None
    autor_ou_agencia: Optional[str] = None
    conteudo_markdown: str = ""
    url: str
    extraido_em: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class SessaoExpiradaError(RuntimeError):
    """Reuters Connect redirecionou para login."""


class BloqueioError(RuntimeError):
    """Anti-bot (DataDome/captcha/Access Denied) bloqueou a página."""


# ─────────────────────────────────────────────────────────────────────────────
# Configuração do navegador
# ─────────────────────────────────────────────────────────────────────────────
def build_browser_config(headless: bool = False, accept_downloads: bool = False,
                         downloads_path: Optional[str] = None) -> BrowserConfig:
    """
    Perfil persistente + anti-bot.

    NOTA sobre browser_type="undetected":
      No crawl4ai 0.9.x, BrowserConfig só aceita "chromium" | "firefox" | "webkit".
      Passar "undetected" quebra o launch (vira channel="undetected").
      O modo "undetected" é ativado pelo UndetectedAdapter (Patchright) em
      build_crawler(), abaixo — é o equivalente oficial na versão atual.
    """
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    return BrowserConfig(
        browser_type="chromium",          # motor; o "undetected" vem do UndetectedAdapter
        proxy=os.environ.get("PROXY_URL") or None,
        # ↓↓↓ Deixe False até validar login/extração. Depois mude para True
        #     (ou rode com --headless) para execuções sem janela.
        headless=headless,
        use_persistent_context=True,      # reaproveita cookies/localStorage/IndexedDB
        user_data_dir=str(SESSION_DIR),   # ./reuters_session
        enable_stealth=True,              # playwright-stealth (o crawl4ai o ignora
                                          # quando o UndetectedAdapter está ativo, que
                                          # já aplica patches equivalentes)
        viewport_width=1366,
        viewport_height=900,
        accept_downloads=accept_downloads,   # usado pelo módulo de imagens (Connect)
        downloads_path=downloads_path,
        verbose=False,
    )


def build_crawler(headless: bool = False, **browser_kwargs) -> AsyncWebCrawler:
    """AsyncWebCrawler com estratégia Playwright + UndetectedAdapter (Patchright)."""
    browser_config = build_browser_config(headless, **browser_kwargs)
    strategy = AsyncPlaywrightCrawlerStrategy(
        browser_config=browser_config,
        browser_adapter=UndetectedAdapter(),   # == browser_type="undetected"
    )
    crawler = AsyncWebCrawler(crawler_strategy=strategy, config=browser_config)
    _install_cookie_backup_hook(strategy)
    return crawler


def build_run_config(session_id: Optional[str] = None) -> CrawlerRunConfig:
    """Configuração por requisição. delay alto porque o Connect é SPA."""
    return CrawlerRunConfig(
        magic=True,                       # heurísticas anti-bot (popups, overlays, nav. humana)
        wait_until="load",
        delay_before_return_html=3.5,     # SPA do Reuters Connect renderiza após o load
        page_timeout=90_000,
        cache_mode=CacheMode.BYPASS,      # sempre conteúdo fresco
        session_id=session_id,
        remove_overlay_elements=True,
        markdown_generator=DefaultMarkdownGenerator(
            # Remove menus, rodapés e blocos de baixa densidade de texto
            content_filter=PruningContentFilterLXML(threshold=0.45, threshold_type="dynamic"),
            options={"ignore_images": True},
        ),
        excluded_tags=["nav", "footer", "header", "aside", "form", "script", "style"],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Backup de cookies: o perfil persistente já guarda cookies "persistentes",
# mas cookies de sessão (sem expiração) podem não sobreviver ao fechar o
# Chrome. Por isso, no --login também gravamos storage_state.json e, nas
# execuções normais, reinjetamos esses cookies no contexto.
# ─────────────────────────────────────────────────────────────────────────────
_CONTEXT_REF: dict = {}


def _install_cookie_backup_hook(strategy: AsyncPlaywrightCrawlerStrategy) -> None:
    async def on_page_context_created(page, context=None, **_):
        _CONTEXT_REF["context"] = context
        _CONTEXT_REF["page"] = page
        if context is not None and COOKIES_BACKUP.exists() and not _CONTEXT_REF.get("injected"):
            try:
                state = json.loads(COOKIES_BACKUP.read_text(encoding="utf-8"))
                cookies = state.get("cookies", [])
                if cookies:
                    await context.add_cookies(cookies)
                _CONTEXT_REF["injected"] = True
            except Exception as exc:  # backup é "best effort"
                print(f"[aviso] não consegui reinjetar cookies do backup: {exc}")
        return page

    strategy.set_hook("on_page_context_created", on_page_context_created)


# ─────────────────────────────────────────────────────────────────────────────
# Modo --login
# ─────────────────────────────────────────────────────────────────────────────
async def run_login() -> None:
    print("=" * 70)
    print(" MODO LOGIN — Reuters Connect")
    print("=" * 70)
    print(f" Perfil persistente: {SESSION_DIR}")
    print(" 1) O navegador vai abrir em", CONNECT_HOME)
    print(" 2) Faça o login normalmente (SSO, 2FA etc.).")
    print(" 3) Quando estiver vendo o conteúdo logado, volte aqui e pressione ENTER.")
    print("=" * 70)

    crawler = build_crawler(headless=False)   # login SEMPRE com janela visível
    await crawler.start()
    try:
        # session_id mantém a aba aberta após o arun() retornar
        login_cfg = CrawlerRunConfig(
            session_id="login",
            wait_until="load",
            page_timeout=120_000,
            cache_mode=CacheMode.BYPASS,
        )
        await crawler.arun(CONNECT_HOME, config=login_cfg)

        # input() em thread separada para não travar o event loop do navegador
        await asyncio.to_thread(input, "\n>>> Pressione ENTER após concluir o login... ")

        context = _CONTEXT_REF.get("context")
        if context is not None:
            state = await context.storage_state()
            COOKIES_BACKUP.write_text(json.dumps(state, indent=2), encoding="utf-8")
            n = len(state.get("cookies", []))
            connect_n = sum(1 for c in state.get("cookies", []) if "reutersconnect" in c.get("domain", ""))
            print(f"[ok] {n} cookies salvos ({connect_n} do reutersconnect.com) em {COOKIES_BACKUP}")
            if connect_n == 0:
                print("[aviso] Nenhum cookie do reutersconnect.com — o login foi concluído?")
        else:
            print("[aviso] Contexto não capturado; dependendo só do perfil persistente.")
    finally:
        await crawler.close()   # fechar limpo faz o Chrome gravar o perfil em disco
    print("[ok] Sessão salva. Agora rode o scraping normalmente (sem --login).")


# ─────────────────────────────────────────────────────────────────────────────
# Detecção de fonte
# ─────────────────────────────────────────────────────────────────────────────
def detectar_fonte(url: str) -> Literal["reuters", "reuters_connect"]:
    host = (urlparse(url).hostname or "").lower()
    if host == "reutersconnect.com" or host.endswith(".reutersconnect.com"):
        return "reuters_connect"
    if host == "reuters.com" or host.endswith(".reuters.com"):
        return "reuters"
    raise ValueError(f"URL não pertence a reuters.com nem reutersconnect.com: {url}")


# ─────────────────────────────────────────────────────────────────────────────
# Verificação de bloqueio / sessão expirada
# ─────────────────────────────────────────────────────────────────────────────
def _alerta(msg: str) -> None:
    bar = "!" * 70
    print(f"\n{bar}\n{msg}\n{bar}\n", file=sys.stderr)


def _parece_login(final_url: str) -> bool:
    """True se a URL final é uma tela de login/SSO (segmento de caminho ou subdomínio)."""
    u = urlparse(final_url)
    host, path = (u.hostname or "").lower(), (u.path or "").lower()
    if any(host.startswith(f"{h}.") for h in LOGIN_URL_HINTS):
        return True
    return re.search(r"/(?:%s)(?:/|$|\?)" % "|".join(map(re.escape, LOGIN_URL_HINTS)), path + "/") is not None


def detectar_problema(result, fonte: str) -> Optional[tuple[str, str]]:
    """
    Diagnóstico silencioso (sem imprimir). Retorna:
      ("bloqueio", marcador)  → DataDome / captcha / Access Denied / HTTP 401-403-429
      ("login", url_final)    → Reuters Connect caiu na tela de login
      None                    → página OK
    Reutilizado pelo módulo de imagens (reuters_images.py).
    """
    html_low = (result.html or "").lower()
    md = _raw_markdown(result).lower()
    title_low = ((result.metadata or {}).get("title", "") or "").lower()
    final_url = (result.redirected_url or result.url or "").lower()
    status = result.status_code or 0

    # --- 1) Sessão expirada (Connect): checada ANTES do anti-bot, porque o
    #        redirect para /login pode vir com status 302/401.
    if fonte == "reuters_connect":
        visivel = f"{title_low}\n{md[:5000]}"
        tem_marcador = any(m in visivel for m in LOGIN_MARKERS)
        pouco_conteudo = len(md) < 1500
        tem_logout = "sign out" in md or "log out" in md
        if _parece_login(final_url) or (tem_marcador and pouco_conteudo and not tem_logout):
            return ("login", final_url)

    # --- 2) Anti-bot ---------------------------------------------------------
    # Procuramos no texto visível/título (evita falso positivo de scripts
    # reCAPTCHA embutidos em páginas normais). A assinatura do DataDome no HTML
    # só conta se a página for curta: páginas normais também carregam o iframe.
    visivel = f"{title_low}\n{md[:5000]}"
    hit = next((m for m in BLOCK_MARKERS if m in visivel), None)
    if hit is None and ("captcha-delivery.com" in html_low or "datadome" in html_low) and len(md) < 800:
        hit = "datadome"
    if hit or status in (401, 403, 429):
        return ("bloqueio", hit or f"HTTP {status}")
    return None


def verificar_bloqueios(result, fonte: str, url_pedida: str) -> None:
    """Exibe alerta claro no terminal e levanta exceção se houver problema."""
    prob = detectar_problema(result, fonte)
    if prob is None:
        return
    tipo, detalhe = prob
    if tipo == "login":
        _alerta(
            "SESSÃO DO REUTERS CONNECT EXPIRADA OU INEXISTENTE\n"
            f"  URL: {url_pedida}\n  URL final: {detalhe}\n"
            "  → Faça login novamente com:\n"
            "        python reuters_scraper.py --login"
        )
        raise SessaoExpiradaError(detalhe)
    _alerta(
        f"BLOQUEIO DETECTADO em {url_pedida}\n"
        f"  marcador: {detalhe}\n"
        "  → Rode com janela visível (sem --headless), resolva o captcha se aparecer,\n"
        "    aguarde alguns minutos e tente de novo. Se for o Reuters Connect, rode:\n"
        "        python reuters_scraper.py --login"
    )
    raise BloqueioError(detalhe)


# ─────────────────────────────────────────────────────────────────────────────
# Extração de campos
# ─────────────────────────────────────────────────────────────────────────────
def _raw_markdown(result) -> str:
    md = result.markdown
    if md is None:
        return ""
    return getattr(md, "raw_markdown", None) or str(md)


def _fit_markdown(result) -> str:
    md = result.markdown
    if md is None:
        return ""
    fit = getattr(md, "fit_markdown", None) or ""
    raw = getattr(md, "raw_markdown", None) or str(md)
    # fit_markdown às vezes corta demais em SPAs; usa raw se fit ficar muito curto
    return fit if len(fit) >= 400 else raw


def _json_ld_articles(html: str) -> list[dict]:
    """Extrai objetos NewsArticle/Article de <script type=application/ld+json>."""
    out: list[dict] = []
    for block in re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html, flags=re.S | re.I,
    ):
        try:
            data = json.loads(unescape(block.strip()))
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if "@graph" in item:
                    stack.extend(item["@graph"] if isinstance(item["@graph"], list) else [item["@graph"]])
                t = item.get("@type")
                types = t if isinstance(t, list) else [t]
                if any(x in ("NewsArticle", "Article", "ReportageNewsArticle") for x in types if x):
                    out.append(item)
            elif isinstance(item, list):
                stack.extend(item)
    return out


def _nomes(val) -> Optional[str]:
    """Normaliza author/publisher do JSON-LD (str | dict | list) em 'A, B'."""
    if not val:
        return None
    vals = val if isinstance(val, list) else [val]
    nomes = []
    for v in vals:
        n = v.get("name") if isinstance(v, dict) else str(v)
        if n and n not in nomes:
            nomes.append(n.strip())
    return ", ".join(nomes) or None


def _meta(html: str, *names: str) -> Optional[str]:
    """Lê <meta name|property=... content=...> (qualquer ordem de atributos)."""
    for name in names:
        for pat in (
            rf'<meta[^>]+(?:name|property|itemprop)=["\']{re.escape(name)}["\'][^>]*content=["\']([^"\']+)["\']',
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:name|property|itemprop)=["\']{re.escape(name)}["\']',
        ):
            m = re.search(pat, html, flags=re.I)
            if m:
                return unescape(m.group(1)).strip()
    return None


def _primeiro(html: str, pattern: str) -> Optional[str]:
    m = re.search(pattern, html, flags=re.S | re.I)
    if not m:
        return None
    txt = re.sub(r"<[^>]+>", " ", m.group(1))
    txt = re.sub(r"\s+", " ", unescape(txt)).strip()
    return txt or None


# A Reuters insere caracteres invisíveis (zero-width) no texto como marca d'água
_INVISIVEIS = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]")


def _limpar(txt: str) -> str:
    return _INVISIVEIS.sub("", txt or "").replace("\u00a0", " ").strip()


def extrair_artigo(result, fonte: str, url: str) -> Artigo:
    html = result.html or ""
    meta = result.metadata or {}
    ld = _json_ld_articles(html)
    ld0 = ld[0] if ld else {}

    # ---- título ----
    titulo = (
        ld0.get("headline")
        or _meta(html, "og:title", "twitter:title")
        or _primeiro(html, r"<h1[^>]*>(.*?)</h1>")
        or meta.get("title")
    )
    if titulo:
        titulo = re.sub(r"\s*[|\-–]\s*Reuters(?: Connect)?\s*$", "", titulo).strip()

    # ---- data ----
    data_pub = (
        ld0.get("datePublished")
        or _meta(html, "article:published_time", "og:article:published_time",
                 "datePublished", "dcterms.date", "date", "sailthru.date")
        or _primeiro(html, r'<time[^>]+datetime=["\']([^"\']+)["\']')
        or _primeiro(html, r'data-testid=["\'][^"\']*(?:date|timestamp)[^"\']*["\'][^>]*>(.*?)<')
    )
    # ---- autor / agência ----
    autor = (
        _nomes(ld0.get("author"))
        or _meta(html, "article:author", "author", "byl", "sailthru.author")
        or _primeiro(html, r'(?:class|data-testid)=["\'][^"\']*(?:byline|author)[^"\']*["\'][^>]*>(.*?)</')
    )
    if not autor:
        agencia = _nomes(ld0.get("publisher")) or _meta(html, "og:site_name")
        autor = agencia or ("Reuters" if fonte == "reuters" else "Reuters (Reuters Connect)")
    autor = re.sub(r"^\s*by\s+", "", autor, flags=re.I)

    conteudo = _limpar(_fit_markdown(result))
    titulo = _limpar(titulo) if titulo else None
    autor = _limpar(autor) if autor else None

    return Artigo(
        fonte=fonte,
        titulo=titulo,
        data_publicacao=data_pub,
        autor_ou_agencia=autor,
        conteudo_markdown=conteudo,
        url=result.redirected_url or url,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Persistência
# ─────────────────────────────────────────────────────────────────────────────
def salvar_json(artigo: Artigo) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path_part = urlparse(artigo.url).path.strip("/").split("/")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", (path_part[-1] if path_part else "") or "index")[:80].strip("-")
    h = hashlib.sha1(artigo.url.encode()).hexdigest()[:8]
    fp = OUTPUT_DIR / f"{artigo.fonte}__{slug or 'artigo'}__{h}.json"
    fp.write_text(json.dumps(artigo.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return fp


# ─────────────────────────────────────────────────────────────────────────────
# Função unificada de scraping
# ─────────────────────────────────────────────────────────────────────────────
async def raspar_url(crawler: AsyncWebCrawler, url: str) -> Optional[Artigo]:
    fonte = detectar_fonte(url)
    # session_id fixo por fonte: reaproveita a mesma aba (menos fingerprint de "novo visitante")
    result = await crawler.arun(url, config=build_run_config(session_id=f"s_{fonte}"))
    if not result.success:
        print(f"[erro] {url}: {result.error_message}", file=sys.stderr)
        # mesmo com falha, o HTML pode conter a página de bloqueio
        if result.html:
            verificar_bloqueios(result, fonte, url)
        return None

    verificar_bloqueios(result, fonte, url)
    artigo = extrair_artigo(result, fonte, url)
    fp = salvar_json(artigo)
    print(f"[ok] {fonte:<16} {(artigo.titulo or '(sem título)')[:70]!r} → {fp.relative_to(BASE_DIR)}")
    return artigo


async def run_scraping(urls: list[str], headless: bool) -> int:
    if any(detectar_fonte(u) == "reuters_connect" for u in urls) and not COOKIES_BACKUP.exists() \
            and not (SESSION_DIR.exists() and any(SESSION_DIR.iterdir())):
        _alerta("Nenhuma sessão encontrada em ./reuters_session.\n"
                "  → Rode primeiro: python reuters_scraper.py --login")

    ok = falhas = 0
    crawler = build_crawler(headless=headless)
    await crawler.start()
    try:
        for url in urls:   # sequencial: contexto persistente é único e evita rate-limit
            try:
                art = await raspar_url(crawler, url)
                ok += bool(art)
                falhas += not art
            except SessaoExpiradaError:
                falhas += 1
                # Sem sessão, as demais URLs do Connect também falharão — pula-as
                restantes = [u for u in urls[urls.index(url) + 1:] if detectar_fonte(u) == "reuters_connect"]
                if restantes:
                    print(f"[info] pulando {len(restantes)} URL(s) do Reuters Connect restantes.")
                    urls = [u for u in urls if u not in restantes]
            except BloqueioError:
                falhas += 1
            except ValueError as exc:
                falhas += 1
                print(f"[erro] {exc}", file=sys.stderr)
            await asyncio.sleep(2)   # respiro entre páginas (anti rate-limit)
    finally:
        await crawler.close()

    print(f"\nResumo: {ok} ok, {falhas} falha(s). Saída em {OUTPUT_DIR}")
    return 0 if falhas == 0 else 1


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────
def main() -> None:
    ap = argparse.ArgumentParser(description="Scraper Reuters / Reuters Connect (crawl4ai)")
    ap.add_argument("urls", nargs="*", help="URLs de reuters.com ou reutersconnect.com")
    ap.add_argument("--login", action="store_true", help="abre o navegador para login manual no Reuters Connect")
    ap.add_argument("--file", "-f", help="arquivo com uma URL por linha")
    ap.add_argument("--headless", action="store_true",
                    help="roda sem janela (use só depois de validar com janela visível)")
    # ---- módulo de imagens (reuters_images.py) ----
    ap.add_argument("--images", action="store_true",
                    help="coletor de pautas: imagens HQ do reuters.com → HD externo + catálogo (lê queries.txt)")
    ap.add_argument("--queries", default="queries.txt", help="lista de termos/URLs para --images")
    ap.add_argument("--fonte", choices=["ambas", "reuters", "connect"], default="ambas",
                    help="--images: só tem efeito se USAR_CONNECT=True em reuters_images.py")
    ap.add_argument("--resolver-captcha", action="store_true",
                    help="--images: ao detectar captcha, pausa para você resolver na janela e tenta de novo")
    args = ap.parse_args()

    if args.login:
        asyncio.run(run_login())
        return

    if args.images:
        import reuters_images   # import tardio: o modo artigo não depende de Pillow/httpx
        sys.exit(asyncio.run(reuters_images.run_images(
            queries_file=Path(args.queries), headless=args.headless,
            fonte=args.fonte, resolver_captcha=args.resolver_captcha,
        )))

    urls = list(args.urls)
    if args.file:
        for line in Path(args.file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    urls = list(dict.fromkeys(urls))   # dedupe preservando ordem
    if not urls:
        ap.error("informe URLs, --file urls.txt ou --login")

    sys.exit(asyncio.run(run_scraping(urls, headless=args.headless)))


if __name__ == "__main__":
    main()
