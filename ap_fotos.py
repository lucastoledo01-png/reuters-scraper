"""As fotos da AP pelas páginas de assunto (16/12/2026).

Cada página de assunto já traz umas 30 fotos com a legenda inteira e o
fotógrafo, então nenhuma matéria é aberta. O robots.txt da AP proíbe a busca
(/search) e as galerias (/gallery), e nenhuma das duas é usada.

A AP às vezes responde com uma verificação contra robôs. Aqui isso é um não: a
página só vale quando abre com 200 de primeira, e a primeira recusa encerra a
rodada. A foto entra no banco com a legenda e não mexe na fila de pautas, para o
coletor do Mac continuar buscando a da Reuters.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

PAUTA = "AP noticias do dia"
ASSUNTOS = (
    "hub/donald-trump", "politics", "business", "us-news", "technology",
    "world-news", "sports", "entertainment", "hub/immigration", "hub/brazil",
)

# O cartão dá o endereço e a manchete da matéria; a legenda mora no alt.
NA_PAGINA = """() => [...document.querySelectorAll('img[alt]')].map(img => {
  const cartao = img.closest('[class*="PagePromo"], [class*="Promo"], article, li') || img.parentElement;
  const links = cartao ? [...cartao.querySelectorAll('a[href*="/article/"]')] : [];
  const titulo = links.map(a => (a.innerText || a.getAttribute('aria-label') || '').trim()).sort((a, b) => b.length - a.length)[0] || '';
  return {alt: img.alt, src: img.currentSrc || img.src || img.dataset.src || '', srcset: img.srcset || img.dataset.srcset || '',
          materia: links[0] ? links[0].href.split('?')[0] : '', titulo};
})"""

CREDITO = re.compile(r"\(([^()]*\b(?:AP Photo|via AP)\b[^()]*)\)\s*$")


def original(endereco: str) -> str:
    """O arquivo da foto por trás do redimensionador `dims.apnews.com`."""
    alvo = (parse_qs(urlparse(endereco).query).get("url") or [""])[0]
    return alvo if urlparse(alvo).hostname == "assets.apnews.com" else ""


def credito_da_ap(legenda: str) -> str:
    """"(AP Photo/Julia Demaree Nikhinson, File)" vira "Julia Demaree Nikhinson/AP". Sem AP na legenda, vazio."""
    m = CREDITO.search(legenda or "")
    if not m:
        return ""
    texto = re.sub(r",\s*(?:File|Pool)\b.*$", "", m.group(1), flags=re.I).strip()
    if texto.lower().startswith("ap photo"):
        autor = texto[len("ap photo"):].strip(" /")
        return f"{autor}/AP" if autor else "AP"
    return texto


def candidatas(brutas: list[dict]) -> list[dict]:
    """Só foto com matéria, legenda e crédito da AP; cada arquivo uma vez."""
    saida: dict[str, dict] = {}
    for b in brutas:
        legenda = re.sub(r"\s+", " ", b.get("alt") or "").strip()
        arquivo = original(b.get("src") or "") or original((b.get("srcset") or "").split(" ")[0])
        credito = credito_da_ap(legenda)
        if arquivo and credito and b.get("materia") and arquivo not in saida:
            saida[arquivo] = {"url_imagem": arquivo, "url_download": arquivo, "url_materia": b["materia"],
                              "titulo_materia": b.get("titulo") or None, "legenda": legenda, "credito": credito}
    return list(saida.values())
