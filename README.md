# reuters-scraper

Coletor de notícias e imagens da Reuters com [crawl4ai](https://github.com/unclecode/crawl4ai).

- `reuters_scraper.py` — extrai artigos (reuters.com / Reuters Connect) para `output/*.json`.
- `reuters_images.py` — coletor de pautas: busca matérias/galerias do reuters.com via DuckDuckGo,
  baixa fotos em 2400px (mín. 1200x800, 80 KB), nomeia semanticamente, embute legenda/crédito
  no EXIF/XMP do JPG e mantém `catalogo_geral.json/.csv` no HD externo `Lucas HD2`.

## Instalação

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
crawl4ai-setup
```

## Uso

```bash
python reuters_scraper.py --login                 # login manual no Reuters Connect (opcional)
python reuters_scraper.py --file urls.txt         # artigos → output/
python reuters_scraper.py --images                # imagens das pautas de queries.txt → HD externo
python reuters_scraper.py --images --resolver-captcha
```

Configurações (limites, pausas, HD, filtros) ficam no topo de `reuters_images.py`.
Respeite os termos de uso da Reuters; as imagens são protegidas por direitos autorais.

## API interna do acervo

Defina `ACERVO_API_TOKEN` no serviço para abrir a API na porta 80. `POST /search`
recebe `{"query":"pauta aprovada","exclude":["hash_url"]}` com
`Authorization: Bearer <token>`. A pauta entra em `queries.txt` e a resposta
traz até 20 registros já coletados, mais `pending` quando ainda não há foto.
`GET /images/<hash_url>` devolve o JPEG do catálogo com o mesmo token.
Configure o token também no serviço web do euajournal. Não exponha o token
em variáveis `NEXT_PUBLIC_*`.

## Os quatro níveis da foto (03/12/2026)

1. **Coletor no computador** de quem produz o dia, lendo a fila das pautas aprovadas.
2. **O banco** (este catálogo), exato e de reserva.
3. **Apify**, pago e raro, chamado pelo Claude na hora (`POST /apify`). O laço automático só com `APIFY_AUTOMATICO=1`.
4. **Commons e bancos oficiais**, na plataforma.

Quem decide a descida é o Claude, na tarefa da foto, lendo `GET /niveis?termo=`. Não há prazo.

### Contrato do coletor (nível 1)

Todas as chamadas com `Authorization: Bearer <token>` e `X-Coletor: <nome do computador>`.

- `GET /fila`: as pautas pendentes. Chamar a cada 30 a 60 s; é também o sinal de vida (o coletor conta como online até 120 s depois da última chamada).
- `POST /fila/estado` com `{"termo", "estado", "fotos", "motivo"}`. Estados: `coletando`, `ok`, `sem_resultado`, `captcha`, `bloqueado`, `erro`. Relatar `coletando` ao começar a pauta e o desfecho ao terminar.
- `POST /upload` para cada foto (corpo JPG, cabeçalho `X-Registro` com o registro do catálogo em base64), como o `nutrir.py`.

A plataforma enfileira com `POST /fila` `{"termos": [{"termo", "story_id"}]}` quando o plano do dia é aprovado.

### Notícias da Reuters (07/12/2026)

No modo `--fila`, o coletor lê também as notícias da Reuters, ao começar e a cada 3 horas, antes das fotos: abre as seções de EUA, negócios e mercados, abre até 15 matérias do dia e manda título, resumo e texto em `POST /api/admin/acervo-worker/noticias` `{"itens": [{"url", "title", "summary", "published_at", "texto"}]}`. A plataforma grava como coletadas e a triagem do dia as lê com a Reuters entre as fontes prioritárias. `--sem-noticias` desliga. As matérias já enviadas ficam em `_noticias_enviadas.json` na pasta local. Código em `noticias_reuters.py`; teste com `python test_noticias_reuters.py`.

### Vídeos da Reuters (09/12/2026)

Junto com as notícias, o coletor lê `reuters.com/video/`, abre os vídeos de hoje e de ontem (até 25) e manda para `POST /api/admin/acervo-worker/videos` o endereço do HLS, a legenda com tempo (`ajo.prod.reuters.tv/v3/caption/en_US/<id>`) e a transcrição do JSON-LD. Eles entram nas sugestões de Reel na frente dos vídeos do YouTube, que viram reserva. A Bloomberg está desligada nos vídeos por decisão do dono (09/12/2026): é TV de estúdio, quase sempre analista desconhecido; continua como fonte de pauta. Quando religada: o player só pede o HLS do Google DAI, com a propaganda costurada no começo; o coletor lê a lista de pedaços desse HLS, acha o pedaço do conteúdo no CDN da Bloomberg (`bbgvod-...`) e manda o `index.m3u8` da mesma pasta, que é o vídeo inteiro sem propaganda, mais a legenda em inglês da faixa `tt-...` (o tempo dela já conta do começo do conteúdo). Código em `videos_site.py`; teste com `python test_videos_site.py`.

A C-SPAN entra ao lado da Reuters (09/12/2026): o coletor lê os clips da home da c-span.org (`/clip/...`, coletivas, discursos e audiências recortados pela própria C-SPAN), confere a data no JSON-LD da página (últimas 36 horas) e baixa vídeo, áudio e legenda pelo `fetch` da aba do Chrome, porque o CDN responde 403 de fora do player. Clip acima de 5 minutos fica de fora. Vídeo e áudio sobem em `POST /api/admin/acervo-worker/videos/arquivo` (a plataforma junta e guarda no Storage) e o item vai para `/videos` com a legenda em texto (`legenda_texto`). Código em `cspan.py`.

AP e CNBC entram junto (09/12/2026): a AP é a segunda agência generalista e a CNBC traz tecnologia, CEOs e mercado. As duas servem vídeo em endereço público, que o worker baixa direto: na AP o manifesto do JW Player, com a legenda da API pública dele (SRT convertido para WebVTT, em `legenda_texto`); na CNBC o MP4 `_MBR_4500` (1080p), com o `.vtt` irmão quando ele tem fala. Código em `ap_cnbc.py`.


