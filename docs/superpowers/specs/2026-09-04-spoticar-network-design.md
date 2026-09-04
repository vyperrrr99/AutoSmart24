# Rete Spoticar — confronto fra il sito del venditore e AutoScout24

**04/09/2026**

## 1. Cosa vogliamo sapere

I grandi network di rivenditori pubblicano su AutoScout24 e sul proprio sito.
Non sappiamo se sia lo stesso parco auto, allo stesso prezzo, per lo stesso
tempo. Le domande, in ordine di importanza:

1. Quante auto di un concessionario stanno su entrambi i siti, quante solo
   sull'uno o sull'altro.
2. Dove i prezzi divergono, e di quanto.
3. Quanto dura un annuncio su ciascun sito, e quale dei due lo ritira prima.
4. Chi ribassa per primo, e di quanto.

Spoticar (rete usato di Stellantis) e' il primo network. La scelta di non
generalizzare subito e' deliberata: vedi §3.

## 2. Cosa risponde il sito, misurato il 04/09/2026

Tutto quello che segue e' stato verificato con richieste vere, non dedotto.

### 2.1 Accesso

Davanti a `curl` con i soli default: **403 AkamaiGHost**, anche su
`robots.txt`. Con il set completo di header di Chrome — `Accept`,
`Accept-Language`, `Accept-Encoding`, `sec-ch-ua`, `sec-ch-ua-mobile`,
`sec-ch-ua-platform`, `Sec-Fetch-Dest/Mode/Site/User`,
`Upgrade-Insecure-Requests` — passa tutto.

Il controllo e' sulla **completezza dell'impronta degli header**: togliendone
anche uno solo torna il 403. Verificato per differenza. Non c'e' challenge
JavaScript, non serve alcun cookie, e il fingerprint TLS di curl non viene
rifiutato — quindi httpx basta, senza browser headless.

Circa 300 richieste nella sessione di analisi, zero blocchi.

`robots.txt` (leggibile con gli header giusti) **non** vieta
`/trova-veicoli-usati` ne' `/concessionari` a `User-agent: *`. Il
`Crawl-delay: 10` e' dichiarato solo per i crawler AI nominati.

### 2.2 Struttura

Drupal, reso lato server: l'HTML contiene gia' i dati, non c'e' API JSON da
ricostruire.

| | |
|---|---|
| stock dichiarato | 16.198 veicoli |
| schede per pagina | 12 |
| filtri | `?page=N&filters[0][chiave]=valore`, valori in minuscolo |
| chiavi valide | `brand`, `model`, `energy`, `gearbox`, `min/max_km`, `min/max_price`, `min/max_year`, `min/max_power`, `colors`, `equipments`, `description` |
| ordinamenti | `price_asc/desc`, `mileage_asc/desc` |

**Tetto di paginazione a 10.000 risultati**: pagina 833 risponde 200, la 834
risponde 404. Stessa famiglia di limite del cap 4.000 di AutoScout24.

Con la strategia per concessionario (§2.4) questo tetto **non ci tocca mai**:
il concessionario piu' grande della rete ha decine di auto, non migliaia.
Resta documentato perche' morderebbe subito se un giorno si tornasse a
paginare lo stock globale.

**Non esiste un ordinamento per data di pubblicazione.** Non c'e' quindi modo
economico di leggere solo i nuovi arrivi: serve una spazzata completa a ogni
giro. Il costo la rende accettabile (§5).

Le chiavi filtro sconosciute vengono **ignorate in silenzio** (il conteggio
resta 16.198), non rifiutate: un errore di battitura in un filtro produce una
spazzata completa senza segnalare nulla. Il codice deve verificare che il
conteggio cambi quando si applica un filtro che dovrebbe restringerlo.

### 2.3 La sitemap non serve, tranne per una cosa

227 file, circa 1,13 milioni di URL. Sono quasi tutte pagine SEO di
combinazione marca/modello/comune (`/land-rover/range-rover-velar/modica`),
non schede veicolo. Inutile per la scoperta degli annunci.

L'unica parte utile e' nel file 35: **690 URL `/concessionari/`**, cioe' la
rete completa dei punti vendita.

### 2.4 L'attribuzione al concessionario e' gratis

La scheda di lista non nomina il venditore. Ma **`/trova-veicoli-usati/<codice-geo>`
funziona** e restituisce lo stock del singolo concessionario, paginato
normalmente: `/trova-veicoli-usati/0000114856` da' 66 veicoli.

Quindi si pagina per concessionario e l'attribuzione arriva da sola, **senza
scaricare le schede di dettaglio**.

Attenzione: il parametro `?store=IT00AMS`, presente nei link della pagina del
concessionario, e' **decorativo** — viene ignorato e restituisce lo stock
intero. Verificato.

### 2.5 Cosa contiene una scheda

Dalla **lista**: marca, modello, versione, km, alimentazione, mese
d'immatricolazione, cambio, prezzo, garanzia, icone dotazioni, il piano di
finanziamento completo in JSON, `data-vo-id` e l'URL di dettaglio, che termina
con una referenza stabile (`...-1202504156`).

Dal **dettaglio**, in chiaro nell'HTML: un `dataLayer` GTM gia' strutturato
(CO2, colore, data d'immatricolazione **al giorno**, prezzo, km, garanzia) piu'
l'identita' completa del concessionario (ragione sociale, codice `IT00EJS01X`,
indirizzo, CAP, citta', coordinate), la **targa** (`GV657CT`), il **telaio
parziale** (`VF1......72646226`), la provenienza ("Aziendale"), il
chilometraggio "certificato", circa 30 voci di dotazione e le specifiche
motore.

### 2.6 L'accoppiamento funziona — provato su auto vere

Tre auto prese dal nostro database AutoScout24, concessionario *Spoticar
Stellantis &You Sesto San Giovanni*, cercate su Spoticar filtrando per
chilometraggio esatto (`min_km` = `max_km`):

| auto (da AutoScout24) | esito | prezzo AS24 | prezzo Spoticar |
|---|---|---|---|
| Citroen C3, 05-2025, 2.865 km | trovata, unica in tutto lo stock | 13.990 EUR | 13.990 EUR |
| Jeep Avenger, 10-2024, 9.298 km | trovata | 18.490 EUR | 18.490 EUR |
| Ford Focus, 09-2022, 14.010 km | trovata, unica | 18.900 EUR | 18.900 EUR |

Tre su tre, prezzo identico. Campione minimo, ma la chiave regge: un
chilometraggio esatto isola una o due auto su 16.198. Nella prova sui 9.298 km
e' comparsa anche una Peugeot 208 diversa con lo stesso km — conferma che il
solo chilometraggio **non** basta e che serve almeno la coppia con marca e
mese d'immatricolazione.

### 2.7 La sovrapposizione esiste gia' nei nostri dati

Nel database AutoScout24 ci sono 13 concessionari con "Spoticar" o
"Stellantis" nella ragione sociale, per **2.088 annunci** (1.393 attivi).
Tracciamo 26 marche su AutoScout24, che coprono quasi tutto il catalogo
Spoticar.

Primo numero interessante, gia' visibile: *Sesto San Giovanni* ha **66 auto
sul proprio sito** e **150 attive su AutoScout24**. Se il rapporto regge sulla
rete, la risposta non sara' "stessi veicoli e stessi prezzi" ma "prezzi
identici su un sottoinsieme".

## 3. Decisioni prese

| decisione | scelta | perche' |
|---|---|---|
| collocazione | modulo dentro AutoSmart24 | il confronto diventa una query SQL invece di un travaso fra due database |
| generalita' | **solo Spoticar**, si generalizza al secondo network | con un solo esempio si astrae sulla cosa sbagliata; il secondo network ci dira' cosa hanno davvero in comune |
| profondita' | liste a ogni giro, **dettaglio una volta sola alla prima comparsa** | a regime costa solo gli arrivi nuovi |
| accoppiamento | due passate, la mappa dei concessionari si **deduce** dai dati | i nomi non corrispondono sempre, e i concessionari che su AutoScout24 non citano Spoticar sono i piu' interessanti da scoprire |
| targa e telaio | si conservano | pubblicati in chiaro, e servono a seguire la stessa auto fra annunci diversi |
| storico prezzi | tabella separata per Spoticar | su AutoScout24 esiste gia' (§6.2) |

## 4. Componenti

Nuovo pacchetto `scraper/src/autosmart24/spoticar/`. Non modifica il codice
AutoScout24 esistente.

| unita' | responsabilita' | dipende da |
|---|---|---|
| `client.py` | il set di header che passa Akamai, ritmo, rilevazione blocchi | httpx |
| `rete.py` | dalla sitemap ai 690 concessionari (codice geo, nome, citta', coordinate) | `client` |
| `lista.py` | **parser puro**: HTML di lista → schede | niente |
| `dettaglio.py` | **parser puro**: HTML scheda → targa, telaio, data esatta, colore, CO2, dotazioni | niente |
| `accoppiamento.py` | le due passate di match | solo SQL |
| `run_manager.py` | orchestrazione del giro | tutte |

I due parser non fanno rete: prendono una stringa e restituiscono dati. Si
testano su HTML salvato, in millisecondi, anche mentre lo scraper gira — la
stessa proprieta' che rende utili i test dello scraper attuale.

## 5. Il giro

Una volta al giorno. E' un host diverso da AutoScout24, quindi non compete per
il budget di richieste: puo' girare in parallelo ai giri notturni.

1. **Rete** — si legge la sitemap 35, se ne estraggono i 690 URL
   `/concessionari/`, e da ciascun URL il codice geo. Le pagine dei
   concessionari si scaricano **solo alla prima comparsa** (per nome, CAP,
   coordinate): 690 richieste una volta sola, poi zero.
2. **Liste** — per ogni concessionario si pagina `/trova-veicoli-usati/<geo>`.
   Circa 1.400 pagine per l'intero stock.
3. **Aggiornamento** — le referenze gia' note ricevono `last_seen_at` e, se il
   prezzo e' cambiato, una riga di storico. Le nuove entrano nella coda di
   dettaglio.
4. **Coda di dettaglio** — con un tetto di **2.000 pagine per giro**, sullo
   stesso principio di `DETAIL_PAGES_PER_RUN` su AutoScout24: il primo giro non
   spara 16.198 richieste in blocco, e l'arretrato iniziale si smaltisce in
   circa otto notti. A regime la coda contiene solo gli arrivi nuovi, quindi il
   tetto non morde. Il valore va tarato misurando la durata del primo giro,
   come si e' fatto per AutoScout24.
5. **Conferma delle sparizioni** — §7.
6. **Accoppiamento** — §8.

Costo a regime: circa **2.100 richieste**, meno di un giro Fiat su
AutoScout24.

## 6. Dati

### 6.1 Tabelle nuove (migrazione `0012`)

**`spoticar_dealers`**
`geo_code` (chiave, es. `0000114856`), `name`, `city`, `zip_code`, `latitude`,
`longitude`, `url`, `first_seen_at`, `last_seen_at`, `active`.

**`spoticar_listings`**
`ref` (chiave, es. `1202504156`), `vo_id`, `url`, `dealer_geo_code` (FK),
`brand`, `model`, `version`, `first_registration` (mese), `mileage_km`,
`price`, `fuel`, `gearbox`, `warranty`, `monthly_payment`,
`first_seen_at`, `last_seen_at`, `last_checked_at`, `status`
(`active` / `disappeared`), `disappeared_at`, `detail_scraped`.
Dal dettaglio: `plate`, `vin_partial`, `registration_date` (giorno),
`body_color`, `co2_emissions_g_km`, `origin`, `equipment` (jsonb).

**`spoticar_price_history`**
`ref` (FK), `price`, `recorded_at`. Una riga alla prima comparsa e una a ogni
variazione — la stessa forma della `price_history` di AutoScout24, tenuta
separata come richiesto.

**`spoticar_matches`**
`spoticar_ref` (FK), `listing_id` (FK verso `listings`), `method`
(`larga` / `stretta`), `confidence`, `first_matched_at`, `last_confirmed_at`,
`broken_at`.

**`spoticar_dealer_map`**
`geo_code` (FK), `dealer_id` (FK verso `dealers`), `match_count`, `confirmed`,
`derived_at`.

### 6.2 Sul lato AutoScout24 non serve nulla

Verificato il 04/09/2026: la tabella `price_history` esiste gia' e contiene
**583.865 righe su 460.124 annunci** dal 24/07/2026. Viene scritta in tre
punti di `run_manager.py` — alla creazione dell'annuncio e a ogni variazione
rilevata, sia dalla lista sia dal dettaglio. Il requisito "storico prezzi per
entrambi i siti" e' gia' soddisfatto da questo lato.

## 7. Rilevazione delle sparizioni

Non si marca sparita un'auto perche' non compare nella lista. Questa e' la
lezione gia' pagata due volte su AutoScout24: i 139 falsi positivi Lancia del
28/07, e il difetto dei redirect del 22/08 dove una pagina sparita rimandava
alla lista del modello.

La regola resta la stessa:

1. Assente dalla lista → **candidata**, non sparita.
2. A fine giro si rilegge la sua scheda.
3. Si marca `disappeared` solo se la scheda risponde 404, oppure redirige
   altrove — e in quel caso si **verifica l'identita'**: la referenza
   nell'URL di destinazione deve essere ancora la sua, altrimenti e' un
   reindirizzamento a una pagina di lista e non prova nulla.

Su Spoticar non distinguiamo "venduta" da "ritirata": registriamo `disappeared`
e la data. La distinzione, se emergera', arrivera' dal confronto con
AutoScout24 — che e' poi uno degli scopi del progetto.

## 8. Accoppiamento, in due passate

### Passata 1 — larga, ignora il venditore

Chiave: `marca + modello normalizzato + mese d'immatricolazione + km esatto`.

Dove restano ambiguita' — due auto con lo stesso chilometraggio, come la
Peugeot 208 comparsa nella prova di §2.6 — il match resta **sospeso**: non si
sceglie a caso e non si scarta, si registra come ambiguo perche' l'analisi
successiva possa vederlo.

### Passata 2 — stretta, dentro il concessionario

Dalle coppie emerse dalla passata 1 si contano le associazioni
(codice geo Spoticar ↔ `dealer_id` AutoScout24). Quelle con **almeno 3 auto in comune**
popolano `spoticar_dealer_map`. La soglia e' un punto di partenza, non un
risultato di misura: va rivista guardando la distribuzione reale dei conteggi
dopo i primi giri, e il valore scelto va registrato in `derived_at` insieme
alla riga.

Poi, **dentro** ogni coppia mappata, si riaccoppia con criteri piu' larghi:
chilometraggio con tolleranza di **500 km**, modello e versione
normalizzati. Normalizzare significa: minuscolo, accenti rimossi, spazi
multipli compressi, punteggiatura tolta (`Citroen C3` = `citroen c3`,
`DS 3 Crossback` = `ds 3 crossback`). Le due soglie sono anch'esse punti di
partenza da rivedere sui dati. Lo spazio di
ricerca sono poche decine di auto, quindi il rischio di falso positivo crolla
proprio dove i criteri si allentano.

Questo recupera i casi che la passata 1 perde: chilometraggio aggiornato su un
lato solo, versione scritta diversamente, modello con nome commerciale diverso.

### Perche' due passate e non una mappa costruita a mano

La mappa dei concessionari e' un **risultato** dell'analisi, non un suo
prerequisito. Costruirla a mano richiederebbe di indovinare quali dei 690
concessionari sono presenti su AutoScout24 e sotto quale nome — e chi sfugge
alla mappatura resta invisibile, mentre sono esattamente i casi da scoprire.

Ogni riga di `spoticar_matches` porta metodo e confidenza. Dopo qualche
settimana i dati diranno quanto pesa la passata 2 e se serva una revisione
manuale della mappa.

## 9. Errori e blocchi

- **403 Akamai** e' il segnale di blocco, l'equivalente del 429 di
  AutoScout24: si ferma quel concessionario, non il giro, e si applica il
  backoff.
- Un guasto su un concessionario **non deve svuotare la coda degli altri** —
  la lezione del pool documentata nella spec del 29/07/2026.
- Un filtro che non restringe il conteggio (§2.2) e' un errore di
  programmazione, non un risultato: va segnalato, non ignorato.

## 10. Test

- **Parser** (`lista.py`, `dettaglio.py`) su HTML salvato in
  `tests/fixtures/spoticar/`, senza rete. Comprende il caso della scheda con
  campi mancanti e quello della pagina 404.
- **Client**: un test che verifica che gli header arrivino **davvero** a
  httpx, ispezionando l'oggetto costruito e non solo la configurazione. E' la
  lezione del proxy del 25/08, dove il test passava mentre il valore non
  raggiungeva il client.
- **Accoppiamento** su dati sintetici, inclusi i casi ambigui: due auto con lo
  stesso chilometraggio, un'auto presente su un solo sito, un concessionario
  senza corrispondenza.
- **Sparizioni**: che una candidata non confermata resti `active`, e che un
  redirect verso una referenza diversa non produca `disappeared`.

Ogni test va verificato rompendo apposta il codice: un test che non puo'
fallire non e' copertura.

## 11. Fuori scope, dichiarato

- Nessuna astrazione multi-network. Il secondo network sara' un lavoro suo, e
  costera' una migrazione.
- Nessuna immagine scaricata.
- Nessuna delle 1,1 milioni di pagine SEO della sitemap.
- Nessuna distinzione fra "venduta" e "ritirata" sul lato Spoticar.
- Nessuna modifica al comportamento dello scraper AutoScout24.

## 12. Cosa impareremo dai dati

Domande che il design lascia deliberatamente aperte, perche' rispondervi ora
significherebbe indovinare:

1. Quanto vale la passata 2 rispetto alla 1 — se recupera poco, si semplifica.
2. Se il rapporto 66 contro 150 di Sesto San Giovanni e' la norma della rete.
3. Se i prezzi restano identici su un campione grande, o se le tre prove erano
   fortunate.
4. Se le auto spariscono prima da un sito o dall'altro in modo sistematico.
