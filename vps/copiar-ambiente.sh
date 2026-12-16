#!/bin/bash
# Põe na área de transferência as variáveis do serviço `coletor`, sem mostrar
# nenhuma na tela. Cole em Ambiente, no EasyPanel, e troque a senha.
set -eu
F="$HOME/Applications/AI Projects/Claude/csltia/.env.easypanel-web"
v() { grep "^$1=" "$F" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }
{
  echo "TELA_SENHA=TROQUE_POR_UMA_SENHA_SUA"
  echo "COLETOR_MODO=fila"
  echo "COLETOR_FONTES=ap"
  echo "EUA_CRON_SECRET=$(v CRON_SECRET)"
  echo "TELEGRAM_BOT_TOKEN=$(v TELEGRAM_BOT_TOKEN)"
  echo "TELEGRAM_CHAT_ID=$(v TELEGRAM_CHAT_ID)"
} | pbcopy
echo "Copiado: 6 linhas. Cole no EasyPanel, em Ambiente."
