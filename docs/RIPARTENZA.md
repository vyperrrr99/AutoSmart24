# Ripartire da un altro PC

Scritto il 23/12/2026, prima di dieci giorni di PC incustodito. Il repository è
**pubblico**, quindi qui ci sono solo i nomi dei file e dei posti, mai i valori.

## Che cosa sta dove

| Che cosa | Dove vive | La sua copia |
|---|---|---|
| Codice dello scraper e della dashboard | questo repository, `/home/vperrone/AutoSmart24` | GitHub `vyperrrr99/AutoSmart24` (pubblico), push dopo ogni commit |
| Database (`autosmart24`, schema `public` dello scraper e `bi` della BI) | volume Docker `autosmart24_postgres_data`, contenitore `autosmart24-postgres-1` (PostgreSQL 16) | dump notturno dell'intera istanza su Google Drive, alle 07:30, a cura della BI: vedi `BACKUP-GESTITO-DALLA-BI.md` |
| Registro delle reti di venditori | `config/reti-venditori.yaml` | in questo repository |
| Stato dei lavori notturni (storico delle reti, redirect mensili) | `stato/` | in questo repository |
| Crontab dei lavori (scansione mancata, riclassificazione, Spoticar, reti) | crontab dell'utente `vperrone` | `docs/crontab.txt` nel repository privato `AutoSmart24-sessione`, ogni notte |
| Sessioni di Claude Code e memoria dell'assistente | `~/.claude/projects/-home-vperrone/` | GitHub `vyperrrr99/AutoSmart24-sessione` (**privato**), ogni notte alle 05:45, segreti oscurati |
| Password Supabase dell'accesso BI | `.env.supabase`, fuori da git | **nessuna**: si porta a mano |
| Configurazione di rclone (Drive) | `~/.config/rclone/rclone.conf`, fuori da git | **nessuna**: si porta a mano, o si rifà `rclone config` |

Le credenziali non vanno su git in nessun caso, nemmeno nel repository privato.

## Ripartire su un PC nuovo

1. **Prerequisiti.** Docker con il plugin compose, git e `gh` autenticato.
2. **Codice.** `git clone https://github.com/vyperrrr99/AutoSmart24.git /home/vperrone/AutoSmart24`.
   Lo stesso percorso evita di correggere crontab e script, che lo citano per
   intero.
3. **Credenziali.** Copiare `.env` da `.env.example`: il database locale ha
   utente e password banali, non è esposto. Riportare a mano `.env.supabase` e
   `rclone.conf`.
4. **Database.**
   - Senza dati: lo scraper riparte da zero e la storia delle vendite si perde.
     Le tabelle le crea il contenitore `app` al primo avvio, perché lancia da
     solo `alembic upgrade head`.
   - Con i dati: ripristinare l'ultimo dump da Drive
     (`drive-autosmart:AutoSmart-Backup`), con la procedura della BI
     (`AutoSmart-BI/scripts/prova_ripristino.py` è la prova settimanale che lo
     fa). Usare i binari di PostgreSQL **16**, come il contenitore: un dump non
     si ripristina su una versione diversa da quella che l'ha prodotto.
5. **Avvio.** `sudo docker compose up -d --build`. L'API risponde su
   `localhost:8001` e la dashboard su `localhost:5173`. Non vanno esposte fuori
   dalla macchina: l'API non ha autenticazione.
6. **Crontab.** Rimettere le righe di AutoSmart24 da `docs/crontab.txt` del
   repository privato `AutoSmart24-sessione`:
   `avvia-se-mancato.sh`, `riclassifica-notturna.sh`, `spoticar-giro.sh`
   (con `SPOTICAR_TETTO_DETTAGLIO=0`), `recupera-dotazioni.sh` e
   `rileva-reti.py`.
   Prima di `crontab file`, controllare che il file sia completo: `crontab`
   sostituisce tutto.
7. **Sessione di Claude.** Seguire `sessione-claude/LEGGIMI.md` nel repository
   privato `AutoSmart24-sessione`.

## Regole che restano valide su qualunque PC

- Il contenitore `app` non si ricrea durante la scansione (dalle 22:00 a circa
  le 13:00). Dopo una migrazione invece va ricreato subito.
- Le query a mano su Postgres vanno lanciate con
  `PGOPTIONS=-cmax_parallel_workers_per_gather=0`, perché `/dev/shm` è di 64 MB.
- Una regola che ricalcola la storia delle vendite si applica solo dopo una prova a
  vuoto e l'ok dell'utente.
