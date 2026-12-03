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
