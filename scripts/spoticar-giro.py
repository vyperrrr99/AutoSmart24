"""Un giro Spoticar completo: rete, liste, dettagli, accoppiamento.

PREREQUISITO: L'IMMAGINE `app` VA RICOSTRUITA PRIMA DEL PRIMO GIRO.

Il servizio `app` non ha bind mount sul sorgente (docker-compose.yml): il
Dockerfile copia `src` e `migrations` DENTRO l'immagine, e questo script viene
montato da solo, con `-v "$PWD/scripts:/scripts"`. Finche' l'immagine non viene
ricostruita:

  - `import autosmart24.spoticar` fallisce con ModuleNotFoundError, perche' il
    pacchetto spoticar esiste solo nel repository, non nell'immagine;
  - `alembic upgrade head` non vede `migrations/versions/0012_spoticar.py` e
    riferisce allegramente di essere gia' alla head 0011, quindi le tabelle
    spoticar_* non vengono create e nessuno se ne accorge dal log.

Cioe': prima si ricostruisce l'immagine, poi si applica la migrazione, poi si
esegue questo script. In quest'ordine.
"""
from __future__ import annotations

import datetime as dt
import logging
import json
import os
import sys

sys.path.insert(0, "/app/src")

from autosmart24.db.session import make_engine, make_session_factory  # noqa: E402
from autosmart24.spoticar.accoppiamento import (  # noqa: E402
    deduci_mappa_concessionari, passata_larga, passata_stretta,
)
from autosmart24.spoticar.client import ClientConRicambio, crea_client_factory  # noqa: E402
from autosmart24.spoticar.run_manager import (  # noqa: E402
    DETTAGLIO_PER_GIRO, TETTO_CONCESSIONARI_PER_GIRO,
    InterruttoreBlocchi, RisultatoGiro, aggiorna_rete, esegui_giro, tetto_da_ambiente,
)

ora = dt.datetime.utcnow()
engine = make_engine(os.environ["DATABASE_URL"])
sessione = make_session_factory(engine)()

# Il round del 05/09/2026 -- un blocco presto, poi 685 concessionari falliti
# uno per uno in 66 minuti -- ha mostrato tre buchi nello stesso giro: nessun
# interruttore che si accorgesse di un blocco sistemico (ora in aggiorna_rete
# ed esegui_giro), nessun rallentamento adattivo (rate_controller, sotto), e
# un solo client HTTP per l'intero giro invece di ricostruirlo ogni tanto
# (ClientConRicambio). I primi due erano gia' possibili prima -- il
# parametro rate_controller di make_spoticar_client esisteva -- ma nessuno li
# usava: qui e' dove si agganciano.
client_factory, rate_controller = crea_client_factory()
client = ClientConRicambio(client_factory)

# UN SOLO interruttore per l'intero giro, costruito qui e passato a entrambe
# le fasi di rete. Senza passarlo, aggiorna_rete ed esegui_giro se ne
# costruivano uno per uno: su un sito che ci sta rifiutando in modo sistemico
# il giro riscopriva lo stesso blocco da capo a ogni fase, ogni volta
# ripartendo da zero blocchi consecutivi e macinando fino alla soglia prima
# di fermarsi. I blocchi contano dove capitano -- sitemap, pannello delle
# faccette, liste, sparizioni, dettagli -- perche' sono lo stesso sito che
# dice di no allo stesso processo.
interruttore = InterruttoreBlocchi()

# 1. La rete: una sola richiesta, la sitemap. Il roster nasce da li' e
#    l'anagrafica dei concessionari (nome, citta', CAP, coordinate) si riempie
#    man mano che si leggono le schede di dettaglio.
risultato_rete = aggiorna_rete(sessione, client, ora=ora, breaker=interruttore)

# 2. Il giro sulle liste, le sparizioni e la coda di dettaglio.
#
# Avvolto perche' un guasto qui non deve portarsi dietro l'accoppiamento, che
# e' solo SQL e non dipende dalla rete. Il 05/09/2026 e' successo esattamente
# questo: un valore da 17 caratteri in una colonna varchar(16) ha fatto
# fallire il commit della coda di dettaglio, e il giro e' morto portandosi
# via anche le due passate -- che avrebbero lavorato benissimo sui 2.507
# annunci gia' raccolti e committati.
#
# Si cattura Exception e non un tipo preciso apposta: cio' che questo blocco
# protegge non e' un errore noto, sono quelli che non abbiamo ancora visto.
# I due tetti sono sovrascrivibili dall'ambiente. Servono per il primo
# riempimento: a regime il giro ne visita 115 sei volte al giorno, ma la prima
# volta si vuole la rete intera in una passata sola, e cambiare il codice per
# un'esecuzione una tantum sarebbe il modo sbagliato di farlo.
#
#   SPOTICAR_TETTO_CONCESSIONARI=690 SPOTICAR_TETTO_DETTAGLIO=20000 ./scripts/spoticar-giro.sh
# `or` e non il secondo argomento di .get(): `-e NOME=` non lascia la
# variabile non impostata, la imposta VUOTA. La riga di cron valorizza solo
# SPOTICAR_TETTO_DETTAGLIO, quindi l'altra arriva come stringa vuota, .get la
# trova, e int("") solleva ValueError -- che il 13/09/2026 ha fatto fallire
# quattro giri di fila lasciando i dati Spoticar fermi per sei giorni.
#
# E' la stessa trappola gia' documentata per SCRAPE_PROXY in http_client.py:
# una stringa vuota non e' "nessun valore", e trattarla come tale va scritto.
# Lo zero passa lo stesso: "0" e' una stringa non vuota, quindi vera.
TETTO_CONCESSIONARI = tetto_da_ambiente("SPOTICAR_TETTO_CONCESSIONARI", TETTO_CONCESSIONARI_PER_GIRO)
TETTO_DETTAGLIO = tetto_da_ambiente("SPOTICAR_TETTO_DETTAGLIO", DETTAGLIO_PER_GIRO)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("spoticar-giro")

guasto_del_giro = None
try:
    esito = esegui_giro(
        sessione, client, ora=ora, breaker=interruttore,
        tetto_concessionari=TETTO_CONCESSIONARI, tetto_dettaglio=TETTO_DETTAGLIO,
    )
except Exception as exc:  # noqa: BLE001 -- vedi sopra
    guasto_del_giro = f"{type(exc).__name__}: {exc}"
    logger.exception("Spoticar: il giro si e' interrotto, l'accoppiamento prosegue")
    sessione.rollback()
    esito = RisultatoGiro()

# 3. L'accoppiamento, nell'ordine: larga, mappa, stretta. La mappa nasce dai
#    match della larga, quindi la stretta non puo' precederla. Pura SQL: gira
#    anche se le fasi di rete sopra si sono fermate per un interruttore
#    scattato, perche' non dipende dalla rete.
larghi = passata_larga(sessione, ora=ora)
sessione.commit()
mappati = deduci_mappa_concessionari(sessione, ora=ora)
sessione.commit()
stretti = passata_stretta(sessione, ora=ora)
sessione.commit()

client.close()

print(json.dumps({
    "quando": ora.isoformat(),
    "concessionari_nuovi": risultato_rete.nuovi,
    "concessionari_disattivati": risultato_rete.disattivati,
    "concessionari_falliti": risultato_rete.falliti,
    "rete_interrotta_da_blocchi": risultato_rete.interrotto_da_blocchi,
    "concessionari": esito.concessionari,
    # Il tetto per giro (TETTO_CONCESSIONARI_PER_GIRO) puo' scegliere meno
    # concessionari del totale attivo: questi tre campi dicono quanti erano
    # in tutto, quanti questo giro ha tentato di visitare e quanti restano
    # per i giri successivi, cosi' un giro parziale non si legge come un
    # giro completo. `rimanenti` conta i non completati, non i non
    # selezionati: un giro fermato a meta' lascia indietro anche una parte di
    # quelli che aveva scelto.
    "concessionari_totali_attivi": esito.concessionari_totali_attivi,
    "concessionari_selezionati": esito.concessionari_selezionati,
    "concessionari_rimanenti": esito.concessionari_rimanenti,
    "pagine": esito.pagine,
    "annunci_nuovi": esito.nuovi,
    "prezzi_cambiati": esito.prezzi_cambiati,
    "spariti": esito.spariti,
    "arricchiti": esito.arricchiti,
    "bloccati": esito.bloccati,
    "senza_filtro": esito.senza_filtro,
    "tetto_concessionari": TETTO_CONCESSIONARI,
    "guasto": guasto_del_giro,
    "falliti": esito.falliti,
    "giro_interrotto_da_blocchi": esito.interrotto_da_blocchi,
    "match_larghi": larghi,
    "concessionari_mappati": mappati,
    "match_stretti": stretti,
}, ensure_ascii=False))
