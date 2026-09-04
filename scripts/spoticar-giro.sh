#!/usr/bin/env bash
# Un giro completo sulla rete Spoticar. Da cron, una volta al giorno.
#
# Puo' girare in parallelo alla scansione AutoScout24: e' un altro host, quindi
# non compete per il budget di richieste di autoscout24.it. Non usa il
# BrandRunGuard e non tocca la coda delle marche.
set -uo pipefail
cd /home/vperrone/AutoSmart24 || exit 1

REGISTRO=stato/spoticar-giri.jsonl

if ! OUT=$(sudo -n docker compose run --rm --no-deps \
      -v "$PWD/scripts:/scripts" \
      app python /scripts/spoticar-giro.py 2>&1); then
  echo "$(date '+%d/%m %H:%M') GIRO SPOTICAR FALLITO"
  echo "$OUT" | tail -5 | sed 's/^/    /'
  printf '{"quando":"%s","esito":"fallito"}\n' "$(date '+%Y-%m-%dT%H:%M:%S%:z')" >> "$REGISTRO"
  exit 1
fi
echo "$OUT" | grep -vE 'Deprecation|warnings.warn' | tail -8 | sed 's/^/  /'
