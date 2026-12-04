#!/bin/zsh
# Dois cliques no Finder: coleta as pautas com o Google Chrome real e envia ao eua.journal.
# Usa o Chrome já aberto na porta 9333 quando ele existe (03/12/2026: sem isso, abria um
# segundo Chrome no mesmo perfil, o CDP não respondia e a coleta morria no início).
cd "$(dirname "$0")"
if curl -s -m 2 http://127.0.0.1:9333/json/version >/dev/null; then
  caffeinate -i .venv/bin/python coletor_chrome.py --cdp-url http://127.0.0.1:9333 2>&1 | tee -a "$HOME/eua-acervo-local.log"
else
  caffeinate -i .venv/bin/python coletor_chrome.py 2>&1 | tee -a "$HOME/eua-acervo-local.log"
fi
echo
echo "Terminou. Pode fechar esta janela."
