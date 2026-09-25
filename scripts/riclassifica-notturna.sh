#!/usr/bin/env bash
# Ripulisce le vendite del giro appena concluso. Da cron ogni 5 minuti: parte da
# solo quando il giro e' finito (vedi sotto).
#
# Perché esiste come script separato. Fino al 06/08/2026 la riclassificazione
# viveva dentro sync-supabase.sh, che la eseguiva prima di pubblicare. Quel
# giorno la BI ha lasciato Supabase e ha commentato quella riga di crontab --
# scelta giusta per la pubblicazione, ma insieme si sarebbe fermata anche la
# riclassificazione, che con Supabase non c'entra nulla.
#
# La differenza non si sarebbe vista subito. Il database avrebbe continuato a
# riempirsi di annunci `sold` a ritmo normale; solo che una parte non sono
# vendite. Sul giro del 02/08 erano 1.305 su 4.014, un terzo. Il tempo di
# vendita è la metrica su cui la BI è costruita, e ogni sparizione lasciata
# come vendita non è rumore attorno a un valore vero: è un evento inventato.
#
# Ora il database locale è l'unica copia che la BI legge, quindi questa pulizia
# non è più un passo della pubblicazione: è la manutenzione della sorgente.
set -uo pipefail
cd /home/vperrone/AutoSmart24 || exit 1

API=http://localhost:8001
PSQL="sudo -n docker exec -i autosmart24-postgres-1 psql -U autosmart24 -tA -d autosmart24"
ESITO=stato/riclassificazione.json

# Il file di esito, chiesto dalla sessione BI il 07/08/2026. Lo leggono i loro
# due lavori delle 09:15 e 09:30 prima di partire.
#
# Il secondo e' quello che conta. Il rinfresco delle viste su dati non ripuliti
# si ripara da solo il giorno dopo; lo snapshot delle 09:30 no -- scrive la
# fotografia di un giorno passato, irripetibile. Se una notte la scansione
# sfora e questa riclassificazione conclude dopo le 09:30, quel giorno entra
# nel loro storico con un terzo di vendite inventate e resta sbagliato per
# sempre, con un numero perfettamente plausibile al posto di quello vero.
#
# Va scritto a ogni uscita, anche e soprattutto ai fallimenti: leggendo un
# esito diverso da `ok` rinunciano subito, invece di aspettare tre ore un
# lavoro che non arrivera'.
#
# Scrittura atomica: senza il mv finale potrebbero leggere un file a meta'.
scrivi_esito() {
  local tmp
  tmp=$(mktemp "${ESITO}.XXXXXX") || return 0
  printf '{"giorno":"%s","esito":"%s","concluso_at":"%s","dettaglio":"%s"}\n' \
    "$(date '+%Y-%m-%d')" "$1" "$(date '+%Y-%m-%dT%H:%M:%S%:z')" "${2:-}" > "$tmp"
  # mktemp crea a 600: il file lo legge un altro processo, non deve dipendere
  # dal fatto che giri con lo stesso utente.
  chmod 644 "$tmp"
  mv -f "$tmp" "$ESITO"
}

# Parte appena il giro e' finito, non a un'ora fissa. Gira da cron ogni 5
# minuti; il flock tiene fuori le esecuzioni sovrapposte, e questa parte decide
# se c'e' qualcosa da fare.
#
# La condizione, proposta dalla BI l'11/09/2026: OGNI marca attiva ha
# completato un giro da quando si e' chiusa la riclassificazione precedente.
# Non dipende da un'ora di riferimento ne' da quanto dura un giro. Fino al
# 25/09 lo script partiva alle 09:00 e aspettava "ogni marca ha un giro dopo
# le 22:00 di ieri": quando il giro finiva alle 07:30 restava fermo un'ora e
# mezza, e quando sforava oltre le 22:00 del giorno dopo la soglia non aveva
# piu' senso.
#
# Due riferimenti diversi, e non vanno confusi:
# - l'ULTIMA CHIUSURA (qualunque esito, dal file letto dalla BI) decide quando
#   ripartire: dopo un "giro_incompleto" si aspetta un giro intero nuovo;
# - l'inizio dell'ULTIMA RICLASSIFICAZIONE RIUSCITA delimita la finestra delle
#   vendite da riesaminare: tutto cio' che e' stato dichiarato da allora, anche
#   se nel frattempo una notte e' saltata. Fino al 25/09 la finestra era "le
#   ultime 26 corse", e con 38 marche le prime dodici di ogni giro ne restavano
#   fuori (Fiat, Audi, BMW, Ford...): due settimane di loro vendite mai
#   riesaminate.
ULTIMA_OK=stato/riclassificazione-ultima-ok.txt

in_utc() { date -u -d "$1" '+%Y-%m-%d %H:%M:%S'; }

RIF_LOCALE=$(sed -n 's/.*"concluso_at":"\([^"]*\)".*/\1/p' "$ESITO" 2>/dev/null)
if [ -n "$RIF_LOCALE" ]; then
  RIF_UTC=$(in_utc "$RIF_LOCALE")
else
  # Nessun esito leggibile: si torna alla vecchia soglia, le 22:00 di ieri.
  RIF_UTC=$(in_utc "yesterday 22:00")
fi

giro_completo() {
  local mancanti
  mancanti=$($PSQL -c "
    SELECT count(*) FROM tracked_brands t WHERE NOT t.paused AND NOT EXISTS (
      SELECT 1 FROM scrape_runs r WHERE r.brand = t.display_name
        AND r.status IN ('success','blocked') AND r.started_at >= '$RIF_UTC')
  " 2>/dev/null | tr -d ' ')
  [ "$mancanti" = "0" ]
}

if ! giro_completo; then
  # Alle 21:55 il giro di oggi non e' finito, e alle 22:00 parte il prossimo:
  # la riclassificazione di oggi non ci sara'. Si scrive, perche' i lavori
  # della BI la aspettano fino a 17 ore e un esito diverso da "ok" li fa
  # rinunciare subito. Il giorno e' quello di oggi, lo stesso per cui
  # l'aspettano -- non quello di domani.
  GIORNO_ESITO=$(sed -n 's/.*"giorno":"\([^"]*\)".*/\1/p' "$ESITO" 2>/dev/null)
  if [ "$(date '+%H%M')" -ge 2155 ] && [ "$GIORNO_ESITO" != "$(date '+%Y-%m-%d')" ]; then
    echo "$(date '+%d/%m %H:%M:%S') non tutte le marche hanno completato un giro dalla riclassificazione precedente — quella di oggi salta"
    scrivi_esito "giro_incompleto" "non tutte le marche hanno completato un giro dalla riclassificazione precedente entro le 21:55"
    exit 1
  fi
  exit 0   # niente da fare adesso: il prossimo controllo fra cinque minuti
fi

AVVIO_UTC=$(date -u '+%Y-%m-%dT%H:%M:%S')
if [ -s "$ULTIMA_OK" ]; then
  DA_UTC=$(cat "$ULTIMA_OK")
else
  DA_UTC=$(date -u -d "$RIF_LOCALE" '+%Y-%m-%dT%H:%M:%S' 2>/dev/null || date -u -d "yesterday 22:00" '+%Y-%m-%dT%H:%M:%S')
fi

echo "=== riclassificazione avviata $(date '+%d/%m %H:%M:%S') · vendite dichiarate dal $DA_UTC UTC ==="

# L'output si cattura, non si incanala: `cmd | tail` restituisce lo stato di
# uscita di tail, quindi un fallimento sembrerebbe un successo.
if ! OUT=$(sudo -n docker compose run --rm --no-deps \
      -v "$PWD/scripts:/scripts" -v "$PWD/config:/app/config" \
      app python /scripts/riclassifica.py --since "$DA_UTC" 2>&1); then
  echo "  RICLASSIFICAZIONE FALLITA — le vendite di stanotte restano non verificate"
  echo "$OUT" | tail -5 | sed 's/^/    /'
  scrivi_esito "fallita" "riclassifica.py ha restituito un errore"
  exit 1
fi
echo "$OUT" | grep -vE 'Deprecation|warnings.warn' | tail -6 | sed 's/^/  /'
# Dopo la conclusione, mai prima: un file scritto all'avvio direbbe "pronto"
# mentre il lavoro e' a meta'.
scrivi_esito "ok" ""
echo "$AVVIO_UTC" > "$ULTIMA_OK.tmp" && mv -f "$ULTIMA_OK.tmp" "$ULTIMA_OK"

# Sorveglianza di un mese sul difetto dei redirect chiuso il 25/08/2026: se
# ricompare un altro blocco di "mai arricchiti" lo vediamo qui invece che
# scoprirlo per caso. Solo un report -- non tocca l'esito della notte.
sudo -n docker compose run --rm --no-deps \
  -v "$PWD/scripts:/scripts" -v "$PWD/stato:/app/stato" \
  app python /scripts/controllo-redirect-mensile.py 2>&1 \
  | grep -vE 'Deprecation|warnings.warn' | sed 's/^/  /'

echo "=== conclusa $(date '+%H:%M:%S') ==="
