#!/usr/bin/env bash
# Un giro completo sulla rete Spoticar. SEI VOLTE AL GIORNO, ogni 4 ore.
#
# Non e' una preferenza: le costanti del modulo sono derivate da questa
# cadenza. TETTO_CONCESSIONARI_PER_GIRO = 115 e' 690/6 e copre l'intera rete
# in esattamente sei giri; DETTAGLIO_PER_GIRO = 300 e' quel che sta in ~1,5
# ore al ritmo di 8-12 secondi a richiesta, con largo margine dentro una
# finestra di 4 ore. A una sola ripresa al giorno la rete si rinfrescherebbe
# ogni SEI giorni e la coda di dettaglio smaltirebbe 300 schede al giorno
# invece di 1.800.
#
# LA PIANIFICAZIONE NON E' INSTALLATA DA QUESTO FILE. Non c'e' nessuna voce di
# cron per questo script: va messa a parte e di proposito, quando si decide di
# far partire la raccolta. Finche' non c'e', questo script gira solo a mano e
# la cadenza qui sopra descrive cio' che il codice si aspetta, non cio' che
# accade.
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
# I due tetti si passano con il VALORE, non con il solo nome. `-e NOME` conta
# che docker erediti la variabile dall'ambiente, ma qui docker gira sotto
# `sudo`, che l'ambiente lo cancella: il 06/09/2026 il giro ha usato i default
# (115 concessionari invece di 690) e ha arricchito 297 auto nonostante
# SPOTICAR_TETTO_DETTAGLIO=0, perche' quello zero non e' mai arrivato.
cd /home/vperrone/AutoSmart24 || exit 1

# Un giro alla volta, mai due.
#
# Con sei riprese al giorno le finestre sono di 4 ore: un giro che sfora --
# perche' il sito e' lento, perche' la coda di dettaglio e' piu' lunga del
# previsto, perche' le pause dopo un blocco si sommano -- incontrerebbe il
# successivo. Due processi che raccolgono insieme dallo stesso IP raddoppiano
# la frequenza di richieste su spoticar.it, che e' il modo piu' rapido per
# tornare bloccati: e' esattamente il guasto da cui questo giro sta uscendo.
# Nessun'altra guardia lo impedisce -- il BrandRunGuard e' di AutoScout24 e
# qui non c'e'.
#
# `flock -n` prende il lucchetto o rinuncia subito. Si esce con 0 e senza
# scrivere nel registro: un giro saltato perche' il precedente e' ancora in
# corso non e' un fallimento, e segnarlo come tale sporcherebbe proprio la
# serie storica su cui si leggono i blocchi. Il messaggio resta sul log di
# cron, dove un operatore lo trova se comincia a comparire spesso -- e se
# comincia a comparire spesso, vuol dire che i tetti per giro vanno abbassati.
LUCCHETTO=stato/spoticar-giro.lock
exec 9>"$LUCCHETTO" || exit 1
if ! flock -n 9; then
  echo "$(date '+%d/%m %H:%M') giro Spoticar saltato: il precedente e' ancora in corso"
  exit 0
fi

REGISTRO=stato/spoticar-giri.jsonl

# La riga di registro si scrive a OGNI uscita, riuscite comprese -- stessa
# convenzione di riclassifica-notturna.sh e per lo stesso motivo. `bloccati` e
# `falliti` esistono proprio perche' un operatore possa distinguere nel tempo
# un blocco del sito da un errore del server: tenere solo i fallimenti totali
# butta via la serie storica su cui quella distinzione si legge, e lascia senza
# risposta la domanda "da quando succede?".
if ! OUT=$(sudo -n docker compose run --rm --no-deps \
      -e SPOTICAR_TETTO_CONCESSIONARI="${SPOTICAR_TETTO_CONCESSIONARI:-}" \
      -e SPOTICAR_TETTO_DETTAGLIO="${SPOTICAR_TETTO_DETTAGLIO:-}" \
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
