"""Alimenta o banco de fotos do servidor a partir do Mac (03/12/2026).

Uso:
    python nutrir.py "Jensen Huang" "Lula" "Federal Reserve"
    python nutrir.py --arquivo pautas.txt
    python nutrir.py --so-enviar            # só manda o que já foi coletado e ainda não subiu

O Chrome abre na tela. Se a Reuters pedir captcha, resolva na janela: a coleta
segue sozinha. As fotos ficam numa pasta local (ACERVO_LOCAL, padrão
~/eua-acervo-local) e, no fim, sobem para o catálogo do servidor pela rota
/api/admin/acervo-worker/enviar, com a mesma deduplicação do worker.

O segredo é o CRON_SECRET do serviço web: variável EUA_CRON_SECRET, ou lido do
arquivo passado em --segredo (padrão: o .env.easypanel-web do repositório).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import httpx

PADRAO_SEGREDO = Path.home() / "Applications/AI Projects/Claude/csltia/.env.easypanel-web"
SERVIDOR = os.environ.get("EUA_SERVIDOR") or "https://euajournal.com"


def ler_segredo(arquivo: Path) -> str:
    if os.environ.get("EUA_CRON_SECRET"):
        return os.environ["EUA_CRON_SECRET"].strip()
    for linha in arquivo.read_text().splitlines():
        if linha.startswith("CRON_SECRET="):
            return linha.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit(f"CRON_SECRET não encontrado em {arquivo}")


def enviar(raiz: Path, segredo: str, filtrar: bool) -> None:
    from apify_reuters import foto_e_da_pauta

    catalogo = json.loads((raiz / "catalogo_geral.json").read_text()) if (raiz / "catalogo_geral.json").exists() else []
    marca = raiz / "_enviadas.json"
    enviadas = set(json.loads(marca.read_text())) if marca.exists() else set()
    pendentes = [r for r in catalogo if r.get("hash_url") not in enviadas]
    print(f"\n[envio] {len(pendentes)} foto(s) para mandar ao servidor")
    novas = duplicadas = fora = 0
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0)) as c:
        for r in pendentes:
            if filtrar and not foto_e_da_pauta(r.get("pauta") or "", r.get("legenda_completa") or "",
                                               r.get("titulo_materia") or ""):
                fora += 1
                enviadas.add(r["hash_url"])
                continue
            arquivo = raiz / r["caminho_relativo"]
            if not arquivo.is_file():
                continue
            cab = base64.b64encode(json.dumps(r, ensure_ascii=False).encode()).decode()
            resp = c.post(f"{SERVIDOR}/api/admin/acervo-worker/enviar", content=arquivo.read_bytes(),
                          headers={"Authorization": f"Bearer {segredo}", "X-Registro": cab,
                                   "Content-Type": "image/jpeg"})
            if resp.status_code != 200:
                print(f"  [erro] HTTP {resp.status_code} {resp.text[:150]} — {r['nome_arquivo']}")
                continue
            if resp.json().get("worker", {}).get("duplicada"):
                duplicadas += 1
            else:
                novas += 1
                print(f"  [subiu] {r['nome_arquivo']}")
            enviadas.add(r["hash_url"])
            marca.write_text(json.dumps(sorted(enviadas)))
    marca.write_text(json.dumps(sorted(enviadas)))
    print(f"[envio] {novas} nova(s) no servidor | {duplicadas} já estavam lá | {fora} fora da pauta")


def main() -> None:
    ap = argparse.ArgumentParser(description="Alimenta o banco de fotos do eua.journal pelo Mac.")
    ap.add_argument("pautas", nargs="*", help="Termos de busca, em inglês de preferência (nomes funcionam nos dois).")
    ap.add_argument("--arquivo", type=Path, help="Arquivo com uma pauta por linha.")
    ap.add_argument("--so-enviar", action="store_true", help="Não coleta; só envia o que falta.")
    ap.add_argument("--sem-filtro", action="store_true", help="Envia também foto cuja legenda não cita a pauta.")
    ap.add_argument("--segredo", type=Path, default=PADRAO_SEGREDO)
    args = ap.parse_args()

    raiz = Path(os.environ.get("ACERVO_LOCAL") or Path.home() / "eua-acervo-local").expanduser()
    raiz.mkdir(parents=True, exist_ok=True)
    os.environ["ACERVO_PATH"] = str(raiz)
    segredo = ler_segredo(args.segredo)

    if not args.so_enviar:
        pautas = list(args.pautas)
        if args.arquivo:
            pautas += [l.strip() for l in args.arquivo.read_text().splitlines() if l.strip() and not l.startswith("#")]
        if not pautas:
            sys.exit("Passe as pautas: python nutrir.py \"Jensen Huang\" \"Lula\"")
        fila = raiz / "queries.txt"
        fila.write_text("\n".join(dict.fromkeys(pautas)) + "\n")
        from reuters_images import run_images
        codigo = asyncio.run(run_images(fila, headless=False, fonte="reuters", resolver_captcha=True))
        print(f"[coleta] terminou com código {codigo}")

    enviar(raiz, segredo, filtrar=not args.sem_filtro)


if __name__ == "__main__":
    main()
