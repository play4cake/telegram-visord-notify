#!/bin/bash
# EN: install.sh - telegram-visord-notify client on a server or PC (run as root from the folder with the client files).
#     install    tv-send -> /usr/local/sbin, queue flush timer telegram-visord-flush (once a minute)
#     test       test message through the gateway (tv-send --test)
#     status     settings, queue, timer
#     uninstall  remove tv-send, the timer and the queue (/etc/telegram-visord.env is KEPT - it holds the machine key)
#   The machine key is placed separately: /etc/telegram-visord.env (root:root 600): TV_URL=, TV_TOKEN=, TV_FALLBACK_AFTER=
# RU: install.sh - клиент telegram-visord-notify на сервере или ПК (запускать от root из папки с файлами клиента).
#     install    tv-send -> /usr/local/sbin, таймер досылки очереди telegram-visord-flush (раз в минуту)
#     test       проверочное сообщение через визор (tv-send --test)
#     status     настройки, очередь, таймер
#     uninstall  убрать tv-send, таймер и очередь (/etc/telegram-visord.env ОСТАЁТСЯ - там ключ машины)
#   Ключ машины кладётся отдельно: /etc/telegram-visord.env (root:root 600): TV_URL=, TV_TOKEN=, TV_FALLBACK_AFTER=
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" = 0 ] || { echo "root is required" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 (3.8+) is required" >&2; exit 1; }

case ${1:-} in
install)
  install -m 755 -o root -g root "$HERE/tv-send" /usr/local/sbin/tv-send
  install -m 644 -o root -g root "$HERE/telegram-visord-flush.service" /etc/systemd/system/telegram-visord-flush.service
  install -m 644 -o root -g root "$HERE/telegram-visord-flush.timer" /etc/systemd/system/telegram-visord-flush.timer
  install -d -m 700 -o root -g root /var/lib/telegram-visord /var/lib/telegram-visord/spool
  systemctl daemon-reload
  systemctl enable --now telegram-visord-flush.timer >/dev/null
  if [ -s /etc/telegram-visord.env ]; then
    chmod 600 /etc/telegram-visord.env
    echo "installed: $(tv-send --version); key file present"
  else
    echo "installed: $(tv-send --version); NO /etc/telegram-visord.env - put the machine key there"
  fi
  ;;
test)
  tv-send --test && tv-send --status ;;
status)
  tv-send --status || true
  systemctl list-timers telegram-visord-flush.timer --no-pager | sed -n '1,2p' ;;
uninstall)
  systemctl disable --now telegram-visord-flush.timer >/dev/null 2>&1 || true
  rm -f /usr/local/sbin/tv-send /etc/systemd/system/telegram-visord-flush.service /etc/systemd/system/telegram-visord-flush.timer
  rm -rf /var/lib/telegram-visord
  systemctl daemon-reload
  echo "removed (key file /etc/telegram-visord.env kept)" ;;
*)
  case ${LC_ALL:-${LC_MESSAGES:-${LANG:-}}} in ru*) l=RU ;; *) l=EN ;; esac
  awk -v l="$l:" 'NR > 1 && !/^#/ {exit} /^# (EN|RU): / {on = $2 == l; sub(/(EN|RU): /, "")} on {sub(/^# ?/, ""); print}' "$0"
  exit 2 ;;
esac
