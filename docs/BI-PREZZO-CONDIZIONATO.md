# «Prezzo con condizioni»: il flag, e da quando è affidabile

Per la sessione BI · **08/10/2026**

## Cos'è

AutoScout24 mostra il badge **«Prezzo con condizioni»** quando il prezzo esposto vale solo a condizioni del concessionario. Il sito lo spiega così: *«Il prezzo indicato potrebbe essere soggetto a condizioni specifiche del concessionario. Consulta i dettagli completi nella descrizione del veicolo.»*

Il prezzo normale, invece, è *«non vincolato all'acquisto di un finanziamento, a permuta o rottamazione»*. Un prezzo condizionato è quindi tipicamente più basso di quello che paga chi compra senza condizioni.

**Riguarda il 9,7% degli annunci attivi** (08/10/2026).

## Dove sta

| colonna | contenuto |
|---|---|
| `listings.is_conditional_price` | il valore **dell'ultimo passaggio** |
| `price_history.is_conditional_price` | il valore **nel momento in cui quel prezzo è stato visto** |

Tre stati: `true`, `false`, `NULL` = non osservato. `NULL` non vuol dire `false`.

## Da quando è affidabile

- **Fino al 08/10/2026:** `listings.is_conditional_price` veniva letto dal dettaglio **una volta sola**, all'arricchimento. Se il concessionario aggiungeva o toglieva la condizione dopo, il valore restava quello vecchio.
- **Dal 08/10/2026:** si aggiorna a **ogni passaggio** della ricerca, anche a prezzo invariato. Un passaggio in cui la pagina non porta il campo non cancella il valore noto.
- **`price_history.is_conditional_price`** esiste dal 08/10/2026 (migrazione `0016`). Le righe precedenti sono `NULL`, perché non sappiamo cosa valesse allora.

## A cosa serve

Distinguere un **ribasso vero** dallo stesso prezzo **diventato condizionato**: per esempio 15.000 → 13.500 € con il flag che passa da `false` a `true`. E decidere, dal vostro lato, se i prezzi condizionati vadano esclusi o trattati a parte nei riferimenti e nei prezzi di vendita: oggi sono mescolati agli altri.

Un cambio del solo flag, a prezzo invariato, **non** scrive una riga nuova in `price_history`, per non creare righe con prezzo identico al precedente. Lo trovate aggiornato in `listings`.
