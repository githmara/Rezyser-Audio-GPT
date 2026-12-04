"""
gui_wczytanie_pdf.py — wczytanie PDF-a w wątku tła z postępem (19.15).

Słownik z naprawą z fontu czyta się ok. 10 s; dotąd `core_pdf.wyciagnij`
biegł w wątku GUI pod `wx.BusyCursor`, więc NVDA przez cały ten czas
milczała, a okno nie odpowiadało. Tu ten sam wzorzec co odczyt stron-skanów
w Poliglocie (`_start_odczytu_skanow`):
  * `wx.ProgressDialog` (modalny dla aplikacji — czytnik ogłasza jego
    pojawienie się, tytuł i treść; zamknięcie = koniec wczytania, po którym
    panel pokazuje swój zwykły komunikat o wyniku);
  * wątek z własnym try/except — wyjątek w paczce `--windowed` nie ma
    dokąd trafić, więc nieoczekiwany ląduje w `error_log.txt` i wraca do
    panelu jako wynik; `threading.excepthook` z `main` jest siatką ostatnią;
  * wszystko, co dotyka wx, przez `wx.CallAfter`, a callback końca sprawdza,
    czy okno jeszcze żyje (zamknięcie aplikacji w trakcie wczytania).

Panel trzyma `watek` (np. jako `_worker_thread`), żeby jego guardy
`is_alive()` objęły też wczytanie PDF-a.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from collections.abc import Callable

import wx

import bledy_ai
import core_pdf
import dziennik_diagnostyczny as dziennik
from i18n import t


def _zapowiedz(funkcja, *argumenty) -> None:
    """`wx.CallAfter`, który po zamknięciu aplikacji (brak `wx.App`) milczy.

    Audyt: aplikacja zniszczona w trakcie wczytania — `CallAfter` z wątku
    rzucał „No wx.App created yet”, co dawało fałszywy wpis diagnostyki
    i raport crasha z `threading.excepthook`.
    """
    if wx.GetApp() is None:
        return
    try:
        wx.CallAfter(funkcja, *argumenty)
    except (AssertionError, RuntimeError):       # aplikacja kończy się właśnie teraz
        pass


class WczytaniePdf:
    """Jedno wczytanie: `start()`, potem `gotowe(wynik, wyjatek)` w wątku GUI.

    `gotowe` dostaje dokładnie jedno z dwóch: `WynikPdf` albo wyjątek
    (`BrakWarstwyTekstu`, `PdfNieDoOtwarcia` albo nieoczekiwany) — panel
    obsługuje je tak samo jak dotąd przy wywołaniu synchronicznym.
    """

    def __init__(self, okno: wx.Window, sciezka: str,
                 gotowe: Callable[[core_pdf.WynikPdf | None, Exception | None], None],
                 wyciagnij: Callable[..., core_pdf.WynikPdf] | None = None) -> None:
        self._okno = okno
        self._sciezka = sciezka
        self._gotowe = gotowe
        # Wstrzykiwane w testach (powolny / rzucający `wyciagnij` bez MainLoop).
        self._wyciagnij = wyciagnij or core_pdf.wyciagnij
        self._dlg: wx.ProgressDialog | None = None
        self._zakonczone = False
        self.watek = threading.Thread(target=self._worker, daemon=True)
        # Zamknięcie okna w trakcie: `Destroy()` okna najwyższego poziomu jest
        # odroczone do bezczynności pętli, a do tego czasu `bool(okno)` jest
        # prawdą, `IsBeingDeleted()` fałszem, a okno bywa nawet „widoczne”
        # (zmierzone) — pewny sygnał to jego `EVT_CLOSE`, słuchany na czas
        # wczytania (ze `Skip()`, więc handler okna głównego działa dalej).
        self._tlw = wx.GetTopLevelParent(okno)
        self._okno_zamkniete = False

    @dziennik.sledz
    def start(self) -> threading.Thread:
        try:
            self._dlg = wx.ProgressDialog(
                t("common.pdf_wczytywanie_tytul"),
                self._tresc(1, 0),
                maximum=100, parent=self._okno,
                style=wx.PD_APP_MODAL | wx.PD_ELAPSED_TIME)
            if self._tlw:
                self._tlw.Bind(wx.EVT_CLOSE, self._przy_zamknieciu)
            self.watek.start()
        except Exception as blad:  # noqa: BLE001 — panel dostaje wyjątek jak z wątku
            # Audyt: wątek, który nie wystartował, zostawiał modalny dialog
            # i zablokowane okno na zawsze — sprzątamy, panel dostaje wyjątek.
            self._zakonczone = True
            dlg, self._dlg = self._dlg, None
            if dlg:
                dlg.Destroy()
            if self._tlw:
                self._tlw.Unbind(wx.EVT_CLOSE, handler=self._przy_zamknieciu)
            self._gotowe(None, blad)
        return self.watek

    def _przy_zamknieciu(self, event: wx.CloseEvent) -> None:
        self._okno_zamkniete = True
        event.Skip()

    def _tresc(self, numer: int, liczba: int) -> str:
        return t("common.pdf_wczytywanie_tresc",
                 nazwa_pliku=os.path.basename(self._sciezka),
                 numer_strony=numer, liczba_stron=liczba or "…")

    def _worker(self) -> None:
        """Wątek tła – żaden bezpośredni wx.* (tylko przez wx.CallAfter!)."""
        try:
            wynik = self._wyciagnij(
                self._sciezka, postep=lambda i, n: _zapowiedz(self._postep, i, n))
        except (core_pdf.BrakWarstwyTekstu, core_pdf.PdfNieDoOtwarcia) as exc:
            _zapowiedz(self._koniec, None, exc)          # oczekiwane — panel ma komunikat
        except Exception as exc:  # noqa: BLE001 — wątek nie może umrzeć po cichu
            bledy_ai.zapisz_diagnostyke(exc, "wczytanie_pdf._worker",
                                        slad=traceback.format_exc())
            _zapowiedz(self._koniec, None, exc)
        else:
            _zapowiedz(self._koniec, wynik, None)

    def _postep(self, numer: int, liczba: int) -> None:
        if not self._dlg or self._zakonczone:
            return
        # Treść (czytana przez NVDA) co ok. 10% stron, pasek przy każdej.
        krok = max(1, liczba // 10)
        procent = min(99, numer * 100 // max(liczba, 1))
        if numer == 1 or numer % krok == 0:
            self._dlg.Update(procent, self._tresc(numer, liczba))
        else:
            self._dlg.Update(procent)

    @dziennik.sledz
    def _koniec(self, wynik: core_pdf.WynikPdf | None, exc: Exception | None) -> None:
        if self._zakonczone:              # wynik stosujemy dokładnie raz
            return
        self._zakonczone = True
        dlg, self._dlg = self._dlg, None
        if dlg:
            dlg.Destroy()
        if self._tlw and not self._okno_zamkniete:
            self._tlw.Unbind(wx.EVT_CLOSE, handler=self._przy_zamknieciu)
        po_odblokowaniu(self._okno, self._dostarcz, wynik, exc)

    @dziennik.sledz
    def _dostarcz(self, wynik: core_pdf.WynikPdf | None, exc: Exception | None) -> None:
        # Okno zamknięte w trakcie wczytania (patrz `__init__`).
        if self._okno_zamkniete:
            return
        self._gotowe(wynik, exc)


LIMIT_ODBLOKOWANIA_S = 2.0
_ATRYBUT_CZEKANIA = "_czeka_na_odblokowanie"


def czeka_na_odblokowanie(okno: wx.Window) -> bool:
    """Czy wynik zakończonego wątku czeka jeszcze na odblokowanie ramki.

    Audyt 19.23: wątek już nie żyje, więc guard `is_alive()` przepuszczał
    „Wczytaj”/„Wyczyść” w szczelinie między zdjęciem blokady a odpaleniem
    timera — a potem dochodził wynik STAREGO wczytania. Panele sprawdzają
    to razem z `is_alive()`.
    """
    return bool(okno) and getattr(okno, _ATRYBUT_CZEKANIA, 0) > 0


def po_odblokowaniu(okno: wx.Window, funkcja: Callable[..., None], *argumenty,
                    _termin: float | None = None, _proba: int = 0) -> None:
    """`funkcja(*argumenty)` dopiero, gdy okno główne znów przyjmuje fokus.

    Wołaj zaraz po `Destroy()` okna postępu `PD_APP_MODAL`, przed pierwszym
    kolejnym oknem. `Destroy()` okna najwyższego poziomu jest odroczone do
    bezczynności pętli, a razem z nim zdjęcie blokady ramki — `wx.CallAfter`
    przychodzi PRZED nią (zmierzone: ok. 120 ms). Okno otwarte na zablokowanej
    ramce (zgoda na odczyt skanów, „wykryto język”, podsumowanie odczytu) przy
    zamknięciu oddawało fokus wyłączonej kontrolce: „'SetFocus' failed 0x57”
    w konsoli i fokus na gołej ramce, więc NVDA milczał (19.23). Limit
    `LIMIT_ODBLOKOWANIA_S` liczony zegarem (timer Windows ma ok. 15 ms
    rozdzielczości, więc licznik prób rozjeżdżał się z opisem): blokada, która
    nie schodzi, nie może zatrzymać wczytania na zawsze. Do wywołania
    `funkcja` okno jest „zajęte” (`czeka_na_odblokowanie`).
    """
    if not okno or okno.IsBeingDeleted():
        return
    if _termin is None:
        _termin = time.monotonic() + LIMIT_ODBLOKOWANIA_S
        setattr(okno, _ATRYBUT_CZEKANIA, getattr(okno, _ATRYBUT_CZEKANIA, 0) + 1)
    tlw = wx.GetTopLevelParent(okno)
    if tlw and not tlw.IsEnabled() and time.monotonic() < _termin:
        wx.CallLater(20, po_odblokowaniu, okno, funkcja, *argumenty,
                     _termin=_termin, _proba=_proba + 1)
        return
    setattr(okno, _ATRYBUT_CZEKANIA, max(0, getattr(okno, _ATRYBUT_CZEKANIA, 1) - 1))
    dziennik.krok("po_odblokowaniu", prob=_proba, ramka_aktywna=bool(tlw and tlw.IsEnabled()))
    funkcja(*argumenty)
