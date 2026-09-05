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
import json
import os
import sys

sys.path.insert(0, "/app/src")

from autosmart24.db.session import make_engine, make_session_factory  # noqa: E402
from autosmart24.spoticar.accoppiamento import (  # noqa: E402
    deduci_mappa_concessionari, passata_larga, passata_stretta,
)
from autosmart24.spoticar.client import ClientConRicambio, crea_client_factory  # noqa: E402
from autosmart24.spoticar.run_manager import aggiorna_rete, esegui_giro  # noqa: E402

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

# 1. La rete. Le pagine dei concessionari si leggono solo alla prima comparsa:
#    fino a ~690 richieste una volta sola, poi zero.
risultato_rete = aggiorna_rete(sessione, client, ora=ora)

# 2. Il giro sulle liste, le sparizioni e la coda di dettaglio.
esito = esegui_giro(sessione, client, ora=ora)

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
    # Quanti concessionari hanno ricevuto latitudine/longitudine dal rivolo
    # di questo giro (vedi CONCESSIONARI_COORDINATE_PER_GIRO in
    # run_manager.py): il roster nasce dalla sola sitemap dal 05/09/2026, e
    # questo e' l'unico dato che si recupera ancora con una richiesta per
    # concessionario, a piccole dosi.
    "coordinate_aggiornate": risultato_rete.coordinate_aggiornate,
    "rete_interrotta_da_blocchi": risultato_rete.interrotto_da_blocchi,
    "concessionari": esito.concessionari,
    # Il tetto per giro (TETTO_CONCESSIONARI_PER_GIRO) puo' scegliere meno
    # concessionari del totale attivo: questi tre campi dicono quanti erano
    # in tutto, quanti questo giro ha tentato di visitare e quanti restano
    # per i giri successivi, cosi' un giro parziale non si legge come un
    # giro completo.
    "concessionari_totali_attivi": esito.concessionari_totali_attivi,
    "concessionari_selezionati": esito.concessionari_selezionati,
    "concessionari_rimanenti": esito.concessionari_rimanenti,
    "pagine": esito.pagine,
    "annunci_nuovi": esito.nuovi,
    "prezzi_cambiati": esito.prezzi_cambiati,
    "spariti": esito.spariti,
    "arricchiti": esito.arricchiti,
    "bloccati": esito.bloccati,
    "falliti": esito.falliti,
    "giro_interrotto_da_blocchi": esito.interrotto_da_blocchi,
    "match_larghi": larghi,
    "concessionari_mappati": mappati,
    "match_stretti": stretti,
}, ensure_ascii=False))
