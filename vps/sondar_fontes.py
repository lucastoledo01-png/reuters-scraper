"""O que cada site entrega a este servidor: pauta, imagem e vídeo (16/12/2026).

    python vps/sondar_fontes.py            todos
    python vps/sondar_fontes.py cnn npr    só alguns

Só leitura: nada é gravado nem mandado à plataforma. Usa o agente declarado do
projeto, respeita o robots.txt e faz uma tentativa por endereço: 401, 403, 429
ou página de verificação é resposta, e o site fica de fora.
"""

from __future__ import annotations

import html
import io
import json
import re
import sys
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from PIL import Image

AGENTE = "eua.journal/1.0"
SITES: dict[str, tuple[str, str]] = {
    # nome: (página, RSS conhecido ou vazio)
    "cnn": ("https://edition.cnn.com/", "http://rss.cnn.com/rss/edition_us.rss"),
    "braziliantimes": ("https://braziliantimes.com/", "https://braziliantimes.com/feed/"),
    "bbc": ("https://www.bbc.com/", "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml"),
    "nbc": ("https://www.nbcnews.com/", "https://feeds.nbcnews.com/nbcnews/public/news"),
    "usatoday": ("https://www.usatoday.com/", ""),
    "usatoday_tech": ("https://www.usatoday.com/tech/", ""),
    "wapo": ("https://www.washingtonpost.com/", "https://feeds.washingtonpost.com/rss/business"),
    "abc": ("https://abcnews.com/", "https://abcnews.go.com/abcnews/usheadlines"),
    "npr": ("https://www.npr.org/sections/national/", "https://feeds.npr.org/1003/rss.xml"),
    "bbc_brasil": ("https://www.bbc.com/portuguese/topics/cdr56r2r88wt", "https://feeds.bbci.co.uk/portuguese/rss.xml"),
    "folha": ("https://www1.folha.uol.com.br/folha-topicos/estados-unidos/", "https://feeds.folha.uol.com.br/mundo/rss091.xml"),
    "elpais_brasil": ("https://brasil.elpais.com/noticias/estados-unidos/", ""),
    "veja": ("https://veja.abril.com.br/noticias-sobre/estados-unidos/", "https://veja.abril.com.br/feed/"),
    "wired": ("https://www.wired.com/", "https://www.wired.com/feed/rss"),
    "yahoo_tech": ("https://tech.yahoo.com/", ""),
    "notjournal": ("https://notjournal.com.br/", "https://notjournal.com.br/feed/"),
}
VERIFICACAO = re.compile(r"just a moment|captcha-delivery|verify you are human|are you a robot|px-captcha|access denied", re.I)
AGENCIA = re.compile(r"getty|reuters|\bAP\b|associated press|afp|epa\b|bloomberg|shutterstock|folhapress|zuma|imago|anadolu", re.I)


class Robos:
    def __init__(self, cliente: httpx.Client):
        self.cliente, self.lidos = cliente, {}

    def deixa(self, url: str) -> bool:
        base = "{0.scheme}://{0.netloc}".format(urlparse(url))
        if base not in self.lidos:
            regras = None
            try:
                r = self.cliente.get(base + "/robots.txt")
                if r.status_code == 200 and "html" not in r.headers.get("content-type", ""):
                    regras = RobotFileParser()
                    regras.parse(r.text.splitlines())
            except httpx.HTTPError:
                pass
            self.lidos[base] = regras
        regras = self.lidos[base]
        return True if regras is None else regras.can_fetch(AGENTE, url)


def pedir(cliente: httpx.Client, robos: Robos, url: str):
    """(resposta, motivo). Motivo preenchido é resposta final: não há segunda tentativa."""
    if not robos.deixa(url):
        return None, "robots.txt não permite"
    try:
        r = cliente.get(url)
    except httpx.HTTPError as exc:
        return None, type(exc).__name__
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    if VERIFICACAO.search(r.text[:6000]) and len(re.sub(r"<[^>]+>", " ", r.text)) < 6000:
        return None, "pediu verificação"
    return r, None


def jsonld(pagina: str) -> list[dict]:
    achados: list[dict] = []

    def andar(o):
        if isinstance(o, dict):
            achados.append(o)
            for v in o.values():
                andar(v)
        elif isinstance(o, list):
            for v in o:
                andar(v)

    for bloco in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", pagina, re.S):
        try:
            andar(json.loads(bloco))
        except ValueError:
            continue
    return achados


def meta(pagina: str, nome: str) -> str:
    m = re.search(rf'<meta[^>]+(?:property|name)="{re.escape(nome)}"[^>]*content="([^"]*)"', pagina) or re.search(
        rf'<meta[^>]+content="([^"]*)"[^>]*(?:property|name)="{re.escape(nome)}"', pagina)
    return html.unescape(m.group(1)) if m else ""


def materias(url: str, pagina: str) -> list[str]:
    """Links do mesmo site com cara de matéria: endereço comprido, com data, número ou muitas palavras."""
    raiz = ".".join((urlparse(url).hostname or "").split(".")[-2:])
    saida: list[str] = []
    for h in re.findall(r'href="([^"#]+)"', pagina):
        u = urljoin(url, html.unescape(h)).split("?")[0]
        p = urlparse(u)
        fim = p.path.rstrip("/").rsplit("/", 1)[-1]
        if p.scheme != "https" or raiz not in (p.hostname or "") or u in saida:
            continue
        if fim.count("-") >= 4 or re.search(r"/20\d\d/\d\d/|/articles?/[a-z0-9]{8,}", p.path):
            saida.append(u)
    return saida


def velho(data: str, dias: int = 7) -> bool:
    """Feed abandonado: o da CNN continua no ar com itens de 2023."""
    try:
        return time.time() - parsedate_to_datetime(data).timestamp() > dias * 86400
    except (TypeError, ValueError):
        return False


def arquivo_do_video(cliente: httpx.Client, robos: Robos, pagina: str) -> str:
    """O arquivo que a página declara baixa DAQUI? A CNBC abre a página e recusa o arquivo à VPS."""
    videos = [d for d in jsonld(pagina) if "VideoObject" in str(d.get("@type"))]
    if not videos:
        return ""
    url = next((str(v["contentUrl"]) for v in videos if str(v.get("contentUrl", "")).startswith("http")), "")
    if not url:
        return "player, sem arquivo"
    if not robos.deixa(url):
        return "robots.txt não permite"
    try:
        with cliente.stream("GET", url, headers={"Range": "bytes=0-99999"}) as r:
            lido = len(next(r.iter_bytes(65536), b""))
            return f"HTTP {r.status_code}, {r.headers.get('content-type', '?')}, {lido} bytes"
    except httpx.HTTPError as exc:
        return type(exc).__name__


def sondar(nome: str, cliente: httpx.Client, robos: Robos) -> dict:
    url, rss = SITES[nome]
    r, motivo = pedir(cliente, robos, url)
    saida: dict = {"fonte": nome, "pagina": motivo or "ok", "links": 0, "rss": "", "texto": 0, "imagem": "", "credito": "", "video": ""}
    links = materias(str(r.url), r.text) if r else []
    saida["links"] = len(links)
    if rss:
        f, m = pedir(cliente, robos, rss)
        itens = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", f.text, re.S) if f else []
        datas = re.findall(r"<(?:pubDate|published|updated|dc:date)>([^<]+)<", "".join(itens[:3]))
        saida["rss"] = m or f"{len(itens)} itens, {datas[0] if datas else 'sem data'}"
        do_rss = [html.unescape(x).split("?")[0] for i in itens for x in re.findall(r"<link>(?:<!\[CDATA\[)?\s*(https?://[^<\]\s]+)", i)]
        if datas and velho(datas[0]):
            saida["rss"] += " (abandonado)"
        elif do_rss:
            links = do_rss
    if r:
        capa = list(dict.fromkeys(urljoin(str(r.url), html.unescape(x)).split("?")[0] for x in re.findall(r'href="([^"]*/videos?/[^"]{12,})"', r.text)))
        saida["video_na_capa"] = len(capa)
        for alvo in capa[:2]:
            time.sleep(2)
            v, m = pedir(cliente, robos, alvo)
            saida["video"] = m or arquivo_do_video(cliente, robos, v.text)
            if saida["video"].startswith("HTTP 20"):
                break
    for alvo in links[:2]:
        time.sleep(2)
        a, m = pedir(cliente, robos, alvo)
        if not a:
            saida["materia"] = m
            continue
        saida["materia"], pagina = "ok", a.text
        saida["texto"] = max(saida["texto"], sum(len(re.sub(r"<[^>]+>", "", p)) for p in re.findall(r"<p\b[^>]*>.*?</p>", pagina, re.S)))
        dados = jsonld(pagina)
        saida["data"] = saida.get("data") or meta(pagina, "article:published_time") or next((str(d["datePublished"]) for d in dados if d.get("datePublished")), "")
        saida["video"] = saida["video"] or arquivo_do_video(cliente, robos, pagina)
        foto = meta(pagina, "og:image")
        if foto and not saida["imagem"]:
            try:
                f = cliente.get(urljoin(alvo, foto)) if robos.deixa(urljoin(alvo, foto)) else None
                saida["imagem"] = "x".join(map(str, Image.open(io.BytesIO(f.content)).size)) if f is not None and f.status_code == 200 else f"HTTP {f.status_code if f is not None else 'robots'}"
            except Exception as exc:
                saida["imagem"] = type(exc).__name__
        legendas = " ".join(re.sub(r"<[^>]+>", " ", x) for x in re.findall(r"<figcaption\b.*?</figcaption>", pagina, re.S)[:4])
        legendas += " " + " ".join(str(d.get(k) or "") for d in dados if "Image" in str(d.get("@type")) for k in ("caption", "creditText", "author", "copyrightNotice"))
        achado = AGENCIA.search(legendas)
        saida["credito"] = saida["credito"] or (achado.group(0) if achado else "")
    return saida


def main() -> None:
    nomes = [a for a in sys.argv[1:] if a in SITES] or list(SITES)
    with httpx.Client(headers={"User-Agent": AGENTE, "Accept-Language": "en-US,pt-BR;q=0.8"}, timeout=25, follow_redirects=True) as cliente:
        robos = Robos(cliente)
        for nome in nomes:
            print("SONDA " + json.dumps(sondar(nome, cliente, robos), ensure_ascii=False), flush=True)
            time.sleep(1)


if __name__ == "__main__":
    main()
