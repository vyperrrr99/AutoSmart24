# Redirect non verificabili: cosa sono e che criterio serve

Analisi del 25/09/2026, sola lettura sul DB di produzione (scrape in corso: i numeri si muovono di qualche unità; oggi sono 609, non 587).

## In breve

1. **Il presupposto dello script di controllo è sbagliato.** Dei 609 annunci "venduti via redirect senza dealer_id", **593 sono stati arricchiti** (`detail_scraped = true`). Non hanno `dealer_id` perché sono **privati**: il dettaglio assegna `dealer_id` solo se `seller.isDealer` (`detail_mapper.extract_dealer`). Solo 16 non sono mai stati arricchiti.
2. **Il redirect non dice nulla in più.** Il 100% punta alla lista del modello (`/lst/<marca>/<modello>`), nessuno a un altro annuncio. È solo il modo in cui AutoScout risponde oggi per un annuncio sparito (~2-3% delle vendite), come un 404.
3. **Il buco vero è 60 volte più grande.** Dal 01/09 sono state dichiarate **36.145 vendite senza `dealer_id`** (29% del totale), quasi tutte di privati; nessuna passa da `reclassify_removals`. Lo script ne contava solo la fetta col redirect.
4. **Criterio proposto, validato:** stessa auto (marca, modello, alimentazione, anno, **km esatti**) **nello stesso CAP**, viva quando la nostra sparisce o ricomparsa entro 2 giorni. Sulle vendite di dealer, dove la verità è nota, ritrova il **99,3%** delle false vendite trovate da `reclassify_removals`, con falsi positivi ≤ 0,8% delle vendite vere.
5. **Scoperta collaterale, più grave:** lo stesso controllo mostra che `reclassify_removals` **lascia come vendute 9.095 vendite di dealer (10,2%)** per cui lo stesso dealer ha un'auto con impronta identica, drive_train compreso.

## Come funziona oggi (codice)

`removal.reclassify_removals` prende solo `status='sold' AND dealer_id IS NOT NULL`. Regole: `dealer_closure` (≥5 auto e ≥50% dello stock del dealer sparite insieme → quarantena), `republished` (stesso dealer + stesso `cross_reference_id` + stessa impronta), `twin_on_sale` (annuncio attivo con stessa impronta: dealer_id, marca, modello, anno, alimentazione, drive_train, km). Ogni regola ha come chiave `dealer_id`: senza, non c'è modo di dire "stesso venditore".

## I 609

| | n | arricchiti | mediana giorni in vendita |
|---|---|---|---|
| Privati | 505 | 500 | 30-52 |
| seller_type vuoto (picco 17-18/09) | 93 | 93 | 52 |
| Dealer mai arricchiti | 11 | 0 | 15-41 |

Nessuno è sparito entro 3 giorni: non sono "nuovi venduti in fretta", sono annunci vecchi di un mese o due.

**Il picco del 17-18/09** sono i 93 senza seller_type: tutti con `cross_reference_id` o comunque in blocchi per CAP (Ghilarza 27, Taviano 23, Cagliari 12, Serramanna 11, Gioia Sannitica 10, Roma 5), spariti in 13 ore. È lo schema di una **chiusura / cambio account di pochi dealer**, che per i dealer arricchiti finirebbe in quarantena. A Gioia Sannitica 8 auto su 10 sono ricomparse nello stesso CAP sotto un account Dealer: false vendite. Le altre non si ritrovano da nessuna parte.

## Validazione sul noto (vendite di dealer dal 01/09)

Verità = decisione di `reclassify_removals`: 89.428 vendite rimaste, 12.931 tolte (twin/republished).

| Esito del criterio (km esatti, CAP) | n |
|---|---|
| False vendite ritrovate | 12.838 / 12.931 (**99,3%**) |
| Colpite ma lasciate vendute: stesso dealer, impronta identica anche nel drive_train | 9.095 → errore di `reclassify`, non del criterio |
| Colpite, altro venditore o drive_train diverso (falsi positivi possibili) | 745 = **0,8%** delle vendite vere |
| Variante ±1.000 km | +5 ritrovate, dubbi raddoppiati (1.397): scartata |

Delle 9.095, 7.372 hanno la copia vista *prima* della conferma della vendita: `reclassify` avrebbe dovuto vederle. Ipotesi (non verificata): la copia nuova non era ancora arricchita, quindi senza `dealer_id` al momento del confronto.

## Cosa cambierebbe

| Popolazione | Totale | Tolte dal criterio | Restano vendute |
|---|---|---|---|
| I 609 redirect | 609 | 38 (22 ripubblicate, 16 gemelle) | 571 (di cui 86 del picco) |
| Tutte le vendite senza dealer_id dal 01/09 | 36.145 | 1.934 (5,4%) | 34.211 |

I privati ripubblicano poco (4,7%) rispetto ai dealer (21,5%: 12.931 tolte + 9.095 mancate su 102.359): la gran parte delle vendite di privati è compatibile con una vendita vera.

## Proposta

1. Aggiungere a `reclassify_removals` un ramo per `dealer_id IS NULL` con la chiave CAP + impronta a km esatti, su **tutte** le vendite senza dealer, non solo i redirect. Motivazione registrata distinta (es. `twin_same_zip`) per poterla rivedere.
2. Gruppi di ≥5 auto con seller_type vuoto sparite nello stesso CAP in 24 h → quarantena (analogo a `dealer_closure`). **Non validato**: pochi casi.
3. Prima ancora: capire perché `reclassify` lascia 9.095 false vendite di dealer (impatto 15 volte maggiore).
4. Correggere lo script di controllo: misura la metà sbagliata del problema.

## Cosa non ho potuto stabilire

- Se le 571 rimaste vendute siano vendite vere: nessun dato positivo di vendita esiste; so solo che nessuna copia con km identici è ricomparsa nello stesso CAP.
- Il tasso di recupero sui privati: la validazione è sui dealer. Un privato che ripubblica con km aggiornati o da un altro CAP sfugge.
- Perché 93 annunci hanno seller_type vuoto e perché `reclassify` manca le 9.095 (ipotesi arricchimento in ritardo).
- Le etichette usate come verità sono a loro volta incomplete (punto 5): falsi positivi e negativi sono stime.

## Appendice: SQL

Tutte le query in una transazione `READ ONLY`. La tabella `listings` ha solo l'indice primario: le correlazioni vanno scritte come hash join, non `EXISTS` correlati (il primo tentativo è stato annullato dopo 2 minuti).

```sql
-- Profilo dei 609
SELECT count(*), count(seller_company_name), count(zip_code), bool_or(detail_scraped)
FROM listings WHERE status='sold' AND redirect_to IS NOT NULL AND dealer_id IS NULL;
SELECT seller_type, detail_scraped, count(*) FROM listings
WHERE status='sold' AND redirect_to IS NOT NULL AND dealer_id IS NULL GROUP BY 1,2;
-- Forme dei redirect (tutto il DB)
SELECT CASE WHEN redirect_to ~ '^/lst/[^/]+/[^/?]+$' THEN 'lst/marca/modello'
            WHEN redirect_to ~ '/annunci/' THEN 'annuncio' ELSE 'altro' END, status, count(*)
FROM listings WHERE redirect_to IS NOT NULL GROUP BY 1,2;
-- Vendite giornaliere per redirect/dealer
SELECT date(sold_at), count(*), count(*) FILTER (WHERE redirect_to IS NOT NULL),
       count(*) FILTER (WHERE dealer_id IS NULL),
       count(*) FILTER (WHERE dealer_id IS NULL AND redirect_to IS NOT NULL)
FROM listings WHERE status='sold' AND sold_at >= '2026-08-25' GROUP BY 1 ORDER BY 1;
```

```sql
-- val.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, brand, model, fuel, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0,
         redirect_to IS NOT NULL redir,
         CASE WHEN status='sold' THEN 'sold' ELSE removal_reason END truth
  FROM listings
  WHERE dealer_id IS NOT NULL AND last_seen_at >= '2026-09-01'
    AND ((status='sold' AND removal_reason IS NULL) OR (status='removed' AND removal_reason IN ('twin_on_sale','republished')))
), y AS (
  SELECT id, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status
  FROM listings WHERE status='active' OR last_seen_at >= '2026-09-01'
), hit AS (
  SELECT DISTINCT p.id FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND y.mileage_km=p.mileage_km
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
  WHERE y.id<>p.id AND y.first_seen_at <= p.t0 + interval '2 days' AND (y.status='active' OR y.last_seen_at >= p.t0)
)
SELECT coalesce(redir::text,'TUTTI') redir, truth, (h.id IS NOT NULL) k, count(*)
FROM pop p LEFT JOIN hit h USING (id) GROUP BY ROLLUP(redir), truth, k ORDER BY 1,2,3;
ROLLBACK;
```

```sql
-- fp.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, dealer_id, brand, model, fuel, drive_train, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0, sold_at,
         CASE WHEN status='sold' THEN 'sold' ELSE removal_reason END truth
  FROM listings
  WHERE dealer_id IS NOT NULL AND last_seen_at >= '2026-09-01'
    AND ((status='sold' AND removal_reason IS NULL) OR (status='removed' AND removal_reason IN ('twin_on_sale','republished')))
), y AS (
  SELECT id, dealer_id, drive_train, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status
  FROM listings WHERE status='active' OR last_seen_at >= '2026-09-01'
), pairs AS (
  SELECT p.id, p.truth, p.mileage_km,
         bool_or(y.dealer_id = p.dealer_id) same_dealer,
         bool_or(y.dealer_id IS DISTINCT FROM p.dealer_id) other_seller,
         bool_or(y.first_seen_at > p.t0) new_after,
         bool_or(y.first_seen_at <= p.t0) coexist,
         bool_or(y.dealer_id = p.dealer_id AND y.drive_train IS NOT DISTINCT FROM p.drive_train) same_dealer_dt,
         bool_or(y.dealer_id = p.dealer_id AND y.first_seen_at > p.t0) same_dealer_new
  FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND y.mileage_km=p.mileage_km
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
  WHERE y.id<>p.id AND y.first_seen_at <= p.t0 + interval '2 days' AND (y.status='active' OR y.last_seen_at >= p.t0)
  GROUP BY 1,2,3
)
SELECT truth, same_dealer, same_dealer_dt, same_dealer_new, other_seller, mileage_km < 1000 lowkm, count(*)
FROM pairs GROUP BY 1,2,3,4,5,6 ORDER BY 1, 7 DESC;
ROLLBACK;
```

```sql
-- miss.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, dealer_id, brand, model, fuel, drive_train, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0, sold_at, price, cross_reference_id xr
  FROM listings
  WHERE dealer_id IS NOT NULL AND last_seen_at >= '2026-09-01' AND status='sold' AND removal_reason IS NULL
), y AS (
  SELECT id, dealer_id, drive_train, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status, price, cross_reference_id xr
  FROM listings WHERE status='active' OR last_seen_at >= '2026-09-01'
), pr AS (
  SELECT DISTINCT ON (p.id) p.*, y.first_seen_at yfs, y.price yprice, y.xr yxr, y.status ystatus
  FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND y.mileage_km=p.mileage_km
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
     AND y.dealer_id=p.dealer_id AND y.drive_train IS NOT DISTINCT FROM p.drive_train
  WHERE y.id<>p.id AND y.first_seen_at > p.t0 AND y.first_seen_at <= p.t0 + interval '2 days'
  ORDER BY p.id, y.first_seen_at
)
SELECT CASE WHEN yfs < sold_at THEN 'a) nuovo visto PRIMA della conferma vendita'
            WHEN yfs < sold_at + interval '12 hours' THEN 'b) entro 12h dopo'
            ELSE 'c) oltre 12h dopo' END quando,
       count(*), count(*) FILTER (WHERE xr IS NOT NULL AND xr=yxr) stesso_xref,
       count(*) FILTER (WHERE abs(price-yprice)<=500) prezzo_500,
       count(*) FILTER (WHERE ystatus='active') y_attivo
FROM pr GROUP BY 1 ORDER BY 1;
ROLLBACK;
```

```sql
-- tol.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, dealer_id, drive_train, brand, model, fuel, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0,
         CASE WHEN status='sold' THEN 'sold' ELSE 'falsa' END truth
  FROM listings
  WHERE dealer_id IS NOT NULL AND last_seen_at >= '2026-09-01'
    AND ((status='sold' AND removal_reason IS NULL) OR (status='removed' AND removal_reason IN ('twin_on_sale','republished')))
), y AS (
  SELECT id, dealer_id, drive_train, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status
  FROM listings WHERE status='active' OR last_seen_at >= '2026-09-01'
), pr AS (
  SELECT p.id, p.truth, bool_or(y.mileage_km=p.mileage_km) esatto,
    bool_or(y.mileage_km=p.mileage_km AND y.dealer_id=p.dealer_id AND y.drive_train IS NOT DISTINCT FROM p.drive_train) esatto_stesso,
    bool_or(y.dealer_id=p.dealer_id AND y.drive_train IS NOT DISTINCT FROM p.drive_train) tol_stesso
  FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND abs(y.mileage_km-p.mileage_km)<=1000
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
  WHERE y.id<>p.id AND y.first_seen_at <= p.t0 + interval '2 days' AND (y.status='active' OR y.last_seen_at >= p.t0)
  GROUP BY 1,2
)
SELECT 'esatto' variante, count(*) FILTER (WHERE esatto) colpiti,
  count(*) FILTER (WHERE esatto AND truth='falsa') conf_riclass,
  count(*) FILTER (WHERE esatto AND truth='sold' AND esatto_stesso) mancati_riclass,
  count(*) FILTER (WHERE esatto AND truth='sold' AND NOT esatto_stesso) dubbi_o_fp
FROM pr
UNION ALL
SELECT 'km+-1000', count(*), count(*) FILTER (WHERE truth='falsa'),
  count(*) FILTER (WHERE truth='sold' AND tol_stesso), count(*) FILTER (WHERE truth='sold' AND NOT tol_stesso) FROM pr;
SELECT count(*) FILTER (WHERE truth='sold') veri_sold, count(*) FILTER (WHERE truth='falsa') falsi FROM pop;
ROLLBACK;
```

```sql
-- apply.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, coalesce(seller_type,'NULL') st, brand, model, fuel, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0, sold_at,
         redirect_to IS NOT NULL redir
  FROM listings
  WHERE dealer_id IS NULL AND status='sold' AND removal_reason IS NULL AND last_seen_at >= '2026-09-01'
), y AS (
  SELECT id, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status
  FROM listings WHERE status='active' OR last_seen_at >= '2026-09-01'
), hit AS (
  SELECT p.id, bool_or(y.first_seen_at > p.t0) nuovo, bool_or(y.first_seen_at <= p.t0) coesist, bool_or(y.status='active') attivo
  FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND y.mileage_km=p.mileage_km
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
  WHERE y.id<>p.id AND y.first_seen_at <= p.t0 + interval '2 days' AND (y.status='active' OR y.last_seen_at >= p.t0)
  GROUP BY 1
)
SELECT redir, st, count(*) tot, count(h.id) match, round(100.0*count(h.id)/count(*),1) pct,
       count(*) FILTER (WHERE h.nuovo) ripubbl, count(*) FILTER (WHERE h.coesist AND NOT h.nuovo) solo_gemello
FROM pop p LEFT JOIN hit h USING (id) GROUP BY ROLLUP(redir, st) ORDER BY 1,2;
ROLLBACK;
```

```sql
-- apply609.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL work_mem='256MB';
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, coalesce(seller_type,'NULL') st, brand, model, fuel, date_part('year',first_registration) yr, mileage_km, zip_code, last_seen_at t0, sold_at
  FROM listings WHERE status='sold' AND redirect_to IS NOT NULL AND dealer_id IS NULL
), y AS (
  SELECT id, brand, coalesce(model,'') model, coalesce(fuel,'') fuel, coalesce(date_part('year',first_registration),0) yr, mileage_km, zip_code, first_seen_at, last_seen_at, status, dealer_id
  FROM listings WHERE status='active' OR last_seen_at >= '2026-08-20'
), j AS (
  SELECT p.id, p.st, y.first_seen_at > p.t0 nuovo, abs(y.mileage_km-p.mileage_km) dkm, y.first_seen_at <= p.t0 + interval '2 days' finestra2, y.dealer_id IS NOT NULL ydealer
  FROM pop p JOIN y ON y.brand=p.brand AND y.zip_code=p.zip_code AND abs(y.mileage_km-p.mileage_km)<=1000
     AND y.model=coalesce(p.model,'') AND y.fuel=coalesce(p.fuel,'') AND y.yr=coalesce(p.yr,0)
  WHERE y.id<>p.id AND (y.status='active' OR y.last_seen_at >= p.t0) AND y.first_seen_at <= p.t0 + interval '30 days'
)
SELECT p.st, count(DISTINCT p.id) tot,
  count(DISTINCT j.id) FILTER (WHERE dkm=0 AND finestra2) esatto_2gg,
  count(DISTINCT j.id) FILTER (WHERE dkm=0 AND finestra2 AND nuovo) esatto_2gg_nuovo,
  count(DISTINCT j.id) FILTER (WHERE dkm=0) esatto_30gg,
  count(DISTINCT j.id) FILTER (WHERE finestra2) km1000_2gg,
  count(DISTINCT j.id) FILTER (WHERE dkm=0 AND finestra2 AND ydealer) esatto_2gg_da_dealer
FROM pop p LEFT JOIN j USING (id) GROUP BY ROLLUP(p.st) ORDER BY 1;
SELECT CASE WHEN first_seen_at < '2026-08-01' THEN 'a) prima 1/8' WHEN first_seen_at < '2026-08-31' THEN 'b) agosto' ELSE 'c) dal 31/8' END prima_vista,
  coalesce(seller_type,'NULL') st, count(*),
  percentile_cont(0.5) within group (order by extract(epoch from sold_at-first_seen_at)/86400)::int med_gg,
  count(*) FILTER (WHERE sold_at-first_seen_at < interval '3 days') meno3gg
FROM listings WHERE status='sold' AND redirect_to IS NOT NULL AND dealer_id IS NULL GROUP BY 1,2 ORDER BY 1,2;
ROLLBACK;
```

```sql
-- spike.sql
BEGIN TRANSACTION READ ONLY;
SET LOCAL statement_timeout='300s';
WITH pop AS (
  SELECT id, zip_code, brand, model, fuel, first_registration fr, mileage_km, last_seen_at t0, price
  FROM listings WHERE status='sold' AND redirect_to IS NOT NULL AND dealer_id IS NULL AND seller_type IS NULL
)
SELECT p.zip_code, count(DISTINCT p.id) tot,
  count(DISTINCT p.id) FILTER (WHERE y.id IS NOT NULL) ritrovate_ovunque,
  count(DISTINCT p.id) FILTER (WHERE y.zip_code=p.zip_code) stesso_cap,
  string_agg(DISTINCT y.zip_code||':'||coalesce(y.seller_type,'?')||':'||y.status, ', ') dove
FROM pop p LEFT JOIN listings y ON y.id<>p.id AND y.brand=p.brand AND y.model IS NOT DISTINCT FROM p.model
  AND y.first_registration IS NOT DISTINCT FROM p.fr AND y.mileage_km=p.mileage_km AND y.mileage_km>1000
  AND y.last_seen_at >= p.t0 - interval '1 day'
GROUP BY 1 ORDER BY 2 DESC;
SELECT date(created_at) d, level, left(message,110) m, count(*) FROM scrape_events
WHERE created_at BETWEEN '2026-09-17 12:00' AND '2026-09-18 12:00' AND level<>'info' GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 12;
ROLLBACK;
```
