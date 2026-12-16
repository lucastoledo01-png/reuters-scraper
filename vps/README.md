# O coletor na VPS

Serviço `coletor` do projeto `euajournal` no EasyPanel (16/12/2026): o Chrome de
verdade numa tela virtual, com acesso remoto por senha, e o mesmo
`coletor_chrome.py` do computador ligado ao mesmo Chrome. Quem resolve um
captcha pela tela remota resolve na sessão que o coletor usa.

| item | valor |
|---|---|
| Fonte | este repositório, ramo `coletor-vps`, `Dockerfile.coletor` |
| Porta interna | 8080 (login e tela). VNC e CDP só em 127.0.0.1 |
| Volume | `dados` em `/dados` (perfil do Chrome, fila local, fotos a entregar) |
| Implantação sem sobreposição | desligar "zero downtime": o perfil aceita um Chrome só |

Variáveis: `TELA_SENHA` (12 ou mais), `EUA_CRON_SECRET` (o `CRON_SECRET` do
`web`), `COLETOR_MODO` (`parado` ou `fila`), `TELEGRAM_BOT_TOKEN` e
`TELEGRAM_CHAT_ID` (avisos).

Este coletor não usa VPN nem proxy, não disfarça o navegador e não resolve
captcha. Recusa da fonte para a fonte.

Reverter: parar o serviço `coletor` no EasyPanel. Nenhum outro serviço depende
dele, e o coletor do computador continua igual.

## Resultado do primeiro teste, conexão direta (16/12/2026)

| fonte | na VPS | no computador, mesmo contêiner |
|---|---|---|
| AP | abre, com o endereço do vídeo | abre |
| CNBC | 403, "Access Denied" | abre |
| C-SPAN | a página abre, o arquivo do vídeo dá 403 | abre e baixa |
| Reuters | uma seção abriu uma vez; início, busca e matéria recusados ("Access is temporarily restricted") | recusada também no contêiner novo; o Chrome antigo do Mac abre |

Nenhuma imagem da Reuters foi baixada pela VPS até aqui.

### A Reuters recusa a automação, e não a VPS (16/12/2026, 16:00)

O dono abriu uma matéria à mão na tela remota, sem captcha. Minutos depois o
coletor pediu a MESMA matéria, no mesmo Chrome, perfil e IP, e recebeu 401,
"Access is temporarily restricted". Nada aqui disfarça o navegador para passar:
a Reuters fica no computador, ou entra por licença.

### Memória

A AP passava de 3 GB: o Chrome acumula na mesma aba de um vídeo para o outro.
São dois vídeos por aba, entregues na hora, e a página não toca vídeo.
