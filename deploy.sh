#!/bin/bash
# EN: deploy.sh - from your workstation: copy the tv-send client to machines (/root/telegram-visord-client) and run
#   install.sh <command> there.
#     ./deploy.sh <ssh-host>... <install|test|status|uninstall>
#     example: ./deploy.sh root@server1 root@pc1 install
#   ssh hosts as for ssh (root@address or an alias from ~/.ssh/config), login as root by key (BatchMode).
#   On your own machine - without ssh: sudo bash client/install.sh <command>.
#   The machine key (/etc/telegram-visord.env) is not part of this - put it there separately.
# RU: deploy.sh - с вашей рабочей машины: копирует клиент tv-send на машины (/root/telegram-visord-client) и запускает
#   там install.sh <команда>.
#     ./deploy.sh <ssh-хост>... <install|test|status|uninstall>
#     пример: ./deploy.sh root@server1 root@pc1 install
#   ssh-хосты - как для ssh (root@адрес или имя из ~/.ssh/config), вход под root по ключу (BatchMode).
#   На своей машине - без ssh: sudo bash client/install.sh <команда>.
#   Ключ машины (/etc/telegram-visord.env) сюда не входит - положите его туда отдельно.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
if [ $# -lt 2 ]; then
  case ${LC_ALL:-${LC_MESSAGES:-${LANG:-}}} in ru*) l=RU ;; *) l=EN ;; esac
  awk -v l="$l:" 'NR > 1 && !/^#/ {exit} /^# (EN|RU): / {on = $2 == l; sub(/(EN|RU): /, "")} on {sub(/^# ?/, ""); print}' "$0"
  exit 2
fi
CMD=${*: -1}; HOSTS=("${@:1:$#-1}")
case $CMD in install|test|status|uninstall) ;; *) echo "unknown command: $CMD" >&2; exit 2 ;; esac
# EN: uninstall also removes the copy in /root (other commands keep it - install.sh runs from there)
# RU: uninstall убирает и копию в /root (при остальных командах она остаётся - из неё работает install.sh)
POST=; [ "$CMD" = uninstall ] && POST='; rm -rf /root/telegram-visord-client'

rc=0
for h in "${HOSTS[@]}"; do
  echo "##### $h: $CMD"
  if tar -C "$HERE/client" -cf - tv-send install.sh telegram-visord-flush.service telegram-visord-flush.timer |
     ssh -o BatchMode=yes -o ConnectTimeout=10 -- "$h" \
       "set -e; rm -rf /root/telegram-visord-client; install -d -m 700 /root/telegram-visord-client; tar -C /root/telegram-visord-client -xf - --no-same-owner; bash /root/telegram-visord-client/install.sh $CMD$POST"; then
    :
  else
    echo "!!! $h: error (code $?)"; rc=1
  fi
done
exit $rc
