"""test_pamiec_opowiesci.py - pamięć długotrwała gry w Opowieściach (19.24).

Do 19.23 streszczenie ruszało od 70% okna 128k, a kolejka miała sztywno sześć
tur (ok. 3% okna). W zwykłej grze nie powstawało więc nigdy i model zapominał
wszystko sprzed sześciu tur; przy bardzo długich zasadach świata wracało co
turę, płatne i bezskuteczne, a jego wpis i tak wypadał po szóstej turze.

Kontrakty (prawdziwe metody panelu na atrapie, zero sieci, bez okien):
  1. streszczenie wyzwala liczba dosłownych tur, nie zajętość okna;
  2. wpis streszczenia nigdy nie wypada z kolejki;
  3. porażka: tury zostają, jeden komunikat, przerwa przed następną próbą;
  4. streszczane jest wszystko poza ostatnią turą, z poprzednim streszczeniem;
  5. przepis każe scalać poprzednie streszczenie w każdej z 9 paczek.

Uruchom:  .venv/Scripts/python -m pytest test_pamiec_opowiesci.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

import core_opowiesci
import gui_opowiesci as go
import opowiesci_ai as oai

PACZKI = sorted(p.parent.parent.name
                for p in Path(__file__).parent.glob("dictionaries/*/opowiesci/streszczenie.yaml"))


def _wpis(n) -> dict[str, str]:
    return {"akcja_gracza": f"akcja {n}", "narracja_skrot": f"scena {n}"}


def _snapshot(zasady: str = "") -> oai.SnapshotOpowiesci:
    return oai.SnapshotOpowiesci(nazwa_gry="g", numer_tury=0, zasady_swiata=zasady)


class Gra:
    """Prawdziwe `_obsluz_ture` / `_streszczenie_*` na panelu bez okna."""

    def __init__(self, monkeypatch, tmp_path, odpowiedzi, zasady=""):
        self.odpowiedzi = odpowiedzi      # funkcja: numer próby → tekst albo wyjątek
        self.wejscia: list[list[dict]] = []
        self.dzwonki = 0
        monkeypatch.setattr(go.wx, "CallAfter", lambda f, *a, **k: f(*a, **k))
        monkeypatch.setattr(go.wx, "Bell", self._dzwonek)
        monkeypatch.setattr(go.wx, "MessageBox",
                            lambda *a, **k: pytest.fail("udane streszczenie nie otwiera okna"))
        monkeypatch.setattr(go.bledy_ai, "zapisz_diagnostyke", lambda *a, **k: None)
        monkeypatch.setattr(oai, "streszczaj_kontekst", self._streszczaj)
        p = self.panel = MagicMock()
        p._snapshot = _snapshot(zasady)
        p._projekt = core_opowiesci.ProjektOpowiesci(str(tmp_path))
        p._projekt.zapisz_game_json = lambda: None
        p._meta_w_toku = False
        for nazwa in ("_streszczenie_blad", "_streszczenie_done", "_streszczenie_worker"):
            setattr(p, nazwa, getattr(go.OpowiesciPanel, nazwa).__get__(p))
        p._spawn_streszczenie = lambda: p._streszczenie_worker(p._snapshot)

    def _dzwonek(self):
        self.dzwonki += 1

    def _streszczaj(self, *, klient, snapshot, model):
        self.wejscia.append(list(snapshot.ostatnie_tury))
        wynik = self.odpowiedzi(len(self.wejscia))
        if isinstance(wynik, Exception):
            raise wynik
        return wynik

    def tury(self, ile: int) -> None:
        for _ in range(ile):
            s = self.panel._snapshot
            s.numer_tury += 1
            wynik = oai.WynikTury(narracja=f"Scena {s.numer_tury}.", wybory=[],
                                  postacie_aktywne=[], stan={}, meta={}, surowy_json="{}")
            go.OpowiesciPanel._obsluz_ture(self.panel, wynik, f"akcja {s.numer_tury}", 3)

    @property
    def kolejka(self) -> list[dict]:
        return self.panel._snapshot.ostatnie_tury

    @property
    def komunikaty(self) -> list[str]:
        return [w.args[0] for w in self.panel._wyswietl_blad_ai.call_args_list]


# --- 1 + 2. zwykła gra ----------------------------------------------------------------
def test_streszczenie_co_kilka_tur_i_nie_wypada(monkeypatch, tmp_path):
    gra = Gra(monkeypatch, tmp_path, lambda n: f"streszczenie {n}")
    gra.tury(oai.TURY_DO_STRESZCZENIA - 1)
    assert not gra.wejscia
    gra.tury(1)
    assert len(gra.wejscia) == 1
    assert [w["narracja_skrot"] for w in gra.kolejka] == ["streszczenie 1", "Scena 6."]
    assert gra.panel._projekt.ostatnie_tury == gra.kolejka
    for _ in range(24):
        gra.tury(1)
        assert gra.kolejka[0]["akcja_gracza"] == oai.AKCJA_STRESZCZENIE
    assert len(gra.wejscia) == 5            # tury 6, 11, 16, 21, 26
    assert gra.wejscia[1][0]["narracja_skrot"] == "streszczenie 1"
    assert gra.komunikaty == []
    assert gra.dzwonki == 30 + 5            # tura + koniec streszczenia
    assert gra.panel._meta_w_toku is False


def test_dlugie_zasady_swiata_nie_mnoza_wywolan(monkeypatch, tmp_path):
    zasady = "Smok strzeże bramy północnej. " * 11000
    gra = Gra(monkeypatch, tmp_path, lambda n: "s", zasady)
    status = oai.oblicz_status_pamieci(
        oai.SnapshotOpowiesci("g", 3, [_wpis(1)], zasady_swiata=zasady), 3, oai.MODEL_DOMYSLNY)
    assert status.poziom == oai.POZIOM_OSTRZEZENIE
    gra.tury(10)
    assert len(gra.wejscia) == 1


# --- 3. porażka --------------------------------------------------------------------------
@pytest.mark.parametrize("blad", [oai.BladDlugosciOdpowiedzi("cut off"), TimeoutError("read timed out")])
def test_porazka_zostawia_tury_i_robi_przerwe(monkeypatch, tmp_path, blad):
    gra = Gra(monkeypatch, tmp_path, lambda n: blad if n == 1 else "s")
    gra.tury(6)
    assert [w["narracja_skrot"] for w in gra.kolejka] == [f"Scena {i}." for i in range(1, 7)]
    assert gra.komunikaty == [go.t("opowiesci.err_streszczenie")]
    assert gra.panel._meta_w_toku is False and gra.panel._btn_wyslij.Enable.called
    gra.tury(oai.PRZERWA_PO_BLEDZIE - 1)
    assert len(gra.wejscia) == 1 and len(gra.kolejka) == 10   # nic nie wypadło
    gra.tury(1)
    assert len(gra.wejscia) == 2 and len(gra.wejscia[1]) == 11
    assert len(gra.komunikaty) == 1 and len(gra.kolejka) == 2


def test_przerwa_nie_przechodzi_na_inna_gre(monkeypatch, tmp_path):
    gra = Gra(monkeypatch, tmp_path, lambda n: RuntimeError("x"))
    gra.tury(6)
    assert gra.panel._projekt.streszczenie_od_tury == 6 + oai.PRZERWA_PO_BLEDZIE
    assert core_opowiesci.ProjektOpowiesci(str(tmp_path)).streszczenie_od_tury == 0


def test_kolejka_ma_granice_i_chroni_streszczenie():
    glowa = {"akcja_gracza": oai.AKCJA_STRESZCZENIE, "narracja_skrot": "dawno"}
    kolejka = [glowa]
    for i in range(40):
        kolejka = oai.dopisz_ture(kolejka, _wpis(i))
    assert kolejka[0] == glowa
    assert kolejka[1:] == [_wpis(i) for i in range(40 - oai.MAX_TUR_DOSLOWNYCH, 40)]


def test_dopisanie_nie_mutuje_kolejki_snapshotu():
    stara = [_wpis(1)]
    oai.dopisz_ture(stara, _wpis(2))
    assert stara == [_wpis(1)]


# --- 4. wejście modelu -------------------------------------------------------------------
def test_ostatnia_tura_nie_idzie_do_streszczenia(monkeypatch):
    wyslane = {}

    def _wywolaj(klient, model, system, messages, **kw):
        wyslane["tresc"] = messages[0]["content"]
        return "Gotowe.", "end_turn"

    monkeypatch.setattr(oai, "_wywolaj_claude", _wywolaj)
    glowa = {"akcja_gracza": oai.AKCJA_STRESZCZENIE, "narracja_skrot": "dawno temu"}
    snap = oai.SnapshotOpowiesci("g", 9, [glowa, _wpis(8), _wpis(9)])
    assert oai.streszczaj_kontekst(None, snap) == "Gotowe."
    payload = json.loads(wyslane["tresc"].split("\n\n", 1)[1])
    assert payload["ostatnie_tury"] == [glowa, _wpis(8)]


@pytest.mark.parametrize("meta, worker", [(True, False), (False, True)])
def test_wysylka_w_trakcie_streszczania_odmawia(monkeypatch, meta, worker):
    """Tura wysłana w tym czasie znikała z kolejki po powrocie streszczenia."""
    okna = []
    monkeypatch.setattr(go.wx, "MessageBox", lambda tresc, *a, **k: okna.append(tresc))
    monkeypatch.setattr(go.threading, "Thread", lambda **k: pytest.fail("drugi wątek"))
    p = MagicMock()
    p._txt_akcja.GetValue.return_value = "Idę dalej"
    p._meta_w_toku = meta
    p._worker_thread.is_alive.return_value = worker
    go.OpowiesciPanel._on_wyslij(p, None)
    assert okna == [go.t("rezyser.tytuly_zajety_tresc")]
    p._txt_akcja.SetValue.assert_not_called()


# --- 5. przepisy ---------------------------------------------------------------------------
def test_jest_dziewiec_paczek():
    assert len(PACZKI) >= 9


@pytest.mark.parametrize("kod", PACZKI)
def test_przepis_scala_poprzednie_streszczenie(kod):
    baza = Path(__file__).parent / "dictionaries" / kod
    przepis = yaml.safe_load((baza / "opowiesci/streszczenie.yaml").read_text(encoding="utf-8"))
    # Zakres słów, a po nim drugi akapit instrukcji: co zrobić z wpisem streszczenia.
    assert "250" in przepis["prompt_systemowy"] and "500" in przepis["prompt_systemowy"]
    assert przepis["max_tokens"] == 3000
    ostatnie = przepis["prompt_systemowy"].strip().rsplit(". ", 1)[1]
    assert ":" in ostatnie and len(ostatnie) > 150
    ui = yaml.safe_load((baza / "gui/ui.yaml").read_text(encoding="utf-8"))["opowiesci"]
    assert ui["err_streszczenie"] != ui["err_dlugosc"]
    assert "streszczenie_skonczone_tresc" not in ui


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
