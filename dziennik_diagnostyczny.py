"""
dziennik_diagnostyczny.py — dziennik przebiegu GUI do załączenia w zgłoszeniu (19.23).

Problem, który ten moduł zamyka: w cyklu 19.23 trzy razy szukano źródła
„'SetFocus' failed with error 0x57” przy wczytywaniu PDF-a ze skanami.
Komunikat wx szedł wyłącznie na konsolę — w paczce ``--windowed`` konsoli nie
ma, więc użytkownik (niewidomy, z NVDA) mógł zawęzić miejsce tylko słuchowo,
a każde zawężenie wymagało tymczasowej diagnostyki i uruchomienia ze źródła.
Dopiero znaczniki fokusa (``wx.Window.FindFocus()``) przy oknach modalnych
pokazały źródło w kilka minut.

Dwie warstwy (decyzja maintainera 2026-12-04):

* **LEKKA — zawsze.** Własny cel ``wx.Log`` w łańcuchu (:class:`wx.LogChain`)
  zapisuje komunikaty wx (błędy, ostrzeżenia, wiadomości i poziom debug, na
  którym wx zgłasza „'SetFocus' failed …” z ``wxLogLastError``). Łańcuch
  przekazuje każdy komunikat dalej do poprzedniego celu, więc zachowanie
  aplikacji się nie zmienia (``wx.LogMessage`` dalej pokazuje okno, konsola
  przy uruchomieniu ze źródła dalej widzi komunikat). Plik powstaje dopiero
  przy pierwszym wpisie — sesja bez komunikatów nie zostawia śladu.
* **PEŁNA — po włączeniu** (menu Pomoc, pamiętane w ``wx.Config``). Filtr
  zdarzeń (``wx.EvtHandler.AddFilter``) zapisuje fokus, kliknięcia przycisków
  i pozycji menu, aktywację i zamknięcie okien; owinięte ``ShowModal`` każdej
  klasy dialogu, ``wx.MessageBox`` i ``wx.ProgressDialog`` zapisują otwarcie
  i zamknięcie z fokusem w obu chwilach (także po zamknięciu, gdy pętla
  odda fokus — tam rodził się błąd 0x57); :func:`sledz` i :func:`krok`
  znaczą kroki wybranych przepływów. Filtr jest dodawany i zdejmowany
  dynamicznie — wyłączony nie kosztuje nic na zdarzeniu.

PRYWATNOŚĆ (kontrakt, pilnowany testami): dziennik może zawierać klasę, nazwę
wx, id i stan kontrolki, etykietę pozycji menu i tytuł okna — teksty
interfejsu z ``ui.yaml`` — oraz etykietę przycisku, ale TYLKO trzymanego pod
nazwą pola albo ze standardowym id (przyciski z treści modelu, np. wybory
opowieści, nie mają żadnego z nich). NIGDY: wartości pól, treści ``MessageBox``
ani wiadomości dialogów, argumentów śledzonych funkcji (niosą nazwy plików),
ścieżek (każda ścieżka bezwzględna → ``<path>``). :func:`krok` przyjmuje
wyłącznie liczby i wartości logiczne — tekst zamienia na nazwę typu.

Osobny plik ``diagnostyka.txt`` (nie ``error_log.txt``): tamten niesie
``CRASH_MARKER`` / ``AI_DIAG_MARKER``, po których intake bota rozpoznaje
zgłoszenie, a szum przebiegu by go rozmywał. Crash zostawia tu jedną linię
z odsyłaczem, żeby oba pliki dało się zestawić w czasie.

Lekcja z ATA (``run_all.py --warnings-as-errors``): rejestrator nie może
zmieniać zachowania, a podmieniony po cichu daje fałszywe „czysto”. Dlatego
łańcuch zamiast podmiany celu i :func:`_sprawdz_cel`, który zapisuje jedną
linię, gdy ktoś inny przejął aktywny cel ``wx.Log``.
"""

from __future__ import annotations

import datetime
import functools
import os
import platform
import re
import threading
import time

import wx

import sciezki

MARKER = "=== REŻYSER AUDIO GPT — DIAGNOSTIC TRACE ==="
PLIK = "diagnostyka.txt"
# Klucz w wx.Config (ta sama nazwa aplikacji co język interfejsu w main.py).
KLUCZ_CONFIG = "/DziennikDiagnostyczny"
# Limit pliku: po przekroczeniu zostaje młodsza połowa (od granicy linii).
LIMIT_BAJTOW = 512 * 1024
_SPRAWDZ_ROZMIAR_CO = 200
_MAKS_DLUGOSC_TEKSTU = 300
_MAKS_DLUGOSC_ETYKIETY = 80

# Poziomy wx.Log zapisywane przez warstwę lekką. Pomijamy Status (tekst paska
# stanu), Info, Trace i Progress — nie niosą diagnozy, a Status bywa echem
# danych. Debug zostaje: na nim wx zgłasza błędy API Windows (0x57).
_POZIOMY = {
    wx.LOG_FatalError: "FATAL",
    wx.LOG_Error: "ERROR",
    wx.LOG_Warning: "WARN",
    wx.LOG_Message: "MSG",
    wx.LOG_Debug: "DEBUG",
}

_BS = chr(92)
# Ścieżka bezwzględna: dysk (C:\ albo C:/), UNC (\\serwer) albo katalog domowy
# POSIX (uruchomienie ze źródła). Zjada do cudzysłowu / końca linii — lepiej
# zgubić kawałek komunikatu niż zostawić nazwę pliku ze skanu.
_SCIEZKA = re.compile(
    "(?:[A-Za-z]:[" + re.escape(_BS) + "/]|" + re.escape(_BS * 2)
    + "|(?<![" + _BS + "w.])/(?:home|Users)/)"
    + "[^'\"<>|" + chr(10) + chr(13) + "]*"
)
# Komunikat wx zaczyna się od pozycji w JEGO źródłach. Od wxPythona 4.4 (budowa
# CMake'iem) to ścieżka bezwzględna z maszyny budującej koło, więc `_SCIEZKA`
# zjadała ją razem z numerem linii, czyli jedynym tropem do miejsca błędu.
# Zostaje sam ogon od `src`/`include`; część przed `wxWidgets` znika jak dotąd.
_ZRODLO_WX = re.compile(
    "^[A-Za-z]:[" + re.escape(_BS) + "/][^'\"<>|:" + chr(10) + chr(13) + "]*["
    + re.escape(_BS) + "/]wxWidgets[" + re.escape(_BS) + "/]"
    + "((?:src|include)[A-Za-z0-9_." + re.escape(_BS) + "/-]*[.](?:cpp|h)[(][0-9]+[)]: )"
)

_blokada = threading.RLock()
_stan = {
    "naglowek": False,     # nagłówek sesji już zapisany
    "pelny": False,        # warstwa pełna włączona
    "zapisow": 0,
    "cel_utracony": False,
}
_sciezka_nadpisana: str | None = None   # testy: plik w katalogu tymczasowym
_lancuch: wx.LogChain | None = None
_cel: _CelWx | None = None
_filtr: _FiltrZdarzen | None = None
_oryginaly: dict[tuple[object, str], object] = {}
_zachowane: list[tuple[object, object]] = []


# ---------------------------------------------------------------------------
# Zapis
# ---------------------------------------------------------------------------

def sciezka_pliku() -> str:
    """Pełna ścieżka ``diagnostyka.txt`` (obok exe / w katalogu źródeł)."""
    if _sciezka_nadpisana:
        return _sciezka_nadpisana
    return os.path.join(sciezki.KATALOG_BAZOWY_STR, PLIK)


def oczysc(tekst: object, maks: int = _MAKS_DLUGOSC_TEKSTU) -> str:
    """Tekst bez ścieżek i nowych linii, przycięty do ``maks`` znaków."""
    tekst = _ZRODLO_WX.sub(lambda m: m.group(1), str(tekst))
    tekst = _SCIEZKA.sub("<path>", tekst)
    tekst = " ".join(tekst.split())
    if len(tekst) > maks:
        tekst = tekst[: maks - 1] + "…"
    return tekst


def _naglowek() -> str:
    try:
        import i18n  # noqa: PLC0415 — i18n nie jest potrzebne do samego zapisu
        wersja = getattr(i18n, "NUMER_WERSJI", "?")
    except Exception:  # noqa: BLE001
        wersja = "?"
    return (
        f"{MARKER}\n"
        f"Version: {wersja}\n"
        f"Time: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n"
        f"Platform: {platform.platform()}\n"
        f"wxPython: {wx.VERSION_STRING}\n"
        f"Full trace: {'on' if _stan['pelny'] else 'off'}\n"
        f"{'-' * 60}\n"
    )


def _przytnij(sciezka: str) -> None:
    """Zostawia młodszą połowę pliku, gdy przekroczył limit."""
    try:
        if os.path.getsize(sciezka) <= LIMIT_BAJTOW:
            return
        with open(sciezka, "rb") as fh:
            fh.seek(-(LIMIT_BAJTOW // 2), os.SEEK_END)
            reszta = fh.read()
        nowa_linia = reszta.find(b"\n")
        reszta = reszta[nowa_linia + 1:] if nowa_linia >= 0 else reszta
        with open(sciezka, "wb") as fh:
            fh.write("[… older entries trimmed …]\n".encode())
            fh.write(reszta)
    except OSError:
        pass


def zapisz(kategoria: str, tresc: str) -> None:
    """Dopisuje jedną linię. Nigdy nie rzuca — dziennik nie może wywrócić GUI.

    ``tresc`` musi już być bezpieczna (bez danych użytkownika); i tak przechodzi
    przez :func:`oczysc`.
    """
    try:
        teraz = datetime.datetime.now()
        watek = threading.current_thread()
        znacznik_watku = "" if watek is threading.main_thread() else f" [{watek.name}]"
        linia = f"{teraz:%H:%M:%S}.{teraz.microsecond // 1000:03d}{znacznik_watku} {kategoria} {oczysc(tresc)}\n"
        with _blokada:
            sciezka = sciezka_pliku()
            if not _stan["naglowek"]:
                _przytnij(sciezka)
                linia = "\n" + _naglowek() + linia
                _stan["naglowek"] = True
            _stan["zapisow"] += 1
            if _stan["zapisow"] % _SPRAWDZ_ROZMIAR_CO == 0:
                _przytnij(sciezka)
            with open(sciezka, "a", encoding="utf-8") as fh:
                fh.write(linia)
    except Exception:  # noqa: BLE001 — ostatnia linia obrony
        pass


# ---------------------------------------------------------------------------
# Opis okien (bez danych użytkownika)
# ---------------------------------------------------------------------------

# Kontrolki, których etykieta jest tekstem interfejsu (ui.yaml), a nie danymi.
_KLASY_Z_ETYKIETA = (wx.Button, wx.CheckBox, wx.RadioButton, wx.ToggleButton,
                     wx.RadioBox, wx.StaticBox)


def _atrybut(okno: wx.Window) -> str | None:
    """``KlasaPanelu._atrybut`` — pod jaką nazwą w kodzie trzyma kontrolkę przodek.

    Zastępuje ``GetName()``, które NIE jest bezpieczne: panele ustawiają nazwę
    dostępności pola statusu na jego treść (Poliglota: „wczytano <nazwa
    pliku>”, zmierzone 2026-12-04). Nazwa atrybutu to identyfikator z kodu —
    tak samo pomocna przy szukaniu miejsca, bez danych użytkownika.
    """
    rodzic = okno.GetParent()
    while rodzic:
        slownik = getattr(rodzic, "__dict__", None) or {}
        for nazwa, wartosc in slownik.items():
            if wartosc is okno:
                return f"{type(rodzic).__name__}.{nazwa}"
        rodzic = rodzic.GetParent()
    return None


def _standardowe_id(id_okna: int) -> bool:
    """wx.ID_OK, wx.ID_CLOSE… (wxPython nie wystawia `wxIsStockID`)."""
    return wx.ID_LOWEST <= id_okna <= wx.ID_HIGHEST


def opisz(okno: object) -> str:
    """``Klasa field=… id=…`` + stan i etykieta interfejsu; nigdy wartość pola.

    Słownictwo wpisów jest angielskie, jak warstwa techniczna ``bledy_ai``:
    plik czyta maintainer, a załącza użytkownik w dowolnym języku.
    """
    try:
        if okno is None or not isinstance(okno, wx.Window) or not okno:
            return "none"
        czesci = [type(okno).__name__]
        atrybut = None
        if not isinstance(okno, wx.TopLevelWindow):
            atrybut = _atrybut(okno)
            if atrybut:
                czesci.append(f"field={atrybut}")
        czesci.append(f"id={okno.GetId()}")
        if not okno.IsEnabled():
            czesci.append("DISABLED")
        if not okno.IsShown():
            czesci.append("hidden")
        if isinstance(okno, wx.TopLevelWindow):
            czesci.append(f"title=«{oczysc(okno.GetTitle(), _MAKS_DLUGOSC_ETYKIETY)}»")
        else:
            # Etykieta tylko dla kontrolek z nazwą pola albo standardowym id
            # (Zamknij, OK…). Przyciski budowane w pętli z treści — wybory
            # opowieści (`gui_opowiesci`), opcje burzy (`gui_rezyser`) — nie
            # mają ani jednego, a ich etykieta to treść użytkownika (audyt 19.23).
            if isinstance(okno, _KLASY_Z_ETYKIETA) and (atrybut or _standardowe_id(okno.GetId())):
                czesci.append(f"label=«{oczysc(okno.GetLabel(), _MAKS_DLUGOSC_ETYKIETY)}»")
            tlw = wx.GetTopLevelParent(okno)
            if tlw:
                czesci.append(f"in={type(tlw).__name__}")
        return " ".join(czesci)
    except Exception:  # noqa: BLE001 — okno w trakcie niszczenia
        return "unavailable"


def fokus() -> str:
    """Kontrolka z fokusem + czy okno główne przyjmuje fokus (tylko wątek GUI).

    Wszystkie cztery źródła 0x57 z 19.23 to fokus oddawany przez natywne okno
    zamykane nad wyłączoną kontrolką albo nad ramką zablokowaną przez okno
    postępu ``PD_APP_MODAL`` — stąd ``main=DISABLED`` przy każdym fokusie.
    """
    if not wx.IsMainThread():
        return "?"
    try:
        opis = opisz(wx.Window.FindFocus())
        app = wx.GetApp()
        glowne = app.GetTopWindow() if app is not None else None
        if glowne:
            opis += f"; main={'enabled' if glowne.IsEnabled() else 'DISABLED'}"
        return opis
    except Exception:  # noqa: BLE001
        return "unavailable"


# ---------------------------------------------------------------------------
# Warstwa lekka: komunikaty wx
# ---------------------------------------------------------------------------

class _CelWx(wx.Log):
    """Cel w łańcuchu: zapisuje komunikat, przekazywaniem zajmuje się LogChain."""

    def DoLogRecord(self, level, msg, info):  # noqa: N802 — API wx
        try:
            nazwa = _POZIOMY.get(level)
            if nazwa is None:
                return
            funkcja = getattr(info, "func", b"") or b""
            if isinstance(funkcja, bytes):
                funkcja = funkcja.decode("ascii", "replace")
            zrodlo = "" if not funkcja or funkcja.startswith("func_") else f" ({funkcja})"
            zapisz(f"wx.{nazwa}{zrodlo}", msg)
        except Exception:  # noqa: BLE001
            pass


def _sprawdz_cel() -> None:
    """Jedna linia, gdy ktoś podmienił aktywny cel wx.Log (fałszywe „czysto”)."""
    if _lancuch is None or _stan["cel_utracony"]:
        return
    try:
        if wx.Log.GetActiveTarget() is not _lancuch:
            _stan["cel_utracony"] = True
            zapisz("DIAG", "active wx.Log target replaced — wx messages are NOT recorded any more")
    except Exception:  # noqa: BLE001
        pass


def zainstaluj() -> None:
    """Instaluje warstwę lekką i owinięcia (wymaga ``wx.App``). Idempotentne.

    Owinięcia okien modalnych powstają od razu, ale piszą tylko przy pełnym
    dzienniku — wyłączone kosztują jedno sprawdzenie flagi na otwarcie okna.
    Pełny dziennik włącza :func:`ustaw_pelny` (``main`` czyta ``wx.Config``).
    """
    global _lancuch, _cel
    if _lancuch is not None:
        return
    # GetActiveTarget() tworzy domyślny cel, jeśli jeszcze go nie ma — bez tego
    # łańcuch nie miałby komu przekazywać i `wx.LogMessage` przestałby
    # pokazywać okno (zmierzone 2026-12-04: SetActiveTarget zwraca wtedy None).
    wx.Log.GetActiveTarget()
    _cel = _CelWx()
    _lancuch = wx.LogChain(_cel)
    _owin_modalne()


def odinstaluj() -> None:
    """Zdejmuje wszystko, co założył :func:`zainstaluj` (testy)."""
    global _lancuch, _cel
    ustaw_pelny(False, zapisz_zmiane=False)
    for (wlasciciel, nazwa), oryginal in list(_oryginaly.items()):
        setattr(wlasciciel, nazwa, oryginal)
    _oryginaly.clear()
    if _lancuch is not None:
        try:
            if wx.Log.GetActiveTarget() is _lancuch:
                stary = _lancuch.GetOldLog()   # DetachOldLog zeruje wskaźnik
                _lancuch.DetachOldLog()
                wx.Log.SetActiveTarget(stary)
        except Exception:  # noqa: BLE001
            pass
        # Destruktor wxLogChain usuwa swój cel, a Python był jego właścicielem:
        # przy wyjściu procesu zwalniał to samo C++ drugi raz — STATUS_HEAP_
        # CORRUPTION (0xc0000374) po „27 passed” (audyt 19.23). Oddajemy
        # własność celu C++; obiekty trzymamy, żeby nie zniknęły przed łańcuchem.
        try:
            import wx.siplib as sip  # noqa: PLC0415
            if _cel is not None and sip.ispyowned(_cel):
                sip.transferto(_cel, None)
        except Exception:  # noqa: BLE001
            pass
        _zachowane.append((_lancuch, _cel))
    _lancuch = None
    _cel = None
    _stan.update(naglowek=False, zapisow=0, cel_utracony=False)


def odnotuj_crash(typ_wyjatku: str) -> None:
    """Odsyłacz z dziennika do ``error_log.txt`` (nazwa typu, bez treści)."""
    zapisz("CRASH", f"{typ_wyjatku} — details in error_log.txt; focus: {fokus()}")


# ---------------------------------------------------------------------------
# Warstwa pełna
# ---------------------------------------------------------------------------

def pelny() -> bool:
    return _stan["pelny"]


def ustaw_pelny(wlacz: bool, zapisz_zmiane: bool = True) -> None:
    """Włącza / wyłącza warstwę pełną (filtr zdarzeń). Bez restartu."""
    global _filtr
    wlacz = bool(wlacz)
    if wlacz == _stan["pelny"]:
        return
    if wlacz:
        _stan["pelny"] = True
        _filtr = _FiltrZdarzen()
        wx.EvtHandler.AddFilter(_filtr)
        if zapisz_zmiane:
            zapisz("DIAG", f"full trace ON; focus: {fokus()}")
    else:
        if zapisz_zmiane:
            zapisz("DIAG", "full trace OFF")
        _stan["pelny"] = False
        if _filtr is not None:
            try:
                wx.EvtHandler.RemoveFilter(_filtr)
            except Exception:  # noqa: BLE001
                pass
            _filtr = None


def krok(nazwa: str, **pola: object) -> None:
    """Znacznik kroku przepływu (tylko przy pełnym dzienniku).

    ``pola`` przyjmują wyłącznie liczby i wartości logiczne; każdy inny typ
    zostaje zapisany jako nazwa typu — tak, żeby nazwa pliku ani treść nie
    mogły tu trafić nawet przez pomyłkę wywołującego.
    """
    if not _stan["pelny"]:
        return
    opis = " ".join(
        f"{k}={v}" if isinstance(v, (bool, int, float)) else f"{k}=<{type(v).__name__}>"
        for k, v in pola.items()
    )
    zapisz("STEP", f"{nazwa} {opis} focus: {fokus()}".replace("  ", " "))


def sledz(funkcja):
    """Dekorator: wejście i wyjście funkcji z fokusem i czasem (pełny dziennik).

    Argumenty NIE są zapisywane — w przepływie wczytania niosą nazwy plików.
    """
    nazwa = funkcja.__qualname__

    @functools.wraps(funkcja)
    def owinieta(*args, **kwargs):
        if not _stan["pelny"]:
            return funkcja(*args, **kwargs)
        _sprawdz_cel()
        zapisz(">", f"{nazwa} focus: {fokus()}")
        start = time.perf_counter()
        try:
            wynik = funkcja(*args, **kwargs)
        except BaseException as exc:
            zapisz("<!", f"{nazwa} exception {type(exc).__name__} after {_ms(start)} ms")
            raise
        zapisz("<", f"{nazwa} {_ms(start)} ms focus: {fokus()}")
        return wynik

    return owinieta


def _ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


# Zdarzenia zapisywane przez filtr: (typ, etykieta w dzienniku).
def _typy_zdarzen() -> dict[int, str]:
    return {
        wx.wxEVT_SET_FOCUS: "FOCUS",
        wx.wxEVT_BUTTON: "CLICK",
        wx.wxEVT_MENU: "MENU",
        wx.wxEVT_CHECKBOX: "CHECK",
        wx.wxEVT_RADIOBOX: "SELECT",
        wx.wxEVT_RADIOBUTTON: "SELECT",
        wx.wxEVT_CHOICE: "SELECT",
        wx.wxEVT_COMBOBOX: "SELECT",
        wx.wxEVT_ACTIVATE: "ACTIVATE",
        wx.wxEVT_CLOSE_WINDOW: "CLOSE",
    }


class _FiltrZdarzen(wx.EventFilter):
    """Filtr przed wszystkimi handlerami; nigdy nie zatrzymuje zdarzenia."""

    def __init__(self) -> None:
        super().__init__()
        self._typy = _typy_zdarzen()

    def FilterEvent(self, event):  # noqa: N802 — API wx
        try:
            etykieta = self._typy.get(event.GetEventType())
            if etykieta is not None:
                self._zapisz(etykieta, event)
        except Exception:  # noqa: BLE001 — filtr nie może zablokować zdarzenia
            pass
        return wx.EventFilter.Event_Skip

    @staticmethod
    def _zapisz(etykieta: str, event: wx.Event) -> None:
        obiekt = event.GetEventObject()
        if etykieta == "ACTIVATE":
            if not event.GetActive():
                return
        elif etykieta == "MENU":
            zapisz("MENU", f"«{_etykieta_menu(obiekt, event.GetId())}» id={event.GetId()}")
            return
        elif etykieta == "FOCUS":
            _sprawdz_cel()
        zapisz(etykieta, opisz(obiekt))


def _etykieta_menu(obiekt: object, id_pozycji: int) -> str:
    try:
        pasek = obiekt.GetMenuBar() if isinstance(obiekt, wx.Frame) else None
        pozycja = pasek.FindItemById(id_pozycji) if pasek else None
        if pozycja is None and isinstance(obiekt, wx.Menu):
            pozycja = obiekt.FindItemById(id_pozycji)
        if pozycja is not None:
            return oczysc(pozycja.GetItemLabelText(), _MAKS_DLUGOSC_ETYKIETY)
    except Exception:  # noqa: BLE001
        pass
    return "?"


# ---------------------------------------------------------------------------
# Okna modalne
# ---------------------------------------------------------------------------

def _po_zamknieciu(nazwa: str) -> None:
    """Fokus po tym, jak pętla obsłużyła zamknięcie okna (źródło 0x57).

    Odroczone: do tego czasu pełny dziennik mógł zostać wyłączony (albo, w
    testach, zdjęty razem z podmienioną ścieżką — wpis trafiał wtedy do
    prawdziwego ``diagnostyka.txt`` w repo, zmierzone 2026-12-04).
    """
    if not _stan["pelny"]:
        return
    zapisz("MODAL.after", f"{nazwa} focus: {fokus()}")


def _odloz_po_zamknieciu(nazwa: str) -> None:
    try:
        if wx.GetApp() is not None:
            wx.CallAfter(_po_zamknieciu, nazwa)
    except Exception:  # noqa: BLE001
        pass


def _owin_show_modal(klasa: type) -> None:
    # Deskryptor metody sip — nie da się go wywołać jak funkcji, wiążemy go
    # z instancją przez `__get__` (zmierzone 2026-12-04).
    oryginal = klasa.__dict__["ShowModal"]

    def show_modal(self, *args, **kwargs):
        if not _stan["pelny"]:
            return oryginal.__get__(self, type(self))(*args, **kwargs)
        nazwa = type(self).__name__
        zapisz("MODAL+", f"{opisz(self)} focus: {fokus()}")
        wynik = oryginal.__get__(self, type(self))(*args, **kwargs)
        zapisz("MODAL-", f"{nazwa} result={wynik} focus: {fokus()}")
        _odloz_po_zamknieciu(nazwa)
        return wynik

    _oryginaly[(klasa, "ShowModal")] = oryginal
    setattr(klasa, "ShowModal", show_modal)


def _owin_message_box() -> None:
    oryginal = wx.MessageBox

    @functools.wraps(oryginal)
    def message_box(message, caption="Message", *args, **kwargs):
        if not _stan["pelny"]:
            return oryginal(message, caption, *args, **kwargs)
        # Treść komunikatu NIE trafia do dziennika (ścieżki, nazwy plików).
        zapisz("MSGBOX+", f"title=«{oczysc(caption, _MAKS_DLUGOSC_ETYKIETY)}» focus: {fokus()}")
        wynik = oryginal(message, caption, *args, **kwargs)
        zapisz("MSGBOX-", f"result={wynik} focus: {fokus()}")
        _odloz_po_zamknieciu("MessageBox")
        return wynik

    _oryginaly[(wx, "MessageBox")] = oryginal
    wx.MessageBox = message_box


def _owin_progress_dialog() -> None:
    oryginal = wx.ProgressDialog

    class ProgressDialog(oryginal):  # noqa: D401 — ta sama nazwa w dzienniku
        """``wx.ProgressDialog`` zapisujący otwarcie i zniszczenie."""

        def __init__(self, *args, **kwargs):
            if _stan["pelny"]:
                zapisz("PROGRESS+", f"before open, focus: {fokus()}")
            super().__init__(*args, **kwargs)
            if _stan["pelny"]:
                zapisz("PROGRESS+", f"{opisz(self)} focus: {fokus()}")

        def Destroy(self):  # noqa: N802 — API wx
            if _stan["pelny"]:
                zapisz("PROGRESS-", f"focus: {fokus()}")
            wynik = super().Destroy()
            if _stan["pelny"]:
                _odloz_po_zamknieciu("ProgressDialog")
            return wynik

    _oryginaly[(wx, "ProgressDialog")] = oryginal
    wx.ProgressDialog = ProgressDialog


def _owin_modalne() -> None:
    """Owija ``ShowModal`` KAŻDEJ klasy dialogu, która ma własną metodę.

    Łatka na ``wx.Dialog`` nie obejmuje ``wx.MessageDialog`` (zmierzone
    2026-12-04: sip daje mu własne ``ShowModal``), więc lista powstaje
    z przeglądu modułu ``wx``, nie z ręcznego wyliczenia.
    """
    for nazwa in dir(wx):
        klasa = getattr(wx, nazwa, None)
        if (isinstance(klasa, type) and issubclass(klasa, wx.Dialog)
                and "ShowModal" in klasa.__dict__ and (klasa, "ShowModal") not in _oryginaly):
            _owin_show_modal(klasa)
    _owin_message_box()
    _owin_progress_dialog()


# ---------------------------------------------------------------------------
# Przełącznik w wx.Config
# ---------------------------------------------------------------------------

def wczytaj_ustawienie(cfg: wx.ConfigBase) -> bool:
    return bool(cfg.ReadBool(KLUCZ_CONFIG, False))


def zapisz_ustawienie(cfg: wx.ConfigBase, wlacz: bool) -> None:
    cfg.WriteBool(KLUCZ_CONFIG, bool(wlacz))
    cfg.Flush()
