"""
test_dziennik_diagnostyczny.py — dziennik przebiegu GUI do zgłoszeń (19.23).

W 19.23 źródło „'SetFocus' failed 0x57” szukano trzy razy, bo komunikat wx
szedł tylko na konsolę, której paczka ``--windowed`` nie ma. Testy pilnują
trzech rzeczy: (1) komunikat wx trafia do ``diagnostyka.txt`` bez zmiany
zachowania aplikacji (łańcuch przekazuje dalej), (2) pełna warstwa zapisuje
fokus, kliknięcia i okna modalne tylko po włączeniu, (3) KONTRAKT PRYWATNOŚCI:
ani wartość pola, ani treść komunikatu, ani nazwa pliku czy ścieżka nie
trafiają do pliku. Bez MainLoop; zdarzenia przez ``ProcessEvent``.

Uruchom:  .venv/Scripts/python -m pytest test_dziennik_diagnostyczny.py -q
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

wx = pytest.importorskip("wx")
yaml = pytest.importorskip("yaml")

import dziennik_diagnostyczny as dd  # noqa: E402
import i18n  # noqa: E402

KORZEN = Path(__file__).parent
BS = chr(92)
TAJNE = "Jan Kowalski PESEL 85010112345"
TAJNY_PLIK = "skan_jan_kowalski.pdf"


@pytest.fixture
def aplikacja():
    app = wx.App(False)
    jezyk = i18n.aktualny_jezyk()
    yield app
    i18n.ustaw_jezyk(jezyk)
    for okno in wx.GetTopLevelWindows():
        okno.Destroy()
    app.ProcessPendingEvents()


class _CichyCel(wx.Log):
    """Poprzedni cel wx.Log bez okien.

    Domyślny ``wxLogGui`` i ``wx.LogBuffer`` przy ``Flush`` pokazują na
    Windows PRAWDZIWE okno komunikatu (zmierzone: test stał 3,5–7,4 s,
    faulthandler zgłaszał RPC_E_CANTCALLOUT_ININPUTSYNCCALL). W aplikacji to
    zamierzone — łańcuch nie zmienia zachowania — ale test potrzebuje ciszy.
    """

    def __init__(self):
        super().__init__()
        self.zebrane = []

    def DoLogRecord(self, level, msg, info):  # noqa: N802
        self.zebrane.append(msg)


@pytest.fixture
def cichy_cel(aplikacja):
    cel = _CichyCel()
    poprzedni = wx.Log.SetActiveTarget(cel)
    yield cel
    wx.Log.SetActiveTarget(poprzedni)
    _zachowane.append(cel)


_zachowane = []   # cele wx.Log żyją do końca procesu (patrz dd.odinstaluj)


@pytest.fixture
def dziennik(cichy_cel, tmp_path, monkeypatch):
    """Zainstalowany dziennik z plikiem w katalogu tymczasowym.

    ``wx.MessageBox`` podmieniony PRZED instalacją — owinięcie bierze atrapę,
    a prawdziwe okno modalne nie zawiesi testu. Zdejmowanie w odwrotnej
    kolejności: najpierw ``odinstaluj`` (przywraca atrapę), potem monkeypatch.
    """
    plik = tmp_path / "diagnostyka.txt"
    monkeypatch.setattr(dd, "_sciezka_nadpisana", str(plik))
    monkeypatch.setattr(wx, "MessageBox", lambda tresc, *_a, **_k: wx.OK)
    dd.zainstaluj()
    yield plik
    dd.odinstaluj()
    assert wx.Log.GetActiveTarget() is cichy_cel


def _tresc(plik: Path) -> str:
    return plik.read_text(encoding="utf-8") if plik.exists() else ""


def _ramka_z_panelem():
    class PanelTestowy(wx.Panel):
        def __init__(self, rodzic):
            super().__init__(rodzic)
            self.btn_wczytaj = wx.Button(self, label="Wczytaj")
            self.pole_statusu = wx.TextCtrl(self, value=TAJNE)
            # Jak Poliglota: nazwa dostępności = treść statusu z nazwą pliku.
            self.pole_statusu.SetName("wczytano " + TAJNY_PLIK)

    ramka = wx.Frame(None, title="Ramka testowa")
    panel = PanelTestowy(ramka)
    ramka.Show()
    return ramka, panel


def _wyslij(okno, typ, klasa=wx.CommandEvent):
    zdarzenie = klasa(typ, okno.GetId())
    zdarzenie.SetEventObject(okno)
    okno.GetEventHandler().ProcessEvent(zdarzenie)


def _bez_danych(tekst: str) -> None:
    assert TAJNE not in tekst
    assert TAJNY_PLIK not in tekst
    assert "Kowalski" not in tekst


# --- warstwa lekka -----------------------------------------------------------

def test_setfocus_na_wylaczonej_kontrolce_trafia_do_pliku(dziennik):
    ramka, panel = _ramka_z_panelem()
    panel.btn_wczytaj.Disable()
    panel.btn_wczytaj.SetFocus()       # wx: "'SetFocus' failed with error 0x57"
    tresc = _tresc(dziennik)
    assert dd.MARKER in tresc
    assert "wx.DEBUG (SetFocus)" in tresc and "0x00000057" in tresc
    # Pozycja w źródłach wx zostaje (wx ≤4.3: względna, 4.4: skrócony ogon).
    assert "window.cpp" in tresc


def test_lancuch_przekazuje_komunikat_poprzedniemu_celowi(dziennik, cichy_cel):
    # Bez przekazania `wx.LogMessage` przestałby pokazywać okno (wxLogGui).
    wx.LogWarning("ostrzezenie testowe")
    wx.Log.FlushActive()
    assert cichy_cel.zebrane == ["ostrzezenie testowe"]
    assert "wx.WARN ostrzezenie testowe" in _tresc(dziennik)
    # Przywrócenie poprzedniego celu sprawdza fixture po `odinstaluj`.


def test_sesja_bez_komunikatow_nie_tworzy_pliku(dziennik):
    _ramka_z_panelem()
    assert not dziennik.exists()


def test_komunikat_wx_ze_sciezka_traci_sciezke(dziennik):
    sciezka = "C:" + BS + "Users" + BS + "jan" + BS + TAJNY_PLIK
    wx.LogError("cannot open file '" + sciezka + "'")
    tresc = _tresc(dziennik)
    assert "wx.ERROR cannot open file '<path>'" in tresc
    _bez_danych(tresc)


@pytest.mark.parametrize("sciezka", [
    "C:" + BS + "Users" + BS + "jan" + BS + TAJNY_PLIK,
    "D:/Dokumenty/" + TAJNY_PLIK,
    BS * 2 + "serwer" + BS + "udzial" + BS + TAJNY_PLIK,
    "/home/jan/" + TAJNY_PLIK,
    "/Users/jan/" + TAJNY_PLIK,
])
def test_oczysc_usuwa_sciezki_bezwzgledne(sciezka):
    wynik = dd.oczysc("plik " + sciezka)
    assert wynik == "plik <path>"


def test_oczysc_zostawia_wzgledna_pozycje_w_zrodlach_wx():
    pozycja = ".." + BS + ".." + BS + "src" + BS + "msw" + BS + "window.cpp(557)"
    assert dd.oczysc(pozycja + ": 'SetFocus' failed") == pozycja + ": 'SetFocus' failed"
    assert dd.oczysc("a\nb") == "a b"


def test_oczysc_skraca_bezwzgledna_pozycje_w_zrodlach_wx():
    # wxPython 4.4 (CMake): `__FILE__` z maszyny budującej koło (zmierzone).
    ogon = "src" + BS + "msw" + BS + "window.cpp(557): 'SetFocus' failed"
    przed = "D:" + BS + BS.join(["a", "Phoenix", "ext", "wxWidgets"]) + BS
    assert dd.oczysc(przed + ogon) == ogon
    # Ścieżka użytkownika nie przechodzi tą furtką: ani w dalszej części
    # komunikatu, ani jako plik w katalogu o tej samej nazwie.
    prywatna = "C:" + BS + BS.join(["Users", "jan", "wxWidgets", "src", TAJNY_PLIK])
    assert dd.oczysc(prywatna) == "<path>"
    assert dd.oczysc(przed + ogon + ": " + prywatna) == ogon + ": <path>"


def test_oczysc_przycina():
    assert len(dd.oczysc("x" * 1000)) == 300


# --- warstwa pełna -----------------------------------------------------------

def test_wylaczona_warstwa_pelna_nie_pisze_nic(dziennik):
    ramka, panel = _ramka_z_panelem()
    _wyslij(panel.btn_wczytaj, wx.wxEVT_BUTTON)
    _wyslij(panel.pole_statusu, wx.wxEVT_SET_FOCUS, wx.FocusEvent)
    dd.krok("krok_testowy", n=1)
    dd.sledz(lambda: None)()
    wx.MessageBox(TAJNE, "Tytuł")
    assert not dziennik.exists()


def test_fokus_i_klik_z_polem_z_kodu_bez_wartosci_ani_nazwy(dziennik):
    ramka, panel = _ramka_z_panelem()
    dd.ustaw_pelny(True)
    panel.pole_statusu.Disable()
    _wyslij(panel.btn_wczytaj, wx.wxEVT_BUTTON)
    _wyslij(panel.pole_statusu, wx.wxEVT_SET_FOCUS, wx.FocusEvent)
    tresc = _tresc(dziennik)
    assert "full trace ON" in tresc
    assert "CLICK Button field=PanelTestowy.btn_wczytaj" in tresc
    assert "label=«Wczytaj»" in tresc
    assert "FOCUS TextCtrl field=PanelTestowy.pole_statusu" in tresc
    assert "DISABLED" in tresc and "in=Frame" in tresc
    # Nazwa dostępności (z nazwą pliku) i wartość pola — nigdy.
    _bez_danych(tresc)


def test_przycisk_z_tresci_bez_etykiety(dziennik):
    # Audyt 19.23: wybory opowieści (`gui_opowiesci`) i opcje burzy
    # (`gui_rezyser`) to przyciski z treści modelu, budowane w pętli — bez pola
    # i bez standardowego id. Ich etykieta to historia użytkownika.
    ramka, panel = _ramka_z_panelem()
    wybor = wx.Button(panel, label="2. " + TAJNE)
    zamknij = wx.Button(panel, wx.ID_CLOSE, label="Zamknij")
    dd.ustaw_pelny(True)
    _wyslij(wybor, wx.wxEVT_BUTTON)
    _wyslij(zamknij, wx.wxEVT_BUTTON)
    tresc = _tresc(dziennik)
    assert "CLICK Button id=" in tresc
    assert "label=«Zamknij»" in tresc              # standardowe id — tekst interfejsu
    _bez_danych(tresc)


def test_odinstaluj_nie_psuje_sterty_przy_wyjsciu(tmp_path):
    # Audyt 19.23: po `odinstaluj` Python i destruktor wxLogChain zwalniały ten
    # sam cel — proces kończył się 0xc0000374 mimo „27 passed”.
    skrypt = tmp_path / "wyjscie.py"
    skrypt.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "import wx\n"
        "import dziennik_diagnostyczny as dd\n"
        "app = wx.App(False)\n"
        f"dd._sciezka_nadpisana = {str(tmp_path / 'd.txt')!r}\n"
        "dd.zainstaluj()\n"
        "dd.ustaw_pelny(True, zapisz_zmiane=False)\n"
        "dd.odinstaluj()\n",
        encoding="utf-8")
    wynik = subprocess.run([sys.executable, str(skrypt)], capture_output=True, timeout=60)
    assert wynik.returncode == 0, (hex(wynik.returncode & 0xFFFFFFFF), wynik.stderr[-500:])


def test_wylaczenie_zdejmuje_filtr(dziennik):
    ramka, panel = _ramka_z_panelem()
    dd.ustaw_pelny(True)
    dd.ustaw_pelny(False)
    przed = _tresc(dziennik)
    assert "full trace OFF" in przed
    _wyslij(panel.btn_wczytaj, wx.wxEVT_BUTTON)
    assert _tresc(dziennik) == przed


def test_message_box_zapisuje_tytul_bez_tresci(dziennik):
    dd.ustaw_pelny(True)
    assert wx.MessageBox("Wczytano " + TAJNY_PLIK + ": " + TAJNE, "Plik wczytany") == wx.OK
    tresc = _tresc(dziennik)
    assert "MSGBOX+ title=«Plik wczytany»" in tresc
    assert "MSGBOX- result=" in tresc
    _bez_danych(tresc)


def test_show_modal_kazdej_klasy_dialogu_jest_owiniete(dziennik):
    # Łatka na wx.Dialog nie obejmuje wx.MessageDialog (własne ShowModal).
    for klasa in (wx.Dialog, wx.MessageDialog, wx.FileDialog, wx.TextEntryDialog,
                  wx.SingleChoiceDialog, wx.DirDialog):
        assert (klasa, "ShowModal") in dd._oryginaly, klasa.__name__
    assert wx.ProgressDialog is not dd._oryginaly[(wx, "ProgressDialog")]


def test_show_modal_zapisuje_otwarcie_zamkniecie_i_fokus_po(dziennik, aplikacja):
    ramka, panel = _ramka_z_panelem()
    dd.ustaw_pelny(True)
    dlg = wx.Dialog(ramka, title="Okno testowe")
    wx.TextCtrl(dlg, value=TAJNE)
    wx.CallAfter(dlg.EndModal, wx.ID_OK)
    assert dlg.ShowModal() == wx.ID_OK
    dlg.Destroy()
    aplikacja.ProcessPendingEvents()
    tresc = _tresc(dziennik)
    assert "MODAL+ Dialog id=" in tresc and "title=«Okno testowe»" in tresc
    assert f"MODAL- Dialog result={wx.ID_OK} focus:" in tresc
    assert "MODAL.after Dialog focus:" in tresc
    _bez_danych(tresc)


def test_odroczony_wpis_po_zamknieciu_milczy_po_wylaczeniu(dziennik, aplikacja):
    # Zmierzone 2026-12-04: CallAfter z MODAL.after przychodził po zdjęciu
    # dziennika i pisał do prawdziwego diagnostyka.txt w repo.
    dd.ustaw_pelny(True)
    dd._odloz_po_zamknieciu("Dialog")
    dd.ustaw_pelny(False)
    aplikacja.ProcessPendingEvents()
    assert "MODAL.after" not in _tresc(dziennik)


def test_fokus_mowi_czy_okno_glowne_jest_zablokowane(dziennik):
    # Wszystkie cztery źródła 0x57 z 19.23: fokus oddany nad zablokowaną ramką.
    ramka, panel = _ramka_z_panelem()
    wx.GetApp().SetTopWindow(ramka)
    assert dd.fokus().endswith("; main=enabled")
    ramka.Disable()
    assert dd.fokus().endswith("; main=DISABLED")


def test_krok_przyjmuje_tylko_liczby(dziennik):
    dd.ustaw_pelny(True)
    dd.krok("wczytanie", plik=TAJNY_PLIK, prob=3, ramka_aktywna=True)
    tresc = _tresc(dziennik)
    assert "STEP wczytanie plik=<str> prob=3 ramka_aktywna=True" in tresc
    _bez_danych(tresc)


def test_sledz_zapisuje_wejscie_i_wyjscie_bez_argumentow(dziennik):
    dd.ustaw_pelny(True)

    @dd.sledz
    def wczytaj(nazwa_pliku):
        return len(nazwa_pliku)

    @dd.sledz
    def padnij(nazwa_pliku):
        raise ValueError(nazwa_pliku)

    assert wczytaj(TAJNY_PLIK) == len(TAJNY_PLIK)
    with pytest.raises(ValueError):
        padnij(TAJNY_PLIK)
    tresc = _tresc(dziennik)
    assert "> test_sledz_zapisuje_wejscie_i_wyjscie_bez_argumentow.<locals>.wczytaj focus:" in tresc
    assert "<locals>.wczytaj " in tresc and " ms focus:" in tresc
    assert "<! test_sledz_zapisuje_wejscie_i_wyjscie_bez_argumentow.<locals>.padnij exception ValueError" in tresc
    _bez_danych(tresc)


def test_podmieniony_cel_wx_log_zostawia_jedna_linie(dziennik):
    # Lekcja z ATA: rejestrator podmieniony po cichu daje fałszywe „czysto”.
    ramka, panel = _ramka_z_panelem()
    dd.ustaw_pelny(True)
    lancuch = wx.Log.SetActiveTarget(wx.LogBuffer())
    try:
        _wyslij(panel.pole_statusu, wx.wxEVT_SET_FOCUS, wx.FocusEvent)
        _wyslij(panel.btn_wczytaj, wx.wxEVT_SET_FOCUS, wx.FocusEvent)
    finally:
        wx.Log.SetActiveTarget(lancuch)
    assert _tresc(dziennik).count("target replaced") == 1


def test_crash_zostawia_odsylacz_z_nazwa_typu(dziennik):
    dd.odnotuj_crash("ZeroDivisionError")
    assert "CRASH ZeroDivisionError — details in error_log.txt" in _tresc(dziennik)


def test_przekroczony_limit_zostawia_mlodsza_polowe(dziennik, monkeypatch):
    monkeypatch.setattr(dd, "LIMIT_BAJTOW", 2000)
    dziennik.write_text("".join(f"stara linia {i:04d}\n" for i in range(300)), encoding="utf-8")
    dd.zapisz("TEST", "nowa linia")
    tresc = _tresc(dziennik)
    assert len(tresc.encode("utf-8")) < 2000
    assert tresc.startswith("[… older entries trimmed")
    assert "stara linia 0299" in tresc and "stara linia 0000" not in tresc
    assert tresc.rstrip().endswith("TEST nowa linia")


# --- integracja z oknem głównym -------------------------------------------------

def test_menu_pomoc_ma_przelacznik_w_stanie_dziennika(dziennik, monkeypatch):
    import main
    i18n.ustaw_jezyk("pl")
    monkeypatch.setattr(main.MainFrame, "_start_update_check", lambda self: None)
    dd.ustaw_pelny(True, zapisz_zmiane=False)
    ramka = main.MainFrame()
    try:
        pozycja = ramka.GetMenuBar().FindItemById(main.ID_DZIENNIK_DIAG)
        assert pozycja.IsCheckable() and pozycja.IsChecked()
        assert ramka.GetMenuBar().FindItemById(main.ID_DZIENNIK_POKAZ) is not None
    finally:
        ramka.Destroy()


def test_pokaz_plik_bez_dziennika_mowi_jak_go_zebrac(dziennik, monkeypatch):
    import main
    i18n.ustaw_jezyk("pl")
    komunikaty = []
    monkeypatch.setattr(wx, "MessageBox", lambda tresc, *_a, **_k: komunikaty.append(tresc) or wx.OK)
    monkeypatch.setattr(main.MainFrame, "_start_update_check", lambda self: None)
    ramka = main.MainFrame()
    try:
        ramka._on_dziennik_pokaz(None)
    finally:
        ramka.Destroy()
    assert komunikaty == [i18n.t("main.dziennik.pusty")]


def test_przelacznik_zapamietuje_wybor(dziennik, monkeypatch):
    zapisane = {}
    monkeypatch.setattr(dd, "zapisz_ustawienie", lambda _cfg, wlacz: zapisane.update(w=wlacz))
    import main
    i18n.ustaw_jezyk("pl")
    monkeypatch.setattr(main.MainFrame, "_start_update_check", lambda self: None)
    ramka = main.MainFrame()
    try:
        zdarzenie = wx.CommandEvent(wx.wxEVT_MENU, main.ID_DZIENNIK_DIAG)
        zdarzenie.SetInt(1)
        ramka._on_dziennik_diag(zdarzenie)
        assert dd.pelny() and zapisane == {"w": True}
        zdarzenie.SetInt(0)
        ramka._on_dziennik_diag(zdarzenie)
        assert not dd.pelny() and zapisane == {"w": False}
    finally:
        ramka.Destroy()


def test_kazda_paczka_ma_klucze_dziennika():
    paczki = [p for p in (KORZEN / "dictionaries").iterdir() if (p / "gui" / "ui.yaml").exists()]
    assert len(paczki) >= 9
    for paczka in paczki:
        main_sekcja = yaml.safe_load((paczka / "gui" / "ui.yaml").read_text(encoding="utf-8"))["main"]
        for klucz in ("dziennik_diag", "dziennik_pokaz"):
            assert "&" in main_sekcja["menu"][klucz], (paczka.name, klucz)
            assert main_sekcja["menu_status"][klucz].strip(), (paczka.name, klucz)
        assert set(main_sekcja["dziennik"]) == {"tytul", "wlaczony", "pusty", "blad_folderu"}, paczka.name
        assert "diagnostyka.txt" in main_sekcja["dziennik"]["wlaczony"], paczka.name
        assert "{sciezka}" in main_sekcja["dziennik"]["blad_folderu"], paczka.name


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
