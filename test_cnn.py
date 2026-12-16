"""python test_cnn.py"""
import json
from datetime import datetime, timezone
import cnn

agora = datetime(2026, 12, 16, 23, tzinfo=timezone.utc)
def bloco(u, d): return f"<url><loc>{u}</loc><news:news><news:publication_date>{d}</news:publication_date></news:news></url>"
B = "https://www.cnn.com/2026/12/16/us/video/"
xml = (bloco(B + "a", "2026-12-16T10:00:00.1Z") + bloco(B + "b", "2026-12-16T22:00:00Z") + bloco(B + "velho", "2026-12-15T10:00:00Z")
       + bloco("https://www.cnn.com/2026/12/16/us/materia", "2026-12-16T22:00:00Z") + bloco(B + "c", "ontem"))
assert cnn.videos_da_lista(xml, agora) == [B + "b", B + "a"], cnn.videos_da_lista(xml, agora)
v = {"@type": "VideoObject", "contentUrl": "https://x.com/a-8000k.mp4", "name": "T &amp; U", "uploadDate": "2026-12-16T12:00:00Z",
     "duration": "PT1M5S", "caption": [{"contentUrl": "https://x.com/cc/a-cc.vtt"}]}
pag = lambda d: f'<script type="application/ld+json">{json.dumps([d])}</script>'
i = cnn.item_da_pagina(B + "b", pag(v))
assert i and (i["titulo"], i["legenda_vtt"], i["segundos"]) == ("T & U", "https://x.com/cc/a-cc.vtt", 65.0), i
assert cnn.item_da_pagina(B, pag({**v, "contentUrl": "https://x.com/logo.png"})) is None
assert cnn.item_da_pagina(B, "<html></html>") is None
print("ok cnn")
