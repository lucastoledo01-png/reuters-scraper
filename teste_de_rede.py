"""Teste de rede da partida do worker (03/12/2026).

O ciclo dava ConnectTimeout em toda busca do DuckDuckGo, e o log não dizia se
o bloqueio era do DuckDuckGo contra o IP da VPS ou se o contêiner não tinha
saída nenhuma. Este teste abre UMA conexão para cada host e grava o resultado
no log, uma vez por partida, para as duas hipóteses se separarem numa leitura.
"""

import os
import socket
import time

import httpx

ALVOS = [
    ("controle", "https://www.google.com/generate_204"),
    ("controle", "https://1.1.1.1/cdn-cgi/trace"),
    ("busca", "https://html.duckduckgo.com/html/"),
    ("busca", "https://duckduckgo.com/"),
    ("busca", "https://www.bing.com/"),
    ("fonte", "https://www.reuters.com/"),
    ("fonte", "https://www.reuters.com/arc/outboundfeeds/news-sitemap-index/?outputType=xml"),
]


def _enderecos(host: str) -> str:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        return ",".join(sorted({("v6:" if i[0] == socket.AF_INET6 else "v4:") + i[4][0] for i in infos})[:3])
    except OSError as exc:
        return f"DNS falhou ({exc.__class__.__name__})"


def testar_rede() -> list[dict]:
    proxy = os.environ.get("PROXY_URL") or None
    resultados: list[dict] = []
    print(f"[rede] teste de partida (proxy={'sim' if proxy else 'nao'})", flush=True)
    with httpx.Client(proxy=proxy, timeout=httpx.Timeout(10.0, connect=8.0), follow_redirects=False,
                      headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/131.0 Safari/537.36"}) as c:
        for papel, url in ALVOS:
            host = httpx.URL(url).host
            inicio = time.monotonic()
            try:
                r = c.get(url)
                resultado = f"HTTP {r.status_code}"
            except httpx.HTTPError as exc:
                resultado = exc.__class__.__name__
            segundos = round(time.monotonic() - inicio, 1)
            enderecos = _enderecos(host)
            resultados.append({"papel": papel, "url": url, "resultado": resultado,
                               "segundos": segundos, "enderecos": enderecos})
            print(f"[rede] {papel:8} {host:28} {resultado:18} {segundos:5.1f}s  {enderecos}", flush=True)
    try:
        import diagnostico
        diagnostico.REDE = {"quando": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "resultados": resultados}
    except Exception:
        pass
    return resultados


if __name__ == "__main__":
    testar_rede()
