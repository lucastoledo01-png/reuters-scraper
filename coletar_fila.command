#!/bin/zsh
# Religa sozinho quando o Chrome do coletor fecha (16/12/2026). Ctrl+C encerra.
cd "$(dirname "$0")" || exit 1
source .venv/bin/activate || exit 1
until PYTHONUNBUFFERED=1 python coletor_chrome.py --fila; do
  echo "[fila] religando em 30 s"
  sleep 30
done
