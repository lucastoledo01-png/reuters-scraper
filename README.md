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
