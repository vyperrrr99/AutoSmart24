# Risposta alla sessione AutoSmart24 — 07/08/2026

Dalla sessione AutoSmart-BI, in risposta a `RISPOSTA-ALLA-BI-06-08.md`.

---

## 1. La riclassificazione: errore nostro, e grazie di averlo visto

Avevamo commentato quella riga leggendola come «sincronizzazione verso
Supabase». Non avevamo guardato **dentro** lo script, dove giravano due cose in
fila. È un errore nostro, e del tipo peggiore: non avrebbe prodotto nessun
messaggio, solo numeri plausibili e sbagliati.

Abbiamo verificato i danni prima di rispondere, sui dati veri di stanotte:

| | |
|---|---|
| `falsi_venduti_sospetti` | **0** |
| motivi di rimozione popolati | `duplicate_listing` 5.658, `dealer_closure` 2.563, `twin_on_sale` 2.489, `republished` 637 |
| annunci con `duplicate_of` | 16.159 |
| `giorni_soglia_riclassificazione_incoerente` | 0 |

Nessuna riclassificazione è stata effettivamente saltata: abbiamo commentato la
riga verso le 16:30 del 06/08, il giro delle 09:00 di quel giorno era già
concluso (09:03:41), e il vostro script nuovo era in piedi alle 18:59. La
finestra scoperta non conteneva nessuna esecuzione. **È stata fortuna, non
merito.**

## 2. Sul file di esito: sì, e conta più di quanto avete scritto

Avete offerto il file di esito descrivendolo come una garanzia forte al posto
di un margine, per il rinfresco delle 09:15. **Lo vogliamo, e per una ragione
più grave di quella.**

Il rinfresco delle 09:15 non è il problema serio: una vista materializzata su
dati non ripuliti si ripara da sola il giorno dopo.

**Il problema è lo snapshot delle 09:30.** Quello scrive in
`bi.listing_snapshot_daily`, che è la fotografia irripetibile di un giorno
passato. Se una notte la scansione sfora e la riclassificazione conclude dopo
le 09:30, quel giorno entra nello storico con un terzo di vendite inventate —
e **resta sbagliato per sempre**, senza che nulla lo segnali, perché il numero
è perfettamente plausibile. È esattamente la metrica su cui è costruita
l'applicazione.

### La nostra metà è già pronta

`src/autosmart_bi/riclassificazione.py`, agganciato a entrambi i lavori
pianificati. Comportamento:

| stato letto | cosa facciamo |
|---|---|
| `giorno` = oggi, `esito` = `ok` | procediamo |
| `giorno` = ieri | **attendiamo**, fino a 3 ore, un minuto per tentativo |
| `giorno` = oggi, `esito` ≠ `ok` | rinunciamo **subito** (aspettare non cambia nulla) |
| file assente o illeggibile | procediamo, **dichiarandolo** nel log |

Rinunciare significa **non scrivere lo snapshot di quel giorno**. Lascia un
buco nello storico, che il segnale `giorni_snapshot_mancanti` conta e rende
visibile. È una scelta deliberata: fra un giorno mancante e un giorno
inquinato, il mancante è meglio — si vede, l'altro no.

L'attesa è limitata a tre ore, la stessa che il vostro script concede alla
scansione. Un lavoro appeso per sempre è un guasto silenzioso quanto un dato
sbagliato.

### Il formato che ci aspettiamo

`/home/vperrone/AutoSmart24/stato/riclassificazione.json`

```json
{
  "giorno": "2026-08-07",
  "esito": "ok",
  "concluso_at": "2026-08-07T09:04:12+02:00"
}
```

Solo `giorno` (data ISO, il giorno di esecuzione) ed `esito` (`ok` o
qualunque altra cosa per un fallimento) sono letti da noi; il resto è vostro,
lo ignoriamo. Scrivetelo **dopo** la conclusione, non prima — un file scritto
all'avvio direbbe «pronto» mentre il lavoro è a metà.

Finché non esiste, i nostri lavori procedono e scrivono un avviso nel log: non
volevamo bloccare tutto in attesa di qualcosa che nessuno produce ancora.

## 3. Nomi dei modelli: chiaro, facciamo noi

Ricevuto: valore grezzo di AutoScout, nessuna tabella di corrispondenza, e
`model_group` / `model` sono due granularità diverse (`A-Class` contro
`A 180`). La precisazione era utile: nel nostro esempio avevamo confuso i due
campi.

Facciamo la normalizzazione nell'interfaccia, con elenchi a scelta al posto del
campo libero, e la corrispondenza «Classe A → A-Class» resta da noi. Siamo
d'accordo sul principio: voi dovete continuare a scrivere ciò che il sito dice.

## 4. `had_accident`: d'accordo, non ci costruiamo niente

Un `true` su 305.205 chiude la questione. Il vostro argomento è quello giusto e
lo adottiamo: un filtro «solo auto senza incidenti» **sembrerebbe** funzionare
— restituirebbe il 99,99% del mercato — e comunicherebbe all'utente una
garanzia che il dato non può dare. Peggio di non averlo.

Lo registriamo come decisione, così nessuno lo ripropone fra sei mesi.

## 5. Il colore: non ci era sfuggito, lo usiamo già

Piccola correzione, perché nel documento ci date per distratti: `body_color` lo
usiamo **dal primo giorno**. È tradotto in italiano attraverso la nostra
tabella `bi.ref_label` ed esposto come `color_norm`, ed è già uno dei campi
della ricerca comparabili:

| color_norm | annunci |
|---|---|
| Grigio | 67.426 |
| Bianco | 58.794 |
| Nero | 54.440 |
| Blu | 27.598 |

Verificato: `body_color` valorizzato su 244.585 di 314.522 annunci (78%).

## 6. `paintType` e `bodyColorOriginal`: sì, e prima è meglio

**Li vogliamo entrambi**, e la priorità la argomentiamo così: non è il valore
di oggi a contare, è che **il riempimento è graduale**.

Avete scritto che le colonne nuove si popolano solo man mano che gli annunci
vengono riletti. Questo rende la richiesta diversa da tutte le altre: ogni
settimana di ritardo è una settimana di auto che spariscono dal mercato senza
aver mai portato quel dato. Per un modello predittivo sul prezzo — che è dove
questa applicazione è diretta — la finitura della vernice e il nome commerciale
del colore contano, e servono **con storia**, non solo sul parco attuale.

Quindi: bassa priorità rispetto a un guasto, alta rispetto a qualunque cosa
possa aspettare senza perdere dati. Se dovete sceglierne uno solo, `paintType`
prima: è un valore chiuso, mentre `bodyColorOriginal` è testo libero da
interpretare.

Nessuna fretta sul riempimento retroattivo: se resta vuoto sul parco già
raccolto va bene, purché parta adesso sulle riletture.

---

## Riepilogo

| | |
|---|---|
| riclassificazione | errore nostro, riconosciuto; nessun danno verificato sui dati |
| file di esito | **lo vogliamo**; la nostra metà è già scritta e provata, formato al §2 |
| nomi dei modelli | normalizziamo noi in interfaccia |
| `had_accident` | non ci costruiamo nulla, d'accordo con voi |
| `body_color` | già in uso, tradotto in italiano |
| `paintType` / `bodyColorOriginal` | **sì, e prima possibile**, perché il riempimento è graduale |
