"""Confronto fra la marca scritta dal sito e la marca seguita.

Dalla notte del 30/10/2026 AutoScout scrive «Citroën» dove prima scriveva
«Citroen». Lo scraper salvava la grafia del sito e poi cercava le auto per la
marca seguita (`tracked_brands.display_name`): ogni Citroën nuova o ripubblicata
spariva dalla vista, senza scheda e senza vendita, e il controllo di identita'
della conferma di vendita scambiava la dieresi per un riuso di id (772 vendite
inventate in un mese).

Due marche sono la stessa se coincidono a meno di accenti, maiuscole e spazi.
Si salva sempre la grafia della marca seguita, cosi' le query per marca restano
semplici uguaglianze.
"""
import unicodedata


def _chiave(nome: str) -> str:
    scomposto = unicodedata.normalize("NFKD", nome)
    senza_accenti = "".join(c for c in scomposto if not unicodedata.combining(c))
    return senza_accenti.strip().casefold()


def stessa_marca(a: str, b: str) -> bool:
    return _chiave(a) == _chiave(b)


def marca_da_salvare(dal_sito: str | None, seguita: str) -> str:
    """La grafia da scrivere in `listings.brand`.

    Una marca davvero diversa resta com'e': e' cio' che permette al controllo
    del riuso di id di riconoscerla.
    """
    if not dal_sito:
        return seguita
    return seguita if stessa_marca(dal_sito, seguita) else dal_sito
