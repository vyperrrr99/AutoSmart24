# Ripubblicazioni: quale criterio applicare

Misura del 05/10/2026, in sola lettura, fatta per decidere la regola a finestra proposta dalla BI il 28/09.

## La domanda

Una vendita di concessionario rimasta `sold`, seguita entro 30 giorni dallo stesso venditore che pubblica un'auto con la stessa identità, era una ripubblicazione. Quanto deve essere stretta "la stessa identità"?

## Il campione e la controprova

**Campione:** 40.151 vendite di concessionari (`duplicate_of IS NULL`) del 25/08-04/09, con 30 giorni pieni di osservazione. Un candidato deve essere:
- dello stesso venditore, con stessa marca, modello e immatricolazione;
- comparso fra 2 giorni prima e 30 giorni dopo la vendita, e dopo il primo avvistamento dell'auto venduta.

**Controprova sullo stesso venditore:** quante auto *diverse* cadono per caso in una fascia di km larga quanto il criterio, ma spostata del 10%. La controprova della BI fra venditori diversi (6%) cerca nel mercato intero invece che nel parco di un concessionario: il bacino non è confrontabile.

## Risultati

| livello | vendite colpite | controprova |
|---|---|---|
| **identica**: km esatti + stessa alimentazione | 10.870 (27,1%) | **13 (0,03%)** |
| stesso `cross_reference_id` + km ±2% | 3.866; fuori dall'identica solo 48 | 83 riferimenti riciclati con km diversi |
| larga: km ±2% (con minimo 500 km) | 11.530; **603** oltre i livelli forti | **~690** per fascia di pari larghezza |

**Il livello largo non aggiunge segnale:** i casi in più (603) sono quanti ne produce il caso (~690).

## Plausibilità delle coppie identiche

- **prezzo:** identico nel 68,2% dei casi, entro ±5% nell'87,3%;
- **km tondi:** 34,7% delle coppie contro 35,7% di tutte le vendite, nessun gonfiamento;
- **diffusione:** 1.338 concessionari, i primi 10 fanno il 19,4%;
- **tempi:** mediana di ricomparsa 0 giorni, 70,1% entro 1 giorno, 89,2% entro 7.

## Oggi, con la finestra corretta dal 25/09

Vendite del 25-28/09 con almeno 7 giorni di osservazione: **583 su 7.116 (8,2%)**, di cui solo il 25% entro 1 giorno.

Le ripubblicazioni dello stesso giorno le prende già la regola notturna, quando gira con la finestra giusta. Il 27% di fine agosto comprende i giorni in cui la riclassificazione non girava. Sfuggono quelle che arrivano dopo la notte della vendita.

`drive_train` differisce in 18 coppie su 583: non è la causa.

## Recupero storico

Vendite di concessionari dal 01/07: **44.078 su 210.550 (20,9%)** da riclassificare col livello forte. La misura indipendente della BI dava 41.512 (22,4%) col criterio largo.

## Criterio proposto

`removed/republished` se, entro 30 giorni dalla vendita, lo stesso venditore pubblica un'auto con:
- stessa marca, modello, immatricolazione, alimentazione e **km esatti**;
- oppure stesso `cross_reference_id` e km entro ±2% (minimo 500).

Il km ±2% senza riferimento resta fuori, perché è indistinguibile dal caso.

## Cosa non è stabilito

- Perché la regola notturna perdesse anche ripubblicazioni dello stesso giorno a fine agosto. Non esiste un timestamp di arricchimento, quindi l'ipotesi del nuovo annuncio ancora senza `dealer_id` non è verificabile.
- Le ripubblicazioni con km ritoccati senza riferimento: esistono (la BI ne stima l'11%), ma non sono separabili dal rumore.

## Query

### Livelli e controprova
```sql
SET statement_timeout = '600s';
WITH s AS (
  SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, cross_reference_id ref, price, sold_at, first_seen_at
  FROM listings
  WHERE status='sold' AND dealer_id IS NOT NULL AND duplicate_of IS NULL
    AND sold_at >= '2026-08-25' AND sold_at < '2026-09-05' AND mileage_km IS NOT NULL
),
p AS (
  SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, cross_reference_id ref, price, first_seen_at
  FROM listings
  WHERE dealer_id IS NOT NULL AND first_seen_at >= '2026-08-20' AND mileage_km IS NOT NULL
),
c AS (  -- candidati: stesso venditore, marca, modello, immatricolazione, comparsi da 2 giorni prima a 30 dopo la vendita
  SELECT s.id sid, s.km skm, p.km pkm, s.fuel sfuel, p.fuel pfuel, s.ref sref, p.ref pref, s.price sprice, p.price pprice,
         extract(epoch FROM p.first_seen_at - s.sold_at)/86400 giorni
  FROM s JOIN p ON p.dealer_id=s.dealer_id AND p.brand=s.brand AND p.model IS NOT DISTINCT FROM s.model
              AND p.first_registration IS NOT DISTINCT FROM s.first_registration
  WHERE p.id <> s.id AND p.first_seen_at > s.sold_at - interval '2 days' AND p.first_seen_at <= s.sold_at + interval '30 days'
    AND p.first_seen_at > s.first_seen_at
),
f AS (
  SELECT sid,
    bool_or(sref IS NOT NULL AND pref = sref AND abs(pkm-skm) <= greatest(500, 0.02*skm)) l1_rif,
    bool_or(pkm = skm AND pfuel IS NOT DISTINCT FROM sfuel) l2_identica,
    bool_or(abs(pkm-skm) <= greatest(500, 0.02*skm)) l3_larga,
    -- controprove sullo stesso venditore: fascia larga quanto il criterio, spostata del 10%
    bool_or(abs(pkm-1.10*skm) <= greatest(500, 0.02*skm)) p3_su,
    bool_or(abs(pkm-0.90*skm) <= greatest(500, 0.02*skm)) p3_giu,
    bool_or(pkm = round(1.10*skm) OR pkm = round(0.90*skm)) p2,
    bool_or(sref IS NOT NULL AND pref = sref AND abs(pkm-skm) > greatest(500, 0.02*skm)) rif_riciclato
  FROM c GROUP BY sid
)
SELECT (SELECT count(*) FROM s) vendite,
  count(*) FILTER (WHERE l1_rif) l1_rif, count(*) FILTER (WHERE l2_identica) l2_identica,
  count(*) FILTER (WHERE l1_rif OR l2_identica) forte, count(*) FILTER (WHERE l3_larga) l3_larga,
  count(*) FILTER (WHERE l3_larga AND NOT (l1_rif OR l2_identica)) solo_larga,
  count(*) FILTER (WHERE p3_su) plac_su, count(*) FILTER (WHERE p3_giu) plac_giu, count(*) FILTER (WHERE p2) plac_identica,
  count(*) FILTER (WHERE rif_riciclato) rif_con_km_diversi
FROM f;
```

### Plausibilità
```sql
SET statement_timeout = '600s';
WITH s AS (
  SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, price, sold_at, first_seen_at
  FROM listings WHERE status='sold' AND dealer_id IS NOT NULL AND duplicate_of IS NULL
    AND sold_at >= '2026-08-25' AND sold_at < '2026-09-05' AND mileage_km IS NOT NULL),
p AS (SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, price, first_seen_at, status
  FROM listings WHERE dealer_id IS NOT NULL AND first_seen_at >= '2026-08-20' AND mileage_km IS NOT NULL),
m AS (SELECT DISTINCT ON (s.id) s.id, s.dealer_id, s.km, s.price sprice, p.price pprice, p.status pstatus,
        extract(epoch FROM p.first_seen_at - s.sold_at)/86400 giorni
  FROM s JOIN p ON p.dealer_id=s.dealer_id AND p.brand=s.brand AND p.model IS NOT DISTINCT FROM s.model
    AND p.first_registration IS NOT DISTINCT FROM s.first_registration AND p.km = s.km AND p.fuel IS NOT DISTINCT FROM s.fuel
  WHERE p.id <> s.id AND p.first_seen_at > s.sold_at - interval '2 days' AND p.first_seen_at <= s.sold_at + interval '30 days'
    AND p.first_seen_at > s.first_seen_at
  ORDER BY s.id, p.first_seen_at)
SELECT 'giorni mediana', percentile_cont(0.5) WITHIN GROUP (ORDER BY giorni)::numeric(6,1)::text FROM m
UNION ALL SELECT 'entro 1 giorno %', round(100.0*count(*) FILTER (WHERE giorni<=1)/count(*),1)::text FROM m
UNION ALL SELECT 'entro 7 giorni %', round(100.0*count(*) FILTER (WHERE giorni<=7)/count(*),1)::text FROM m
UNION ALL SELECT 'prezzo identico %', round(100.0*count(*) FILTER (WHERE pprice=sprice)/count(*),1)::text FROM m
UNION ALL SELECT 'prezzo entro ±5% %', round(100.0*count(*) FILTER (WHERE abs(pprice-sprice)<=0.05*sprice)/count(*),1)::text FROM m
UNION ALL SELECT 'km tondi (x1000) fra le coppie %', round(100.0*count(*) FILTER (WHERE km%1000=0)/count(*),1)::text FROM m
UNION ALL SELECT 'km tondi fra tutte le vendite %', (SELECT round(100.0*count(*) FILTER (WHERE km%1000=0)/count(*),1)::text FROM s)
UNION ALL SELECT 'ricomparsa ancora attiva oggi %', round(100.0*count(*) FILTER (WHERE pstatus='active')/count(*),1)::text FROM m
UNION ALL SELECT 'concessionari coinvolti', count(DISTINCT dealer_id)::text FROM m
UNION ALL SELECT 'quota dei primi 10 concessionari %', (SELECT round(100.0*sum(n)/(SELECT count(*) FROM m),1)::text FROM (SELECT count(*) n FROM m GROUP BY dealer_id ORDER BY 1 DESC LIMIT 10) t);
```

### Oggi (25-28/09); lo storico è la stessa query con date diverse
```sql
SET statement_timeout = '600s';
WITH s AS (
  SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, drive_train, sold_at, first_seen_at
  FROM listings WHERE status='sold' AND dealer_id IS NOT NULL AND duplicate_of IS NULL
    AND sold_at >= '2026-09-25 12:00' AND sold_at < '2026-09-28 12:00' AND mileage_km IS NOT NULL),
p AS (SELECT id, dealer_id, brand, model, first_registration, mileage_km km, fuel, drive_train, first_seen_at
  FROM listings WHERE dealer_id IS NOT NULL AND first_seen_at >= '2026-09-20' AND mileage_km IS NOT NULL),
m AS (SELECT DISTINCT ON (s.id) s.id, (p.drive_train IS DISTINCT FROM s.drive_train) dt_diverso,
        extract(epoch FROM p.first_seen_at - s.sold_at)/86400 giorni
  FROM s JOIN p ON p.dealer_id=s.dealer_id AND p.brand=s.brand AND p.model IS NOT DISTINCT FROM s.model
    AND p.first_registration IS NOT DISTINCT FROM s.first_registration AND p.km = s.km AND p.fuel IS NOT DISTINCT FROM s.fuel
  WHERE p.id <> s.id AND p.first_seen_at > s.sold_at - interval '2 days' AND p.first_seen_at <= s.sold_at + interval '30 days'
    AND p.first_seen_at > s.first_seen_at
  ORDER BY s.id, p.first_seen_at)
SELECT (SELECT count(*) FROM s) vendite_25_28set, count(*) identiche, round(100.0*count(*)/(SELECT count(*) FROM s),1) pct,
  count(*) FILTER (WHERE dt_diverso) drive_train_diverso, count(*) FILTER (WHERE giorni <= 1) entro_1g
FROM m;
```
