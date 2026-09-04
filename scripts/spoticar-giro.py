"""Un giro Spoticar completo: rete, liste, dettagli, accoppiamento."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, "/app/src")

from autosmart24.db.models import SpoticarDealer  # noqa: E402
from autosmart24.db.session import make_engine, make_session_factory  # noqa: E402
from autosmart24.spoticar.accoppiamento import (  # noqa: E402
    deduci_mappa_concessionari, passata_larga, passata_stretta,
)
from autosmart24.spoticar.client import make_spoticar_client  # noqa: E402
from autosmart24.spoticar.rete import (  # noqa: E402
    SITEMAP_CONCESSIONARI, estrai_concessionario, estrai_url_concessionari,
    geo_code_da_url,
)
from autosmart24.spoticar.run_manager import esegui_giro  # noqa: E402

ora = dt.datetime.utcnow()
engine = make_engine(os.environ["DATABASE_URL"])
sessione = make_session_factory(engine)()
client = make_spoticar_client()

# 1. La rete. Le pagine dei concessionari si leggono solo alla prima comparsa:
#    690 richieste una volta sola, poi zero.
url_rete = estrai_url_concessionari(client.get(SITEMAP_CONCESSIONARI).text)
nuovi_concessionari = 0
for url in url_rete:
    geo = geo_code_da_url(url)
    if not geo:
        continue
    riga = sessione.get(SpoticarDealer, geo)
    if riga is not None:
        riga.last_seen_at = ora
        riga.active = True
        continue
    c = estrai_concessionario(client.get(url).text, url)
    sessione.add(
        SpoticarDealer(
            geo_code=c.geo_code, name=c.name, city=c.city, zip_code=c.zip_code,
            latitude=c.latitude, longitude=c.longitude, url=c.url,
            first_seen_at=ora, last_seen_at=ora, active=True,
        )
    )
    nuovi_concessionari += 1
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
