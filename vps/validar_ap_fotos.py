"""Uma página de assunto da AP e uma foto, sem mandar nada. E um vídeo da CNN, só os primeiros bytes."""
import asyncio, io, os, re, sys
sys.path[:0] = ["/tmp", "/app", "/app/vps"]
import httpx
from PIL import Image
from playwright.async_api import async_playwright
import ap_fotos


def cnn() -> str:
    c = httpx.Client(headers={"User-Agent": "eua.journal/1.0"}, timeout=25, follow_redirects=True)
    h = c.get("https://edition.cnn.com/").text
    for x in dict.fromkeys(re.findall(r'href="(/20\d\d/\d\d/\d\d/[^"?]*/video/[^"?]+)', h)):
        m = re.search(r'"contentUrl":\s*"([^"]+\.mp4)"', c.get("https://edition.cnn.com" + x).text)
        if m:
            with c.stream("GET", m.group(1), headers={"Range": "bytes=0-99999"}) as r:
                return f"{r.status_code} {r.headers.get('content-type')} {r.headers.get('content-range')} {x[-50:]}"
    return "sem vídeo na capa"


async def ap() -> str:
    async with async_playwright() as p:
        b = await p.chromium.connect_over_cdp(os.environ.get("COLETOR_CDP", "http://127.0.0.1:9333"))
        pg = await b.contexts[0].new_page()
        try:
            await pg.route(re.compile(r"\.(m3u8|mp4|ts)(\?|$)|doubleclick|jwpcdn|googlesyndication|taboola"), lambda r: r.abort())
            r = await pg.goto("https://apnews.com/hub/donald-trump", wait_until="domcontentloaded", timeout=60000)
            if not r or r.status != 200:
                return f"não abriu de primeira: {r.status if r else '?'}"
            await asyncio.sleep(5)
            fotos = ap_fotos.candidatas(await pg.evaluate(ap_fotos.NA_PAGINA))
            if not fotos:
                return "abriu, sem foto"
            f = httpx.get(fotos[0]["url_download"], headers={"User-Agent": "eua.journal/1.0"}, timeout=40)
            tam = Image.open(io.BytesIO(f.content)).size if f.status_code == 200 else ""
            return f"{len(fotos)} fotos; a primeira {f.status_code} {tam} | {fotos[0]['credito']} | {fotos[0]['legenda'][:90]} | {fotos[0]['titulo_materia']}"
        finally:
            await pg.close()


print("CNN:", cnn(), flush=True)
print("AP:", asyncio.run(ap()), flush=True)
