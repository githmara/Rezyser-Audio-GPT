"""
test_poliglota_skany.py — Poliglota: wczytanie PDF-a ze stronami-skanami (v19.14).

Prawdziwy `PoliglotaPanel` bez `MainLoop` (wzorzec z CLAUDE.md): dialogi,
wątek i `wx.CallAfter` podmienione na synchroniczne atrapy, model na atrapę
`core_skany.odczytaj_strony`. Kontrakty:
  1. zgoda → wynik `.html` ze stroną-skanem na swoim miejscu + podsumowanie;
  2. „Pomiń" → dzisiejsza ścieżka `.txt`, ani jednego wywołania modelu;
  3. provider bez odczytu (`openai_compat`, brak klucza) → BEZ pytania
     o zgodę, a informacja mówi, dlaczego odczytu nie ma;
  4. PDF w całości zeskanowany dostaje tę samą ofertę;
  5. nieoczekiwany błąd wątku → komunikat + sam tekst warstwy (zero ciszy);
  6. drugi „Wczytaj" w trakcie odczytu nic nie startuje;
  7. „Anuluj" w oknie postępu ustawia przerwanie dla następnej strony.

Uruchom:  .venv/Scripts/python -m pytest test_poliglota_skany.py -q
Albo jako skrypt (deleguje do pytesta): .venv/Scripts/python test_poliglota_skany.py
"""

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

wx = pytest.importorskip("wx")

import core_llm as cl  # noqa: E402
import core_skany as cs  # noqa: E402
import i18n  # noqa: E402
from test_core_pdf import _zbuduj_pdf  # noqa: E402


class _Zapis:
    def __init__(self):
        self.zgody: list[str] = []
        self.komunikaty: list[str] = []
        self.dlugie: list[tuple[str, str]] = []
        self.odczyty: list[tuple] = []
        self.odpowiedz_zgody = wx.ID_YES
        self.postep_dalej = True


@pytest.fixture
def srodowisko(monkeypatch):
    import gui_diagnostyka as gd
    import gui_poliglota as gp

    zapis = _Zapis()
    app = wx.App(False)
    jezyk_przed = i18n.aktualny_jezyk()
    i18n.ustaw_jezyk("pl")

    class Dialog:
        def __init__(self, _rodzic, tresc, *_a, **_k):
            zapis.zgody.append(tresc)

        def SetYesNoLabels(self, *_a):
            return True

        def ShowModal(self):
            return zapis.odpowiedz_zgody

        def Destroy(self):
            pass

    class Postep:
        def __init__(self, *_a, **_k):
            pass

        def Update(self, *_a):
            return zapis.postep_dalej, False

        def WasCancelled(self):
            return not zapis.postep_dalej

        def Destroy(self):
            pass

        def __bool__(self):
            return True

    class WatekSynchroniczny:
        def __init__(self, target, args=(), daemon=None):
            self._cel, self._args = target, args

        def start(self):
            self._cel(*self._args)

        def is_alive(self):
            return False

    monkeypatch.setattr(wx, "MessageBox", lambda tresc, *a, **k: zapis.komunikaty.append(tresc))
    monkeypatch.setattr(wx, "MessageDialog", Dialog)
    monkeypatch.setattr(wx, "ProgressDialog", Postep)
    monkeypatch.setattr(wx, "CallAfter", lambda f, *a, **k: f(*a, **k))
    monkeypatch.setattr(gp.threading, "Thread", WatekSynchroniczny)
    import gui_wczytanie_pdf as gwp      # 19.15: wczytanie PDF-a też w wątku
    monkeypatch.setattr(gwp.threading, "Thread", WatekSynchroniczny)
    monkeypatch.setattr(gd, "pokaz_tekst", lambda _r, tytul, tresc: zapis.dlugie.append((tytul, tresc)))
    monkeypatch.setattr(gd, "pokaz_raport_raz", lambda _r: None)

    def odczytaj(klient, sciezka, akapity_stron, strony, **_kw):
        zapis.odczyty.append((sciezka, akapity_stron, strony))
        return [cs.WynikStrony(n, cs.STATUS_OK, f"**Imię:** [[ILLEGIBLE]] strona {n}",
                               znaczniki={"ILLEGIBLE": 1}) for n in strony], None

    monkeypatch.setattr(cs, "odczytaj_strony", odczytaj)
    # Konstruktor panelu (`_init_api`) wczytywal PRAWDZIWY `golden_key.env` do
    # `os.environ` na reszte zestawu (bramka higieny, 2026-11-16). Klienta
    # i tak podstawiamy nizej.
    monkeypatch.setattr(gp, "load_dotenv", lambda *_a, **_k: False)

    ramka = wx.Frame(None)
    panel = gp.PoliglotaPanel(ramka)
    panel._client = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None)
    panel._api_dostepne = True
    try:
        yield panel, zapis
    finally:
        ramka.Destroy()
        app.Destroy()
        i18n.ustaw_jezyk(jezyk_przed)


def _wczytaj(panel, sciezka):
    panel._txt_file.SetValue(str(sciezka))
    panel._on_load(None)


def _mieszany(tmp_path):
    p = tmp_path / "mieszany.pdf"
    _zbuduj_pdf(p, [[("Wstep dokumentu.", 72, 700)], [], [("Koniec dokumentu.", 72, 700)]])
    return p


def test_zgoda_daje_html_ze_skanem_na_swoim_miejscu(srodowisko, tmp_path):
    panel, zapis = srodowisko
    _wczytaj(panel, _mieszany(tmp_path))
    assert len(zapis.zgody) == 1 and "2" in zapis.zgody[0]
    assert "Anthropic (api.anthropic.com)" in zapis.zgody[0]
    assert "około 1 (w centach amerykańskich)" in zapis.zgody[0]
    assert "USD" not in zapis.zgody[0]
    assert [o[2] for o in zapis.odczyty] == [[2]]
    assert panel._file_ext == ".html"
    tresc = panel._file_content
    assert tresc.index("Wstep dokumentu.") < tresc.index("strona 2") \
        < tresc.index("Koniec dokumentu.")
    assert "[nieczytelne]" in tresc and "[[ILLEGIBLE]]" not in tresc
    assert len(zapis.dlugie) == 1
    tytul, podsumowanie = zapis.dlugie[0]
    assert "Odczytano z obrazu stron: 1 z 1" in podsumowanie
    assert "nieczytelnych albo zamazanych: 1" in podsumowanie
    assert not panel._btn_load.IsEnabled()        # plik wczytany — jak dotąd


def test_pomin_zostawia_sciezke_txt_bez_modelu(srodowisko, tmp_path):
    panel, zapis = srodowisko
    zapis.odpowiedz_zgody = wx.ID_NO
    _wczytaj(panel, _mieszany(tmp_path))
    assert zapis.odczyty == []
    assert panel._file_ext == ".txt"
    assert panel._file_content == "Wstep dokumentu.\n\nKoniec dokumentu."
    assert any("ich treści nie będzie w wyniku: 2" in k for k in zapis.komunikaty)


@pytest.mark.parametrize("klient, fraza", [
    (cl.KlientLLM(cl.PROVIDER_OPENAI_COMPAT, None, model_override="x"), "openai_compat"),
    (None, "wymaga klucza API"),
])
def test_bez_odczytu_bez_pytania_ale_z_powodem(srodowisko, tmp_path, klient, fraza):
    panel, zapis = srodowisko
    panel._client = klient
    _wczytaj(panel, _mieszany(tmp_path))
    assert zapis.zgody == [] and zapis.odczyty == []
    assert any(fraza in k for k in zapis.komunikaty), zapis.komunikaty


def test_pdf_w_calosci_skanem_dostaje_oferte(srodowisko, tmp_path):
    panel, zapis = srodowisko
    p = tmp_path / "skan.pdf"
    _zbuduj_pdf(p, [[], []])
    _wczytaj(panel, p)
    assert zapis.odczyty[0][1:] == ([[], []], [1, 2])
    assert panel._file_ext == ".html" and "strona 2" in panel._file_content


def test_pdf_w_calosci_skanem_bez_zgody_mowi_jak_dotad(srodowisko, tmp_path):
    panel, zapis = srodowisko
    zapis.odpowiedz_zgody = wx.ID_NO
    p = tmp_path / "skan.pdf"
    _zbuduj_pdf(p, [[], []])
    _wczytaj(panel, p)
    assert panel._file_content == "" and panel._file_ext == ""
    assert len(zapis.komunikaty) == 1


def test_blad_watku_mowi_i_wczytuje_sam_tekst(srodowisko, tmp_path, monkeypatch):
    panel, zapis = srodowisko

    def pada(*_a, **_k):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(cs, "odczytaj_strony", pada)
    monkeypatch.setattr("bledy_ai.zapisz_diagnostyke", lambda *_a, **_k: None)
    _wczytaj(panel, _mieszany(tmp_path))
    assert zapis.dlugie[0][0] == "Odczyt stron-skanów nie powiódł się"
    assert "simulated failure" in zapis.dlugie[0][1]
    assert panel._file_ext == ".txt" and "Koniec dokumentu." in panel._file_content


def test_drugi_wczytaj_w_trakcie_odczytu_nic_nie_startuje(srodowisko, tmp_path):
    panel, zapis = srodowisko

    class Zywy:
        def is_alive(self):
            return True

    panel._worker_thread = Zywy()
    _wczytaj(panel, _mieszany(tmp_path))
    # 19.15: odmowa z komunikatem („Przetwarzanie jest już w toku”), nie cisza.
    assert zapis.zgody == [] and panel._file_content == ""
    assert zapis.komunikaty == ["Przetwarzanie jest już w toku. Poczekaj na zakończenie."]


def test_nic_nie_odczytano_to_nie_sukces_tylko_sam_tekst(srodowisko, tmp_path, monkeypatch):
    # Audyt 19.14: 401 na pierwszej stronie dawało plik z samymi akapitami
    # błędów „wczytany" komunikatem o sukcesie.
    panel, zapis = srodowisko
    monkeypatch.setattr(cs, "odczytaj_strony", lambda _k, _s, _a, strony, **_kw: (
        [cs.WynikStrony(n, cs.STATUS_BLAD, powod="p", szczegol="AuthenticationError: 401")
         for n in strony], None))
    _wczytaj(panel, _mieszany(tmp_path))
    assert panel._file_ext == ".txt"
    assert panel._file_content == "Wstep dokumentu.\n\nKoniec dokumentu."
    assert "Odczytano z obrazu stron: 0 z 1" in zapis.dlugie[0][1]
    assert "AuthenticationError: 401" in zapis.dlugie[0][1]


def test_detekcja_jezyka_z_tresci_bez_akapitow_pochodzenia(srodowisko, tmp_path, monkeypatch):
    # Audyt 19.14: polskie akapity pochodzenia przestawiały wykryty język
    # krótkiego angielskiego formularza na `pl`.
    import core_poliglota
    panel, zapis = srodowisko
    widziane = []
    monkeypatch.setattr(core_poliglota, "wykryj_jezyk_zrodlowy",
                        lambda tekst, **_kw: widziane.append(tekst) or "pl")
    panel._combo_jezyk.SetSelection(0)
    _wczytaj(panel, _mieszany(tmp_path))
    assert widziane and "odczytany z obrazu" not in widziane[0]
    assert "strona 2" in widziane[0] and "[[ILLEGIBLE]]" not in widziane[0]
    panel._on_clear(None)
    assert panel._tekst_detekcji == ""


# --- 19.15: strony ze zniekształconą warstwą tekstu (urwana mapa ToUnicode) ---

def _ze_znieksztalcona(tmp_path, *, dobre=True):
    """Strona dobra – zniekształcona – dobra (albo sama zniekształcona)."""
    from test_core_pdf import _pdf_cid, _scal_pdf
    zla, dobra, cala = tmp_path / "zla.pdf", tmp_path / "dobra.pdf", tmp_path / "slownik.pdf"
    _pdf_cid(zla, [("Утверждено к печати Ученым советом", 700)])
    if not dobre:
        return zla
    _zbuduj_pdf(dobra, [[("Wstep dokumentu.", 72, 700)]])
    _scal_pdf(cala, dobra, zla, dobra)
    return cala


def test_strona_znieksztalcona_dostaje_oferte_odczytu(srodowisko, tmp_path):
    panel, zapis = srodowisko
    _wczytaj(panel, _ze_znieksztalcona(tmp_path))
    assert len(zapis.zgody) == 1
    zgoda = zapis.zgody[0]
    assert "ze zniekształconym tekstem" in zgoda and ": 2" in zgoda
    assert "bez warstwy tekstu" not in zgoda          # skanów tu nie ma
    assert "około 1 (w centach amerykańskich)" in zgoda
    assert [o[2] for o in zapis.odczyty] == [[2]]
    # Odczyt ZASTĘPUJE śmieci strony 2, a nie dokleja się obok nich.
    assert panel._file_ext == ".html"
    assert "ɍɬɜɟɪɠɞɟɧɨ" not in panel._file_content and "strona 2" in panel._file_content


def test_pomin_ostrzega_a_lingua_nie_widzi_smieci(srodowisko, tmp_path, monkeypatch):
    import core_poliglota
    panel, zapis = srodowisko
    zapis.odpowiedz_zgody = wx.ID_NO
    widziane = []
    monkeypatch.setattr(core_poliglota, "wykryj_jezyk_zrodlowy",
                        lambda tekst, **_kw: widziane.append(tekst) or "pl")
    panel._combo_jezyk.SetSelection(0)
    _wczytaj(panel, _ze_znieksztalcona(tmp_path))
    assert zapis.odczyty == []
    assert "ɍɬɜɟɪɠɞɟɧɨ" in panel._file_content         # zostaje — ale nie po cichu
    assert any("tekst zapisany w PDF-ie jest zniekształcony" in k and ": 2." in k
               for k in zapis.komunikaty), zapis.komunikaty
    assert widziane and all("ɍ" not in w for w in widziane)


def test_caly_pdf_znieksztalcony_bez_detekcji_z_komunikatem(srodowisko, tmp_path, monkeypatch):
    # Słownik rosyjski: lingua na literach IPA zgadywała `de`. Bez dobrego
    # tekstu detekcji NIE MA — i to mówimy, zamiast przełączyć język po cichu.
    import core_poliglota
    panel, zapis = srodowisko
    zapis.odpowiedz_zgody = wx.ID_NO
    wywolania = []
    monkeypatch.setattr(core_poliglota, "wykryj_jezyk_zrodlowy",
                        lambda tekst, **_kw: wywolania.append(tekst) or "de")
    panel._combo_jezyk.SetSelection(0)
    jezyk_przed = panel._jezyk_aktywny
    _wczytaj(panel, _ze_znieksztalcona(tmp_path, dobre=False))
    assert wywolania == []
    assert panel._jezyk_aktywny == jezyk_przed
    assert any("Języka dokumentu nie wykryto" in k for k in zapis.komunikaty)
    # Powrót combo na „Wykryj automatycznie" też nie pyta lingua o śmieci.
    panel._on_jezyk_pipeline_change(None)
    panel._maybe_ostrzez_o_jezyku_zrodla()
    assert wywolania == []
    panel._on_clear(None)
    assert panel._bez_detekcji is False


def test_strona_naprawiona_z_fontu_bez_oferty_ale_z_informacja(srodowisko, tmp_path,
                                                                monkeypatch):
    # Etap 2: font osadzony zna swoje glify — tekst wraca bez płatnego
    # odczytu, a słuchacz dostaje zdanie, że litery odtworzono.
    import core_poliglota
    from test_core_pdf import _pdf_osadzony
    panel, zapis = srodowisko
    widziane = []
    monkeypatch.setattr(core_poliglota, "wykryj_jezyk_zrodlowy",
                        lambda tekst, **_kw: widziane.append(tekst) or "ru")
    panel._combo_jezyk.SetSelection(0)
    p = tmp_path / "osadzony.pdf"
    _pdf_osadzony(p)
    _wczytaj(panel, p)
    assert zapis.zgody == [] and zapis.odczyty == []
    assert panel._file_ext == ".txt" and "Утве" in panel._file_content
    assert any("odtworzył litery z czcionki osadzonej w pliku: 1." in k
               for k in zapis.komunikaty), zapis.komunikaty
    assert widziane and "Утве" in widziane[0]


def test_mojibake_przekodowany_z_informacja(srodowisko, tmp_path):
    # Etap 4: strona w złej stronie kodowej wraca jako cyrylica, bez oferty
    # odczytu obrazu, a słuchacz dostaje zdanie, co program zrobił.
    panel, zapis = srodowisko
    p = tmp_path / "mojibake.pdf"
    _zbuduj_pdf(p, [[("Ïîâåñòü î Ãîðå-Çëî÷àñòèè. Áèáëèîòåêà ëèòåðàòóðû Äðåâíåé Ðóñè.",
                      72, 700)]])
    _wczytaj(panel, p)
    assert zapis.zgody == [] and "Повесть о Горе-Злочастии" in panel._file_content
    assert any("przekodował (latin-1>cp1251): 1." in k for k in zapis.komunikaty), \
        zapis.komunikaty


class _AtrapaPostepu:
    """Okno postępu bez blokady ramki: `Update` i `Destroy` bez skutków."""

    def __init__(self, *_a, **_k):
        pass

    def Update(self, *_a):
        return True, False

    def Destroy(self):
        pass


def test_konwerter_pyta_przed_zapisem_smieci(tmp_path, monkeypatch):
    # Konwerter nie ma odczytu obrazu: mówi, które strony są zniekształcone,
    # i domyślnie NIE konwertuje (dotąd: .docx z IPA i dialog „Sukces”).
    import gui_konwerter as gk
    app = wx.App(False)
    jezyk_przed = i18n.aktualny_jezyk()
    i18n.ustaw_jezyk("pl")
    pytania = []
    monkeypatch.setattr(wx, "MessageBox",
                        lambda tresc, _t="", styl=0, *_a, **_k: pytania.append((tresc, styl)) or wx.NO)
    zapisy = []
    monkeypatch.setattr(gk.docx.document.Document, "save", lambda self, p: zapisy.append(p))
    # 19.23: prawdziwe okno postępu blokuje ramkę do odroczonego `Destroy()`,
    # a wynik wczytania czeka na zdjęcie blokady (timer, którego bez MainLoop
    # nikt nie obsłuży). Test dotyczy pytania Konwertera, nie okna postępu.
    monkeypatch.setattr(wx, "ProgressDialog", _AtrapaPostepu)
    ramka = wx.Frame(None)
    try:
        panel = gk.KonwerterPanel(ramka)
        panel._txt_file.SetValue(str(_ze_znieksztalcona(tmp_path)))
        panel._on_build(None)
        # 19.15: PDF czytany w wątku — czekamy na niego i oddajemy CallAfter.
        panel._worker_thread.join(30)
        app.ProcessPendingEvents()
    finally:
        ramka.Destroy()
        app.Destroy()
        i18n.ustaw_jezyk(jezyk_przed)
    assert len(pytania) == 1
    tresc, styl = pytania[0]
    assert "tekst 1 z 3 stron jest zniekształcony: 2." in tresc
    assert styl & wx.YES_NO and styl & wx.NO_DEFAULT
    assert zapisy == []


def test_timer_anulowania_czyta_dialog_w_trakcie_strony(srodowisko):
    # Audyt 19.14 [WYSOKA]: „Anuluj" czytane tylko w `Update()` na starcie
    # strony przepuszczało następną stronę. Timer odpytuje `WasCancelled`.
    panel, zapis = srodowisko
    panel._postep_skanow = wx.ProgressDialog("t", "m")
    panel._anuluj_skany.clear()
    panel._skany_sprawdz_anulowanie(None)
    assert not panel._anuluj_skany.is_set()
    zapis.postep_dalej = False
    panel._skany_sprawdz_anulowanie(None)
    assert panel._anuluj_skany.is_set()


def test_anuluj_w_oknie_postepu_ustawia_przerwanie(srodowisko):
    panel, zapis = srodowisko
    zapis.postep_dalej = False
    panel._postep_skanow = wx.ProgressDialog("t", "m")
    panel._anuluj_skany.clear()
    panel._skany_postep(1, 3, 5)
    assert panel._anuluj_skany.is_set()


def test_kontrolki_wlaczone_zanim_okno_postepu_zniknie(srodowisko):
    # 19.23 (test uzytkownika): Destroy() okna postepu przy WYLACZONYM
    # "Wczytaj" - okno oddaje fokus wylaczonemu przyciskowi, w konsoli
    # "'SetFocus' failed 0x57", a fokus spada na ramke (NVDA milczy).
    panel, _zapis = srodowisko
    stan_przy_zamknieciu = []

    class Postep:
        def Destroy(self):
            stan_przy_zamknieciu.append((panel._txt_file.IsEnabled(),
                                         panel._btn_browse.IsEnabled(),
                                         panel._btn_load.IsEnabled()))

        def __bool__(self):
            return True

    for wlacz in (panel._txt_file, panel._btn_browse, panel._btn_load):
        wlacz.Disable()
    panel._postep_skanow = Postep()
    panel._zamknij_postep_skanow()
    assert stan_przy_zamknieciu == [(True, True, True)]


def test_fokus_na_statusie_zanim_wczytaj_zgasnie(srodowisko, tmp_path):
    # 19.23 (drugi test uzytkownika): po wczytaniu "Wczytaj" gasl z fokusem,
    # a okno "Plik wczytany" oddawalo fokus wylaczonemu przyciskowi (0x57).
    panel, _zapis = srodowisko
    kolej = []
    panel._lbl_file_status.SetFocus = lambda: kolej.append("fokus na status")
    gaszenie = panel._btn_load.Disable
    panel._btn_load.Disable = lambda: (kolej.append("Wczytaj wylaczony"), gaszenie())
    plik = tmp_path / "a.txt"
    plik.write_text("Zwykły tekst do wczytania, całkiem polski.", encoding="utf-8")
    _wczytaj(panel, plik)
    assert "fokus na status" in kolej
    assert kolej.index("fokus na status") < len(kolej) - 1 - kolej[::-1].index("Wczytaj wylaczony")


def test_handler_timera_anulowania_tylko_czyta_dialog(srodowisko):
    # 19.23 (dlug 1.6, reentrancja): timer wchodzi w srodek
    # `ProgressDialog.Update()` (zmierzone sonda). Handler moze wiec tylko
    # zapytac o "Anuluj" - Update/Destroy w srodku Update to zagniezdzenie.
    panel, _zapis = srodowisko
    wywolania = []

    class Postep:
        def __getattr__(self, nazwa):
            def metoda(*_a, **_k):
                wywolania.append(nazwa)
                return nazwa == "WasCancelled"
            return metoda

        def __bool__(self):
            return True

    panel._postep_skanow = Postep()
    panel._anuluj_skany = threading.Event()
    panel._skany_sprawdz_anulowanie(None)
    assert wywolania == ["WasCancelled"]
    assert panel._anuluj_skany.is_set()


def test_koniec_odczytu_czeka_na_odblokowanie_ramki(srodowisko):
    # 19.23 (trzeci test uzytkownika): Destroy() okna postepu PD_APP_MODAL jest
    # odroczone do idle, a z nim zdjecie blokady ramki. Pierwsze okno po odczycie
    # ("wykryto jezyk" albo podsumowanie) stalo na zablokowanej ramce i przy
    # zamknieciu oddawalo fokus wylaczonej kontrolce (0x57).
    import time
    panel, _zapis = srodowisko
    dalej = []
    for nazwa in ("_skany_gotowe_dalej", "_skany_blad_dalej", "_obrazy_gotowe_dalej",
                  "_obrazy_blad_dalej", "_zastepcze_koniec_dalej"):
        setattr(panel, nazwa, lambda *a, nazwa=nazwa: dalej.append(nazwa))
    ramka = panel.GetTopLevelParent()
    ramka.Disable()                          # jak pod oknem postepu PD_APP_MODAL
    panel._skany_gotowe("a.pdf", None, [], None, "", "")
    panel._skany_blad("a.pdf", None, "blad")
    panel._obrazy_gotowe("a.png", [], None, "", "")
    panel._obrazy_blad("a.png", "blad")
    panel._zastepcze_koniec("a.pdf", None, 0, None, "blad")
    assert dalej == []                       # ramka zablokowana - nic nie rusza
    # Audyt 19.23: watek juz nie zyje, ale wynik czeka - guardy "zajety" trzymaja.
    assert panel._zajety()
    ramka.Enable()
    # Bez MainLoop `wx.Yield` nie obsluguje timerow (zmierzone) - pompa reczna.
    petla = wx.GUIEventLoop()
    koniec = time.time() + 2
    while len(dalej) < 5 and time.time() < koniec:
        while petla.Pending():
            petla.Dispatch()
        time.sleep(0.02)
    assert sorted(dalej) == sorted(["_skany_gotowe_dalej", "_skany_blad_dalej",
                                    "_obrazy_gotowe_dalej", "_obrazy_blad_dalej",
                                    "_zastepcze_koniec_dalej"])
    assert not panel._zajety()


# Uruchomienie jako skrypt — deleguje do pytesta (kanon v19.2.1).
if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
