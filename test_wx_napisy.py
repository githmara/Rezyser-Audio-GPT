"""
test_wx_napisy.py - napisy rysowane przez wx w jezyku interfejsu (19.23).

Zgloszenie z testu 19.22.1: okno postepu odczytu skanow czytalo "Cancel"
w polskim interfejsie, a natywnego przycisku nie da sie przemianowac po
utworzeniu. Testy mierza:
  * KATALOG - generowany .mo czyta niezaleznie gettext z biblioteki standardowej,
  * WX - wx.GetTranslation i przyciski okna postepu po zainstalowaniu
    (pl wygrywa z "Zrezygnuj" z wxstd, islandzki dziala mimo braku wxstd),
  * PACZKI - kazda paczka ma komplet kluczy sekcji wx_napisy.

Uruchom:  .venv/Scripts/python -m pytest test_wx_napisy.py -q
"""

import gettext
import io
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))

import i18n
import wx_napisy

wx = pytest.importorskip("wx")
KORZEN = Path(__file__).parent


@pytest.fixture
def aplikacja():
    app = wx.App(False)
    jezyk = i18n.aktualny_jezyk()
    yield app
    wx.Translations.Set(None)
    wx_napisy._tlumaczenia = None
    i18n.ustaw_jezyk(jezyk)


def test_katalog_mo_czyta_gettext():
    dane = wx_napisy.katalog_mo({"Cancel": "Anuluj", "Elapsed time:": "Upłynęło:"})
    tr = gettext.GNUTranslations(io.BytesIO(dane))
    assert tr.gettext("Cancel") == "Anuluj"
    assert tr.gettext("Elapsed time:") == "Upłynęło:"
    assert tr.gettext("Skip") == "Skip"


@pytest.mark.parametrize("kod, anuluj, uplynelo", [
    ("pl", "Anuluj", "Upłynęło:"),          # wxstd mowi "Zrezygnuj" - nasz katalog wygrywa
    ("is", "Hætta við", "Liðinn tími:"),    # wx nie ma islandzkiego katalogu
    ("en", "Cancel", "Elapsed time:"),
])
def test_wx_tlumaczy_napisy_okna_postepu(aplikacja, tmp_path, kod, anuluj, uplynelo):
    i18n.ustaw_jezyk(kod)
    assert wx_napisy.zainstaluj(kod, str(tmp_path)) is True
    assert wx.GetTranslation("Cancel") == anuluj
    assert wx.GetTranslation("Elapsed time:") == uplynelo
    ramka = wx.Frame(None)
    try:
        dlg = wx.GenericProgressDialog("T", "x", maximum=3, parent=ramka,
                                       style=wx.PD_CAN_ABORT | wx.PD_ELAPSED_TIME)
        etykiety = [c.GetLabel() for c in dlg.GetChildren()]
        dlg.Destroy()
    finally:
        ramka.Destroy()
    assert anuluj in etykiety and uplynelo in etykiety


def test_zapis_katalogu_nie_przepisuje_tej_samej_tresci(tmp_path):
    # Audyt 19.23 A3: druga instancja przepisywala plik czytany przez pierwsza.
    sciezka = tmp_path / "k.mo"
    wx_napisy._zapisz_katalog(str(sciezka), b"abc")
    mtime = sciezka.stat().st_mtime_ns
    wx_napisy._zapisz_katalog(str(sciezka), b"abc")
    assert sciezka.stat().st_mtime_ns == mtime
    wx_napisy._zapisz_katalog(str(sciezka), b"inna")
    assert sciezka.read_bytes() == b"inna"
    assert [p.name for p in tmp_path.iterdir()] == ["k.mo"]       # bez sierot .tmp


def test_jezyk_spoza_tabeli_wx(aplikacja, tmp_path, monkeypatch):
    # Audyt 19.23 A4: galaz bez wx.LanguageInfo wolala nieistniejace SetLanguageStr.
    i18n.ustaw_jezyk("is")
    monkeypatch.setattr(wx.Locale, "FindLanguageInfo", staticmethod(lambda kod: None))
    assert wx_napisy.zainstaluj("is", str(tmp_path)) is True
    assert wx.GetTranslation("Cancel") == "Hætta við"


@pytest.mark.parametrize("numer, oczekiwany_klucz", [
    ("19.23.0-WIP", "app.wersja_rozwojowa"),
    ("19.23.0", "app.wersja"),
])
def test_tytul_okna_nie_nazywa_wip_wydaniem(aplikacja, monkeypatch, numer, oczekiwany_klucz):
    # 19.23 (test uzytkownika): "19.23.0-WIP – Wersja Wydawnicza" przeczylo samo sobie.
    import main
    i18n.ustaw_jezyk("pl")
    monkeypatch.setattr(i18n, "NUMER_WERSJI", numer)
    monkeypatch.setattr(main.MainFrame, "_start_update_check", lambda self: None)
    ramka = main.MainFrame()
    try:
        tytul = ramka.GetTitle()
    finally:
        ramka.Destroy()
    oczekiwany = i18n.t(oczekiwany_klucz, numer_wersji=numer)
    assert oczekiwany in tytul and numer in tytul


def test_kazda_paczka_ma_komplet_kluczy():
    klucze = {k.split(".", 1)[1] for k in wx_napisy.NAPISY_WX.values()}
    paczki = [p for p in (KORZEN / "dictionaries").iterdir() if (p / "gui" / "ui.yaml").exists()]
    assert len(paczki) >= 9
    for paczka in paczki:
        dane = yaml.safe_load((paczka / "gui" / "ui.yaml").read_text(encoding="utf-8"))
        sekcja = dane.get("wx_napisy") or {}
        assert set(sekcja) == klucze, paczka.name
        assert all(isinstance(v, str) and v.strip() for v in sekcja.values()), paczka.name


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
