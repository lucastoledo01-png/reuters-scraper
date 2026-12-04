#!/bin/zsh
cd "$(dirname "$0")" || exit 1
source .venv/bin/activate || exit 1
python coletor_chrome.py --fila
