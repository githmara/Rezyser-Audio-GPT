"""
dziennik_myslenia.py — czytelny zapis myślenia modelu (19.24).

Od 19.24 aplikacja i autotłumacze pracują na modelu, który myśli zawsze
(`core_llm.EFFORT_MYSLENIA`). Użytkownik płaci za to myślenie, więc ma móc je
przeczytać: `core_llm` prosi API o streszczenie, a ten moduł dopisuje je do
pliku tekstowego.

* **Aplikacja** (:func:`podlacz`): ``myslenie_ai.txt`` obok programu, wpisy
  dopisywane na końcu; po przekroczeniu limitu zostaje młodsza połowa.
* **Autotłumacze** (:func:`dziennik_brata`): ``skrypty/myslenie_<brat>.md``,
  zaczynany od nowa przy każdym przebiegu — recenzent czyta go obok draftu.
  `_docs` i `_akcenty` mają gęstszy zapis (plik na sekcję / na parę) i na czas
  tych wywołań podstawiają własną listę.

**To NIE jest plik do zgłoszeń.** W przeciwieństwie do ``diagnostyka.txt``
i ``error_log.txt`` streszczenie cytuje treść projektu (postacie, fabułę,
tłumaczony dokument). Dlatego osobny plik, którego żaden komunikat nie każe
załączać, i dlatego nic z niego nie trafia do tamtych dwóch.

Interfejs jest celowo listowy: `core_llm._zbierz_myslenie` woła ``.append()``,
więc wołający może podać zwykłą listę (testy, `_docs`) albo ten dziennik.
"""

from __future__ import annotations

import datetime
import os
import threading
from pathlib import Path
from typing import Any

import sciezki

PLIK_APLIKACJI = "myslenie_ai.txt"
LIMIT_BAJTOW = 512 * 1024

_blokada = threading.RLock()


class DziennikMyslenia:
    """Odbiorca streszczeń: każde ``append`` to jeden wpis w pliku.

    Nigdy nie rzuca: wynik modelu jest już zapłacony i ważniejszy niż jego
    streszczenie. ``opis`` (co model właśnie robił) wołający ustawia przed
    wywołaniem; trafia do nagłówka wpisu.
    """

    def __init__(self, sciezka: str | os.PathLike, *, opis: str = "",
                 od_nowa: bool = False) -> None:
        self.sciezka = Path(sciezka)
        self.opis = opis
        self._od_nowa = od_nowa

    def append(self, tekst: str) -> None:
        naglowek = f"## {datetime.datetime.now():%Y-%m-%d %H:%M:%S}"
        if self.opis:
            naglowek += f" — {self.opis}"
        try:
            with _blokada:
                self.sciezka.parent.mkdir(parents=True, exist_ok=True)
                tryb = "w" if self._od_nowa else "a"
                with open(self.sciezka, tryb, encoding="utf-8",
                          errors="replace", newline="\n") as fh:
                    fh.write(f"{naglowek}\n\n{tekst.strip()}\n\n")
                self._od_nowa = False
                _przytnij(self.sciezka)
        # Nie samo `OSError` (plik zajęty, dysk pełny, brak praw): połówka
        # emoji w streszczeniu dawała `UnicodeEncodeError`, który wychodził
        # z `wywolaj_llm` i kasował opłaconą odpowiedź (audyt 19.24).
        except Exception:  # noqa: BLE001
            pass


def _przytnij(sciezka: Path) -> None:
    """Ponad limitem zostaje młodsza połowa, od początku pierwszego pełnego wpisu."""
    if sciezka.stat().st_size <= LIMIT_BAJTOW:
        return
    reszta = sciezka.read_bytes()[-(LIMIT_BAJTOW // 2):]
    wpis = reszta.find(b"\n## ")
    # Bez granicy wpisu (jeden ogromny) tniemy na granicy linii: środek znaku
    # UTF-8 dałby plik, którego edytor nie otworzy jako tekstu.
    od = wpis + 1 if wpis >= 0 else reszta.find(b"\n") + 1
    sciezka.write_bytes(reszta[od:])


def podlacz(klient: Any, panel: str) -> Any:
    """Klient LLM panelu GUI z zapisem do ``myslenie_ai.txt``. ``None`` → ``None``."""
    if klient is not None:
        klient.myslenie_zapis = DziennikMyslenia(
            os.path.join(sciezki.KATALOG_BAZOWY_STR, PLIK_APLIKACJI), opis=panel)
    return klient


def dziennik_brata(root: Path, brat: str) -> DziennikMyslenia:
    """Zapis jednego przebiegu autotłumacza: ``skrypty/myslenie_<brat>.md``."""
    nazwa = brat.removeprefix("buduj_wielojezyczne_") or "brat"
    return DziennikMyslenia(root / "skrypty" / f"myslenie_{nazwa}.md", od_nowa=True)
