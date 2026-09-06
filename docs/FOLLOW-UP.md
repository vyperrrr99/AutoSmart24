# Lavoro rimandato

Elenco vivo dei follow-up noti: cose viste, capite, e rimandate di proposito
o per mancanza di tempo. Versionato apposta — non nella memoria privata della
sessione — così un incidente locale non può cancellarlo senza lasciare
traccia nella cronologia di git.

Quando si chiude un follow-up, spostarlo in fondo sotto "Chiusi", con la data
e il commit che l'ha risolto. Non cancellarlo: la cronologia di cosa è stato
rimandato e perché è la parte utile.

---

## Aperti

### `BrandRunGuard` può restare bloccato per sempre senza guasto visibile

Scoperto il 31/08/2026: Fiat non ha prodotto **nessuna** riga in `scrape_runs`
dal 25/08 sera, per tre giorni interi, nonostante il suo trigger delle 22:00
scattasse regolarmente ogni notte (`next_run` avanzava di un giorno alla
volta) e la sua posizione in coda venisse mostrata normalmente
(`/queue` la elencava sempre in posizione 6-7 con `eta_seconds: 0`).

La causa più probabile: `BrandRunGuard` (`scheduler.py`) è un
`set()` in memoria di processo che marca una marca come "in corso" con
`try_acquire()` e la libera con `release()` in un blocco `finally`. Se il
thread che detiene il lock **muore o resta bloccato senza mai raggiungere
quel `finally`** — un kill del processo, un hang di rete non limitato dal
timeout del client HTTP — il guard resta acquisito per sempre. Ogni tentativo
successivo (cron notturno, retry, avvio manuale) trova `try_acquire()` che
rifiuta silenziosamente: **nessuna riga creata, nessun evento loggato**,
solo un `logger.warning` che non arriva a database. Da fuori è
indistinguibile da "in coda, aspetta il suo turno" — motivo per cui c'è
voluto un confronto esplicito fra `next_run` (che avanzava) e `scrape_runs`
(che non si muoveva) per scoprirlo.

Il guard vive nel processo `app`: un riavvio del container lo azzera. Fatto
il 31/08 alle 23:xx — Fiat è ripartita al primo tentativo dopo il riavvio.

**Manca un tetto**: nessun timeout libera il guard da solo se il thread che
lo detiene sparisce. Andrebbe aggiunto — per esempio, scadenza sul lock, o un
controllo che confronta periodicamente `BrandRunGuard._running` con i
`scrape_runs` realmente in stato `running` e libera le marche orfane.

### `search_total` non è mai scritto

Da fine luglio 2026. Zero riferimenti nel codice di produzione, zero giri con
quel campo valorizzato a database (verificato l'ultima volta il 30/08/2026).
Durante la fase di ricerca la dashboard non ha una percentuale, solo una barra
indeterminata. Innocuo, mai chiuso.

### Nessuna sorveglianza sui giri che restano `running`

Il 21/08/2026 Jeep è rimasta `running` per dieci ore (la macchina era
sospesa) ed è stata chiusa a mano. Nessuno script controlla le righe orfane
in `scrape_runs` in modo continuo — l'unico che lo fa,
`attiva-due-macchine.sh`, è in disuso dopo l'abbandono della seconda macchina
(Surfshark non riusciva a dare al contenitore un IP di uscita separato senza
rompere Tailscale). Se un giro si pianta di notte, al mattino la coda risulta
ferma e nessuno se ne accorge finché non si guarda a mano.

### Fallimenti isolati del pool di lavoro non lasciano traccia aggregata

`run_worker_pool` isola un'eccezione per singolo job — registrata in
`failures`, non ferma il pool — ma non c'è un tetto complessivo su quanti job
possono fallire in un giro prima che valga la pena fermarsi e segnalarlo. Un
problema sistematico ma sotto la soglia di un 403/429 esplicito passerebbe
silenzioso.

### Nessun tetto aggregato sugli skip

Imparentato col punto sopra. Singoli skip (annuncio non processabile,
riprovato la notte dopo) sono normali; non c'è una soglia oltre la quale il
volume di skip in un giro segnali un problema strutturale invece che rumore
di fondo.

### Autoflush fuori dal punto in cui si scrive

Segnalato come rischio nel ciclo di scrittura del giro: un flush automatico
di SQLAlchemy fuori dalla sezione pensata per proteggere la scrittura
potrebbe esporre righe a metà scritte a una query concorrente. Da
riverificare puntualmente nel codice — non ricontrollato di recente.

### Migrazione del fuso orario

`datetime.utcnow()` è usato ovunque ed è deprecato (`DeprecationWarning` in
ogni esecuzione di test, centinaia di occorrenze). Non rotto, da migrare a
oggetti timezone-aware prima che Python lo rimuova in una versione futura.

### Sorveglianza mensile sui redirect non verificabili

Aperto il 30/08/2026. `scripts/controllo-redirect-mensile.py`, agganciato a
`riclassifica-notturna.sh`, traccia se ricompare un blocco di annunci "mai
arricchiti" marcati venduti via redirect alla pagina di lista invece che
404/410 — il difetto che ha prodotto 373 vendite Fiat non verificabili il
23/08, ripulite lo stesso giorno (`removal_reason = redirect_unverified`).

**Da rivedere entro fine settembre 2026.** Se lo storico in
`stato/redirect-mensile.jsonl` resta a zero, l'incidente era legato solo
all'arretrato Fiat pre-correzione e il follow-up si chiude. Se cresce, serve
un criterio strutturale invece della pulizia una tantum.

### Righe duplicate in `price_history`

Aperto il 04/09/2026, misurato: **7.031 righe su 583.865 (1,2%)** ripetono il
prezzo della riga precedente per lo stesso annuncio. Lo scarto medio fra la
riga e il suo doppione e' di **5,1 minuti**, mai oltre un'ora: e' lo stesso
giro che registra la variazione due volte, una volta dal percorso della lista
e una da quello del dettaglio (`run_manager.py`, i punti attorno alle righe
380 e 178).

Esempio: Alfa Romeo Tonale 2023-01, 21.609 km — 25.990 il 27/07, poi 23.990
scritto due volte l'08/08, poi 24.990 scritto due volte il 30/08.

**Conseguenza**: la sequenza dei prezzi resta corretta, ma qualunque conteggio
di "quante volte ha cambiato prezzo" e' gonfiato dell'1,2%, e compaiono
variazioni con delta zero che non sono mai avvenute. Da segnalare alla BI se
usa quel conteggio.

**Correzione**: scrivere la riga solo se il prezzo differisce dall'ultimo
registrato per quell'annuncio, non solo da `row.price` in memoria. Le righe
gia' scritte si ripuliscono con una query una tantum.

### Spoticar dietro Akamai: la strategia decisa il 05/09/2026

Il primo giro e' stato bloccato dopo poche richieste e ha continuato a bussare
685 volte in 66 minuti. Misurato lo stesso giorno: 7 richieste passano poi
arriva 403; il blocco dura e poi si rilascia da solo; un processo nuovo dopo un
blocco riparte subito. I cookie ricevuti sono `ak_bmsc`, `bm_mi`, `bm_sv` --
**non** `_abck`, quindi e' Bot Manager nella versione senza sensore
JavaScript: nessuna challenge da eseguire.

Ordine di intervento deciso con l'utente:

1. **Meno richieste.** Le liste si chiedono gia' per concessionario
   (`/trova-veicoli-usati/<geo>`), quindi l'attribuzione al venditore viene
   dall'URL. Nome, citta' e CAP arrivano dal dataLayer di qualunque scheda di
   dettaglio. Restano solo le coordinate, da prendere a rivolo (venti pagine di
   concessionario a giro). Elimina le 690 richieste su cui siamo caduti.
2. **Header coerenti.** `Sec-Fetch-Site: none` su ogni richiesta dice "sono
   arrivato dal nulla" migliaia di volte; un browser manda `same-origin` e un
   `Referer` navigando dentro il sito.
3. **Ritmo dichiarato dal sito.** Il loro robots.txt chiede `Crawl-delay: 10`
   ai crawler che nomina; andavamo a 3-8 secondi, ora a 8-12 (media 10, quindi
   sotto la soglia circa meta' delle volte e sopra l'altra meta').
4. **Spalmare.** ~1.350 pagine di lista in sei riprese nell'arco della giornata
   invece che in una raffica di quattro ore.
5. Interruttore sui blocchi consecutivi, backoff adattivo, rinnovo sessione.

**Fatto il 05/09/2026, dopo la revisione**: interruttore condiviso da tutte le
fasi del giro (prima ognuna se ne costruiva uno e il blocco veniva riscoperto
tre volte); **ricambio del client HTTP a ogni blocco** e ogni 5 richieste
invece che ogni 30. Quest'ultimo e' l'unico adattamento che le misure sopra
sostengono davvero: 7 richieste passano e poi arriva 403, quindi una soglia a
30 non poteva mai scattare prima di un blocco, e "un processo nuovo dopo un
blocco riparte subito" dice che a essere rifiutata e' la sessione (i cookie
`ak_bmsc`/`bm_sv`), non l'IP. La pausa di tre minuti restituiva alla richiesta
successiva lo stesso barattolo di cookie appena respinto.

Le coordinate dei concessionari non erano perse dal punto 1: stanno nel blocco
`drupal-settings-json` di ogni scheda di dettaglio (`field_pdv_coord_x` =
longitudine, `_y` = latitudine), accanto al `voRefbase` che gia' leggevamo. Il
"rivolo" di venti pagine di concessionario a giro e' stato tolto: ora il giro
non apre **nessuna** pagina di concessionario.

**Proxy: solo come ultima risorsa.** **Playwright: piano B**, eventualmente
come scraper separato, se i punti sopra non bastano.

Non si fa: falsificazione dell'impronta TLS (la misura dice che httpx in HTTP/2
passa, quindi non e' li' che ci discriminano) e browser headless (servirebbe se
ci fosse `_abck` da validare, e non c'e').

### Arricchimento Spoticar: solo per le auto che AutoScout24 non ha

Deciso il 06/09/2026 dall'utente, e la ragione e' che il dato sarebbe
duplicato. Per un'auto accoppiata, dotazioni, colore, data esatta e
alimentazione li abbiamo gia' dal lato AutoScout24, che li raccoglie da
sempre: scaricare la scheda Spoticar per riottenerli costa una richiesta e non
aggiunge nulla. Serve invece per le auto che su AutoScout24 non ci sono -- fra
il 39% e il 65% dello stock secondo la misura del 05/09 -- dove la scheda
Spoticar e' l'unica fonte.

Il costo che si evita non e' piccolo: 13.000 auto a circa 10 secondi l'una
sono oltre trenta ore di richieste.

**Per la prima fase l'arricchimento e' sospeso del tutto** (`SPOTICAR_TETTO_DETTAGLIO=0`).
Il codice resta: la coda, il tetto, la guardia sul dettaglio vuoto e i test.
Si riaccendera' quando si sapra' a cosa serve davvero -- la domanda aperta e'
se targa e dotazioni Spoticar aggiungano qualcosa all'analisi, o se il
confronto si regga interamente su prezzo, chilometraggio e immatricolazione,
che arrivano tutti dalle liste.

**Quando si riaccendera'**, `annunci_da_arricchire` va cambiata: oggi seleziona
qualunque annuncio attivo non ancora arricchito, e dovra' invece escludere
quelli che hanno un accoppiamento non rotto in `spoticar_matches`. L'ordine
delle fasi nel giro va rivisto di conseguenza, perche' oggi la coda di
dettaglio gira PRIMA dell'accoppiamento e non saprebbe ancora quali auto sono
gia' coperte.

### Non fermare i container Spoticar filtrando per immagine

Il 06/09/2026 lo scraper AutoScout24 e' rimasto fermo **21 ore** per questo
comando, usato per interrompere un giro Spoticar:

    docker ps -q --filter ancestor=autosmart24-app --filter status=running | xargs docker stop

`ancestor=autosmart24-app` seleziona **qualunque** container costruito da
quell'immagine, e il servizio `app` -- lo scheduler di produzione -- ne fa
parte. E' uscito con codice 137, e poiche' `restart: unless-stopped` considera
intenzionale uno stop manuale non e' piu' ripartito: nemmeno al riavvio della
macchina. Il giro notturno si e' fermato su Citroen, lasciato `running` in
`scrape_runs`, che a sua volta avrebbe bloccato per sempre
`riavvia-a-coda-libera.sh` (aspetta che i `running` siano zero).

I giri Spoticar girano in container effimeri creati da `docker compose run`,
che hanno lo stesso `ancestor` del servizio. Per fermarne uno si usa il nome
del contenitore o il comando, mai l'immagine:

    docker ps --filter ancestor=autosmart24-app --format '{{.ID}} {{.Command}}' \
      | grep spoticar-giro | cut -d' ' -f1 | xargs -r docker stop

E prima di fermare qualcosa vale la pena guardare che cosa si sta per
fermare, invece di fidarsi del filtro.

---

## Chiusi

*(vuoto per ora — i follow-up sopra sono tutti aperti al 30/08/2026)*
