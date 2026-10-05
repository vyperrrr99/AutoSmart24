# Il backup lo fa l'applicazione BI — cosa dovete sapere

Da leggere nella sessione che sviluppa AutoSmart24. Scritto il **06/08/2026**
dalla sessione AutoSmart-BI.

---

## 1. In breve: non costruitene un altro

Da oggi l'applicazione BI salva ogni giorno alle **07:30** l'**intera istanza
PostgreSQL** su Google Drive — quindi anche tutte le vostre tabelle in
`public`. Più i due repository e i due file `.env` cifrati.

**Non serve che ne facciate uno vostro.** Due backup dello stesso database a
orari diversi non raddoppiano la sicurezza: raddoppiano il carico e creano due
posti dove cercare quando serve davvero.

Fino al 06/08/2026 **non esisteva alcuna copia di sicurezza** di questo
progetto, né vostra né nostra.

Il backup delle 07:30 è l'**unica seconda copia** di tutto il database, anche
dello schema `public` dello scraper: dal 06/08/2026 nulla viene più duplicato su
Supabase, che serve solo per l'accesso. Il dump contiene l'intera istanza, ma la
verifica quotidiana controlla solo le tabelle di `bi`. Le nostre tabelle nello
schema `bi`, poi — `bi.listing_snapshot_daily` sono 2,08 milioni di righe che
fotografano il mercato in ciascun giorno passato, e riscansionare domani non
restituisce il 27 luglio. La cosa senza una seconda copia era nostra, quindi
la custodia è nostra.

## 2. Cose che romperebbero il backup — avvisateci prima

Il backup passa dal **vostro** contenitore Docker. Queste cose lo spezzano:

| se cambiate | conseguenza |
|---|---|
| il nome del contenitore `autosmart24-postgres-1` | il backup fallisce ogni giorno |
| l'utente `autosmart24` o il database `autosmart24` | idem |
| **la versione maggiore di PostgreSQL** (oggi 16.14) | gli archivi vecchi potrebbero non essere più ripristinabili |
| l'aggiunta di uno schema nuovo che va conservato | finirebbe nel backup ma non nelle verifiche |

Il caso della versione merita una riga in più: usiamo di proposito i binari
**dentro** il vostro contenitore, non quelli dell'host, perché apt su questa
macchina offre PostgreSQL 18 e un dump prodotto dalla 18 non si ripristina su
un server 16. Se aggiornate la versione, ditecelo: va rifatta la prova di
ripristino, non solo il codice.

## 3. La finestra 07:30–07:45 è occupata

La giornata della macchina adesso è:

```
22:00–13:00  la vostra scansione (9-15 ore di lavoro, misurato a fine settembre)
07:30–07:45  backup (dump + caricamento su Drive, ~10 minuti, satura la banda in salita)
a fine giro  la vostra riclassificazione (dal 25/09 parte entro 5 minuti dalla fine)
09:30        snapshot giornaliero della BI
domenica 08:00  prova di ripristino settimanale
```

Non pianificate lavori pesanti in quella fascia. Il backup usa
`flock -n /tmp/backup-bi.lock`, quindi non si sovrappone a se stesso, ma non
sa nulla dei vostri processi.

## 4. Un nome di database da non usare mai

La prova di ripristino settimanale **crea ed elimina** database il cui nome
inizia per `restore_prova_`.

**Non chiamate mai così un database che vi serve**: verrebbe eliminato senza
domande la domenica mattina. Il prefisso è una guardia — il nostro codice
rifiuta di ripristinare su qualunque altro nome, proprio per non poter
sovrascrivere `autosmart24` per errore — ma la guardia protegge voi solo se il
prefisso resta riservato.

## 5. Come si ripristina

La procedura completa per una macchina nuova e vuota è in
`/home/vperrone/AutoSmart-BI/docs/BACKUP.md`, ed è scritta per essere seguita
da chi non ha altro che il Drive.

In sintesi: `rclone copy` dell'archivio, `docker compose up -d postgres` dal
**vostro** `docker-compose.yml`, `pg_restore`. Il dump non è cifrato di
proposito, quindi non serve nessuna passphrase per riavere i dati. Serve solo
per i `.env`.

Verificato dal vivo il 06/08/2026: 2.080.643 righe di storico ripristinate con
conteggi identici alla sorgente.

## 6. IMPORTANTE: la sincronizzazione verso Supabase è stata fermata

Il **06/08/2026**, con decisione dell'utente, l'applicazione BI si è spostata
interamente sul PC. Conseguenze che vi riguardano direttamente:

- **la vostra riga di crontab delle 09:00 è stata commentata**, non rimossa.
  La trovate in `crontab -e` preceduta da una nota con la data;
- **i dati derivati su Supabase sono stati cancellati**: lo schema `bi` e le
  cinque tabelle `public` (`listings`, `price_history`, `dealers`,
  `brand_catalog`, `tracked_brands`). Il database è passato da **473 MB a
  11 MB**;
- **su Supabase resta solo lo schema `auth`**, che serve al login
  dell'applicazione BI. Non toccatelo: se sparisce, nessuno entra più.

Il motivo era una scadenza vera: a 473 MB su un limite di 500, e crescendo di
5 MB al giorno, il piano gratuito sarebbe passato **in sola lettura** entro
cinque giorni — e la vostra sincronizzazione avrebbe smesso di scrivere in
silenzio.

**Non riattivate quella riga senza parlarne.** Ripartendo, in poche settimane
si tornerebbe esattamente al punto di prima. Se vi serve di nuovo un ambiente
Supabase, avvisateci: va prima ricreato lo schema (`make migra-supabase` dalla
parte BI) e ridiscusso cosa vale la pena copiare.

Il database di riferimento adesso è quello sul PC, che è anche l'unico che
riceve i vostri dati. È la stessa istanza di sempre — non cambia nulla per lo
scraper, che ha sempre scritto lì.

## 7. Domande aperte sui dati, quando avete tempo

Nessuna è urgente. Le lasciamo qui perché è il canale giusto.

1. **I nomi dei modelli sono in inglese.** Nel database Mercedes è `A-Class`,
   non «Classe A». Un utente italiano che digita il nome che conosce non trova
   nulla, pur essendoci 5.134 annunci. È il valore grezzo di AutoScout o passa
   da una normalizzazione vostra? Se è grezzo ce ne occupiamo noi
   nell'interfaccia (elenchi al posto del campo libero) — ma se aveste già una
   tabella di corrispondenza, useremmo quella.
2. **`had_accident` è sempre `false`** su tutte le righe che abbiamo guardato.
   È un campo che AutoScout non espone, o non viene raccolto?
3. **Il colore della vernice** (nome commerciale e finitura, metallizzato o
   pastello) non risulta raccolto. Sul prezzo di rivendita conta; se è
   ottenibile, ci interessa.
