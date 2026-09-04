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

import httpx

sys.path.insert(0, "/app/src")

from autosmart24.db.models import SpoticarDealer  # noqa: E402
from autosmart24.db.session import make_engine, make_session_factory  # noqa: E402
from autosmart24.scraping.http_client import BlockedError  # noqa: E402
from autosmart24.spoticar.accoppiamento import (  # noqa: E402
    deduci_mappa_concessionari, passata_larga, passata_stretta,
)
from autosmart24.spoticar.client import make_spoticar_client  # noqa: E402
from autosmart24.spoticar.rete import (  # noqa: E402
    SITEMAP_CONCESSIONARI, concessionari_dalla_sitemap, estrai_concessionario,
    estrai_url_concessionari,
)
from autosmart24.spoticar.run_manager import esegui_giro  # noqa: E402

# Ogni quanti concessionari si fa commit dentro il ciclo della rete. Al primo
# giro il ciclo fa 690 richieste, da 40 a 90 minuti: con un solo commit alla
# fine, un errore al concessionario 689 butterebbe via gli altri 688 e il giro
# dopo li rifarebbe tutti da capo. Spec §9: il guasto su uno non deve costare
# gli altri.
COMMIT_OGNI = 50

ERRORI_DI_RETE = (BlockedError, httpx.HTTPStatusError, httpx.TransportError)

ora = dt.datetime.utcnow()
engine = make_engine(os.environ["DATABASE_URL"])
sessione = make_session_factory(engine)()
client = make_spoticar_client()

# 1. La rete. Le pagine dei concessionari si leggono solo alla prima comparsa:
#    690 richieste una volta sola, poi zero.
nuovi_concessionari = 0
falliti_rete = 0
geo_visti: set[str] = set()
try:
    url_rete = estrai_url_concessionari(client.get(SITEMAP_CONCESSIONARI).text)
except ERRORI_DI_RETE:
    # Senza sitemap non si aggiorna la rete, ma il resto del giro (liste,
    # sparizioni, dettagli, accoppiamento) lavora sui concessionari gia' a
    # database e non ha motivo di saltare.
    url_rete = []
    falliti_rete += 1

# Un URL il cui codice geografico non si estrae conta come fallimento: senza
# contarlo, un elenco letto a meta' passerebbe per completo e la disattivazione
# qui sotto spegnerebbe in silenzio i concessionari non riconosciuti.
coppie_rete, illeggibili = concessionari_dalla_sitemap(url_rete)
falliti_rete += illeggibili

for i, (geo, url) in enumerate(coppie_rete, 1):
    geo_visti.add(geo)
    riga = sessione.get(SpoticarDealer, geo)
    if riga is not None:
        riga.last_seen_at = ora
        riga.active = True
    else:
        try:
            c = estrai_concessionario(client.get(url).text, url)
        except ERRORI_DI_RETE:
            # Un blocco o un errore su un concessionario non deve costare gli
            # altri 689: si conta e si prosegue. Al giro successivo il geo non
            # sara' ancora a database e verra' ritentato.
            falliti_rete += 1
            continue
        sessione.add(
            SpoticarDealer(
                geo_code=c.geo_code, name=c.name, city=c.city, zip_code=c.zip_code,
                latitude=c.latitude, longitude=c.longitude, url=c.url,
                first_seen_at=ora, last_seen_at=ora, active=True,
            )
        )
        nuovi_concessionari += 1
    if i % COMMIT_OGNI == 0:
        sessione.commit()
sessione.commit()

# I concessionari spariti dalla sitemap si disattivano, ma SOLO se il giro
# della rete e' andato a buon fine per intero: su un elenco parziale si
# disattiverebbero in silenzio punti vendita vivi, che poi smetterebbero di
# essere visitati e i cui annunci resterebbero congelati per sempre.
disattivati = 0
if url_rete and falliti_rete == 0:
    for riga in sessione.query(SpoticarDealer).filter(SpoticarDealer.active.is_(True)):
        if riga.geo_code not in geo_visti:
            riga.active = False
            disattivati += 1
    sessione.commit()

# 2. Il giro sulle liste, le sparizioni e la coda di dettaglio.
esito = esegui_giro(sessione, client, ora=ora)

# 3. L'accoppiamento, nell'ordine: larga, mappa, stretta. La mappa nasce dai
#    match della larga, quindi la stretta non puo' precederla.
larghi = passata_larga(sessione, ora=ora)
sessione.commit()
mappati = deduci_mappa_concessionari(sessione, ora=ora)
sessione.commit()
stretti = passata_stretta(sessione, ora=ora)
sessione.commit()

print(json.dumps({
    "quando": ora.isoformat(),
    "concessionari_nuovi": nuovi_concessionari,
    "concessionari_disattivati": disattivati,
    "concessionari_falliti": falliti_rete,
    "concessionari": esito.concessionari,
    "pagine": esito.pagine,
    "annunci_nuovi": esito.nuovi,
    "prezzi_cambiati": esito.prezzi_cambiati,
    "spariti": esito.spariti,
    "arricchiti": esito.arricchiti,
    "bloccati": esito.bloccati,
    "falliti": esito.falliti,
    "match_larghi": larghi,
    "concessionari_mappati": mappati,
    "match_stretti": stretti,
}, ensure_ascii=False))
