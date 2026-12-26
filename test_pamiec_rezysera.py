"""test_pamiec_rezysera.py - Pamięć Długotrwała Reżysera i długa Księga Świata (19.24).

Pomiar 2026-12-26 na prawdziwej fabule pokazał cztery ciche defekty: anchor po
samym tekście nagłówka gubił 94% nowej fabuły w projektach z aktami, ucięte
streszczenie zastępowało pamięć, przy ogromnej Księdze automat płacił za
streszczenia, które nic nie zwalniały, a pamięć robocza malała dopiero po
ponownym wczytaniu (za to do 8000 znaków).

Kontrakty (prawdziwy silnik i metody panelu na atrapie, zero sieci, bez okien):
  1. między streszczeniem a tym, co dostaje model, nigdy nie ma luki;
  2. niepewny anchor = więcej tekstu, nigdy mniej;
  3. ucięte streszczenie nie jest zapisywane;
  4. długa Księga nie obcina krótkiej fabuły i nie uruchamia automatu;
  5. po streszczeniu pamięć zwalnia się od razu, do ok. 30% okna.

Uruchom:  .venv/Scripts/python -m pytest test_pamiec_rezysera.py -q
"""
from __future__ import annotations

import json
import string
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

import core_rezyser as cr
import core_tokeny as ct
import gui_rezyser as gr
import przepisy_rezysera as pr
import rezyser_ai as rai

KORZEN = Path(__file__).parent
PACZKI = sorted(p.parent.parent.name for p in KORZEN.glob("dictionaries/*/gui/ui.yaml"))
ZDANIE = "Bohater szedł dalej przez zaśnieżone miasto i liczył kroki.\n"
OKNO = cr.OKNO_KONTEKSTU_MAX


def _proza(udzial: float) -> str:
    """Tekst zajmujący mniej więcej ``udzial`` okna licznika."""
    na_zdanie = ct.policz_tokeny_chat([ZDANIE * 100], ct.MODEL_DOMYSLNY_REZYSER) / 100
    return ZDANIE * int(OKNO * udzial / na_zdanie)


def _akty(od: int, do: int, udzial_sceny: float = 0.0) -> str:
    """Akty po dwie sceny; numery scen powtarzają się w każdym akcie."""
    tresc = _proza(udzial_sceny) if udzial_sceny else ZDANIE * 12
    return "".join(
        f"Akt {a}\n\nScena 1\n\nakt{a}scena1\n{tresc}\nScena 2\n\nakt{a}scena2\n{tresc}\n"
        for a in range(od, do + 1))


@pytest.fixture
def dysk(tmp_path):
    (tmp_path / "skrypty").mkdir()
    return tmp_path


def _projekt(dysk, tekst: str, ksiega: str = "") -> cr.ProjektRezysera:
    (dysk / "skrypty" / "p.txt").write_text(tekst, encoding="utf-8")
    (dysk / "skrypty" / "p.md").write_text(ksiega, encoding="utf-8")
    projekt = cr.ProjektRezysera(str(dysk))
    projekt.nazwa_pliku = "p"
    return projekt


def _wczytany(dysk, tekst: str, ksiega: str = "", **kw):
    projekt = _projekt(dysk, tekst, ksiega)
    return projekt, projekt.wczytaj("p", **kw)


def _udzial(tekst: str) -> float:
    return ct.policz_tokeny_chat([tekst], ct.MODEL_DOMYSLNY_REZYSER) / OKNO


def _meta(dysk) -> Path:
    return dysk / "runtime" / "skrypty" / "p_streszczenie_meta.json"


# --- 1. Anchor przy powtarzalnych numerach scen --------------------------------

@pytest.mark.parametrize("stary_format", [False, True])
def test_nowe_akty_trafiaja_do_streszczenia_w_calosci(dysk, stary_format):
    stare, calosc = _akty(1, 4), _akty(1, 7)
    projekt = _projekt(dysk, stare)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=stare)
    if stary_format:
        meta = json.loads(_meta(dysk).read_text(encoding="utf-8"))
        del meta["naglowki_do_markera"]
        _meta(dysk).write_text(json.dumps(meta), encoding="utf-8")

    pamiec, fragment, naglowek = projekt.wejscie_pamieci_dlugotrwalej(calosc)

    assert pamiec == "PAMIĘĆ" and naglowek == "Scena 2"
    assert fragment.startswith("Scena 2\n\nakt4scena2")
    assert calosc.endswith(fragment)
    assert "akt4scena1" not in fragment, "streszczenie ma być przyrostowe"


def test_przebudowane_akty_streszczaja_calosc(dysk):
    """Usunięty akt przesuwa numerację wystąpień: nie wolno zgadywać."""
    projekt = _projekt(dysk, _akty(1, 4))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_akty(1, 4))
    po_zmianie = _akty(2, 7)
    _p, fragment, naglowek = projekt.wejscie_pamieci_dlugotrwalej(po_zmianie)
    assert naglowek is None and fragment == po_zmianie


def test_jedyny_rozdzial_przezywa_dopisany_prolog(dysk):
    rozdzialy = "".join(f"Rozdział {n}\n\nr{n}\n{ZDANIE * 12}\n" for n in range(1, 4))
    projekt = _projekt(dysk, rozdzialy)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=rozdzialy)
    _p, fragment, naglowek = projekt.wejscie_pamieci_dlugotrwalej(
        f"Prolog\n\n{ZDANIE}\n{rozdzialy}Rozdział 4\n\nr4\n")
    assert naglowek == "Rozdział 3" and "r4" in fragment and "r2" not in fragment


def test_reczna_poprawka_nie_przesuwa_anchora(dysk):
    projekt = _projekt(dysk, _akty(1, 4))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_akty(1, 4))
    przed = _meta(dysk).read_bytes()
    projekt.full_story = _akty(1, 7)
    projekt.zapisz_streszczenie("PAMIĘĆ bez literówki")
    assert _meta(dysk).read_bytes() == przed
    assert "akt5scena1" in projekt.wejscie_pamieci_dlugotrwalej(_akty(1, 7))[1]


def test_reczna_notatka_nie_udaje_streszczenia_calosci(dysk):
    projekt = _projekt(dysk, _akty(1, 4))
    projekt.full_story = _akty(1, 4)
    projekt.zapisz_streszczenie("Klimat ma być mroczny.")
    pamiec, fragment, _n = projekt.wejscie_pamieci_dlugotrwalej(_akty(1, 4))
    assert pamiec == "Klimat ma być mroczny." and fragment == _akty(1, 4)


# --- 2. Wczytanie: bez luki i bez zbędnego cięcia -------------------------------

def test_wczytanie_zostawia_ok_30_procent_okna(dysk):
    calosc = _akty(1, 10, 0.05)                         # ok. 100% okna
    projekt = _projekt(dysk, calosc)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=calosc)
    projekt, wynik = _wczytany(dysk, calosc)
    assert calosc.endswith(projekt.full_story)
    assert 0.2 < _udzial(projekt.full_story) <= cr.UDZIAL_OGONA + 0.001
    assert wynik.rekoncyliacja.tryb == "snap" and projekt.summary_text == "PAMIĘĆ"


def test_wczytanie_nie_gubi_fabuly_nowszej_niz_ogon(dysk):
    calosc = _akty(1, 10, 0.05)
    projekt = _projekt(dysk, _akty(1, 4, 0.05))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_akty(1, 4, 0.05))
    projekt, _w = _wczytany(dysk, calosc, wybor_markera=lambda *_: pytest.fail("anchor jest pewny"))
    assert projekt.full_story.startswith("Scena 2\n\nakt4scena2")
    assert calosc.endswith(projekt.full_story)


def test_wczytanie_prozy_bez_naglowkow_nie_ma_luki(dysk):
    stare = _proza(0.4)
    projekt = _projekt(dysk, stare)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=stare)
    nowe = "NOWE\n" + _proza(0.5)
    projekt, _w = _wczytany(dysk, stare + nowe)
    assert projekt.full_story == nowe


def test_niepewny_anchor_pyta_a_za_dlugi_wybor_tnie(dysk):
    calosc = _akty(1, 10, 0.05)
    projekt = _projekt(dysk, calosc)
    projekt.zapisz_streszczenie("Napisane ręcznie")
    pytania = []
    projekt, wynik = _wczytany(
        dysk, calosc, wybor_markera=lambda m, _s: pytania.append(m) or m[0].offset)
    assert pytania and wynik.rekoncyliacja.sekcja_przekroczyla_limit
    assert _udzial(projekt.full_story) <= cr.UDZIAL_OGONA + 0.001


@pytest.mark.parametrize("udzial_ksiegi", [0.72, 0.9, 1.1])
def test_dluga_ksiega_nie_obcina_krotkiej_fabuly(dysk, udzial_ksiegi):
    fabula = _akty(1, 3)
    projekt = _projekt(dysk, fabula)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=fabula)
    projekt, wynik = _wczytany(dysk, fabula, _proza(udzial_ksiegi))
    assert projekt.full_story == fabula and wynik.rekoncyliacja.tryb == "calosc"


def test_nieczytelna_pamiec_nie_zastepuje_fabuly(dysk):
    calosc = _akty(1, 10, 0.05)
    (dysk / "skrypty" / "p_streszczenie.txt").write_bytes(b"\xb3\xf3\xff")
    projekt, _w = _wczytany(dysk, calosc)
    assert projekt.full_story == calosc
    assert (dysk / "skrypty" / "p_streszczenie.txt").exists()


# --- 3. Ucięte streszczenie -----------------------------------------------------

def _postprod(monkeypatch, przepis, stop):
    monkeypatch.setattr(rai.cl, "wywolaj_llm", lambda *a, **k: ("Urwane w pół", stop))
    return rai.wykonaj_postprodukcje_calosc(None, przepis, "x")


def test_uciete_streszczenie_to_blad_a_pelne_nie(monkeypatch):
    przepis = pr.zaladuj_przepis("streszczenie", "pl")
    wynik = _postprod(monkeypatch, przepis, "max_tokens")
    assert wynik.przerwano_bledem and wynik.blad and wynik.tekst == "Urwane w pół"
    assert not _postprod(monkeypatch, przepis, "end_turn").przerwano_bledem


def test_uciety_raport_zostaje_dostepny(monkeypatch):
    raport = pr.PrzepisRezysera(id="r", etykieta="r", kategoria=pr.KATEGORIA_POSTPROD,
                                zakres=pr.ZAKRES_CALOSC)
    wynik = _postprod(monkeypatch, raport, "max_tokens")
    assert not wynik.przerwano_bledem and wynik.ostrzezenie


@pytest.mark.parametrize("auto", [False, True])
def test_worker_nie_zapisuje_ucietego(monkeypatch, auto):
    monkeypatch.setattr(gr.wx, "CallAfter", lambda f, *a: f(*a))
    monkeypatch.setattr(rai.cl, "wywolaj_llm", lambda *a, **k: ("Urwane", "max_tokens"))
    panel = MagicMock()
    gr.RezyserPanel._postprod_calosc_worker(panel, SimpleNamespace(
        przepis=pr.zaladuj_przepis("streszczenie", "pl"), tresc_modelu="x",
        ksiega=None, auto=auto))
    panel._domknij_postprodukcje.assert_not_called()
    czesciowe = panel._on_postprod_error.call_args.args[1]
    assert czesciowe == (None if auto else ["Urwane"])


# --- 4. Automat i zwalnianie pamięci --------------------------------------------

class _Panel(MagicMock):
    @property
    def full_story(self):
        return self._projekt.full_story


def _panel(projekt) -> _Panel:
    p = _Panel()
    p._projekt = projekt
    p._api_dostepne, p._worker_thread, p._auto_pamiec_wykonane = True, None, False
    p.SKRYPTY_DIR = "skrypty"
    return p


@pytest.mark.parametrize("ksiega, fabula, rusza", [
    (0.01, 0.92, True),    # zwykły projekt
    (0.68, 0.25, False),   # okno zajęła Księga
    (0.55, 0.60, True),    # długa Księga, ale fabułę jest z czego skrócić
])
def test_automat_tylko_gdy_zwolni_miejsce(dysk, monkeypatch, ksiega, fabula, rusza):
    monkeypatch.setattr(gr.sciezki, "KATALOG_BAZOWY_STR", str(dysk))
    projekt, _w = _wczytany(dysk, _proza(fabula), _proza(ksiega))
    assert projekt.status_pamieci_modelu().poziom == cr.POZIOM_ALARM
    panel = _panel(projekt)
    gr.RezyserPanel._spawn_auto_pamiec(panel)
    assert panel._start_postprodukcje.called is rusza


def test_po_streszczeniu_pamiec_zwalnia_sie_od_razu(dysk, monkeypatch):
    monkeypatch.setattr(gr.wx, "MessageBox", lambda *a, **k: None)
    calosc = _akty(1, 10, 0.05)
    projekt, _w = _wczytany(dysk, calosc)
    panel = _panel(projekt)
    panel._auto_pamiec_wykonane = True
    projekt.full_story += "Akt 11\n"                    # dopisane w trakcie generowania
    gr.RezyserPanel._on_postprod_pamiec(panel, SimpleNamespace(
        nazwa="p", pelny_tekst=calosc, auto=True,
        przepis=pr.zaladuj_przepis("streszczenie", "pl")), "PAMIĘĆ")
    assert projekt.full_story.endswith("Akt 11\n")
    assert 0.2 < _udzial(projekt.full_story) <= cr.UDZIAL_OGONA + 0.001
    assert projekt.status_pamieci_modelu().poziom == cr.POZIOM_OK
    assert panel._auto_pamiec_wykonane is False, "automat ma móc zadziałać ponownie"
    assert panel._txt_full_story.SetValue.call_args.args[0] == projekt.full_story
    assert (dysk / "skrypty" / "p.txt").read_text(encoding="utf-8") == calosc


def test_streszczenie_na_zyczenie_nie_zabiera_fabuly_ktora_sie_miesci(dysk):
    projekt, _w = _wczytany(dysk, _akty(1, 10, 0.02))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=projekt.full_story)
    przed = projekt.full_story
    assert not projekt.zwolnij_pamiec_robocza() and projekt.full_story == przed


# --- 5. Blokada i rady ----------------------------------------------------------

@pytest.mark.parametrize("udzial, blokada", [(0.65, False), (0.72, True)])
def test_wysylka_przy_dlugiej_ksiedze(monkeypatch, udzial, blokada):
    okna, watki = [], []
    monkeypatch.setattr(gr.wx, "MessageBox", lambda tresc, *a, **k: okna.append(tresc))
    monkeypatch.setattr(gr.threading, "Thread", lambda **k: watki.append(k) or MagicMock())
    panel = _panel(MagicMock(nazwa_pliku="p"))
    panel._txt_user_input.GetValue.return_value = "Pisz dalej"
    panel._txt_file_name.GetValue.return_value = "p"
    panel._txt_ksiega_swiata.GetValue.return_value = _proza(udzial)
    panel._aktualny_przepis.return_value = pr.zaladuj_przepis("audiobook", "pl")
    gr.RezyserPanel._on_wyslij(panel, None)
    assert bool(watki) is not blokada
    assert panel._txt_user_input.SetValue.called is not blokada, "instrukcja ma zostać w polu"
    assert len(okna) == (1 if blokada else 0)
    if blokada:
        assert "72%" in okna[0] or "71%" in okna[0]
        assert "70%" in okna[0]


@pytest.mark.parametrize("ksiega, fabula, klucze", [
    (0.20, 0.10, ["pamiec_status_ok"]),
    (0.30, 0.10, ["pamiec_status_ksiega", "pamiec_status_ok"]),
    (0.05, 0.75, ["pamiec_status_ostrzezenie"]),
    (0.65, 0.20, ["pamiec_status_bez_streszczenia", "pamiec_status_ksiega"]),
    (0.05, 0.92, ["pamiec_status_alarm"]),
])
def test_status_radzi_to_co_pomoze(dysk, monkeypatch, ksiega, fabula, klucze):
    uzyte = []
    monkeypatch.setattr(gr, "t", lambda k, **_: uzyte.append(k.split(".")[1]) or k)
    monkeypatch.setattr(gr.wx, "Colour", lambda *a: a)
    projekt, _w = _wczytany(dysk, _proza(fabula), _proza(ksiega))
    panel = _panel(projekt)
    panel._KOLORY_POZIOMOW = gr.RezyserPanel._KOLORY_POZIOMOW
    gr.RezyserPanel._aktualizuj_pamiec_modelu(panel)
    assert sorted(uzyte) == klucze


def test_status_liczy_tyle_co_payload(dysk):
    projekt, _w = _wczytany(dysk, _akty(1, 2), ZDANIE)
    projekt.summary_text = "PAMIĘĆ"
    assert projekt.status_pamieci_modelu().tokeny == projekt.policz_tokeny_payloadu()


def test_bez_internetu_ogon_liczy_sie_w_znakach(monkeypatch):
    monkeypatch.setattr(ct, "_TOKENIZER_OFFLINE", True)
    tekst = ZDANIE * 1000
    ogon = tekst[cr.poczatek_ogona(tekst, 1000):]
    assert 0 < len(ogon) <= 1000 * ct.ZNAKI_NA_TOKEN and ogon.startswith("Bohater")


# --- 5b. Audyt przed wydaniem 19.24 ---------------------------------------------

def _numerowane(od: int, do: int) -> str:
    return "".join(f"<{i}> Zdanie numer {i}: bohater idzie dalej przez miasto.\n\n"
                   for i in range(od, do))


def _rozdzialy(*zakresy) -> str:
    return "".join(f"Rozdział {n}\n\n{_numerowane(a, b)}"
                   for n, (a, b) in enumerate(zakresy, 1))


def test_skrocony_poczatek_prozy_nie_robi_luki(dysk):
    """Długość z chwili streszczenia wskazywała w głąb nowej fabuły."""
    projekt = _projekt(dysk, _numerowane(0, 5000))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_numerowane(0, 5000))
    projekt, _w = _wczytany(dysk, _numerowane(2500, 9000),
                            wybor_markera=lambda *_: pytest.fail("pozycja jest pewna"))
    assert "<5000> " in projekt.full_story


def test_wyciete_ostatnie_linijki_nie_robia_luki(dysk):
    """Podręcznik każe reżyserowi usuwać końcówkę: działa wcześniejsza próbka."""
    projekt = _projekt(dysk, _numerowane(0, 5000))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_numerowane(0, 5000))
    calosc = _numerowane(0, 4995) + _numerowane(6000, 9000)
    projekt, _w = _wczytany(dysk, calosc)
    assert "<6000> " in projekt.full_story


def test_przepisana_proza_nie_udaje_pewnosci(dysk):
    """Żadna próbka nie pasuje: sama długość nie wystarcza, user ma dostać komunikat."""
    projekt = _projekt(dysk, _numerowane(0, 5000))
    projekt.zapisz_streszczenie("PAMIĘĆ", content=_numerowane(0, 5000))
    _p, wynik = _wczytany(dysk, _numerowane(20000, 27000), wybor_markera=lambda *_: None)
    assert wynik.rekoncyliacja.interaktywny


def test_usuniety_rozdzial_i_przenumerowanie(dysk):
    """Ciąg nagłówków dalej się zgadza, ale „Rozdział 7" to dawny ósmy."""
    stare = _rozdzialy(*[(i * 100, i * 100 + 100) for i in range(6)], (600, 650))
    projekt = _projekt(dysk, stare)
    projekt.zapisz_streszczenie("PAMIĘĆ", content=stare)
    nowe = _rozdzialy(*[(i * 100, i * 100 + 100) for i in (0, 1, 3, 4, 5)],
                      (600, 700), (700, 800), (800, 900))
    _p, fragment, naglowek = projekt.wejscie_pamieci_dlugotrwalej(nowe)
    assert naglowek == "Rozdział 6" and "<650> " in fragment and "<599> " not in fragment


@pytest.mark.parametrize("nowa, zostaje", [
    ("Anna mieszka w Helsinkach i szuka siostry od trzech lat.", True),
    ("Anna mieszka w Helsinkach i szuka brata.", True),
    ("Klimat ma być mroczny, a dialogi krótkie i oschłe.", False),
])
def test_pamiec_napisana_od_zera_traci_kotwice(dysk, nowa, zostaje):
    projekt = _projekt(dysk, _akty(1, 4))
    projekt.zapisz_streszczenie(
        "Anna mieszka w Helsinkach i szuka siostry od dwóch lat.", content=_akty(1, 4))
    projekt.zapisz_streszczenie(nowa)
    assert _meta(dysk).exists() is zostaje


@pytest.mark.parametrize("probki", ["x", [1, [2], [None, "a"], [5, 7], [3, " "]], [], None])
def test_uszkodzone_probki_nie_wywracaja(probki):
    assert cr.koniec_objetego("Rozdział 1\n\ntekst", {"probki_konca": probki}) is None


def test_prolog_nie_kasuje_niewczytanej_powiesci(dysk, monkeypatch):
    okna = []
    monkeypatch.setattr(gr.wx, "MessageBox", lambda tresc, *a, **k: okna.append(tresc))
    projekt = _projekt(dysk, _akty(1, 3))
    panel = _panel(projekt)
    gr.RezyserPanel._on_wstaw_prolog(panel, None)
    assert (dysk / "skrypty" / "p.txt").read_text(encoding="utf-8") == _akty(1, 3)
    assert okna == [gr.t("rezyser.prolog_plik_istnieje_tresc")]
    panel._po_wstawieniu_struktury.assert_not_called()


@pytest.mark.parametrize("zastane", [None, "", "\n\n  \n"])
def test_prolog_dziala_w_nowym_i_pustym_projekcie(dysk, zastane):
    projekt = _projekt(dysk, zastane or "")
    if zastane is None:
        (dysk / "skrypty" / "p.txt").unlink()
    projekt.wstaw_prolog()
    assert (dysk / "skrypty" / "p.txt").read_text(encoding="utf-8").strip() == "Prolog"


@pytest.mark.parametrize("handler", ["_on_load", "_on_hard_reset"])
def test_podmiana_projektu_czeka_na_odpowiedz_ai(monkeypatch, handler):
    okna = []
    monkeypatch.setattr(gr.wx, "MessageBox",
                        lambda tresc, *a, **k: okna.append(tresc) or gr.wx.YES)
    panel = _panel(MagicMock())
    panel._worker_thread = MagicMock(**{"is_alive.return_value": True})
    panel._odmow_gdy_worker_zyje = gr.RezyserPanel._odmow_gdy_worker_zyje.__get__(panel)
    getattr(gr.RezyserPanel, handler)(panel, None)
    assert okna == [gr.t("rezyser.tytuly_zajety_tresc")]
    panel._projekt.twardy_reset.assert_not_called()
    panel._projekt.wczytaj.assert_not_called()


def test_znacznik_modelu_w_tekscie_to_zwykle_znaki():
    tekst = "Napis <|endoftext|> na murze. " * 50
    assert ct.policz_tokeny_chat([tekst], ct.MODEL_DOMYSLNY_REZYSER) > 100
    assert cr.poczatek_ogona(tekst, 50) > 0


# --- 6. Dziewięć paczek ---------------------------------------------------------

POLA = {
    "pamiec_status_alarm": {"tokeny", "maks"},
    "pamiec_status_bez_streszczenia": {"tokeny", "maks"},
    "pamiec_status_ksiega": {"procent"},
    "ksiega_za_dluga_tytul": set(),
    "ksiega_za_dluga_tresc": {"procent", "limit"},
    "pamiec_ucieta_tresc": set(),
    "prolog_plik_istnieje_tytul": set(),
    "prolog_plik_istnieje_tresc": set(),
    "punkt_odniesienia_koncowka_tresc": {"liczba_znakow"},
}


@pytest.mark.parametrize("kod", PACZKI)
def test_paczka_ma_komunikaty_i_limit(kod):
    ui = yaml.safe_load((KORZEN / f"dictionaries/{kod}/gui/ui.yaml").read_text(encoding="utf-8"))
    for klucz, pola in POLA.items():
        tekst = ui["rezyser"][klucz]
        assert {p for _, p, _, _ in string.Formatter().parse(tekst) if p} == pola, (kod, klucz)
    przepis = pr.zaladuj_przepis("streszczenie", kod)
    assert przepis.max_tokens_wyjscia == 6000, kod


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
