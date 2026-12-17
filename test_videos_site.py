"""python test_videos_site.py"""
from datetime import datetime, timezone
import videos_site as v

agora = datetime(2026, 12, 9, 20, tzinfo=timezone.utc)
links = [
    "https://www.reuters.com/video/watch/idRW432709122026RP1/?chan=home",
    "https://www.reuters.com/video/watch/idRW432709122026RP1/",
    "https://www.reuters.com/video/watch/idRW432709122026RP1",
    "https://www.reuters.com/video/watch/idRW111101122026RP1/",
    "https://www.reuters.com/video/",
]
assert v.videos_do_dia("reuters", links, agora) == ["https://www.reuters.com/video/watch/idRW432709122026RP1/"]
assert v.legenda_da_reuters("https://ajo.prod.reuters.tv/v3/playlist/798521/master.m3u8") == "https://ajo.prod.reuters.tv/v3/caption/en_US/798521"
assert v._segundos("PT2M56.25S") == 176.2 or v._segundos("PT2M56.25S") == 176.3
assert v.videos_do_dia("bloomberg", ["https://www.bloomberg.com/news/videos/2026-12-09/x"], agora)
print("ok")

midia_bbg = [
    "https://dai.google.com/ondemand/hls/content/2708340/vid/x/SCL/streams/y/master.m3u8",
    "https://bbgvod-azure-us-east1-zenko.akamaized.net/vod/vod/m/AAA/BBB/af95/1/index.m3u8",
]
assert v._escolher_video("bloomberg", {}, midia_bbg) == midia_bbg[1], "bloomberg: o original do CDN"
assert v._escolher_video("bloomberg", {}, midia_bbg[:1]) is None, "bloomberg: só DAI não serve"
print("ok bloomberg")

MESTRE = "https://dai.google.com/ondemand/hls/content/1/vid/2/SCL/streams/3/master.m3u8"
PAGINAS_FALSAS = {
    MESTRE: '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900,RESOLUTION=960x540\nhttps://dai.google.com/x/media/baixa.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=5000,RESOLUTION=1920x1080\nhttps://dai.google.com/x/media/alta.m3u8\n#EXT-X-MEDIA:TYPE=SUBTITLES,URI="https://dai.google.com/x/media/tt-1.m3u8",GROUP-ID="s"\n',
    "https://dai.google.com/x/media/alta.m3u8": "#EXTM3U\n#EXTINF:15,\nhttps://redirector.googlevideo.com/ad1.ts\n#EXT-X-DISCONTINUITY\n#EXTINF:10,\nhttps://bbgvod-a.global.ssl.fastly.net/vod/vod/m/A/B/c/1/segment0.ts\n",
    "https://dai.google.com/x/media/tt-1.m3u8": "#EXTM3U\n#EXTINF:15,\n../../../../empty.vtt\n#EXT-X-DISCONTINUITY\n#EXTINF:82,\n../hls-webvtt/z/0/0-83.vtt\n",
}
video, vtt = v.original_da_bloomberg([MESTRE], baixar=PAGINAS_FALSAS.__getitem__)
assert video == "https://bbgvod-a.global.ssl.fastly.net/vod/vod/m/A/B/c/1/index.m3u8", video
assert vtt == "https://dai.google.com/x/hls-webvtt/z/0/0-83.vtt", vtt
assert v._titulo_limpo("Watch Existing Home Sales Fall - Bloomberg") == "Existing Home Sales Fall"
assert v._data_do_endereco("https://www.bloomberg.com/news/videos/2026-12-09/x-video") == "2026-12-09T12:00:00Z"
print("ok bloomberg sem propaganda")

import cspan
hrefs = [
    "https://www.c-span.org/clip/news-conference/fed-chair-warsh-announces-quarter-point-interest-hike/5212229",
    "https://www.c-span.org/clip/news-conference/fed-chair-warsh-announces-quarter-point-interest-hike/5212229?x=1",
    "https://www.c-span.org/program/news-conference/secretary-of-state-rubio-holds-year-end-news-conference/688767",
]
assert v.videos_do_dia("cspan", hrefs) == [hrefs[0]], v.videos_do_dia("cspan", hrefs)
MESTRE_CS = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=497450,RESOLUTION=1024x576,AUDIO="program_audio_0",SUBTITLES="subs"\n1576p.m3u8\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="program_audio_0",LANGUAGE="eng",NAME="Alternate Audio",URI="196a.m3u8"\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",URI="1cap.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1038390,RESOLUTION=1280x720,AUDIO="program_audio_0",SUBTITLES="subs"\n1720p.m3u8\n'
m = cspan.ler_mestre(MESTRE_CS, "https://iphone.c-spanvideo.org/cmaf/1.m3u8")
assert m == {"altura": 720, "video": "https://iphone.c-spanvideo.org/cmaf/1720p.m3u8", "audio": "https://iphone.c-spanvideo.org/cmaf/196a.m3u8", "legenda": "https://iphone.c-spanvideo.org/cmaf/1cap.m3u8"}, m
arq, dur, _ = cspan.ler_playlist('#EXTM3U\n#EXT-X-MAP:URI="1720p.cmfv",BYTERANGE="947@0"\n#EXTINF:30,\n#EXT-X-BYTERANGE:3500517@947\n1720p.cmfv\n#EXTINF:4,\n1720p.cmfv\n', "https://iphone.c-spanvideo.org/cmaf/1720p.m3u8")
assert arq == "https://iphone.c-spanvideo.org/cmaf/1720p.cmfv" and dur == 34.0, (arq, dur)
vtt = cspan.vtt_dos_pedacos([b"\x00\x00moof....mdat" + b"WEBVTT\n\n1\n00:00:03.289 --> 00:00:05.210 align:left\nhere in the room\n", b"xxWEBVTT\n\n2\n00:00:35.000 --> 00:00:36.000\nsecond part\n\x00\x00"])
assert vtt.startswith("WEBVTT\n\n1\n00:00:03.289") and "second part" in vtt and vtt.count("WEBVTT") == 1, vtt
assert v._do_dia("2026-12-09T13:05:22-05:00", v.datetime(2026, 12, 10, 12, tzinfo=v.timezone.utc))
assert not v._do_dia("2026-12-07T13:05:22-05:00", v.datetime(2026, 12, 10, 12, tzinfo=v.timezone.utc))
print("ok cspan")

import ap_cnbc
hrefs = [
    "https://apnews.com/video/melania-trump-visits-young-patients-at-childrens-hospital-for-annual-holiday-tradition-3c7584d62fca4c7ca84f0ea3768cdf83",
    "https://apnews.com/article/x-123",
    "https://www.cnbc.com/video/2026/12/09/uber-ceo-dara-khosrowshahi-details-new-robotaxi-in-partnership-with-rivian.html",
    "https://www.cnbc.com/video/2026/11/01/old.html",
]
agora = v.datetime(2026, 12, 10, 1, tzinfo=v.timezone.utc)
assert v.videos_do_dia("ap", hrefs, agora) == [hrefs[0]]
assert v.videos_do_dia("cnbc", hrefs, agora) == [hrefs[2]]
html = 'x "https:\\/\\/pdl-iphone-cnbc-com.akamaized.net\\/7\\/9c\\/1-uberceo_MBR_4500.mp4" "https://pdl-iphone-cnbc-com.akamaized.net/7/9c/1-uberceo_MBR_1200.mp4" "https://pdl-iphone-cnbc-com.akamaized.net/7/9c/1-uberceo_L.mp4"'
assert ap_cnbc.video_da_cnbc(html, "") == "https://pdl-iphone-cnbc-com.akamaized.net/7/9c/1-uberceo_MBR_4500.mp4"
assert ap_cnbc.video_da_cnbc("nada", "https://x/1_L.mp4") is None
assert ap_cnbc.srt_para_vtt("1\n00:00:00,000 --> 00:00:04,215\nMelania Trump: I will read\n") == "WEBVTT\n\n1\n00:00:00.000 --> 00:00:04.215\nMelania Trump: I will read\n"
print("ok ap cnbc")

# A rodada entrega por site, guarda o que não serve e não perde o que veio antes de a aba fechar (16/12/2026).
import asyncio, json, tempfile
from pathlib import Path

base = Path(tempfile.mkdtemp())
enviados_teste: list = []


async def itens_falsos(page, abrir, site, pular, vistos, itens, servidor, segredo):
    if site == "ap":
        vistos.add("velho")
        itens.extend({"url": f"ap{i}"} for i in range(3) if f"ap{i}" not in pular)
    elif site == "cnbc":
        itens.append({"url": "cnbc1"})
        raise RuntimeError("Target page, context or browser has been closed")


class RespostaFalsa:
    def __init__(self, n): self.n = n
    def raise_for_status(self): pass
    def json(self): return {"ok": True, "gravados": self.n, "ja_existiam": 0, "recusados": [{"url": "ap1", "motivo": "x"}]}


class ClienteFalso:
    def __init__(self, **_): pass
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def post(self, url, headers, json):
        enviados_teste.append([i["url"] for i in json["itens"]])
        return RespostaFalsa(len(json["itens"]))


v._itens_do_site, v.httpx.Client, v.PAGINAS = itens_falsos, ClienteFalso, {"ap": [], "cnbc": []}
try:
    asyncio.run(v.coletar_videos(None, None, base, "https://x", "s"))
    raise AssertionError("a aba fechada tem de subir")
except RuntimeError as e:
    assert "closed" in str(e)
assert enviados_teste == [["ap0", "ap1", "ap2"], ["cnbc1"]], enviados_teste
assert set(json.loads((base / v.ENVIADOS).read_text())) == {"ap0", "ap2", "cnbc1"}
assert json.loads((base / v.VISTOS).read_text()) == ["velho"]
print("ok entrega por site")
