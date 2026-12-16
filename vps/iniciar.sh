#!/bin/bash
# O volume nasce do root; daqui para a frente tudo roda como `coletor`.
set -eu
mkdir -p /dados
chown coletor:coletor /dados
ulimit -u 1500
exec setpriv --reuid=18733 --regid=18733 --init-groups --no-new-privs python /app/vps/supervisor.py
