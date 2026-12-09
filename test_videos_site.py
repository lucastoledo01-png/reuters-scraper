"""python test_videos_site.py"""
from datetime import datetime, timezone
import videos_site as v

agora = datetime(2026, 12, 9, 20, tzinfo=timezone.utc)
links = [
    "https://www.reuters.com/video/watch/idRW432709122026RP1/?chan=home",
    "https://www.reuters.com/video/watch/idRW432709122026RP1/",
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
