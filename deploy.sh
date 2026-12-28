#!/bin/bash
# deploy.sh - from your workstation: copy the tv-send client to machines (/root/telegram-visord-client) and run
# install.sh <command> there.
#   ./deploy.sh <ssh-host>... <install|test|status|uninstall>
#   example: ./deploy.sh root@server1 root@pc1 install
# ssh hosts as for ssh (root@address or an alias from ~/.ssh/config), login as root by key (BatchMode).
# On your own machine - without ssh: sudo bash client/install.sh <command>.
# The machine key (/etc/telegram-visord.env) is not part of this - put it there separately.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
[ $# -ge 2 ] || { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
CMD=${*: -1}; HOSTS=("${@:1:$#-1}")
case $CMD in install|test|status|uninstall) ;; *) echo "unknown command: $CMD" >&2; exit 2 ;; esac
# uninstall also removes the copy in /root (other commands keep it - install.sh runs from there)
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
