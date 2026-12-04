"""Napisy rysowane przez sam wxWidgets — w języku interfejsu, z ``ui.yaml``.

Okno postępu (``wx.ProgressDialog``) ma przycisk przerwania i etykiety czasu,
których aplikacja nie podaje: wx bierze je ze swoich zasobów po angielsku
(„Cancel”, „Elapsed time:”). Natywne okno postępu na Windows nie wystawia
przycisku jako okna potomnego, więc nie da się go przemianować po
utworzeniu — stąd zgłoszenie z 19.22.1: odczyt skanów kończył się czytanym
przez NVDA „Cancel” w polskim interfejsie.

Rozwiązanie bez ``wx.Locale`` (to przestawia locale C, czyli daty i liczby):
``wx.Translations`` z dwoma katalogami.
  1. ``wxstd`` z pakietu wx, jeśli jest (w paczce PyInstallera go nie ma);
  2. NASZ katalog, generowany przy starcie z sekcji ``wx_napisy`` ``ui.yaml``
     do katalogu tymczasowego (instalacja w Program Files nie daje prawa
     zapisu obok exe). Dodany jako OSTATNI wygrywa (zmierzone: wxstd
     tłumaczy „Cancel” jako „Zrezygnuj”, a aplikacja wszędzie mówi
     „Anuluj”), a działa też dla języków, których wx nie zna (islandzki).

Jedynym źródłem tekstów zostaje więc ``ui.yaml``, jak dla każdego napisu GUI.
Awaria jest nieszkodliwa (zostaje angielski wx), ale nie cicha: trafia do
``error_log.txt``.
"""

from __future__ import annotations

import os
import struct
import tempfile
import traceback

import wx

from i18n import t

#: msgid z kodu źródłowego wxWidgets → klucz ``ui.yaml``. Etykiety okna
#: postępu (``progdlg``) i jego przycisku; msgid muszą być dosłownie takie jak
#: w wx, łącznie z dwukropkiem.
NAPISY_WX: dict[str, str] = {
    "Cancel": "wx_napisy.anuluj",
    "Close": "wx_napisy.zamknij",
    "Skip": "wx_napisy.pomin",
    "Elapsed time:": "wx_napisy.uplynelo",
    "Estimated time:": "wx_napisy.szacowany_czas",
    "Remaining time:": "wx_napisy.pozostalo",
}
DOMENA = "rezyser_wx"

_tlumaczenia: wx.Translations | None = None    # trzymane, żeby wx miał żywy obiekt


def katalog_mo(slownik: dict[str, str]) -> bytes:
    """Plik ``.mo`` (GNU gettext, little-endian) z nagłówkiem UTF-8."""
    wpisy = {"": "Content-Type: text/plain; charset=UTF-8\n", **slownik}
    klucze = sorted(wpisy)
    ids = [k.encode("utf-8") for k in klucze]
    wartosci = [wpisy[k].encode("utf-8") for k in klucze]
    n = len(klucze)
    tabela_oryg = 7 * 4
    tabela_tlum = tabela_oryg + n * 8
    poczatek_danych = tabela_tlum + n * 8
    opisy_oryg, opisy_tlum, dane = [], [], b""
    for napis in ids:
        opisy_oryg.append((len(napis), poczatek_danych + len(dane)))
        dane += napis + b"\0"
    for napis in wartosci:
        opisy_tlum.append((len(napis), poczatek_danych + len(dane)))
        dane += napis + b"\0"
    naglowek = struct.pack("<7I", 0x950412DE, 0, n, tabela_oryg, tabela_tlum, 0, 0)
    return (naglowek + b"".join(struct.pack("<2I", *o) for o in opisy_oryg)
            + b"".join(struct.pack("<2I", *o) for o in opisy_tlum) + dane)


def napisy_jezyka() -> dict[str, str]:
    """msgid wx → tekst z ``ui.yaml``; klucz bez tłumaczenia jest pomijany."""
    wynik = {}
    for msgid, klucz in NAPISY_WX.items():
        tekst = t(klucz)
        if isinstance(tekst, str) and tekst and tekst != f"[{klucz}]":
            wynik[msgid] = tekst
    return wynik


def zainstaluj(kod_jezyka: str, katalog_bazowy: str | None = None) -> bool:
    """Włącza tłumaczenie napisów wx dla ``kod_jezyka``. Wymaga istniejącego ``wx.App``.

    Zwraca ``True``, gdy nasz katalog jest aktywny. ``katalog_bazowy`` służy
    testom; domyślnie katalog tymczasowy użytkownika.
    """
    global _tlumaczenia
    try:
        napisy = napisy_jezyka()
        if not napisy:
            return False
        baza = katalog_bazowy or os.path.join(tempfile.gettempdir(), "rezyser_audio_wx")
        folder = os.path.join(baza, kod_jezyka, "LC_MESSAGES")
        os.makedirs(folder, exist_ok=True)
        _zapisz_katalog(os.path.join(folder, DOMENA + ".mo"), katalog_mo(napisy))

        wx.FileTranslationsLoader.AddCatalogLookupPathPrefix(baza)
        katalog_wx = os.path.join(os.path.dirname(wx.__file__), "locale")
        if os.path.isdir(katalog_wx):
            wx.FileTranslationsLoader.AddCatalogLookupPathPrefix(katalog_wx)
        tlumaczenia = wx.Translations()
        info = wx.Locale.FindLanguageInfo(kod_jezyka)
        if info is not None:
            tlumaczenia.SetLanguage(info.Language)
        else:   # audyt 19.23 A4: wxPython 4.3 nie ma SetLanguageStr
            tlumaczenia.SetLanguage(kod_jezyka)
        tlumaczenia.AddStdCatalog()                # brak w paczce = nic złego
        aktywny = tlumaczenia.AddCatalog(DOMENA)   # ostatni = pierwszeństwo
        wx.Translations.Set(tlumaczenia)
        _tlumaczenia = tlumaczenia
        if not aktywny:
            raise RuntimeError(f"wx nie wczytał katalogu {DOMENA} dla '{kod_jezyka}' z {baza}")
        return True
    except Exception as blad:  # noqa: BLE001 — angielski wx to nie powód, by nie wstać
        _zapisz_blad(blad)
        return False


def _zapisz_katalog(sciezka: str, dane: bytes) -> None:
    """Zapis ``.mo`` odporny na drugą instancję aplikacji startującą naraz.

    Audyt 19.23 A3: dwie instancje przepisywały ten sam plik w miejscu, więc
    wx potrafił wczytać katalog ucięty w pół — i ``AddCatalog`` zwracał True.
    Ta sama treść nie jest więc przepisywana wcale, a inna idzie przez plik
    tymczasowy i atomowe ``os.replace``: czytelnik widzi stary albo nowy
    komplet, nigdy połowę.
    """
    try:
        with open(sciezka, "rb") as plik:
            if plik.read() == dane:
                return
    except OSError:
        pass
    tymczasowy = f"{sciezka}.{os.getpid()}.tmp"
    os.makedirs(os.path.dirname(sciezka) or ".", exist_ok=True)
    with open(tymczasowy, "wb") as plik:
        plik.write(dane)
    try:
        os.replace(tymczasowy, sciezka)
    except OSError:
        # Plik trzymany przez drugą instancję (Windows): jej komplet jest
        # równie dobry, o ile ma naszą treść — inaczej to prawdziwa awaria.
        try:
            os.remove(tymczasowy)
        except OSError:
            pass
        with open(sciezka, "rb") as plik:
            if plik.read() != dane:
                raise


def _zapisz_blad(blad: Exception) -> None:
    try:
        import sciezki
        sciezka = os.path.join(sciezki.KATALOG_BAZOWY_STR, "error_log.txt")
        os.makedirs(os.path.dirname(sciezka), exist_ok=True)
        with open(sciezka, "a", encoding="utf-8") as log:
            log.write(f"\n[wx_napisy] wxWidgets strings stay in English: {blad!r}\n"
                      f"{traceback.format_exc()}\n")
    except Exception:  # noqa: BLE001 — log niedostępny: nic więcej nie zrobimy
        pass
