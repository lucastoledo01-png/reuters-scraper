#!/usr/bin/env python3
"""
Coletor automatizado de pautas — imagens HQ do reuters.com público (sem login)

    python reuters_scraper.py --images                      # lê queries.txt
    python reuters_scraper.py --images --queries pautas.txt
    python reuters_scraper.py --images --resolver-captcha   # pausa p/ resolver captcha antes de parar

Fluxo por pauta (linha do queries.txt — termo ou URL direta):
  1. Trava: HD externo "Lucas HD2" montado, gravável e com espaço.
  2. DuckDuckGo: até MAX_URLS_POR_PAUTA URLs (site:reuters.com + site:reuters.com/pictures/).
  3. Abre cada matéria/galeria (pausa aleatória 6–12 s), lê o JSON da página (Fusion/Arc XP)
     e monta a URL da CDN com width=2400.
  4. Dedupe GLOBAL pelo hash da URL original no catalogo_geral.json (antes de baixar).
  5. Baixa em memória → Pillow valida ≥1000x560 e ≥80 KB → embute legenda/crédito/pauta/URL
     no próprio JPG (EXIF ImageDescription, XPComment, XMP, comentário JPEG) sem recomprimir
     → grava com nome semântico → atualiza metadata.json da pasta + catálogo mestre (JSON/CSV).
  6. Se o DataDome bloquear: para na hora, com aviso. O progresso já está salvo
     (catálogo + _progresso_coleta.json), então a próxima execução continua de onde parou.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import platform
import random
import re
import shutil
import sys
import unicodedata
from datetime import datetime, timezone
from html import escape as xml_escape
from html import unescape
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

import httpx
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

import reuters_scraper as rs
from trava_arquivo import trava_exclusiva

# ═════════════════════════════════════════════════════════════════════════════
# CONFIGURAÇÃO
# ═════════════════════════════════════════════════════════════════════════════
USAR_CONNECT = False                          # Reuters Connect desativado (foco 100% reuters.com)

HD_LABEL = "Lucas HD2"
PASTA_NO_HD = Path("BIMG") / "reuter"         # → /Volumes/Lucas HD2/BIMG/reuter

MAX_URLS_POR_PAUTA = 20                       # matérias + galerias vindas do DuckDuckGo
MAX_IMAGENS_POR_PAUTA = 10                    # novas imagens salvas por pauta, por execução
PAUSA_ENTRE_MATERIAS = (6.0, 12.0)            # s, aleatório, entre aberturas no reuters.com
PAUSA_ENTRE_BUSCAS = (3.0, 6.0)               # s, entre páginas/consultas do DuckDuckGo
PAUSA_ENTRE_IMAGENS = (0.8, 2.0)              # s, entre downloads na CDN

MIN_WIDTH = 1000                              # o mesmo da plataforma (16/12/2026)
MIN_HEIGHT = 560                              # 1000 px em 16:9; 800 recusava toda foto deitada de 1000 px
MIN_FILE_SIZE_KB = 80
TARGET_WIDTH = 2400                           # width forçado na CDN (resizer) da Reuters
QUALIDADE_JPEG = 90                           # quality= pedido à CDN (o site usa 80)

LIMITE_SLUG_LEGENDA = 60                      # caracteres úteis do trecho descritivo do nome
LIMITE_SLUG_PAUTA = 40
FILTRAR_GALERIAS_POR_PAUTA = True             # em galerias genéricas, só fotos cuja legenda cita a pauta
CSV_DELIMITADOR = ";"                         # ";" abre direto no Excel em português
MIN_ESPACO_LIVRE_GB = 2

CONNECT_SEARCH_URL: Optional[str] = None      # só se USAR_CONNECT=True (padrão: …/feed?query={q})
TMP_DOWNLOADS = rs.BASE_DIR / ".downloads_tmp"

CATALOGO_JSON = "catalogo_geral.json"
CATALOGO_CSV = "catalogo_geral.csv"
PROGRESSO_JSON = "_progresso_coleta.json"
# ═════════════════════════════════════════════════════════════════════════════

_IGNORAR_URL = re.compile(
    r"(author-service-images|\.svg(?:$|\?)|\.gif(?:$|\?)|/logos?/|[-_/]logo[-_.]|avatar|favicon|/icons?/|sprite)", re.I)
_DATA_NO_FIM = re.compile(r"-20\d{2}-\d{2}-\d{2}/?$")
_ID_ARC = re.compile(r"/([A-Z0-9]{20,32})\.(?:jpe?g|png|webp)", re.I)
DDG_URL = "https://html.duckduckgo.com/html/"
BING_NEWS_RSS = "https://www.bing.com/news/search"

CAMPOS_CATALOGO = [  # ordem das colunas (as 9 primeiras são as pedidas)
    "caminho_relativo", "nome_arquivo", "pauta", "titulo_materia", "legenda_completa",
    "credito", "resolucao", "data_coleta", "url_materia",
    "url_imagem", "url_download", "hash_url", "sha1", "largura", "altura", "tamanho_kb",
    "tipo_pagina", "fonte",
]

# Palavras vazias (EN + PT) e ruído típico de legendas de agência
STOPWORDS = set("""
a an the of in on at for to with by from and or as during after before while into onto over under
near about against between through is are was were be been being his her its their our your this
that these those it he she they we you who whom which what where when than then there here also
de da do das dos e o os as em no na nos nas para por pelo pela com um uma uns umas ao aos à às
que se sua seu suas seus ou mas foi sao é
file photo photos reuters handout via pool picture pictures image images taken shows seen
stringer staff illustration filephoto
""".split())
_MESES = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
          r"janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro")


# ─────────────────────────────────────────────────────────────────────────────
# Exceções / modelos
# ─────────────────────────────────────────────────────────────────────────────
class IPBloqueado(RuntimeError):
    """DataDome bloqueou o acesso: parar a execução inteira."""


class Candidata(BaseModel):
    fonte: Literal["reuters", "reuters_connect"] = "reuters"
    url_imagem: str                          # URL original da foto (CDN Arc / item do Connect)
    url_download: Optional[str] = None       # URL efetivamente baixada (width=2400)
    url_materia: str
    titulo_materia: Optional[str] = None
    legenda: Optional[str] = None
    credito: Optional[str] = None
    tipo_pagina: str = "materia"             # materia | galeria | item_connect

    @property
    def hash_url(self) -> str:
        return hash_url_imagem(self.url_imagem)


class RegistroCatalogo(BaseModel):
    caminho_relativo: str
    nome_arquivo: str
    pauta: str
    titulo_materia: Optional[str] = None
    legenda_completa: Optional[str] = None
    credito: Optional[str] = None
    resolucao: str
    data_coleta: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    url_materia: str
    url_imagem: str
    url_download: Optional[str] = None
    hash_url: str
    sha1: str
    largura: int
    altura: int
    tamanho_kb: float
    tipo_pagina: str = "materia"
    fonte: str = "reuters"


# ─────────────────────────────────────────────────────────────────────────────
# Utilidades de texto / hash
# ─────────────────────────────────────────────────────────────────────────────
def _ascii(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()


def slug(texto: str, limite: int = 80) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _ascii(texto).lower()).strip("_")[:limite].strip("_") or "sem_nome"


def chave_imagem(url: str) -> str:
    """Identidade estável da foto: o ID Arc (igual em matérias/galerias diferentes) ou a URL sem query."""
    m = _ID_ARC.search(unescape(url))
    if m:
        return f"arc:{m.group(1).upper()}"
    u = urlparse(url)
    return f"url:{(u.hostname or '').lower()}{u.path}"


def hash_url_imagem(url: str) -> str:
    return hashlib.sha1(chave_imagem(url).encode()).hexdigest()[:16]


def limpar_legenda_para_slug(texto: str) -> str:
    t = rs._limpar(texto or "")
    t = re.sub(r"^\s*(?:FILE\s+PHOTO|FILE)\s*[:\-–]\s*", "", t, flags=re.I)
    t = re.sub(r"\s*(?:REUTERS|Reuters)/[^.]*\.?\s*$", "", t)              # crédito no fim
    t = re.sub(r"[A-Z][\w .'-]+/(?:via\s+)?REUTERS.*$", "", t)              # "X/via REUTERS"
    t = re.sub(r"\b(?:%s)\.?\s+\d{1,2}(?:st|nd|rd|th)?,?(?:\s+\d{4})?" % _MESES, " ", t, flags=re.I)
    t = re.sub(r"\b(?:19|20)\d{2}\b", " ", t)                               # anos
    return t


def slug_legenda(texto: str, limite: int = LIMITE_SLUG_LEGENDA) -> str:
    """Trecho descritivo do nome: sem stopwords, crédito e datas; cortado em palavra inteira."""
    tokens = re.findall(r"[a-z0-9]+", _ascii(limpar_legenda_para_slug(texto)).lower())
    vistos, saida, tamanho = set(), [], 0
    for tok in tokens:
        if tok in STOPWORDS or tok in vistos or (len(tok) == 1 and not tok.isdigit()):
            continue
        extra = len(tok) + (1 if saida else 0)
        if tamanho + extra > limite:
            break
        saida.append(tok)
        vistos.add(tok)
        tamanho += extra
    return "_".join(saida) or "sem_descricao"


def palavras_pauta(pauta: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _ascii(pauta).lower()) if len(t) >= 3 and t not in STOPWORDS]


def _credito_da_legenda(legenda: str) -> Optional[str]:
    m = re.search(r"((?:REUTERS|Reuters)/[^.]+|[A-Z][\w .'-]+/(?:via )?REUTERS[^.]*)\.?\s*$", legenda or "")
    return m.group(1).strip() if m else None


# ─────────────────────────────────────────────────────────────────────────────
# 1) HD externo — trava de segurança
# ─────────────────────────────────────────────────────────────────────────────
def _montado_externo(p: Path) -> bool:
    try:
        if not p.is_dir():
            return False
        if platform.system() == "Windows":
            return True
        # /Volumes/Lucas HD2 pode existir como pasta "fantasma" no disco interno
        return os.path.ismount(p) and os.stat(p).st_dev != os.stat(Path.home()).st_dev
    except OSError:
        return False


def localizar_hd(label: Optional[str] = None) -> Optional[Path]:
    label = label or HD_LABEL
    sistema = platform.system()
    cands: list[Path] = []
    if sistema == "Darwin":
        cands.append(Path("/Volumes") / label)
    elif sistema == "Linux":
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        cands += [Path("/media") / user / label, Path("/run/media") / user / label,
                  Path("/media") / label, Path("/mnt") / label]
        try:
            for linha in Path("/proc/mounts").read_text().splitlines():
                mp = linha.split()[1].replace("\\040", " ")
                if Path(mp).name == label:
                    cands.append(Path(mp))
        except OSError:
            pass
    elif sistema == "Windows":
        import ctypes
        import string
        for letra in string.ascii_uppercase:
            raiz = f"{letra}:\\"
            if not os.path.exists(raiz):
                continue
            buf = ctypes.create_unicode_buffer(261)
            if ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
                    ctypes.c_wchar_p(raiz), buf, 261, None, None, None, None, 0) and buf.value == label:
                cands.append(Path(raiz))
    return next((c for c in cands if _montado_externo(c)), None)


def trava_hd() -> Path:
    acervo_path = os.environ.get("ACERVO_PATH")
    if acervo_path:
        raiz = Path(acervo_path).expanduser()
        if not raiz.is_absolute() or not raiz.is_dir():
            rs._alerta(f"ACERVO_PATH deve apontar para um diretório existente: {raiz}")
            sys.exit(2)
        try:
            (raiz / ".teste_escrita").write_bytes(b"ok")
            (raiz / ".teste_escrita").unlink()
        except OSError as exc:
            rs._alerta(f"ACERVO_PATH sem permissão de escrita: {raiz}: {exc}")
            sys.exit(2)
        return raiz
    hd = localizar_hd()
    if hd is None:
        rs._alerta(f"HD EXTERNO '{HD_LABEL}' NÃO ENCONTRADO\n"
                   "  → Conecte o HD externo e rode o comando novamente.\n"
                   "  Nada foi baixado (proteção contra gravar no disco interno por engano).")
        sys.exit(2)
    raiz = hd / PASTA_NO_HD
    try:
        raiz.mkdir(parents=True, exist_ok=True)
        (raiz / ".teste_escrita").write_bytes(b"ok")
        (raiz / ".teste_escrita").unlink()
    except OSError as exc:
        rs._alerta(f"HD '{HD_LABEL}' conectado, mas SEM PERMISSÃO DE ESCRITA em {raiz}\n  {exc}")
        sys.exit(2)
    livre = shutil.disk_usage(hd).free / 1024**3
    if livre < MIN_ESPACO_LIVRE_GB:
        rs._alerta(f"HD '{HD_LABEL}' com pouco espaço: {livre:.1f} GB (mínimo {MIN_ESPACO_LIVRE_GB} GB).")
        sys.exit(2)
    print(f"[hd] {raiz}  ({livre:.1f} GB livres)")
    return raiz


# ─────────────────────────────────────────────────────────────────────────────
# 2) Persistência: escrita atômica, catálogo mestre, progresso, metadata por pasta
# ─────────────────────────────────────────────────────────────────────────────
def _gravar_atomico(destino: Path, dados: bytes) -> None:
    tmp = destino.with_name(destino.name + ".part")
    tmp.write_bytes(dados)
    os.replace(tmp, destino)     # nunca deixa arquivo pela metade se cair no meio


def _gravar_json(destino: Path, obj) -> None:
    _gravar_atomico(destino, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def _ler_json(caminho: Path, padrao):
    if not caminho.exists():
        return padrao
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        bak = caminho.with_name(caminho.name + f".corrompido_{datetime.now():%Y%m%d%H%M%S}")
        shutil.copy2(caminho, bak)
        print(f"[aviso] {caminho.name} ilegível; cópia guardada em {bak.name}, começando vazio")
        return padrao


class Catalogo:
    """catalogo_geral.json (lista de objetos) + catalogo_geral.csv — só acrescenta registros."""

    def __init__(self, raiz: Path):
        self.raiz = raiz
        self.json_path = raiz / CATALOGO_JSON
        self.csv_path = raiz / CATALOGO_CSV
        self.registros: list[dict] = _ler_json(self.json_path, [])
        self.hashes = {r["hash_url"] for r in self.registros if r.get("hash_url")}
        self.sha1s = {r["sha1"] for r in self.registros if r.get("sha1")}
        self._importar_legado()

    def _importar_legado(self) -> None:
        """Inclui no catálogo imagens de execuções antigas (metadata.json das subpastas)."""
        novos = 0
        for meta in sorted(self.raiz.glob("*/metadata.json")):
            dados = _ler_json(meta, {})
            for i in dados.get("imagens", []):
                url_img = i.get("url_imagem") or i.get("url_original") or ""
                arquivo = i.get("arquivo") or i.get("nome_arquivo") or ""
                h = i.get("hash_url") or hash_url_imagem(url_img)
                if not url_img or h in self.hashes or not (meta.parent / arquivo).exists():
                    continue
                self.registros.append(RegistroCatalogo(
                    caminho_relativo=f"{meta.parent.name}/{arquivo}", nome_arquivo=arquivo,
                    pauta=dados.get("pauta") or dados.get("termo") or meta.parent.name,
                    titulo_materia=i.get("titulo_materia"),
                    legenda_completa=i.get("legenda_completa") or i.get("legenda"),
                    credito=i.get("credito"), resolucao=(i.get("resolucao") or "").replace(" ", ""),
                    data_coleta=i.get("data_coleta") or i.get("baixado_em") or "",
                    url_materia=i.get("url_materia") or i.get("pagina_origem") or "",
                    url_imagem=url_img, url_download=i.get("url_download"), hash_url=h,
                    sha1=i.get("sha1", ""), largura=i.get("largura", 0), altura=i.get("altura", 0),
                    tamanho_kb=i.get("tamanho_kb", 0), fonte=i.get("fonte", "reuters"),
                ).model_dump())
                self.hashes.add(h)
                self.sha1s.add(i.get("sha1", ""))
                novos += 1
        if novos:
            print(f"[catálogo] {novos} imagem(ns) de execuções anteriores importada(s)")
            self._salvar()

    def ja_baixada(self, hash_url: str) -> Optional[str]:
        if hash_url not in self.hashes:
            return None
        return next((r["caminho_relativo"] for r in self.registros if r["hash_url"] == hash_url), "?")

    def registrar(self, reg: RegistroCatalogo) -> None:
        # Dois escritores desde 03/12/2026: o ciclo do worker e a rota /upload, que
        # recebe as fotos coletadas no Mac. Cada um relê o disco sob trava antes
        # de gravar, senão o segundo apagaria o que o primeiro acabou de pôr.
        with trava_exclusiva(self.raiz / ".catalogo.lock"):
            no_disco = _ler_json(self.json_path, [])
            conhecidos = {r.get("hash_url") for r in no_disco}
            self.registros = no_disco + [r for r in self.registros if r.get("hash_url") not in conhecidos]
            self.registros.append(reg.model_dump())
            self.hashes = {r["hash_url"] for r in self.registros if r.get("hash_url")}
            self.sha1s = {r["sha1"] for r in self.registros if r.get("sha1")}
            self._salvar()

    def _salvar(self) -> None:
        _gravar_json(self.json_path, self.registros)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=CAMPOS_CATALOGO, delimiter=CSV_DELIMITADOR, extrasaction="ignore")
        w.writeheader()
        w.writerows(self.registros)
        _gravar_atomico(self.csv_path, buf.getvalue().encode("utf-8-sig"))   # BOM: acentos ok no Excel


class Progresso:
    """Matérias/galerias já processadas por completo (não são reabertas ao rodar de novo)."""

    def __init__(self, raiz: Path):
        self.path = raiz / PROGRESSO_JSON
        self.trava_path = raiz / ".progresso.lock"
        self.dados = _ler_json(self.path, {"materias": {}})

    def concluida(self, url: str) -> bool:
        return self.dados["materias"].get(url, {}).get("completa", False)

    def marcar(self, url: str, pauta: str, completa: bool, novas: int, status: str = "ok") -> None:
        # Relê dentro da trava: duas cópias do coletor não apagam o trabalho uma da outra.
        with trava_exclusiva(self.trava_path):
            dados = _ler_json(self.path, {"materias": {}})
            materias = dados.setdefault("materias", {})
            ant = materias.get(url, {})
            materias[url] = {
                "pauta": pauta, "completa": completa, "status": status,
                "imagens_novas": ant.get("imagens_novas", 0) + novas,
                "data": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            _gravar_json(self.path, dados)
            self.dados = dados

    def esgotada_em(self, pauta: str) -> Optional[str]:
        self.dados = _ler_json(self.path, {"materias": {}})
        return self.dados.get("pautas_esgotadas", {}).get(pauta)

    def marcar_esgotada(self, pauta: str, data: str) -> None:
        with trava_exclusiva(self.trava_path):
            dados = _ler_json(self.path, {"materias": {}})
            dados.setdefault("pautas_esgotadas", {})[pauta] = data
            _gravar_json(self.path, dados)
            self.dados = dados


def slug_pauta(pauta: str) -> str:
    """'Nvidia IA' → 'nvidia_ia'; URL → slug legível do caminho."""
    if pauta.startswith(("http://", "https://")):
        partes = [p for p in urlparse(pauta).path.split("/") if p and p not in ("item", "collection", "featured")]
        legiveis = [p for p in partes if "-" in p]
        pauta = max(legiveis, key=len) if legiveis else (partes[-1] if partes else "url")
        pauta = _DATA_NO_FIM.sub("", pauta)
    return slug(pauta, LIMITE_SLUG_PAUTA)


class PastaPauta:
    def __init__(self, raiz: Path, pauta: str):
        self.pauta = pauta
        self.slug = slug_pauta(pauta)
        self.dir = raiz / self.slug                 # criada só ao salvar a 1ª imagem
        self.meta_path = self.dir / "metadata.json"
        self.meta = _ler_json(self.meta_path, {"pauta": pauta, "imagens": []})
        self.salvas_agora = 0

    def nome_livre(self, base: str, hash_url: str, ext: str) -> str:
        for n in (4, 6, 8, 16):                     # id curto; cresce só se houver colisão
            nome = f"{base}__{hash_url[:n]}.{ext}"
            if not (self.dir / nome).exists():
                return nome
        return f"{base}__{hash_url}_{random.randint(0, 9999)}.{ext}"

    def salvar(self, dados: bytes, nome: str, reg: RegistroCatalogo) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        _gravar_atomico(self.dir / nome, dados)
        self.meta["imagens"].append({"arquivo": nome, **reg.model_dump()})
        self.meta["atualizado_em"] = reg.data_coleta
        _gravar_json(self.meta_path, self.meta)
        self.salvas_agora += 1


# ─────────────────────────────────────────────────────────────────────────────
# 3) Validação (Pillow) + metadados embutidos no JPG, sem recomprimir
# ─────────────────────────────────────────────────────────────────────────────
def validar_imagem(dados: bytes) -> tuple[bool, int, int, str, str]:
    kb = len(dados) / 1024
    try:
        with Image.open(io.BytesIO(dados)) as img:
            w, h = img.size
            fmt = img.format or "JPEG"
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        return False, 0, 0, "", f"não é imagem válida ({exc.__class__.__name__}, {kb:.0f} KB)"
    motivos = []
    if w < MIN_WIDTH:
        motivos.append(f"largura < {MIN_WIDTH}")
    if h < MIN_HEIGHT:
        motivos.append(f"altura < {MIN_HEIGHT}")
    if kb < MIN_FILE_SIZE_KB:
        motivos.append(f"{kb:.0f} KB < {MIN_FILE_SIZE_KB} KB")
    return (not motivos), w, h, fmt, ", ".join(motivos)


def _xmp(desc: str, titulo: str, credito: str, pauta: str, url: str) -> bytes:
    def e(s: str) -> str:
        return xml_escape(s or "", quote=True)
    return f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">
   <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{e(desc)}</rdf:li></rdf:Alt></dc:description>
   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{e(titulo)}</rdf:li></rdf:Alt></dc:title>
   <dc:creator><rdf:Seq><rdf:li>{e(credito)}</rdf:li></rdf:Seq></dc:creator>
   <dc:subject><rdf:Bag><rdf:li>{e(pauta)}</rdf:li><rdf:li>Reuters</rdf:li></rdf:Bag></dc:subject>
   <dc:source>{e(url)}</dc:source>
   <photoshop:Credit>{e(credito)}</photoshop:Credit>
   <photoshop:Source>{e(url)}</photoshop:Source>
   <photoshop:Headline>{e(titulo)}</photoshop:Headline>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>""".encode("utf-8")


def _segmento(marker: int, payload: bytes) -> bytes:
    payload = payload[:65533]                              # limite do formato JPEG por segmento
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def embutir_metadados(dados: bytes, fmt: str, *, legenda: str, credito: str, pauta: str,
                      titulo: str, url_materia: str) -> bytes:
    """
    Grava o contexto DENTRO do arquivo sem recomprimir o JPEG (só troca os segmentos de cabeçalho):
      • EXIF: ImageDescription, Artist, Copyright, XPTitle/XPComment/XPKeywords (Windows), UserComment
      • XMP: dc:description/title/creator/subject/source, photoshop:Credit/Headline/Source
      • Comentário JPEG (COM)
    """
    if fmt not in ("JPEG", "MPO"):                         # raro na CDN: converte para JPG
        with Image.open(io.BytesIO(dados)) as im:
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=95)
            dados = buf.getvalue()

    desc = (f"{legenda or titulo or ''} | Crédito: {credito or 'Reuters'} | Pauta: {pauta} | "
            f"Matéria: {titulo or ''} | URL: {url_materia}")
    with Image.open(io.BytesIO(dados)) as im:
        exif = im.getexif()                                # preserva EXIF original, se houver
    # Campos EXIF do tipo ASCII não aceitam acentos (viram "?"): vão transliterados.
    # A versão completa em UTF-8 fica no XPComment, UserComment, XMP e COM.
    exif[0x010E] = _ascii(desc)                            # ImageDescription
    exif[0x013B] = _ascii(credito or "Reuters")            # Artist
    exif[0x8298] = _ascii(f"{credito or 'Reuters'} / Thomson Reuters")   # Copyright
    exif[0x9C9B] = (titulo or legenda or "").encode("utf-16le") + b"\0\0"  # XPTitle
    exif[0x9C9C] = desc.encode("utf-16le") + b"\0\0"                       # XPComment
    exif[0x9C9E] = f"{pauta};Reuters".encode("utf-16le") + b"\0\0"         # XPKeywords
    exif.get_ifd(0x8769)[0x9286] = b"UNICODE\x00" + desc.encode("utf-16-be")  # UserComment
    exif_bytes = exif.tobytes()                            # já inclui o cabeçalho "Exif\0\0"

    if dados[:2] != b"\xff\xd8":
        return dados
    # Reconstrói: SOI + APP0(JFIF) + APP1(EXIF) + APP1(XMP) + COM + demais segmentos + imagem
    i, manter, app0 = 2, [], b""
    while i + 4 <= len(dados) and dados[i] == 0xFF:
        marker = dados[i + 1]
        if marker in (0xDA, 0xD9):                         # início dos dados comprimidos
            break
        tam = int.from_bytes(dados[i + 2:i + 4], "big")
        seg = dados[i:i + 2 + tam]
        if marker == 0xE0 and not app0:
            app0 = seg
        elif marker not in (0xE1, 0xFE):                   # descarta EXIF/XMP/COM antigos
            manter.append(seg)
        i += 2 + tam
    xmp = b"http://ns.adobe.com/xap/1.0/\x00" + _xmp(desc, titulo or "", credito or "", pauta, url_materia)
    return (b"\xff\xd8" + app0 + _segmento(0xE1, exif_bytes) + _segmento(0xE1, xmp)
            + _segmento(0xFE, desc.encode("utf-8")) + b"".join(manter) + dados[i:])


# ─────────────────────────────────────────────────────────────────────────────
# 4) HTTP (httpx) com cookies da sessão do navegador
# ─────────────────────────────────────────────────────────────────────────────
async def sincronizar_cookies(client: httpx.AsyncClient) -> None:
    cookies: list[dict] = []
    if rs.COOKIES_BACKUP.exists():
        cookies += _ler_json(rs.COOKIES_BACKUP, {}).get("cookies", [])
    ctx = rs._CONTEXT_REF.get("context")
    if ctx is not None:
        try:
            cookies += await ctx.cookies()
        except Exception:
            pass
    jar = httpx.Cookies()
    for c in cookies:
        jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
    client.cookies = jar


async def baixar_bytes(client: httpx.AsyncClient, url: str, referer: str) -> Optional[bytes]:
    motivo = ""
    for tentativa in (1, 2, 3):          # a CDN às vezes demora a gerar o 2400px (1ª vez = timeout)
        try:
            r = await client.get(url, headers={"Referer": referer},
                                 timeout=httpx.Timeout(30.0 * tentativa, connect=15.0))
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return r.content
            motivo = f"HTTP {r.status_code}"
            if r.status_code < 500:
                break
        except httpx.HTTPError as exc:
            motivo = exc.__class__.__name__
        await asyncio.sleep(2 * tentativa)
    ctx = rs._CONTEXT_REF.get("context")              # fallback: pelo próprio navegador
    if ctx is not None:
        try:
            resp = await ctx.request.get(url, headers={"Referer": referer}, timeout=60_000)
            if resp.ok and resp.headers.get("content-type", "").startswith("image/"):
                return await resp.body()
        except Exception:
            pass
    print(f"    [falha download] {motivo}: {url[:110]}")
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 5) Pipeline de uma imagem: dedupe global → baixa → valida → embute → nomeia → cataloga
# ─────────────────────────────────────────────────────────────────────────────
async def processar_candidata(client, pasta: PastaPauta, catalogo: Catalogo, cand: Candidata,
                              dados: Optional[bytes] = None) -> bool:
    existente = catalogo.ja_baixada(cand.hash_url)         # ANTES de baixar
    if existente:
        print(f"    [JÁ NO HD] {existente}")
        return False
    if dados is None:
        if not cand.url_download:
            return False
        dados = await baixar_bytes(client, cand.url_download, referer=cand.url_materia)
        if dados is None:
            return False
    ok, w, h, fmt, motivo = validar_imagem(dados)
    if not ok:
        print(f"    [IGNORADA] {w}x{h}px — {motivo}")
        return False
    sha1 = hashlib.sha1(dados).hexdigest()
    if sha1 in catalogo.sha1s:                             # mesma foto vinda de outra URL
        print("    [JÁ NO HD] arquivo idêntico já catalogado")
        return False

    final = embutir_metadados(dados, fmt, legenda=cand.legenda or "", credito=cand.credito or "",
                              pauta=pasta.pauta, titulo=cand.titulo_materia or "", url_materia=cand.url_materia)
    base = f"{pasta.slug}__{slug_legenda(cand.legenda or cand.titulo_materia or '')}__{w}x{h}"
    nome = pasta.nome_livre(base, cand.hash_url, "jpg")
    reg = RegistroCatalogo(
        caminho_relativo=f"{pasta.slug}/{nome}", nome_arquivo=nome, pauta=pasta.pauta,
        titulo_materia=cand.titulo_materia, legenda_completa=cand.legenda, credito=cand.credito,
        resolucao=f"{w}x{h}", url_materia=cand.url_materia, url_imagem=cand.url_imagem,
        url_download=cand.url_download, hash_url=cand.hash_url, sha1=sha1,
        largura=w, altura=h, tamanho_kb=round(len(final) / 1024, 1),
        tipo_pagina=cand.tipo_pagina, fonte=cand.fonte,
    )
    pasta.salvar(final, nome, reg)        # 1º o arquivo + metadata.json da pasta…
    catalogo.registrar(reg)               # …depois o catálogo mestre (JSON + CSV)
    print(f"    [SALVA] {nome}  ({len(final) / 1024:.0f} KB)")
    return True


# ─────────────────────────────────────────────────────────────────────────────
# 6) Descoberta de URLs: DuckDuckGo (não toca no reuters.com → não aciona o DataDome)
# ─────────────────────────────────────────────────────────────────────────────
def normalizar_url_reuters(href: str) -> Optional[str]:
    """Só matérias/galerias do www.reuters.com; remove query e o ID de foto em /pictures/.../ID/."""
    href = unescape(href)
    if "uddg=" in href:
        href = parse_qs(urlparse(href).query).get("uddg", [href])[0]
    u = urlparse(urljoin("https://www.reuters.com/", href))
    if (u.hostname or "").lower() not in ("www.reuters.com", "reuters.com"):
        return None
    partes = [p for p in u.path.split("/") if p]
    if partes and partes[0] == "pictures" and len(partes) >= 3 and _ID_ARC.search(f"/{partes[-1]}.jpg"):
        partes = partes[:-1]                               # foto avulsa → galeria inteira
    caminho = "/" + "/".join(partes) + "/"
    return f"https://www.reuters.com{caminho}" if _DATA_NO_FIM.search(caminho) else None


# A VPS não alcança o DuckDuckGo (ConnectTimeout medido em 03/12/2026 pela
# rota /status); o Bing responde. Depois da primeira falha de rede o DDG sai da
# rodada inteira, para não gastar um minuto de timeout por consulta.
_DDG_FORA = False


async def _bing_consulta(client: httpx.AsyncClient, consulta: str, limite: int) -> list[str]:
    """Reserva do DDG: o RSS do Bing News. Não toca no reuters.com."""
    try:
        r = await client.get(BING_NEWS_RSS, params={"q": consulta, "format": "rss", "count": "50", "setmkt": "en-US"})
    except httpx.HTTPError as exc:
        print(f"  [bing] erro de rede: {exc.__class__.__name__}")
        return []
    if r.status_code != 200:
        print(f"  [bing] HTTP {r.status_code}")
        return []
    urls: list[str] = []
    for link in re.findall(r"<link>(.*?)</link>", r.text):
        link = unescape(link)
        alvo = parse_qs(urlparse(link).query).get("url", [link])[0]
        url = normalizar_url_reuters(alvo)
        if url and url not in urls:
            urls.append(url)
    return urls[:limite]


async def _consulta(client: httpx.AsyncClient, consulta: str, limite: int) -> list[str]:
    urls = [] if _DDG_FORA else await _ddg_consulta(client, consulta, limite)
    if not urls:
        urls = await _bing_consulta(client, consulta, limite)
        print(f"  [bing] {len(urls)} URL(s) para: {consulta}")
    return urls


async def _ddg_consulta(client: httpx.AsyncClient, consulta: str, limite: int) -> list[str]:
    global _DDG_FORA
    urls: list[str] = []
    dados = {"q": consulta}
    for _pagina in range(3):                               # até 3 páginas (~30 resultados)
        try:
            r = await client.post(DDG_URL, data=dados, headers={"Referer": "https://html.duckduckgo.com/"})
        except httpx.HTTPError as exc:
            print(f"  [ddg] erro de rede: {exc.__class__.__name__} (DDG fora desta rodada, segue pelo Bing)")
            _DDG_FORA = True
            break
        if r.status_code != 200 or "result__a" not in r.text:
            if "anomaly" in r.text.lower() or r.status_code in (202, 403, 429):
                print(f"  [ddg] DuckDuckGo limitou a página {_pagina + 1} — seguindo com {len(urls)} URL(s)")
            break
        for href in re.findall(r'class="result__a" href="([^"]+)"', r.text):
            url = normalizar_url_reuters(href)
            if url and url not in urls:
                urls.append(url)
        if len(urls) >= limite:
            break
        forms = [f for f in re.findall(r"<form[^>]*>(.*?)</form>", r.text, re.S) if 'value="Next"' in f]
        if not forms:
            break
        dados = {k: unescape(v) for k, v in re.findall(r'name="([^"]+)" value="([^"]*)"', forms[-1])}
        await asyncio.sleep(random.uniform(*PAUSA_ENTRE_BUSCAS))
    return urls[:limite]


async def buscar_urls_pauta(client: httpx.AsyncClient, pauta: str) -> list[str]:
    materias = await _consulta(client, f"site:reuters.com {pauta}", MAX_URLS_POR_PAUTA)
    await asyncio.sleep(random.uniform(*PAUSA_ENTRE_BUSCAS))
    galerias = await _consulta(client, f"site:reuters.com/pictures/ {pauta}", MAX_URLS_POR_PAUTA)
    urls: list[str] = []                                   # intercala matéria/galeria
    for i in range(max(len(materias), len(galerias))):
        for lista in (materias, galerias):
            if i < len(lista) and lista[i] not in urls:
                urls.append(lista[i])
    urls = urls[:MAX_URLS_POR_PAUTA]
    n_gal = sum("/pictures/" in u for u in urls)
    print(f"  [busca] {len(urls)} URL(s): {len(urls) - n_gal} matéria(s) + {n_gal} galeria(s)")
    return urls


# ─────────────────────────────────────────────────────────────────────────────
# 7) Extração das imagens de uma página do reuters.com (matéria ou galeria)
# ─────────────────────────────────────────────────────────────────────────────
def url_alta_resolucao(url: str, largura_original: int = 0, srcset_max: int = 0) -> str:
    """width=2400 (ou maior do srcset), sem height/smart (que cortam), sem passar do original.
    O auth= do resizer assina só a imagem, então width/quality podem ser trocados."""
    u = urlparse(url)
    if "/resizer/" not in u.path and "width=" not in u.query:
        return url
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    alvo = max(TARGET_WIDTH, srcset_max)
    if largura_original:
        alvo = min(alvo, largura_original)
    q.update(width=str(alvo), quality=str(QUALIDADE_JPEG))
    for k in ("height", "smart", "focal"):
        q.pop(k, None)
    return urlunparse(u._replace(query=urlencode(q, safe=":/,")))


def _fusion(html: str) -> Optional[dict]:
    i = html.find("Fusion.globalContent=")
    if i < 0:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html[i + len("Fusion.globalContent="):])
        return data.get("result") or data
    except (json.JSONDecodeError, AttributeError):
        return None


def extrair_imagens_pagina(html: str, url_pagina: str, pauta: str) -> tuple[list[Candidata], str, str]:
    """Retorna (candidatas, título da matéria/galeria, tipo_pagina)."""
    data = _fusion(html) or {}
    titulo = rs._limpar(
        (data.get("headlines") or {}).get("basic") or data.get("title") or data.get("basic_headline")
        or rs._meta(html, "og:title") or "")
    titulo = re.sub(r"\s*\|\s*Reuters\s*$", "", titulo)
    tipo = "galeria" if (data.get("type") == "gallery" or "/pictures/" in url_pagina) else "materia"
    cands: dict[str, Candidata] = {}

    def add(img: dict) -> None:
        base = img.get("resizer_url") or img.get("url")
        if not base or _IGNORAR_URL.search(base):
            return
        url_img = img.get("url") or base
        h = hash_url_imagem(url_img)
        if h in cands:
            return
        legenda = rs._limpar(img.get("caption") or img.get("subtitle") or img.get("alt_text") or "")
        credito = _credito_da_legenda(legenda) or (f"REUTERS/{rs._limpar(str(img['authors']))}"
                                                   if img.get("authors") else None)
        try:
            w0 = int(img.get("width") or 0)
        except (TypeError, ValueError):
            w0 = 0
        cands[h] = Candidata(url_imagem=url_img, url_download=url_alta_resolucao(base, largura_original=w0),
                             url_materia=url_pagina, titulo_materia=titulo or None,
                             legenda=legenda or None, credito=credito, tipo_pagina=tipo)

    def walk(o) -> None:       # só imagens da própria página (não percorre authors/outras matérias)
        if isinstance(o, dict):
            if o.get("type") == "image" and (o.get("resizer_url") or o.get("url")):
                add(o)
            for k in ("basic", "images", "content_elements", "promo_items", "lead_art"):
                if k in o:
                    walk(o[k])
        elif isinstance(o, list):
            for v in o:
                walk(v)

    if data:
        walk(data.get("content_elements"))     # galeria: todas as fotos, na ordem
        walk(data.get("promo_items"))
        walk((data.get("related_content") or {}).get("images"))

    if not cands:                              # fallback: imagem principal via <img srcset>
        for tag in re.findall(r"<img\b[^>]*>", html):
            if 'srcset="' not in tag:
                continue
            srcset = re.search(r'srcset="([^"]+)"', tag)
            alt = re.search(r'alt="([^"]*)"', tag)
            melhor, maior = None, 0
            for parte in unescape(srcset.group(1)).split(","):
                bits = parte.strip().split()
                if len(bits) == 2 and bits[1][:-1].isdigit() and int(bits[1][:-1]) > maior:
                    melhor, maior = bits[0], int(bits[1][:-1])
            if melhor and not _IGNORAR_URL.search(melhor) and "reuters.com" in melhor:
                cands[hash_url_imagem(melhor)] = Candidata(
                    url_imagem=melhor.split("?")[0], url_download=url_alta_resolucao(melhor, srcset_max=maior),
                    url_materia=url_pagina, titulo_materia=titulo or None, tipo_pagina=tipo,
                    legenda=rs._limpar(unescape(alt.group(1))) if alt else None)
                break                          # só a principal (as demais são de outras matérias)

    lista = list(cands.values())
    # Galerias genéricas ("Pictures of the day") misturam assuntos: mantém só fotos da pauta
    pal = palavras_pauta(pauta)
    if (tipo == "galeria" and FILTRAR_GALERIAS_POR_PAUTA and pal and not pauta.startswith("http")
            and not set(pal) & set(re.findall(r"[a-z0-9]+", _ascii(titulo).lower()))):
        antes = len(lista)

        def cita(texto: str) -> bool:      # palavra inteira (ou plural/possessivo: "nvidias")
            toks = re.findall(r"[a-z0-9]+", _ascii(texto).lower())
            return any(t == p or (len(p) >= 4 and t.startswith(p)) for p in pal for t in toks)
        lista = [c for c in lista if cita(c.legenda or "")]
        print(f"    [galeria] {len(lista)}/{antes} foto(s) citam a pauta")
    return lista, titulo, tipo


# ─────────────────────────────────────────────────────────────────────────────
# 8) Navegação no reuters.com com parada imediata se o DataDome bloquear
# ─────────────────────────────────────────────────────────────────────────────
def _tipo_datadome(html: str) -> str:
    m = re.search(r"'t'\s*:\s*'(\w+)'", html or "")
    return {"bv": "IP banido (bloqueio duro)", "fe": "desafio captcha"}.get(m.group(1) if m else "", "bloqueio")


async def abrir_pagina(crawler, url: str, fonte: str, *, headless: bool, resolver_captcha: bool):
    sid = f"img_{fonte}"
    for tentativa in (1, 2):
        result = await crawler.arun(url, config=rs.build_run_config(session_id=sid))
        prob = rs.detectar_problema(result, fonte) if result.html else None
        if prob is None and not result.success and "anti-bot" in (result.error_message or "").lower():
            prob = ("bloqueio", result.error_message)
        if prob is None:
            if not result.success:
                print(f"    [erro] {result.error_message}")
                return None
            return result
        if prob[0] == "login":
            rs.verificar_bloqueios(result, fonte, url)               # (Connect) pede --login
        if resolver_captcha and not headless and tentativa == 1:
            rs._alerta(f"CAPTCHA em {url}\n  → Resolva na janela do navegador e pressione ENTER aqui.")
            await asyncio.to_thread(input, ">>> ENTER após resolver... ")
            continue
        raise IPBloqueado(f"{_tipo_datadome(result.html)} — {prob[1]}")
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 9) Reuters Connect — DESATIVADO por padrão (USAR_CONNECT = False). Experimental,
#    nunca validado com login; mantido só para reativação futura.
# ─────────────────────────────────────────────────────────────────────────────
_ITEM_RE = re.compile(r'href="((?:https://www\.reutersconnect\.com)?/(?:[a-z0-9]+/)?item/[^"#]+)"', re.I)


def _links_itens_connect(html: str) -> list[str]:
    return list(dict.fromkeys(urljoin("https://www.reutersconnect.com/", unescape(h)).split("?")[0]
                              for h in _ITEM_RE.findall(html)))


async def _download_pelo_botao(page) -> Optional[bytes]:
    for sel in ('button:has-text("Download")', '[aria-label*="Download" i]', '[data-testid*="download" i]'):
        botao = page.locator(sel).first
        try:
            if await botao.count() == 0 or not await botao.is_visible():
                continue
            async with page.expect_download(timeout=60_000) as info:
                await botao.click()
                await asyncio.sleep(1.5)
                conf = page.locator('[role="dialog"] button:has-text("Download")').last
                if await conf.count():
                    await conf.click()
            dl = await info.value
            dados = Path(await dl.path()).read_bytes()
            await dl.delete()
            return dados
        except Exception:
            await page.keyboard.press("Escape")
    return None


async def coletar_connect(crawler, client, pasta, catalogo, pauta, *, headless, resolver_captcha) -> None:
    sid = "img_reuters_connect"
    url_busca = (CONNECT_SEARCH_URL or "https://www.reutersconnect.com/feed?query={q}").format(q=quote(pauta))
    res = await abrir_pagina(crawler, url_busca, "reuters_connect", headless=headless,
                             resolver_captcha=resolver_captcha)
    itens = _links_itens_connect(res.html or "") if res else []
    print(f"  [connect] {len(itens)} item(ns)")
    tentativas = 0                                       # downloads no Connect consomem cota
    for item in itens:
        if pasta.salvas_agora >= MAX_IMAGENS_POR_PAUTA or tentativas >= MAX_IMAGENS_POR_PAUTA:
            return
        if catalogo.ja_baixada(hash_url_imagem(item)):
            continue
        await asyncio.sleep(random.uniform(*PAUSA_ENTRE_MATERIAS))
        res = await abrir_pagina(crawler, item, "reuters_connect", headless=headless,
                                 resolver_captcha=resolver_captcha)
        if not res:
            continue
        html = res.html or ""
        leg = rs._limpar(rs._meta(html, "og:description", "description") or "") or None
        cand = Candidata(fonte="reuters_connect", url_imagem=item, url_materia=item, tipo_pagina="item_connect",
                         titulo_materia=rs._limpar(rs._meta(html, "og:title") or "") or None,
                         legenda=leg, credito=_credito_da_legenda(leg or ""))
        sess = crawler.crawler_strategy.browser_manager.sessions.get(sid)
        dados = await _download_pelo_botao(sess[1]) if sess else None
        if dados:
            tentativas += 1
            cand.url_download = "download:botao"
            await processar_candidata(client, pasta, catalogo, cand, dados=dados)


# ─────────────────────────────────────────────────────────────────────────────
# 10) Orquestração
# ─────────────────────────────────────────────────────────────────────────────
def ler_queries(arquivo: Path) -> list[str]:
    if os.environ.get("ACERVO_PATH") and arquivo.name == "queries.txt":
        arquivo = Path(os.environ["ACERVO_PATH"]) / "queries.txt"
    if not arquivo.exists() and not arquivo.is_absolute():
        arquivo = rs.BASE_DIR / arquivo
    if not arquivo.exists():
        rs._alerta(f"Arquivo de pautas não encontrado: {arquivo}")
        sys.exit(2)
    linhas = [l.strip() for l in arquivo.read_text(encoding="utf-8").splitlines()]
    return list(dict.fromkeys(l for l in linhas if l and not l.startswith("#")))


async def run_images(queries_file: Path, headless: bool = False, fonte: str = "ambas",
                     resolver_captcha: bool = False) -> int:
    raiz = trava_hd()                                   # ← para aqui se o HD não estiver conectado
    pautas = ler_queries(queries_file)
    usar_connect = USAR_CONNECT and fonte in ("ambas", "connect")
    if fonte == "connect" and not USAR_CONNECT:
        print("[aviso] Reuters Connect desativado (USAR_CONNECT = False). Usando só reuters.com.")
    catalogo = Catalogo(raiz)
    progresso = Progresso(raiz)
    print(f"[config] {len(pautas)} pauta(s) | até {MAX_URLS_POR_PAUTA} URLs e {MAX_IMAGENS_POR_PAUTA} "
          f"imagens novas/pauta | mín {MIN_WIDTH}x{MIN_HEIGHT}px, {MIN_FILE_SIZE_KB} KB | "
          f"catálogo: {len(catalogo.registros)} imagem(ns)")

    crawler = rs.build_crawler(headless=headless, accept_downloads=usar_connect,
                               downloads_path=str(TMP_DOWNLOADS) if usar_connect else None)
    client = httpx.AsyncClient(
        proxy=os.environ.get("PROXY_URL") or None,
        follow_redirects=True, timeout=httpx.Timeout(60.0),
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                 "Accept-Language": "en-US,en;q=0.9"})
    await crawler.start()
    total, paginas_abertas, codigo = 0, 0, 0
    pasta: Optional[PastaPauta] = None
    try:
        for n, pauta in enumerate(pautas, 1):
            if not raiz.is_dir() or (not os.environ.get("ACERVO_PATH") and localizar_hd() is None):
                rs._alerta(f"HD '{HD_LABEL}' foi desconectado. Interrompendo (progresso salvo).")
                return 2
            pasta = PastaPauta(raiz, pauta)
            print(f"\n=== [{n}/{len(pautas)}] {pauta}  →  {pasta.dir}")
            if pauta.startswith(("http://", "https://")):
                if rs.detectar_fonte(pauta) != "reuters":
                    if usar_connect:
                        await coletar_connect(crawler, client, pasta, catalogo, pauta,
                                              headless=headless, resolver_captcha=resolver_captcha)
                    else:
                        print("  [pulado] URL do Reuters Connect (USAR_CONNECT = False)")
                    continue
                urls = [normalizar_url_reuters(pauta) or pauta]
            else:
                urls = await buscar_urls_pauta(client, pauta)
            pendentes = [u for u in urls if not progresso.concluida(u)]
            if len(pendentes) < len(urls):
                print(f"  [progresso] {len(urls) - len(pendentes)} URL(s) já processada(s) antes — pulando")

            for url in pendentes:
                if pasta.salvas_agora >= MAX_IMAGENS_POR_PAUTA:
                    break
                if paginas_abertas:
                    espera = random.uniform(*PAUSA_ENTRE_MATERIAS)
                    print(f"  … aguardando {espera:.0f}s")
                    await asyncio.sleep(espera)
                print(f"  → {url}")
                res = await abrir_pagina(crawler, url, "reuters", headless=headless,
                                         resolver_captcha=resolver_captcha)
                paginas_abertas += 1
                if paginas_abertas == 1:              # UA real do navegador no httpx
                    page = rs._CONTEXT_REF.get("page")
                    if page is not None:
                        try:
                            client.headers["User-Agent"] = (await page.evaluate("navigator.userAgent")
                                                            ).replace("HeadlessChrome", "Chrome")
                        except Exception:
                            pass
                await sincronizar_cookies(client)
                if res is None:
                    progresso.marcar(url, pauta, completa=False, novas=0, status="erro")
                    continue
                cands, titulo, tipo = extrair_imagens_pagina(res.html or "", url, pauta)
                print(f"    {tipo}: {titulo[:80]!r} — {len(cands)} imagem(ns)")
                antes, completa = pasta.salvas_agora, True
                for cand in cands:
                    if pasta.salvas_agora >= MAX_IMAGENS_POR_PAUTA:
                        completa = False                 # sobrou foto: reabre na próxima execução
                        break
                    if await processar_candidata(client, pasta, catalogo, cand):
                        await asyncio.sleep(random.uniform(*PAUSA_ENTRE_IMAGENS))
                progresso.marcar(url, pauta, completa=completa, novas=pasta.salvas_agora - antes,
                                 status="ok" if cands else "sem_imagens")

            if usar_connect and pasta.salvas_agora < MAX_IMAGENS_POR_PAUTA:
                await coletar_connect(crawler, client, pasta, catalogo, pauta,
                                      headless=headless, resolver_captcha=resolver_captcha)
            total += pasta.salvas_agora
            print(f"  ✔ {pasta.salvas_agora} imagem(ns) nova(s) em {pasta.slug}/")
            pasta = None
    except IPBloqueado as exc:
        codigo = 3
        total += pasta.salvas_agora if pasta else 0
        rs._alerta(
            "DATADOME BLOQUEOU O ACESSO AO REUTERS.COM — COLETA INTERROMPIDA\n"
            f"  Motivo: {exc}\n"
            f"  Progresso salvo: {total} imagem(ns) nova(s) nesta execução; "
            f"{len(catalogo.registros)} no catálogo.\n"
            "  → Aguarde algumas horas (ou troque de rede) e rode o MESMO comando:\n"
            "    matérias e imagens já processadas serão puladas automaticamente.\n"
            "  → Para tentar resolver o captcha manualmente: --resolver-captcha (janela visível).")
    except rs.SessaoExpiradaError:
        codigo = 1
    finally:
        await client.aclose()
        await crawler.close()
        shutil.rmtree(TMP_DOWNLOADS, ignore_errors=True)

    print(f"\nResumo: {total} imagem(ns) nova(s) | catálogo: {len(catalogo.registros)} | "
          f"{raiz / CATALOGO_CSV}")
    return codigo


if __name__ == "__main__":
    arq = Path(sys.argv[1]) if len(sys.argv) > 1 else rs.BASE_DIR / "queries.txt"
    sys.exit(asyncio.run(run_images(arq)))
