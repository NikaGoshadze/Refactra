#!/usr/bin/env bash
# Limits how many connections one address can hold open to the website, run as root by
# refactra-connection-limit.service.
#
# Every open connection costs Caddy memory, and a few thousand from one computer would use all of
# it. A browser opens up to six, and people in one office can share an address. Packets to a published container port skip UFW but pass Docker's
# DOCKER-USER chain, which Docker leaves to the administrator. Each container's own connections to
# other servers pass it too, arriving from a Docker bridge, and are not counted.
set -euo pipefail

limit=${REFACTRA_CONNECTIONS_PER_ADDRESS:-200}
chain=REFACTRA-LIMIT

stop() {
  while iptables -w -D DOCKER-USER -j "$chain" 2>/dev/null; do :; done
  iptables -w -F "$chain" 2>/dev/null || return 0
  iptables -w -X "$chain"
}

start() {
  stop
  iptables -w -N "$chain"
  iptables -w -A "$chain" -i br-+ -j RETURN
  iptables -w -A "$chain" -i docker0 -j RETURN
  iptables -w -A "$chain" -p tcp --syn -m multiport --dports 80,443 \
    -m connlimit --connlimit-above "$limit" --connlimit-mask 32 -j REJECT --reject-with tcp-reset
  iptables -w -I DOCKER-USER -j "$chain"
}

case ${1:-} in
  start | stop) "$1" ;;
  *)
    echo "Usage: connection-limit.sh start|stop" >&2
    exit 2
    ;;
esac
