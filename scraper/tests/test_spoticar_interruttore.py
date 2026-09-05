from autosmart24.spoticar.run_manager import BLOCCHI_CONSECUTIVI_MASSIMI, InterruttoreBlocchi


def test_un_blocco_isolato_non_fa_scattare_linterruttore():
    i = InterruttoreBlocchi(soglia=5)
    for _ in range(4):
        assert i.registra_blocco() is False
    assert i.scattato is False
    assert i.consecutivi == 4


def test_un_successo_riazzera_il_conteggio():
    i = InterruttoreBlocchi(soglia=5)
    for _ in range(4):
        i.registra_blocco()
    i.registra_successo()
    assert i.consecutivi == 0
    assert i.scattato is False


def test_la_soglia_di_blocchi_consecutivi_fa_scattare_linterruttore():
    i = InterruttoreBlocchi(soglia=5)
    for _ in range(4):
        assert i.registra_blocco() is False
    # Il quinto blocco consecutivo e' la transizione: solo questa chiamata
    # ritorna True.
    assert i.registra_blocco() is True
    assert i.scattato is True


def test_una_volta_scattato_resta_scattato_anche_dopo_un_successo():
    # Il chiamante decide cosa fare di un interruttore scattato (fermare la
    # fase, loggare): non e' compito della classe "guarire" da sola a meta'
    # round solo perche' una richiesta successiva e' passata.
    i = InterruttoreBlocchi(soglia=2)
    i.registra_blocco()
    i.registra_blocco()
    assert i.scattato is True
    i.registra_successo()
    assert i.scattato is True


def test_le_chiamate_dopo_lo_scatto_non_ritornano_di_nuovo_true():
    i = InterruttoreBlocchi(soglia=2)
    assert i.registra_blocco() is False
    assert i.registra_blocco() is True
    assert i.registra_blocco() is False, "solo la transizione ritorna True"


def test_la_soglia_di_default_e_la_costante_del_modulo():
    i = InterruttoreBlocchi()
    assert i.soglia == BLOCCHI_CONSECUTIVI_MASSIMI
