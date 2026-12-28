#!/bin/sh
set -eu

# A plain "docker run" starts as the image's own unprivileged user.
if [ "$(id -u)" != "0" ]; then
  exec "$@"
fi

# YouTube answers "Sign in to confirm you're not a bot" to servers whose packets
# leave without any delay. A few milliseconds on this container's own interface
# avoid that. The delay is optional: without it the bot still starts.
delay_ms="${EGRESS_DELAY_MS:-8}"
case "$delay_ms" in
  0) ;;
  *[!0-9]* | ?????*) echo "entrypoint: ignoring invalid EGRESS_DELAY_MS" >&2 ;;
  *)
    if tc qdisc replace dev eth0 root netem delay "${delay_ms}ms" limit 10000; then
      echo "entrypoint: outgoing packets are delayed by ${delay_ms} ms" >&2
    else
      echo "entrypoint: cannot delay outgoing packets, YouTube may refuse downloads" >&2
    fi
    ;;
esac

# The container started as root, so HOME still points at a directory the bot cannot read.
export HOME=/app
exec setpriv --reuid=10001 --regid=10001 --init-groups --inh-caps=-all --bounding-set=-all "$@"
