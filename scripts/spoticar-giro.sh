#!/usr/bin/env bash
# Un giro completo sulla rete Spoticar. Da cron, una volta al giorno.
#
# Puo' girare in parallelo alla scansione AutoScout24: e' un altro host, quindi
# non compete per il budget di richieste di autoscout24.it. Non usa il
# BrandRunGuard e non tocca la coda delle marche.
#
# PREREQUISITO: L'IMMAGINE `app` VA RICOSTRUITA PRIMA DEL PRIMO GIRO E PRIMA
# DELLA MIGRAZIONE 0012.
#
# Il servizio `app` non ha bind mount sul sorgente: il Dockerfile copia `src` e
# `migrations` DENTRO l'immagine, e qui sotto si monta soltanto `scripts/`.
# Finche' l'immagine non viene ricostruita:
#
#   - questo script muore su `ModuleNotFoundError: autosmart24.spoticar`,
#     perche' il pacchetto esiste solo nel repository;
#   - `alembic upgrade head` non vede `migrations/versions/0012_spoticar.py` e
#     riferisce di essere gia' alla head 0011, quindi le tabelle spoticar_*
#     non vengono create e dal log sembra tutto a posto.
#
# Ordine obbligato: ricostruire l'immagine, applicare la migrazione, poi il
# primo giro.
set -uo pipefail
cd /home/vperrone/AutoSmart24 || exit 1

REGISTRO=stato/spoticar-giri.jsonl

# La riga di registro si scrive a OGNI uscita, riuscite comprese -- stessa
# convenzione di riclassifica-notturna.sh e per lo stesso motivo. `bloccati` e
# `falliti` esistono proprio perche' un operatore possa distinguere nel tempo
# un blocco del sito da un errore del server: tenere solo i fallimenti totali
# butta via la serie storica su cui quella distinzione si legge, e lascia senza
# risposta la domanda "da quando succede?".
if ! OUT=$(sudo -n docker compose run --rm --no-deps \
      -v "$PWD/scripts:/scripts" \
      app python /scripts/spoticar-giro.py 2>&1); then
  echo "$(date '+%d/%m %H:%M') GIRO SPOTICAR FALLITO"
  echo "$OUT" | tail -5 | sed 's/^/    /'
  printf '{"quando":"%s","esito":"fallito"}\n' "$(date '+%Y-%m-%dT%H:%M:%S%:z')" >> "$REGISTRO"
  exit 1
fi
echo "$OUT" | grep -vE 'Deprecation|warnings.warn' | tail -8 | sed 's/^/  /'

# L'ultima riga di output dello script e' il JSON del giro: si registra quella,
# cosi' il registro porta i conteggi veri e non solo "ok". Se per qualche
# motivo non fosse JSON valido, si ripiega su una riga minima invece di
# scrivere spazzatura nel registro.
RIGA=$(echo "$OUT" | grep -vE 'Deprecation|warnings.warn' | tail -1)
if echo "$RIGA" | python3 -c 'import json,sys; json.loads(sys.stdin.read())' 2>/dev/null; then
  printf '{"quando":"%s","esito":"ok","giro":%s}\n' \
    "$(date '+%Y-%m-%dT%H:%M:%S%:z')" "$RIGA" >> "$REGISTRO"
else
  printf '{"quando":"%s","esito":"ok"}\n' "$(date '+%Y-%m-%dT%H:%M:%S%:z')" >> "$REGISTRO"
fi
