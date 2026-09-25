# La rete Spoticar: cinque tabelle nuove, e cosa ci si può fare

Per la sessione che sviluppa AutoSmart-BI. Scritto il **05/09/2026**.

Spoticar è la rete usato di Stellantis: 690 punti vendita in Italia e circa
16.200 auto. Molti di quei concessionari pubblicano anche su AutoScout24, ed è
questo che rende il confronto possibile: **le stesse auto, sui due canali dello
stesso venditore**, con i prezzi affiancati.

Le tabelle stanno nello stesso database che già leggete. Nessuna colonna di
`listings`, `dealers` o `price_history` è cambiata.

---

## 1. Cosa dicono i primi dati

Misurato il 05/09/2026 su un concessionario reale (*Spoticar Stellantis &You
Sesto San Giovanni*), leggendo dal vivo:

| | |
|---|---|
| auto sul sito Spoticar | 66 |
| annunci attivi su AutoScout24 | **150** |
| campione confrontato | 35 auto |
| trovate su entrambi | 26 |
| **allo stesso identico prezzo** | **24** |
| a prezzo diverso | 2 (±200 €) |

Due cose da qui. La prima: **il concessionario pubblica più del doppio su
AutoScout24 che sul proprio sito** — la domanda "usano gli stessi veicoli" ha
già una risposta, ed è no. La seconda: dove l'auto c'è su entrambi, il prezzo è
quasi sempre identico; i due scarti misurati erano di 200 € in direzioni
opposte, il che somiglia più a un ribasso che arriva sui due siti in momenti
diversi che a una politica di prezzo differenziata. È un'ipotesi, e
`spoticar_price_history` la risolverà nel giro di qualche settimana.

---

## 2. Le tabelle

### `spoticar_dealers` — i punti vendita

| colonna | tipo | contenuto |
|---|---|---|
| `geo_code` | varchar(16) PK | codice del sito, es. `0000114856` |
| `name` | varchar(256) | ragione sociale come la scrive il dataLayer della scheda auto (`edealerName`), **tutta minuscola**: es. `spoticar stellantis &you sesto san giovanni`. Non ha il suffisso " a CITTÀ" del titolo di pagina — quel suffisso non c'è proprio in questa sorgente |
| `city`, `zip_code` | varchar | dal dataLayer della scheda auto (`edealerCity`, `edealerPostalCode`), anche questi minuscoli |
| `latitude`, `longitude` | float | coordinate del punto vendita, dalle impostazioni Drupal della scheda auto |
| `url` | varchar(512) | pagina sul sito, dalla sitemap |
| `first_seen_at`, `last_seen_at` | timestamp | |
| `active` | boolean | falso se sparito dalla sitemap |

> **L'anagrafica si riempie strada facendo, non tutta insieme.** Dal
> 05/09/2026 il roster nasce dalla **sola sitemap**: un punto vendita nuovo
> compare con `geo_code`, `url` e le date, e tutto il resto — nome, città,
> CAP, coordinate — resta `NULL` finché il giro non legge una scheda di
> dettaglio di quel concessionario. Le auto di quel punto vendita ci sono già
> da subito (l'attribuzione viene dall'URL della lista, non dall'anagrafica);
> è la riga in `spoticar_dealers` a completarsi dopo. Se aggregate per nome,
> **usate `geo_code` come chiave e trattate `name` come un'etichetta che può
> ancora mancare**. Il motivo è che il sito sta dietro Akamai e ci ha bloccati
> aprendo 690 pagine di concessionario in fila: quelle pagine non si aprono
> più, e i dati che davano si prendono gratis da schede che il giro legge
> comunque.

### `spoticar_listings` — le auto

Chiave `ref`, la referenza in coda all'URL (`...-1202504156`).

Dalla **lista** (ogni giro): `brand`, `model`, `version`, `first_registration`
(**mese**, normalizzato al giorno 1), `mileage_km`, `price`, `fuel`, `gearbox`,
`warranty`, `monthly_payment`, `dealer_geo_code`.

Dal **dettaglio** (una volta sola, alla prima comparsa): `plate` (la targa,
pubblicata in chiaro), `vin_partial`, `registration_date` (**giorno** esatto),
`body_color`, `co2_emissions_g_km`, `origin` (es. "Aziendale"), `equipment`
(jsonb, circa 67 voci per auto).

Stato: `status` (`active` / `disappeared`), `disappeared_at`, `detail_scraped`,
`first_seen_at`, `last_seen_at`, `last_checked_at`.

> **Due colonne di data, e non sono la stessa cosa.** `first_registration` viene
> dalla lista e ha solo il mese. `registration_date` viene dal dettaglio ed è il
> giorno esatto. Per i confronti con `listings.first_registration` di
> AutoScout24 usate la prima: è quella su cui è costruito l'accoppiamento.

### `spoticar_price_history` — i prezzi nel tempo

`ref`, `price`, `recorded_at`. Una riga alla prima comparsa e una a ogni
variazione. **È separata dalla vostra `price_history`**, che resta quella di
AutoScout24: il confronto fra i due andamenti è l'analisi, non il dato.

### `spoticar_matches` — l'accoppiamento

| colonna | contenuto |
|---|---|
| `spoticar_ref` → `spoticar_listings.ref` | |
| `listing_id` → `listings.id` | l'annuncio AutoScout24 |
| `method` | `larga` o `stretta`, vedi §4 |
| `confidence` | 0.9 per `larga`, 0.7 per `stretta` |
| `first_matched_at`, `last_confirmed_at` | |
| `broken_at` | **smentita**: l'evidenza dice che non erano la stessa auto |
| `superseded_at` | **conclusa**: erano la stessa auto, poi uno dei due annunci è finito e un altro ne ha preso il posto (tipicamente: venduto su AutoScout24 e ripubblicato con un id nuovo) |

Tre stati, da due colonne:

| stato | condizione | cosa farne |
|---|---|---|
| in corso | `broken_at IS NULL AND superseded_at IS NULL` | confronti di prezzo e copertura di oggi |
| conclusa | `superseded_at IS NOT NULL` | **è un dato**: porta la data in cui l'annuncio è sparito. Serve a distinguere vendite da ritiri |
| smentita | `broken_at IS NOT NULL` | escludere sempre |

**Filtrate sempre `broken_at IS NULL`.** Per i confronti su ciò che è in vendita
oggi aggiungete `superseded_at IS NULL`; per le sparizioni tenete le concluse.
Al massimo una coppia *in corso* per ogni `spoticar_ref` e per ogni `listing_id`.
Una stessa auto Spoticar può invece avere più coppie concluse, una per ogni
annuncio AutoScout24 che le è stato accanto nel tempo.

Le copie AutoScout24 (`duplicate_of IS NOT NULL`) non vengono mai accoppiate.

Fino al 25/09/2026 la distinzione non esisteva: tutto finiva in `broken_at`.
La migrazione `0015` ha riqualificato come concluse le 457 righe rotte, su 472,
il cui partner era già sparito al momento della rottura.

### `spoticar_dealer_map` — chi è chi

`geo_code` ↔ `dealer_id`, più `match_count` e `derived_at`. **Dedotta dai dati,
non dichiarata**: si contano le coppie che emergono dagli accoppiamenti e si
promuovono quelle con almeno 3 auto in comune. I nomi non bastavano — un
concessionario della rete si chiama `GUADAGNI S.P.A.` e non nomina Spoticar da
nessuna parte.

Attenzione: **più `geo_code` possono mappare sullo stesso `dealer_id`**. È la
forma normale di un gruppo con più filiali e un solo account AutoScout24.

---

## 3. Le interrogazioni da cui partire

```sql
-- Copertura per concessionario: quante auto su ciascun canale
SELECT d.name,
       count(DISTINCT s.ref) AS su_spoticar,
       count(DISTINCT l.id)  AS su_autoscout,
       count(DISTINCT m.id)  AS in_comune
FROM spoticar_dealer_map dm
JOIN spoticar_dealers d       ON d.geo_code = dm.geo_code
LEFT JOIN spoticar_listings s ON s.dealer_geo_code = dm.geo_code AND s.status = 'active'
LEFT JOIN listings l          ON l.dealer_id = dm.dealer_id      AND l.status = 'active'
LEFT JOIN spoticar_matches m  ON m.spoticar_ref = s.ref
                              AND m.broken_at IS NULL AND m.superseded_at IS NULL
GROUP BY d.name ORDER BY in_comune DESC;

-- Dove i prezzi divergono
SELECT s.brand, s.model, s.price AS spoticar, l.price AS autoscout,
       l.price - s.price AS scarto, m.method, m.confidence
FROM spoticar_matches m
JOIN spoticar_listings s ON s.ref = m.spoticar_ref
JOIN listings l          ON l.id  = m.listing_id
WHERE m.broken_at IS NULL AND m.superseded_at IS NULL
  AND s.price IS DISTINCT FROM l.price
ORDER BY abs(l.price - s.price) DESC;

-- Chi ritira prima l'annuncio (le coppie concluse contano: sono il dato)
SELECT s.brand, s.model, s.disappeared_at AS via_da_spoticar,
       l.sold_at AS via_da_autoscout, l.status
FROM spoticar_matches m
JOIN spoticar_listings s ON s.ref = m.spoticar_ref
JOIN listings l          ON l.id  = m.listing_id
WHERE m.broken_at IS NULL AND (s.status = 'disappeared' OR l.status <> 'active');
```

---

## 4. Come nasce un accoppiamento, e quanto fidarsi

Due passate, a ogni giro (sei volte al giorno, vedi §6).

**Larga** (`confidence` 0.9). Ignora il venditore e accoppia su
`marca + modello + mese d'immatricolazione + chilometraggio esatto`. Misurato:
un chilometraggio esatto isola una o due auto su 16.198. Ma non basta da solo —
una ricerca a 9.298 km restituiva sia una Jeep Avenger sia una Peugeot 208.

**Stretta** (`confidence` 0.7). Dentro una coppia di concessionari già mappata,
con criteri più larghi: marca uguale, immatricolazione uguale, chilometraggio
entro 500 km. Serve a recuperare i casi che la larga perde.

**La regola che rende sicuro tutto questo**: se una chiave individua più di
un'auto da un lato o dall'altro, la coppia resta **sospesa**. Un'ambiguità non
produce mai un accoppiamento indovinato. Un accoppiamento sbagliato
inventerebbe una differenza di prezzo che non esiste, che è peggio di un dato
mancante.

---

## 5. Cosa non è vero, o non lo è ancora

Questa è la sezione da leggere prima di costruirci sopra.

**Alcune marche non si accoppieranno mai, e non è un difetto da correggere.**
I due siti usano tassonomie diverse per il modello. AutoScout24 chiama i
Mercedes `180`, `200`, `220`; Spoticar li chiama `classe-a`, `cla`, `glb`.
Nessuna normalizzazione unisce le due. Le marche Stellantis — Fiat, Peugeot,
Citroën, Jeep, Opel, circa 10.500 auto su 16.198 — usano invece gli stessi
nomi, ed è lì che il confronto funziona. Se contate la copertura per marca,
aspettatevi un buco su Mercedes e DS che è del sito, non nostro.

**"Sparito" non vuol dire "venduto".** Su Spoticar registriamo solo
`disappeared` con la data. Non abbiamo modo di distinguere una vendita da un
ritiro, e non ce lo inventiamo. La distinzione, se emergerà, verrà proprio dal
confronto con AutoScout24 — dove il tempo di vendita lo sappiamo.

**`confirmed` su `spoticar_dealer_map` è oggi sempre vero.** La colonna esiste
per una revisione manuale che non c'è ancora. Non usatela come filtro
significativo.

**Le soglie sono punti di partenza, non misure.** Tre auto in comune per
mappare due concessionari, 500 km di tolleranza nella passata stretta: numeri
scelti a tavolino, da rivedere quando ci saranno dati.

**Il primo riempimento prende giorni, e le liste non si leggono tutte ogni
giro.** Ogni giro visita al massimo 115 concessionari su 690 (il resto arriva
ai giri successivi, a rotazione) e legge al massimo 300 schede di dettaglio.
Con sei giri al giorno la rete si rivede una volta al giorno e l'arretrato
iniziale di 16.200 dettagli si smaltisce in circa nove giorni. Fino ad allora
`detail_scraped` sarà falso per molte auto, e targa, dotazioni, data esatta e
l'anagrafica di parecchi concessionari mancheranno. Le colonne dalla lista —
prezzo compreso — ci sono dal primo giro che tocca quel concessionario.

---

## 6. Quando gira

Sei giri al giorno, ogni 4 ore, indipendenti dalla scansione AutoScout24: è un
altro sito, quindi non compete per il budget di richieste. Circa 540 richieste
per giro (una sitemap, un pannello dei filtri, ~230 pagine di lista, fino a
300 schede di dettaglio), a 8-12 secondi l'una: circa un'ora e mezza dentro
una finestra di quattro. Un lucchetto impedisce a due giri di sovrapporsi.

Al 05/09/2026 la pianificazione **non è ancora installata**: lo script esiste
e gira a mano, la voce di cron si aggiunge quando si decide di far partire la
raccolta.

L'esito di ogni giro finisce in `stato/spoticar-giri.jsonl`, una riga JSON per
esecuzione, con i contatori `bloccati` e `falliti` separati — un blocco e un
errore del server sono eventi diversi e collassarli nasconderebbe quale dei due
sta capitando.
