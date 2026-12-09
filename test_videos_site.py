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
