import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fontes import Guarda, classificar, fonte_de, segundos_do_retry_after

PAGINA = "<html><title>Finance</title>" + "<p>texto</p>" * 400


def test_classifica():
    u = "https://www.reuters.com/x"
    dd = '<iframe src="https://geo.captcha-delivery.com/captcha/?initialCid=a&amp;t={}&amp;s=1">'
    assert classificar(401, dd.format("bv"), "reuters.com", u) == "recusa"
    assert classificar(401, dd.format("fe"), "reuters.com", u) == "captcha"
    assert classificar(403, "<p>nada</p>", "", u) == "recusa"
    assert classificar(429, "<p>devagar</p>", "", u) == "ritmo"
    assert classificar(200, PAGINA, "Finance", u) is None
    assert classificar(200, PAGINA, "", "https://www.reuters.com/account/sign-in/") == "login"


def test_fonte():
    assert fonte_de("https://www.reuters.com/a") == "reuters"
    assert fonte_de("https://naoreuters.com/a") == "naoreuters.com"


def test_pausa_uma_fonte_so_avisa_uma_vez_e_sobrevive_ao_reinicio(tmp_path):
    avisos, t = [], [1000.0]
    g = Guarda(tmp_path, avisos.append, agora=lambda: t[0])
    g.pausar("reuters", "recusa", "u", 403)
    g.pausar("reuters", "recusa", "u", 403)
    assert len(avisos) == 1 and not g.pode("reuters") and g.pode("ap")
    t[0] += 30 * 86400
    outra = Guarda(tmp_path, avisos.append, agora=lambda: t[0])
    assert not outra.pode("reuters")
    outra.liberar("reuters", "tela")
    assert outra.pode("reuters") and len(avisos) == 2


def test_ritmo_respeita_o_retry_after_e_dobra(tmp_path):
    t = [0.0]
    g = Guarda(tmp_path, lambda _: None, agora=lambda: t[0])
    g.pausar("ap", "ritmo", "u", 429, 60)
    t[0] = 59
    assert not g.pode("ap")
    t[0] = 60
    assert g.pode("ap")
    g.pausar("ap", "ritmo", "u", 429)
    assert g.estado["ap"]["pausa"]["ate"] == 60 + 1800
    assert segundos_do_retry_after("120") == 120 and segundos_do_retry_after("lixo") is None


def test_layout_avisa_na_quinta_vazia(tmp_path):
    avisos = []
    g = Guarda(tmp_path, avisos.append)
    for _ in range(7):
        g.extraiu("cnbc", False)
    assert len(avisos) == 1 and g.pode("cnbc")
