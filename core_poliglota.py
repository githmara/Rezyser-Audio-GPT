"""
core_poliglota.py – Silnik modułu „Poliglota AI".

Cały Python-owy „brain" modułu Poliglota: ładowanie reguł z plików YAML
w folderze ``dictionaries/`` i ich stosowanie wg wskazanego trybu i języka.

Publiczne API (prosty, wysokopoziomowy interfejs używany przez GUI):

    import core_poliglota

    # lista dostępnych wariantów (do wypełnienia ComboBoxa w GUI):
    core_poliglota.lista_wariantow(tryb="Rezyser",  jezyk="pl")
    core_poliglota.lista_wariantow(tryb="Szyfrant", jezyk="pl")

    # przetwarzanie tekstu (opcje to MUTOWALNY dict — silnik dopisuje do
    # niego kanał zwrotny: _segmenty_wynikowe, przesuniecie_faktyczne):
    opcje = {"przesuniecie": 7}          # parametry zależne od algorytmu
    wynik = core_poliglota.przetworz(
        tekst,
        tryb="Szyfrant",       # lub "Rezyser"
        jezyk="pl",
        wariant="cezar",       # id z YAML (np. "islandzki", "odwracanie")
        opcje=opcje,
    )

    # metadane pomocne przy zapisie pliku wynikowego:
    core_poliglota.kod_iso(tryb="Rezyser", jezyk="pl",
                           wariant="islandzki", opcje={})
    core_poliglota.sufiks_nazwy_pliku(tryb, jezyk, wariant,
                                      oryginalna_nazwa, opcje)
    core_poliglota.zapisz_wynik(...)          # HTML / DOCX / TXT z tagiem lang

Tłumacz AI (OpenAI) znajduje się w osobnym module: ``tlumacz_ai.py``.

Konwencja nazewnicza w YAML-ach (dictionaries/):

    dictionaries/
    └── <jezyk>/                          # "pl" (docelowo też "en", "de", …)
        ├── podstawy.yaml                  # polskie_znaki + alfabet
        ├── akcenty/                       # Tryb Reżysera
        │   └── <id>.yaml                  # np. islandzki.yaml
        └── szyfry/                        # Tryb Szyfranta
            └── <id>.yaml                  # np. odwracanie.yaml

Silnik skanuje te foldery leniwie (cache) i nie wymaga żadnej rejestracji
nowych plików w kodzie – wystarczy wrzucić YAML i uruchomić aplikację.
"""

from __future__ import annotations

import copy
import difflib
import os
import random
import re
import sys
from dataclasses import dataclass
from typing import Any, Callable

import yaml

# python-docx potrzebne tylko do zapisu .docx – importujemy globalnie,
# bo GUI i tak ma tę zależność.
import docx
from docx.oxml.ns import qn
from docx.oxml.shared import OxmlElement

from num2words import num2words

import czyszczenie_tekstu
import detektor_pism
import jezyki_lingua
import sciezki
# v18.24.2: wspólny rejestr powodów pominięcia pliku reguł (patrz
# `gui_diagnostyka`). Import jest jednokierunkowy i bez ryzyka cyklu —
# `przepisy_rezysera` ciągnie tylko `os`/`sys`/`yaml`/`sciezki`.
from przepisy_rezysera import (
    POWOD_KSZTALT,
    POWOD_LINGUA,
    POWOD_PARSE,
    opis_bledu_yaml,
    zglos_pominiecie,
)

# 13.5: detekcja języka oparta na ``lingua-language-detector``.
# Lingua jest deterministyczna z założenia (operuje na n-gramowych modelach
# statystycznych, nie na losowych próbkach), znacznie dokładniejsza dla
# krótkich tekstów niż dawne ``langdetect``, i — co dla nas kluczowe — pozwala
# zawęzić zestaw rozpoznawanych języków do tych, dla których faktycznie mamy
# słowniki w ``dictionaries/``. Dzięki temu detektor nigdy nie zwróci kodu
# języka, którego silnik i tak nie umiałby przetworzyć.
#
# Builder ładuje modele leniwie przy pierwszej detekcji (~1–2 s, ~100 MB RAM),
# dlatego trzymamy go za lazy singletonem ``_zbuduj_detektor_lingua``,
# uruchamianym dopiero przy realnym wywołaniu, nie w czasie importu modułu.
try:
    from lingua import Language as _LinguaLanguage
    from lingua import LanguageDetectorBuilder as _LinguaBuilder
except ImportError:                                             # pragma: no cover
    _LinguaLanguage = None   # type: ignore[assignment]
    _LinguaBuilder = None    # type: ignore[assignment]


# =============================================================================
# Ścieżki, stałe i cache
# =============================================================================
_ROOT_DIR = sciezki.KATALOG_BAZOWY_STR
DICTIONARIES_DIR = os.path.join(_ROOT_DIR, "dictionaries")

# Mapowanie nazw trybów → podfolderów języka
TRYB_REZYSER = "Rezyser"
TRYB_SZYFRANT = "Szyfrant"

_FOLDER_DLA_TRYBU: dict[str, str] = {
    TRYB_REZYSER:  "akcenty",
    TRYB_SZYFRANT: "szyfry",
}

# Cache wczytanych danych (thread-safe dla odczytu – yaml.safe_load zwraca kopię)
_CACHE_PODSTAWY:  dict[str, dict]       = {}          # jezyk → dict
_CACHE_WARIANTOW: dict[tuple[str, str], list[dict]] = {}   # (tryb, jezyk) → lista


# =============================================================================
# Funkcje niskiego poziomu – czyste, bezstanowe, używane przez akcenty i szyfry
# =============================================================================

def normalizuj_liczby(tekst: str, jezyk: str = "pl") -> str:
    """Zamienia cyfrowe zapisy liczb na słowa (np. ``123`` → ``sto dwadzieścia trzy``).

    13.3: parametr ``jezyk`` decyduje, w jakim języku ``num2words`` rozwija
    cyfrę. Domyślnie ``"pl"`` — backward-compat. Akcent angielski musi
    przekazać ``"en"`` (``123`` → ``one hundred and twenty-three``), bo
    inaczej w angielski tekst wkleilibyśmy polskie słowa.

    Liczby, których biblioteka nie potrafi zapisać dla danego języka
    (nieznane locale, bardzo duże wartości), zostawiamy w oryginale —
    lepiej zostawić cyfry niż wybuchnąć.
    """
    def zamien(match: re.Match[str]) -> str:
        if match.group().startswith("&"):      # encja numeryczna: „&#160;” zostaje
            return match.group()
        try:
            return num2words(match.group(), lang=jezyk)
        except Exception:
            return match.group()
    # Audyt 19.23: „&#160;” dawało „&#sto sześćdziesiąt;” (dosłownie w wyniku).
    return re.sub(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);|\d+", zamien, tekst)


def sklej_pojedyncze_litery(tekst: str) -> str:
    """Scala SERIE wiszących pojedynczych liter (np. „w y s” → „wys”).

    Audyt 18.12 (W-2): dawny wzorzec ``\\b([a-z])\\s+`` sklejał KAŻDĄ
    pojedynczą literę z następnym wyrazem — a jednoliterowe SŁOWA to
    codzienność (pl „w/z/i/a/o/u”, es „y”, it „e”, transliteracje ru
    „v/i/u/s/k”): „brzmi w trzcinie”→„bzhmi vtzhcinie”, „couldn't say”→
    „couldn'tsay” (apostrof tworzy granicę słowa). Sklejamy więc tylko
    ciąg CO NAJMNIEJ DWÓCH samotnych liter — faktyczne rozstrzelenie
    („s z c z y t”→„szczyt”), nie słowo-literę przed normalnym wyrazem.
    """
    def _sklej(m: re.Match[str]) -> str:
        return re.sub(r"\s+", "", m.group(0))
    return re.sub(r"(?i)\b[a-z](?:\s+[a-z]\b)+(?!\w)", _sklej, tekst)


# Didaskalia nawiasowe usuwamy po KSZTAŁCIE (para nawiasów), nigdy po treści:
# rodzina ASCII ``()`` i pełnej szerokości ``（）`` (pismo CJK), żeby przyszła
# paczka nie potrzebowała linijki Pythona. Treść dopasowania nie przekracza
# PUSTEJ linii, więc twardo zawijany nawias łapie się cały, ale sierocy „("
# nie zje dwóch akapitów (zmierzone przed 18.27: akapit z otwarciem nawiasu,
# pusta linia, drugi akapit z domknięciem — całość schodziła do jednego
# zdania). Nawiasy OTWIERAJĄCE są wyłączone z treści: dopasowanie startuje od
# najgłębszego otwarcia, więc niedomknięty nawias nie pochłania prozy w drodze
# do następnego domknięcia.
_RE_DIDASKALIA = re.compile(
    r"[(（](?:[^()（）\n]|\n(?!\s*\n))*[)）]"
)

# Wielokropek typograficzny: cała higiena kropek niżej jest zapisana na ASCII,
# a „…" (U+2026) sypią i książki, i model. Zwijamy go przed regułami kropek,
# żeby te same reguły objęły oba zapisy.
_WIELOKROPEK = "…"


def _usun_didaskalia(tekst: str) -> str:
    """Usuwa nawiasowe didaskalia, także zagnieżdżone, do punktu stałego.

    Jeden przebieg zostawiłby po „(mówi (cicho))" resztkę „(mówi )" — czyli
    słowo, które syntezator PRZECZYTA. Powtarzamy więc podstawienie, dopóki
    coś ubywa; limit iteracji chroni przed patologicznym wejściem. Tekst bez
    domknięcia nie daje trafienia, więc pętla kończy się od razu.
    """
    for _ in range(10):
        nowy = _RE_DIDASKALIA.sub("", tekst)
        if nowy == tekst:
            break
        tekst = nowy
    return tekst


def oczysc_tekst_tts(tekst: str, z_normalizacja: bool = True,
                     jezyk: str = "pl") -> str:
    """Oczyszcza tekst pod syntezator mowy (TTS).

    Etapy — wszystkie poza pierwszym są NIEZALEŻNE od języka wejścia:
      1. (opcjonalnie) normalizacja liczb w języku ``jezyk`` — jedyny etap
         językowy, por. :func:`normalizuj_liczby`;
      2. znaczniki zapisu: gwiazdki, znaki ``=``, hashtagi nagłówków
         Markdown (składnia zapisu nie ma języka);
      3. nawiasowe didaskalia (:func:`_usun_didaskalia`);
      4. higiena interpunkcji: wielokropki (ASCII i „…"), osierocone
         przecinki, wielokrotne spacje.

    Nawiasów KWADRATOWYCH nie tyka — tam żyją tagi mówców (``[Anna]``)
    i audio-tagi ElevenLabs (``[whispers]``). Dawny docstring obiecywał ich
    usuwanie, czego ten kod nigdy nie robił (i nie może).

    18.27: z etapów wypadły reguły zależne od polszczyzny — lista wykrzykników
    (``khh|hh|pff|ahh|ehh``) i frazy „z wplecionymi wdechami" (artefakty
    gpt-4, których model w trybie teatru czytanego już nie produkuje).
    Zmierzone: dla ``ru`` („Кхх", „Пфф") i ``fi`` („Öhh") były no-opem, a dla
    ``is`` szkodliwe — kasowały autorskie „Pff," i „Ahh," z dialogu, bo te
    przypadkiem stoją w liście ASCII. Lista wykrzykników per język byłaby
    długiem bez końca, a wejściem Poligloty jest DOWOLNY plik z dysku, gdzie
    taki dźwięk bywa treścią autora, nie artefaktem. Paczka, która chce wyciąć
    własną frazę, robi to danymi: ``zamiany:`` w ``akcenty/oczyszczenie*.yaml``
    przyjmuje ``regex: true`` z pustą ``zamiana``. Niezmiennika pilnuje
    ``test_oczyszczanie_tts.py`` (bramki: G1 — brak literału językowego
    w ścieżce czyszczenia, G2 — symetria wyniku między paczkami).
    """
    if z_normalizacja:
        tekst = normalizuj_liczby(tekst, jezyk)
    tekst = re.sub(r"[\*=]+", "", tekst)
    tekst = re.sub(r"^#+\s*", "", tekst, flags=re.MULTILINE)
    tekst = _usun_didaskalia(tekst)
    tekst = tekst.replace(_WIELOKROPEK, "...")
    tekst = re.sub(r"^\s*,\s*", "", tekst, flags=re.MULTILINE)
    tekst = re.sub(r"([!\?\.])\s*,\s*", r"\1 ", tekst)
    tekst = re.sub(r",\s*\.\.\.", "...", tekst)
    tekst = re.sub(r"(?:\.\s*){4,}", "... ", tekst)
    tekst = re.sub(r"([!\?\.])\s*\.\.\.\s*", r"\1 ", tekst)
    tekst = re.sub(r"^\s*\.\.\.\s*", "", tekst, flags=re.MULTILINE)
    tekst = re.sub(r"\.\.\.([^\s\.])", r"... \1", tekst)
    tekst = re.sub(r" {2,}", " ", tekst)
    return tekst.strip()


def procesuj_z_ochrona_tagow(tekst: str, funkcja: Callable[[str], str]) -> str:
    """Stosuje ``funkcja`` tylko do zwykłego tekstu, pomijając tagi HTML.

    Dzieli wejście na naprzemienne fragmenty „tekst” / „<tag>”; funkcja
    przetwarzająca trafia wyłącznie na pozycje parzyste listy.
    """
    parts = re.split(r"(<[^>]+>)", tekst)
    for i in range(0, len(parts), 2):
        parts[i] = funkcja(parts[i])
    return "".join(parts)


def _kontekst_wersalikami(tekst: str, poczatek: int, koniec: int) -> bool:
    """Czy trafienie ``[poczatek, koniec)`` leży w słowie pisanym WERSALIKAMI.

    Rozszerza trafienie do granic wyrazu (maksymalny ciąg liter dowolnego
    pisma) i pyta o małą literę: jej brak przy co najmniej dwóch literach,
    z których co najmniej jedna jest wielka, to tekst pisany wersalikami.
    Wzorzec ze spacją (`` SP`` → ``ШП`` w ``de/rosyjski``) dotyka DWÓCH
    wyrazów — wtedy wersalikami musi być całość, inaczej podniesienia nie ma.

    Progu „dwie litery" pilnuje świadomie: samotne „Ж" to inicjał albo
    początek zdania, nie krzyk, więc zostaje przy „Zh".
    """
    i = poczatek
    while i > 0 and tekst[i - 1].isalpha():
        i -= 1
    j = koniec
    while j < len(tekst) and tekst[j].isalpha():
        j += 1
    litery = [z for z in tekst[i:j] if z.isalpha()]
    if len(litery) < 2 or any(z.islower() for z in litery):
        return False
    return any(z.isupper() for z in litery)


def _moze_podniesc_wersaliki(wzor: str, zamiana: str, *, regex: bool) -> bool:
    """Czy dla tej reguły podnoszenie wyniku ma szansę cokolwiek zmienić.

    Dwa warunki wykluczające — oba dokładne, nie heurystyczne — trzymają
    ścieżkę wolną (skanowanie trafień) przy garstce reguł z klasy „jedna
    litera źródła, wiele znaków wyniku" (`Ж` → `Zh`), a całą resztę
    zostawiają szybkiemu ``str.replace``/``re.sub``:

      * wynik bez małej litery → podniesienie jest tożsamością;
      * wzorzec z małą literą → trafi wyłącznie w tekst z małą literą,
        więc kontekstem nigdy nie będą wersaliki. Dla ``regex: true`` tego
        warunku NIE stosujemy: mała litera we wzorcu bywa częścią klasy
        (``[a-z]``), a flaga ``(?i)`` pozwala jej dopasować wielką.
    """
    if not wzor or not any(z.islower() for z in zamiana):
        return False
    if regex:
        return True
    return not any(z.islower() for z in wzor)


def _zamien_literalnie(tekst: str, wzor: str, zamiana: str) -> str:
    """``str.replace`` z podniesieniem wyniku w wyrazach pisanym wersalikami."""
    wynik: list[str] = []
    poz = 0
    while True:
        trafienie = tekst.find(wzor, poz)
        if trafienie < 0:
            wynik.append(tekst[poz:])
            return "".join(wynik)
        koniec = trafienie + len(wzor)
        wynik.append(tekst[poz:trafienie])
        wynik.append(zamiana.upper()
                     if _kontekst_wersalikami(tekst, trafienie, koniec)
                     else zamiana)
        poz = koniec


def _zastosuj_zamiany(tekst: str, zamiany: list[dict]) -> str:
    """Stosuje listę par ``{wzor, zamiana, regex?}`` z pliku YAML.

    Wzory oznaczone ``regex: true`` używają ``re.sub``, pozostałe są
    traktowane jako zwykłe stringi i zamieniane przez ``str.replace``.

    18.22: **wynik reguły trafionej w wyrazie pisanym WERSALIKAMI jest
    podnoszony do wersalików.** Reguła jednoliterowa z wielo-znakowym
    wynikiem (`Ж` → `Zh`, `Þ` → `Th`, `ß` → `ss`) jest poprawna dla
    „Ждать", a dla „ЖДАТЬ" dawała „ZhDAT'". Wariantu w danych dosypać się
    nie da (wzorzec ma tylko jedną literę, więc nie ma czego odmieniać
    wielkością — patrz kanon ALL-CAPS z v18.21, który domknął wzorce
    WIELOLITEROWE), a reguła pozycyjna na literę byłaby ~120 pozycjami
    długu w danych. Krok jest bezwarunkowy: dotyczy zarówno pre-passu
    ``usun_polskie_znaki``, jak i właściwych ``zamiany``, w Reżyserze
    i w Poliglocie jednakowo.
    """
    for para in zamiany:
        wzor    = para.get("wzor", "")
        zamiana = para.get("zamiana", "")
        regex   = bool(para.get("regex"))
        # 19.21 (audyt F7): wzorca nie ma w tekście → `replace` i tak nic nie
        # zmieni, a sprawdzenie wersalików kosztowało 1,7 mln wywołań na książkę.
        if not regex and (not wzor or wzor not in tekst):
            continue
        if not _moze_podniesc_wersaliki(wzor, zamiana, regex=regex):
            tekst = re.sub(wzor, zamiana, tekst) if regex else tekst.replace(wzor, zamiana)
            continue
        if regex:
            tekst = re.sub(
                wzor,
                lambda m: (m.expand(zamiana).upper()
                           if _kontekst_wersalikami(m.string, m.start(), m.end())
                           else m.expand(zamiana)),
                tekst,
            )
        else:
            tekst = _zamien_literalnie(tekst, wzor, zamiana)
    return tekst


def _ostrzez_o_lancuchu_zamian(zamiany: list[dict], kontekst: str) -> None:
    """Loguje WARN, gdy ``zamiana`` reguły #i zawiera ``wzor`` reguły #j>i.

    Wykrywa klasyczną pułapkę sekwencyjnego ``str.replace``: reguła
    wprowadzająca znak, który łapie późniejsza reguła w tej samej liście,
    daje niezamierzony wynik (np. ``ñ → nj`` PRZED ``j → x`` produkuje
    ``ñ → nx``, nie ``nj``). Pomija pary z ``regex: true`` — heurystyka
    substring jest tam zwodnicza (np. ``\\d`` zawsze pasuje do każdej
    zamiana zawierającej cyfrę).

    Wywoływana raz przy ładowaniu wariantu (akcent / szyfr) w
    :func:`_zaladuj_warianty`. Tylko log WARN — nigdy nie blokuje
    ładowania pliku, bo niektóre „pętle" są celowe (np. transliteracja
    diakrytyków: ``ó → o``, potem dla docelowego TTS ``o → u``;
    rozpad dwuznaku ``szcz → shch``, potem ``ch → h``).

    Format outputu: JEDNA linia agregatu per plik. Listujemy maksymalnie
    3 pierwsze trafienia + ile dodatkowych pominęliśmy. Nie spamujemy
    stdout przy 60+ regułach w jednym akcencie.

    Issue #15 (v15.3.1): autor paczki ES wpadł w pętlę w GUI Managera
    Reguł, który nie ostrzegał o sekwencyjności listy. Walidacja w silniku
    daje WARN w stdout/logu przy starcie aplikacji z konsoli.
    """
    pary = [(p.get("wzor", ""), p.get("zamiana", ""), bool(p.get("regex")))
            for p in zamiany if isinstance(p, dict)]
    trafienia: list[str] = []
    for i, (wzor_i, zam_i, regex_i) in enumerate(pary):
        if not zam_i or regex_i:
            continue
        for j in range(i + 1, len(pary)):
            wzor_j, _, regex_j = pary[j]
            if not wzor_j or regex_j:
                continue
            if wzor_j in zam_i:
                trafienia.append(
                    f"#{i+1} ({wzor_i!r}->{zam_i!r}) -> #{j+1} ({wzor_j!r}->...)"
                )
                break  # pierwszy match per regula i — nie dubluj diagnostyki
    if not trafienia:
        return
    podglad = "; ".join(trafienia[:3])
    reszta = f" (+{len(trafienia) - 3} kolejnych)" if len(trafienia) > 3 else ""
    _dev_log(
        f"WARN {kontekst}: {len(trafienia)} potencjalnych "
        f"petli sekwencyjnego str.replace -> {podglad}{reszta}. "
        f"Jesli celowe (rozpad dwuznaku w pipeline) - zignoruj; jesli niezamierzone "
        f"(klasyk: ñ->nj przed j->x daje nx) - zamien TARGET pierwszy, SOURCE potem."
    )


def _usun_polskie_znaki(tekst: str, podstawy: dict) -> str:
    """Pre-pass paczki: obce znaki → pismo paczki wg ``podstawy.yaml``.

    Funkcja NIE normalizuje liczb samodzielnie – to robi pipeline akcentu
    (flaga ``normalizuj_liczby`` w YAML-u akcentu).

    v19.17 — greka: warianty litery greckiej (tonos, politonik, symbole
    matematyczne ``ϕ ϑ ϵ``, znak mikro, znak omu) najpierw sprowadzone do 24
    liter bazowych — przez Unicode, nie tablicę, bo wariantów jest kilkaset —
    a potem zwykła tablica ``polskie_znaki`` (litera → jej transliteracja:
    ``λόγος`` → ``logos``). Nazwę samotnej litery (``π`` → ``pi``) rozwija
    osobny krok, :func:`_rozwin_nazwy_liter`, wołany przez akcent, oczyszczenie
    i przepust natywny (:func:`_prepass_dla_glosu`) — nigdy przez szyfr.
    """
    tekst = _sprowadz_greke(tekst, podstawy)
    return _zastosuj_zamiany(tekst, podstawy.get("polskie_znaki", []))


# -----------------------------------------------------------------------------
# Greka (v19.17)
# -----------------------------------------------------------------------------
# Litery bazowe budowane z kodów, nie wpisane literą (pułapka escape'ów
# narzędzi agenta). 24 małe α–ω bez końcowej ς (U+03C2) i 24 wielkie Α–Ω bez
# nieprzydzielonego U+03A2.
GRECKIE_MALE: str = "".join(chr(c) for c in range(0x03B1, 0x03CA) if c != 0x03C2)
GRECKIE_WIELKIE: str = "".join(chr(c) for c in range(0x0391, 0x03AA) if c != 0x03A2)
_SIGMA = chr(0x03C3)
_SIGMA_KONCOWA = chr(0x03C2)


def _zbuduj_mape_greki() -> dict[str, str]:
    """Wariant litery greckiej → jej litera bazowa (NFKD bez znaków łączących).

    Zakresy: Greek and Coptic, Greek Extended (politonik), Mathematical
    Alphanumeric Symbols (pogrubiona/kursywna greka), plus ``µ`` (U+00B5,
    znak mikro z klawiatury) i ``Ω`` (U+2126, znak omu). Bierzemy tylko to,
    co rozkłada się DOKŁADNIE do jednej z 48 liter bazowych — koptyjskie
    litery i nabla zostają poza mapą, bo nie są greką czytaną w tekście.
    """
    import unicodedata
    baza = set(GRECKIE_MALE + GRECKIE_WIELKIE)
    mapa = {_SIGMA_KONCOWA: _SIGMA}
    kody = [*range(0x0370, 0x0400), *range(0x1F00, 0x2000),
            *range(0x1D6A8, 0x1D7CC), 0x00B5, 0x2126]
    for kod in kody:
        znak = chr(kod)
        if znak in baza:
            continue
        rdzen = "".join(c for c in unicodedata.normalize("NFKD", znak)
                        if not unicodedata.combining(c))
        if rdzen == _SIGMA_KONCOWA:
            rdzen = _SIGMA
        if len(rdzen) == 1 and rdzen in baza:
            mapa[znak] = rdzen
    return mapa


MAPA_WARIANTOW_GREKI: dict[str, str] = _zbuduj_mape_greki()
_TABLICE_GREKI: dict[str, dict[int, str]] = {}
_REGEXY_NAZW: dict[tuple, tuple[re.Pattern, dict[str, str]]] = {}


def _sprowadz_greke(tekst: str, podstawy: dict) -> str:
    """Krok 1 pre-passu: wariant greckiej litery → litera bazowa.

    Litera stojąca w ``alfabet`` paczki jest jej własna i zostaje — przyszła
    paczka ``el`` nie straci akcentu graficznego we własnym tekście.
    """
    alfabet = str(podstawy.get("alfabet") or "")
    tablica = _TABLICE_GREKI.get(alfabet)
    if tablica is None:
        wlasne = set(alfabet) | set(alfabet.lower())
        tablica = {ord(z): b for z, b in MAPA_WARIANTOW_GREKI.items()
                   if z not in wlasne}
        _TABLICE_GREKI[alfabet] = tablica
    return tekst.translate(tablica)


def _rozwin_nazwy_liter(tekst: str, podstawy: dict) -> str:
    """Akcent, PIERWSZY krok: samotna litera z ``nazwy_liter`` → jej nazwa.

    „Samotna" = żaden sąsiad nie jest literą: cyfra, łącznik, spacja, nawias
    i apostrof granicą są, litera innego pisma — nie (``μg`` zostaje do
    transliteracji jako ``mg``). Klucze ``nazwy_liter`` są małe; wielka litera
    dostaje tę samą nazwę.

    Musi iść PRZED normalizacją liczb (zmierzone przy wdrożeniu: „2π" po
    `normalizuj_liczby` to „dwaπ", litera traci samotność i wychodzi „dwap").
    Szyfr tego kroku NIGDY nie robi (decyzja maintainera 2026-11-08): „π" po
    szyfrze i odszyfrowaniu ma wrócić jako „p", nie jako dwuliterowe „pi",
    które Cezar przesunąłby w dwie niezwiązane litery szyfrogramu.
    """
    tekst = _sprowadz_greke(tekst, podstawy)
    # Tylko wpisy jednoznakowe (audyt S2): klasa `[...]` z wieloznakowego
    # `wzor` trafiała pojedynczą literę spoza słownika → KeyError ubijał cały
    # dokument w paczce edytowanej ręcznie / Managerem (bramka audyt_podstaw
    # widzi tylko paczki repo). Wpis o złym kształcie jest pomijany.
    wpisy = tuple((str(w.get("wzor", "")), str(w.get("nazwa", "")))
                  for w in (podstawy.get("nazwy_liter") or [])
                  if isinstance(w, dict) and w.get("wzor") and w.get("nazwa")
                  and len(str(w["wzor"])) == 1)
    if not wpisy:
        return tekst
    zbudowany = _REGEXY_NAZW.get(wpisy)
    if zbudowany is None:
        nazwy: dict[str, str] = {}
        for wzor, nazwa in wpisy:
            nazwy[wzor] = nazwa
            if len(wzor.upper()) == 1:
                nazwy.setdefault(wzor.upper(), nazwa)
        klasa = "".join(re.escape(z) for z in sorted(nazwy))
        wzorzec = re.compile(f"(?<![^\\W\\d_])[{klasa}](?![^\\W\\d_])")
        zbudowany = (wzorzec, nazwy)
        _REGEXY_NAZW[wpisy] = zbudowany
    wzorzec, nazwy = zbudowany

    def _nazwa(m: re.Match) -> str:
        # Cyfra tuż obok dostaje spację: liczba zamienia się potem w słowo,
        # a „2π" bez niej dawało jedno sklejone „dwapi" (zmierzone).
        przed = " " if m.start() > 0 and tekst[m.start() - 1].isdigit() else ""
        po = " " if m.end() < len(tekst) and tekst[m.end()].isdigit() else ""
        return przed + nazwy.get(m.group(0), m.group(0)) + po

    return wzorzec.sub(_nazwa, tekst)


def _prepass_dla_glosu(tekst: str, podstawy: dict) -> str:
    """Pełny pre-pass paczki w tekście, który NIE przechodzi przez akcent (v19.17).

    Dotyczy narzędzia ``oczyszczenie`` i przepustu natywnego (akapit już
    w języku głosu) — czyli każdej ścieżki Reżysera poza Naprawiaczem Tagów,
    który treści nie zmienia. Kolejność jak w akcencie: samotna litera →
    nazwa (PRZED liczbami), potem tablica ``polskie_znaki``. Litery własnego
    alfabetu paczki tablica nie zawiera (sprawdzone na 9 paczkach), więc
    fińskie ``ä``/``å`` zostają nietknięte.

    Dlaczego pełny, a nie tylko greka (decyzja maintainera 2026-11-09, teoria
    „przepustu natywnego" obalona pomiarem na Cerence): głos wysokiej jakości
    czyta litery własnego języka i najwyżej część angielskiego — polski głos
    spłaszcza ``Müller`` do „muler", a większość obcej łacinki PRZEMILCZA (w
    słowie albo całkiem, nawet przy czytaniu znakami). Grecka litera bez
    greckiego głosu milknie, z greckim głosem idzie jako „2 mikro pi".
    Pre-pass daje to samo spłaszczenie co głos — różnica tylko graficzna — ale
    deterministycznie i bez ciszy. Lepsze brzmienie obcych słów to zadanie
    narzędzi AI świadomych kontekstu, nie czytnika ekranu czytającego w locie.

    Paczka DWUPISMOWA (``ru``: cyrylica + łacinka w ``alfabet``, bo pierścień
    Cezara szyfruje też łacińskie nazwy): jej tablica mapuje łacińskie
    diakrytyki na cyrylicę, co w słowie łacińskim dawało słowo z dwóch pism
    („Wałęsa" → „Waлэнsa", audyt S1) — klasę, którą v19.16 uznało za defekt.
    Tu łacińskie litery słowa pisanego łacinką zostają jak w źródle (jak do
    v19.16); tablica dostaje tylko pozostałe znaki tego słowa.
    """
    tekst = _rozwin_nazwy_liter(tekst, podstawy)
    alfabet = str(podstawy.get("alfabet") or "")
    pisma = {detektor_pism.pismo_znaku(z) for z in alfabet} - {None}
    if detektor_pism.LACINKA not in pisma or len(pisma) < 2:
        return _usun_polskie_znaki(tekst, podstawy)

    def _slowo(m: re.Match) -> str:
        slowo = m.group(0)
        if detektor_pism.dominujace_pismo(slowo) != detektor_pism.LACINKA:
            return _usun_polskie_znaki(slowo, podstawy)
        return "".join(
            z if detektor_pism.pismo_znaku(z) == detektor_pism.LACINKA
            else _usun_polskie_znaki(z, podstawy)
            for z in slowo)

    return re.sub(r"\w+", _slowo, tekst)


# =============================================================================
# Ładowanie plików YAML
# =============================================================================

def _dev_log(komunikat: str) -> None:
    """Strażowany ``print`` na konsolę dewelopera (wzorzec ``core_llm._dev_log``).

    v18.24.2: goły ``print`` w tym module milczał w buildzie ``--windowed``
    (``sys.stdout`` jest tam ``None``, a ``print`` z takim celem nic nie robi),
    więc diagnostyka i tak nie docierała — a przy stdout ZAMKNIĘTYM mogła rzucić
    ``ValueError`` z loadera danych. Guard usuwa oba ryzyka; kanałem dla
    UŻYTKOWNIKA jest rejestr pominięć (:mod:`gui_diagnostyka`).
    """
    try:
        if sys.stdout is not None:
            print(f"[core_poliglota] {komunikat}", file=sys.stdout)
    except Exception:  # noqa: BLE001 — log nigdy nie może ubić wywołania
        pass


def _zaladuj_yaml(sciezka: str) -> dict:
    """Wczytuje pojedynczy plik YAML i zwraca słownik (lub ``{}``).

    v18.24.2: błąd składni trafia do wspólnego rejestru pominięć, bo
    ``akcenty/`` i ``szyfry/`` to pliki, które Manager Reguł sam wystawia
    użytkownikowi do edycji w edytorze tekstu. Bez tego akcent albo szyfr
    znikał z listy Poligloty bez ani jednego słowa wyjaśnienia (w paczce
    ``--windowed`` konsoli nie ma), a raport „reguły sprawdzone" w Managerze
    Reguł obejmowałby tylko część kategorii, które ten Manager pokazuje.
    """
    try:
        with open(sciezka, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        zglos_pominiecie(sciezka, POWOD_PARSE, opis_bledu_yaml(exc))
        return {}
    except Exception as exc:  # noqa: BLE001 — OSError / UnicodeDecodeError
        zglos_pominiecie(sciezka, POWOD_PARSE, str(exc).replace("\n", " "))
        return {}
    # Plik PUSTY (``null`` po wykasowaniu treści) i plik sparsowany do czegoś
    # innego niż mapa (goły skalar, lista) dostają od v18.28.0 wpis o KSZTAŁCIE.
    # Do v18.27.0 obie te ścieżki wracały jako ciche ``{}``, z argumentem „nie
    # umiemy wskazać brakującego pola" — a to był argument za milczeniem o
    # SZCZEGÓLE, nie za milczeniem o pominięciu: akcent albo szyfr znikał
    # z listy Poligloty, choć w Managerze Reguł plik był widoczny i wyglądał na
    # sprawny. Szczegół podajemy uczciwie techniczny (typ korzenia).
    if not isinstance(data, dict):
        zglos_pominiecie(sciezka, POWOD_KSZTALT, type(data).__name__)
        return {}
    return data


def wyczysc_cache() -> None:
    """Zapomina wczytane podstawy i warianty (akcenty/szyfry).

    Odpowiednik ``przepisy_rezysera.wyczysc_cache`` — wołany przez „Odśwież"
    w Managerze Reguł (v18.24.2), żeby poprawka pliku akcentu albo szyfru
    działała bez zamykania aplikacji. Rejestr powodów pominięcia czyści
    ``przepisy_rezysera``, bo jest wspólny dla wszystkich loaderów.

    Od v18.26.1 zeruje TAKŻE mapowanie i singleton detektora ``lingua``.
    Wcześniej „Odśwież" nie dotykało ani jednego, ani drugiego, więc obietnica
    „naprawa bez restartu" nie obejmowała detekcji języka: paczka DODANA
    w Managerze Reguł nie wchodziła do detektora do zamknięcia aplikacji,
    a poprawiona wartość ``lingua:`` (np. ``NORWEGIAN`` → ``BOKMAL``) nadal
    była tą błędną — przy czym NIC tego użytkownikowi nie mówiło.

    Budowa detektora ładuje modele n-gramowe i jest kosztowna, ale ta funkcja
    chodzi wyłącznie z jawnej akcji użytkownika (jedyny wołający to
    ``gui_diagnostyka.przeskanuj_reguly``), więc koszt jest zamierzony. Worker
    w tle, który trzyma referencję do starego detektora, dokończy nią pracę —
    obiekt jest niemutowalny, a kolejne wywołanie zbuduje świeży.
    """
    global _LINGUA_MAPOWANIE_CACHE, _LINGUA_DETEKTOR, _LINGUA_DETEKTOR_BLD_FAILED
    _CACHE_PODSTAWY.clear()
    _CACHE_WARIANTOW.clear()
    _LINGUA_MAPOWANIE_CACHE = None
    _LINGUA_DETEKTOR = None
    _LINGUA_DETEKTOR_BLD_FAILED = False
    _CACHE_ALFABETOW_PACZEK.clear()
    _CACHE_OBECNYCH.clear()


# {tuple(kody) | None: {kod: alfabet}} — audyt N5: listdir + isfile przy każdym
# akapicie cyrylicy i węźle Naprawiacza kosztowały 3× czas dokumentu.
_CACHE_ALFABETOW_PACZEK: dict[tuple[str, ...] | None, dict[str, str]] = {}


def _zaladuj_podstawy(jezyk: str) -> dict:
    """Zwraca dict z ``<jezyk>/podstawy.yaml`` (cache w pamięci)."""
    if jezyk in _CACHE_PODSTAWY:
        return _CACHE_PODSTAWY[jezyk]

    sciezka = os.path.join(DICTIONARIES_DIR, jezyk, "podstawy.yaml")
    if not os.path.exists(sciezka):
        _dev_log(f"Brak pliku podstaw dla jezyka {jezyk}: {sciezka}")
        _CACHE_PODSTAWY[jezyk] = {}
        return _CACHE_PODSTAWY[jezyk]

    _CACHE_PODSTAWY[jezyk] = _zaladuj_yaml(sciezka)
    return _CACHE_PODSTAWY[jezyk]


def slowa_akcentu(jezyk: str) -> list[str]:
    """Zwraca listę słów-wyzwalaczy parsera akcentów dla danego języka.

    13.3+: pole ``slowo_akcent`` w ``dictionaries/<jezyk>/podstawy.yaml``
    zawiera listę słów (lower-case), które ``core_rezyser`` traktuje jako
    znacznik „tu mowa o akcencie X" w Księdze Świata. Funkcja zwraca:

      * listę z YAML-a, gdy pole istnieje i jest niepuste,
      * fallback ``["akcent"]`` dla starszych paczek bez pola lub gdy
        plik podstaw nie istnieje (zachowanie sprzed 13.3).

    Wynik jest płaską listą stringów; wpisy nie-stringowe filtrujemy
    defensywnie (gdyby ktoś wpisał liczbę albo zagnieżdżoną listę).
    """
    podstawy = _zaladuj_podstawy(jezyk)
    surowe = podstawy.get("slowo_akcent")
    if not isinstance(surowe, list):
        return ["akcent"]
    czyste = [str(s).strip().lower() for s in surowe if isinstance(s, str) and s.strip()]
    return czyste or ["akcent"]


def _zaladuj_warianty(tryb: str, jezyk: str) -> list[dict]:
    """Zwraca listę wszystkich wariantów (akcentów/szyfrów) dla pary tryb+język.

    Rezultat jest sortowany wg pola ``kolejnosc`` (rosnąco) z YAML-i,
    a jako tie-breaker używana jest etykieta (alfabetycznie).
    """
    klucz = (tryb, jezyk)
    if klucz in _CACHE_WARIANTOW:
        return _CACHE_WARIANTOW[klucz]

    podfolder = _FOLDER_DLA_TRYBU.get(tryb)
    if podfolder is None:
        _CACHE_WARIANTOW[klucz] = []
        return []

    katalog = os.path.join(DICTIONARIES_DIR, jezyk, podfolder)
    if not os.path.isdir(katalog):
        _CACHE_WARIANTOW[klucz] = []
        return []

    warianty: list[dict] = []
    for nazwa_pliku in os.listdir(katalog):
        if not nazwa_pliku.lower().endswith((".yaml", ".yml")):
            continue
        cfg = _zaladuj_yaml(os.path.join(katalog, nazwa_pliku))
        if not cfg:
            continue
        if "id" not in cfg:
            cfg["id"] = os.path.splitext(nazwa_pliku)[0]
        if "etykieta" not in cfg:
            cfg["etykieta"] = cfg["id"]
        cfg.setdefault("kolejnosc", 999)
        # 15.3.1: WARN dla potencjalnych pętli sekwencyjnego str.replace.
        # OPT-IN przez ENV var REZYSER_VALIDATE_ZAMIANY=1 — bo wiele celowych
        # pipeline'ów (rozpad dwuznaków typu szcz→shch→sh) trygruje fałszywie
        # pozytywne WARN-y, które spamowałyby stdout NVDA-userów przy każdym
        # starcie aplikacji. Autor paczki debugujący pętlę a la #15
        # (ñ→nj/j→x) świadomie ustawia ENV var w VS Code / batchu i widzi
        # diagnostykę zaraz po starcie aplikacji z konsoli.
        if os.environ.get("REZYSER_VALIDATE_ZAMIANY"):
            zamiany_cfg = cfg.get("zamiany")
            if isinstance(zamiany_cfg, list) and zamiany_cfg:
                _ostrzez_o_lancuchu_zamian(
                    zamiany_cfg, f"{jezyk}/{podfolder}/{nazwa_pliku}",
                )
        warianty.append(cfg)

    warianty.sort(key=lambda c: (c.get("kolejnosc", 999), c.get("etykieta", "")))
    _CACHE_WARIANTOW[klucz] = warianty
    return warianty


# =============================================================================
# Publiczne API – listowanie i wyszukiwanie wariantów
# =============================================================================

def lista_wariantow(tryb: str, jezyk: str = "pl") -> list[dict]:
    """Zwraca listę wariantów do wypełnienia ComboBox w GUI.

    Każdy element to słownik z *przynajmniej* kluczami ``id``, ``etykieta``,
    ``opis``, ``iso``, ``kategoria``. GUI zazwyczaj interesuje tylko
    ``etykieta`` (widoczna w liście) i ``id`` (przekazywane do
    :func:`przetworz`). Pozostałe pola mogą być przydatne w tooltipach.
    """
    return list(_zaladuj_warianty(tryb, jezyk))


def wariant_po_id(tryb: str, jezyk: str, id_: str) -> dict | None:
    """Zwraca surową konfigurację wariantu (z YAML) po jego ``id``, lub ``None``."""
    for cfg in _zaladuj_warianty(tryb, jezyk):
        if cfg.get("id") == id_:
            return cfg
    return None


def wariant_po_etykiecie(tryb: str, jezyk: str, etykieta: str) -> dict | None:
    """Zwraca surową konfigurację wariantu po jego ``etykieta`` (widocznej w GUI)."""
    for cfg in _zaladuj_warianty(tryb, jezyk):
        if cfg.get("etykieta") == etykieta:
            return cfg
    return None


# =============================================================================
# Publiczne API – detekcja języka tekstu źródłowego (multi-language ready)
# =============================================================================
#
# Kontekst: dziś GUI Poligloty hardkoduje ``JEZYK_BAZOWY = "pl"`` i wywołuje
# ``langdetect.detect()`` tylko do ostrzegania użytkownika. Gdy powstaną
# drugie, trzecie `dictionaries/<kod>/`, GUI będzie musiał podmienić hardkod
# na wynik :func:`wykryj_jezyk_zrodlowy` – infrastruktura jest już gotowa.

# 15.3: dwie bazy referencyjne (pl rdzeń projektu + en międzynarodowy fallback)
# muszą zawierać identyczny zestaw plików konceptualnie wspólnych. Eliminacja
# stuba referencyjnego — gdyby en zabrakło pliku `opowiesci/baza.yaml`, fallback
# `opowiesci_ai._zaladuj_przepis` (pl → en) ciszą zawiedzie.
_JEZYKI_REFERENCYJNE: tuple[str, ...] = ("pl", "en")

# 15.3: cztery podfoldery językowe + dodatkowy `opowiesci/` (wymóg silnika 5).
_PODFOLDERY_JEZYKOWE: tuple[str, ...] = ("akcenty", "szyfry", "rezyser", "opowiesci")

# 15.3: pliki w `akcenty/` wspólne dla wszystkich języków (narzędzia czyszczenia).
# Pozostałe `akcenty/<jezyk>.yaml` to akcenty obcojęzyczne — reguła natywności
# (każdy z N wdrożonych języków minus własny natywny = N-1 plików) sprawia, że
# zawartość per-język się różni i nie nadaje się do crosschecku 1:1 między
# bazami referencyjnymi pl ↔ en.
_NARZEDZIA_AKCENTOW: frozenset[str] = frozenset({
    "oczyszczenie.yaml",
    "oczyszczenie_bez_liczb.yaml",
    "oczyszczenie_bez_zmian.yaml",
    "naprawiacz_tagow.yaml",
})


def _pliki_yaml_jezyka(kod: str) -> set[str]:
    """Względne ścieżki wszystkich plików ``*.yaml`` w ``dictionaries/<kod>/``.

    Zwraca posixowe ścieżki (``"podstawy.yaml"``, ``"gui/ui.yaml"``,
    ``"akcenty/angielski.yaml"``, ...) niezależnie od OS-a — porównanie między
    językami musi być deterministyczne.
    """
    folder = os.path.join(DICTIONARIES_DIR, kod)
    pliki: set[str] = set()
    if os.path.isfile(os.path.join(folder, "podstawy.yaml")):
        pliki.add("podstawy.yaml")
    if os.path.isfile(os.path.join(folder, "gui", "ui.yaml")):
        pliki.add("gui/ui.yaml")
    for pod in _PODFOLDERY_JEZYKOWE:
        pod_dir = os.path.join(folder, pod)
        if not os.path.isdir(pod_dir):
            continue
        for nazwa in os.listdir(pod_dir):
            if nazwa.endswith(".yaml"):
                pliki.add(f"{pod}/{nazwa}")
    return pliki


def _zestaw_referencyjny(kod: str) -> set[str]:
    """Podzbiór plików języka który MUSI być identyczny między pl i en.

    Pomija akcenty obcojęzyczne (``akcenty/<jezyk>.yaml`` poza whitelistą
    ``_NARZEDZIA_AKCENTOW``), bo te są z definicji per-język inne.
    """
    return {
        p for p in _pliki_yaml_jezyka(kod)
        if not p.startswith("akcenty/")
        or os.path.basename(p) in _NARZEDZIA_AKCENTOW
    }


def _jezyk_kompletny(kod: str) -> bool:
    """Czy folder ``dictionaries/<kod>/`` ma komplet plików pełnej obsługi?

    Kryterium bazowe (każdy język):

      1. ``podstawy.yaml``             – alfabet + transliteracja (Cezar)
      2. ``gui/ui.yaml``               – tłumaczenie warstwy interfejsu
      3. ``akcenty/<id>.yaml``  ≥ 1   – tryb Poligloty
      4. ``szyfry/<id>.yaml``   ≥ 1   – tryb Szyfranta
      5. ``rezyser/<id>.yaml``  ≥ 1   – tryb Reżysera
      6. ``opowiesci/<id>.yaml`` ≥ 1  – tryb Opowieści (15.3)

    Wzmocniony kontrakt dla języków referencyjnych (pl, en):

      Oba muszą zawierać **identyczny zestaw plików** poza akcentami
      obcojęzycznymi (``_zestaw_referencyjny``). Powód: silnik Opowieści
      fallbackuje brakujące przepisy ``<jezyk>/opowiesci/X.yaml`` na
      ``en/opowiesci/X.yaml`` (15.3 zmiana z pl→en, dla parytetu
      międzynarodowego). Jeśli en byłoby stubem fallback cicho zawodzi
      mid-game. Symetrycznie pl jest rdzeniem projektu — brak czegoś
      w pl względem en oznacza niedokończony rdzeń. Crosscheck pomija
      akcenty obcojęzyczne, bo reguła natywności wyklucza akcent własnego
      języka (pl/akcenty/angielski.yaml vs en/akcenty/polski.yaml).

      Jeśli pl LUB en nie spełnia kontraktu — żaden z nich nie pojawi się
      w :func:`dostepne_jezyki_bazowe`. Reszta języków NIE jest filtrowana
      crosscheckiem (brakujące pliki rozwiązuje fallback do en).

    13.9: dodany 5. warunek (``rezyser/``).
    15.3: dodany 6. warunek (``opowiesci/``) + crosscheck pl/en.

    Args:
        kod: dwuliterowy kod języka (nazwa folderu w ``dictionaries/``).

    Returns:
        True gdy wszystkie warunki spełnione, False przy stubach.
    """
    folder = os.path.join(DICTIONARIES_DIR, kod)
    if not os.path.isfile(os.path.join(folder, "podstawy.yaml")):
        return False
    if not os.path.isfile(os.path.join(folder, "gui", "ui.yaml")):
        return False
    for pod in _PODFOLDERY_JEZYKOWE:
        pod_dir = os.path.join(folder, pod)
        if not os.path.isdir(pod_dir):
            return False
        if not any(p.endswith(".yaml") for p in os.listdir(pod_dir)):
            return False
    if kod in _JEZYKI_REFERENCYJNE:
        druga_baza = next(j for j in _JEZYKI_REFERENCYJNE if j != kod)
        if _zestaw_referencyjny(kod) != _zestaw_referencyjny(druga_baza):
            return False
    return True


def dostepne_jezyki_bazowe() -> list[str]:
    """Zwraca posortowaną listę kodów KOMPLETNYCH języków w ``dictionaries/``.

    „Kompletny" oznacza folder spełniający wszystkie sześć warunków
    z :func:`_jezyk_kompletny` (podstawy + gui/ui.yaml + akcenty/ + szyfry/
    + rezyser/ + opowiesci/, każdy z minimum jednym plikiem ``*.yaml``).
    Bazy referencyjne pl/en dodatkowo crosscheckują się 1:1 na zestawie
    plików (poza akcentami obcojęzycznymi). Stuby (np. folder z samym
    ``podstawy.yaml`` bez podfolderów) są filtrowane — silnik nie umiałby
    przetwarzać tekstu w takim języku, więc nie powinny pojawiać się
    w komunikatach typu „obsługiwane języki" ani w selektorze języka
    interfejsu w GUI.

    Returns:
        Listę kodów ISO języków gotowych do użycia, np. ``["de", "en",
        "es", "fi", "fr", "is", "it", "pl", "ru"]`` po 14.0.
    """
    if not os.path.isdir(DICTIONARIES_DIR):
        return []
    wynik: list[str] = []
    for nazwa in sorted(os.listdir(DICTIONARIES_DIR)):
        if not os.path.isdir(os.path.join(DICTIONARIES_DIR, nazwa)):
            continue
        if _jezyk_kompletny(nazwa):
            wynik.append(nazwa)
    return wynik


def natywna_nazwa(kod: str) -> str:
    """Natywna nazwa języka (prefiks `etykieta` w `<kod>/podstawy.yaml`).

    Przykład: dla ``kod="fi"`` zwraca ``"Suomi"`` (z etykiety
    ``"Suomi – foneettiset perusteet"``). Fallback na sam kod ISO,
    gdy etykieta nie ma separatora ` – ` lub nie istnieje.

    13.4: wyciągnięte z ``main._natywna_nazwa`` na poziom modułu, żeby GUI
    Poligloty mogło użyć tego helpera w komunikacie A11Y o zmianie języka
    pipeline'u (NVDA odczytuje pełne natywne nazwy zamiast kodów ISO).
    """
    etyk = _zaladuj_podstawy(kod).get("etykieta", "")
    if isinstance(etyk, str) and etyk:
        nazwa = etyk.split(" – ", 1)[0].strip()
        if nazwa:
            return nazwa
    return kod


def lista_wspieranych_jezykow_natywnie(jezyk_pierwszy: str | None = None) -> str:
    """Zwraca natywne nazwy wspieranych języków, gotowe do komunikatu GUI.

    Skanuje `dictionaries/<kod>/podstawy.yaml`, czyta pole `etykieta`
    i bierze prefiks przed separatorem ` – ` (em-dash z otaczającymi
    spacjami — konwencja przyjęta we WSZYSTKICH plikach `podstawy.yaml`).
    Format zwrotny to natywne nazwy języków rozdzielone przecinkami,
    z zachowaniem oryginalnych znaków (cyrylica, Þ, Æ itp.).

    Sortowanie hybrydowe:
      * gdy ``jezyk_pierwszy`` jest podany i obecny w wyniku
        :func:`dostepne_jezyki_bazowe` — ten kod idzie na pierwszą
        pozycję, reszta alfabetycznie po kodzie ISO. Pozwala GUI
        priorytetyzować język interfejsu użytkownika w komunikatach
        (np. dla użytkownika EN: „English, Polski, Suomi…" zamiast
        twardego „Polski, …").
      * w przeciwnym razie — PL twardo na pierwszym miejscu (rdzeń
        projektu, bezpieczny domyślny), reszta po ISO.

    Args:
        jezyk_pierwszy: Opcjonalny dwuliterowy kod ISO języka, który
                        ma się pojawić jako pierwszy element listy.
                        Najczęściej `i18n.aktualny_jezyk()`.
                        Jeśli None lub kod nieobecny w `dictionaries/` —
                        spadamy na PL-hardcode.

    Returns:
        Po 13.1: ``"Polski"`` (jedyny w pełni wdrożony język).
        Po 13.2 z fińskim, gdy `jezyk_pierwszy="fi"`: ``"Suomi, Polski"``.
        Pusty string, gdy `dictionaries/` nie istnieje lub żaden język
        nie przechodzi filtra kompletności z :func:`dostepne_jezyki_bazowe`.
    """
    kody = dostepne_jezyki_bazowe()
    if not kody:
        return ""

    if jezyk_pierwszy and jezyk_pierwszy in kody:
        kolejnosc = [jezyk_pierwszy] + sorted(k for k in kody if k != jezyk_pierwszy)
    elif "pl" in kody:
        kolejnosc = ["pl"] + sorted(k for k in kody if k != "pl")
    else:
        kolejnosc = sorted(kody)

    natywne: list[str] = []
    for kod in kolejnosc:
        nazwa = natywna_nazwa(kod)
        if nazwa and nazwa != kod:
            natywne.append(nazwa)
    return ", ".join(natywne)


def _mapa_nazw_jezykow() -> dict[str, str]:
    """Nazwa języka (sfoldowana) → kod ISO; klucze niejednoznaczne wypadają.

    Trzy źródła, wszystkie DETERMINISTYCZNE: polska nazwa z kanonu lingua
    („fiński"), nazwa enuma jako angielski przymiotnik („finnish") i natywna
    nazwa z etykiety podstaw — ta ostatnia WYŁĄCZNIE dla paczek wdrożonych,
    bo tylko tam etykieta jest sprawdzonym źródłem („suomi", „íslenska").
    Klucz, który dwa źródła przypisują różnym kodom, usuwamy w całości:
    wołający ma wtedy zapytać model, a nie dostać wynik zależny od kolejności
    pętli. Mapa nie ma cache'u — buduje się raz na kliknięcie „Przetwórz",
    więc paczka dodana w Managerze Reguł jest widoczna od razu.
    """
    kandydaci: dict[str, set[str]] = {}

    def _dodaj(nazwa: str, kod: str) -> None:
        klucz = jezyki_lingua.fold_nazwy(nazwa.strip())
        if klucz:
            kandydaci.setdefault(klucz, set()).add(kod)

    for kod, (enum, polska) in jezyki_lingua.KANON.items():
        _dodaj(polska, kod)
        _dodaj(enum, kod)
    for kod in dostepne_jezyki_bazowe():
        nazwa = natywna_nazwa(kod)
        if nazwa and nazwa != kod:
            _dodaj(nazwa, kod)
    return {k: next(iter(v)) for k, v in kandydaci.items() if len(v) == 1}


def kod_iso_z_nazwy_jezyka(nazwa: str) -> str:
    """Kod ISO dla nazwy języka wpisanej w Tłumaczu AI albo ``""`` (19.8).

    ``""`` nie jest błędem, tylko sygnałem „nie wiem na pewno" — Tłumacz AI
    wraca wtedy do mikrocallu ISO. Dopasowanie jest DOKŁADNE (po foldzie
    wielkości liter i diakrytyków): „Fiński", „finski", „Finnish", „Suomi"
    → ``fi``; „Norwegian", „pt-BR" czy „brazylijski portugalski" → ``""``,
    bo zgadywanie częściowych dopasowań dawałoby dokładnie te pomyłki, przed
    którymi ostrzega granica lingua (`NORWEGIAN` nie jest enumem).
    """
    if not isinstance(nazwa, str) or not nazwa.strip():
        return ""
    return _mapa_nazw_jezykow().get(jezyki_lingua.fold_nazwy(nazwa.strip()), "")


# Minimalna długość tekstu (po strip), przy której uznajemy detekcję za
# wiarygodną. Lingua dla krótszych próbek miewa fałszywe alarmy (np. „OK"
# bywa klasyfikowane jako fiński). Niżej operujemy na sticky-fallbacku: zbyt
# krótki akapit dziedziczy język po poprzednim (a na samym początku pliku —
# po parametrze ``jezyk`` przekazanym do :func:`przetworz`).
_MIN_TEKST_DLA_DETEKCJI = 20


# ---------------------------------------------------------------------------
# Mapowania ISO ↔ ``lingua.Language`` i lazy singleton detektora
# ---------------------------------------------------------------------------
# 13.4.3: mapowanie nie jest już zhardkodowane w Pythonie. Każdy
# ``dictionaries/<kod>/podstawy.yaml`` deklaruje własne pole ``lingua:``
# (wartość = nazwa enum-a ``lingua.Language``, np. ``POLISH``, ``GERMAN``).
# Dzięki temu dodanie nowego języka bazowego (de/es/fr → 13.5+) sprowadza się
# do utworzenia folderu z plikami YAML — bez zmian w kodzie Pythona, spójnie
# z obietnicą „nowy język = nowy folder", którą trzymamy też dla dynamicznego
# dispatchu akcentów (``zastosuj_reguly_fonetyczne``) i ``dostepne_jezyki_bazowe``.

_LINGUA_MAPOWANIE_CACHE: dict[str, Any] | None = None

# Nazwy, które człowiek wpisuje odruchowo, a których enum ``lingua.Language``
# NIE ZNA, choć sam język obsługuje pod inną nazwą. To nie literówki (te łapie
# `difflib` niżej), a rozjazdy NAZEWNICTWA — i najgroźniejsza klasa, bo paczka
# wygląda na poprawną: „norweski" w lingua istnieje wyłącznie jako dwa odrębne
# standardy pisane, a „flamandzki" jako niderlandzki.
_LINGUA_ALIASY: dict[str, tuple[str, ...]] = {
    "NORWEGIAN": ("BOKMAL", "NYNORSK"),
    "SLOVENIAN": ("SLOVENE",),
    "FLEMISH": ("DUTCH",),
    "FILIPINO": ("TAGALOG",),
    "MANDARIN": ("CHINESE",),
    "FARSI": ("PERSIAN",),
    "MOLDOVAN": ("ROMANIAN",),
    "BRAZILIAN": ("PORTUGUESE",),
}


def _podpowiedz_nazwe_lingua(wartosc: str, kod: str = "") -> list[str]:
    """Nazwy enuma, które user prawdopodobnie miał na myśli (może być pusta).

    TRZY źródła, w tej kolejności. Pierwszym jest od v18.29.0 KANON po kodzie
    ISO folderu (:mod:`jezyki_lingua`) i to nie jest kolejna heurystyka:
    folder nazywa się ``sv``, więc jedyną poprawną wartością pola jest
    ``SWEDISH``. Podpowiedź przestaje być zgadywaniem podobieństwa nazw i staje
    się odpowiedzią — a użytkownik Managera Reguł, który wpisał ``NORWEGIAN``
    w folderze ``nb``, dostaje ``BOKMAL`` zamiast trzech kandydatów do
    samodzielnej weryfikacji.

    Dopiero dla folderu POZA kanonem (kod, którego detektor nie zna, albo
    nietypowa nazwa folderu) zostają dwa dawne źródła: kuratorska mapa
    :data:`_LINGUA_ALIASY` (rozjazd nazewnictwa) i ``difflib`` (literówka).
    Kandydaci z obu są weryfikowani przez ``hasattr``, żeby zmiana enuma
    w nowszej wersji lingua nie zaczęła produkować martwych podpowiedzi.

    Wynik ``difflib`` jest DODATKOWO filtrowany po pierwszej literze i to nie
    jest ozdoba — zmierzone na wersji 2.1.1: bez tego filtra „NORWEGIAN"
    dostaje podpowiedź „GEORGIAN", a „FLEMISH" (przy luźniejszym progu)
    „POLISH". Podpowiedź semantycznie absurdalna jest gorsza niż jej brak, bo
    użytkownik nie ma jak jej zweryfikować. Filtr zachowuje przy tym WSZYSTKIE
    trafienia prawdziwe (POLSIH→POLISH, GERMEN→GERMAN, ICELANDIAN→ICELANDIC,
    SLOVENIAN→SLOVENE).
    """
    if _LinguaLanguage is None:
        return []
    nazwa = wartosc.strip().upper()
    z_kanonu = jezyki_lingua.nazwa_enuma(kod) if kod else None
    # `getattr` obowiązuje TAKŻE kandydata z kanonu: kanon jest lustrem enuma,
    # ale lustrem STATYCZNYM, więc po aktualizacji biblioteki u kogoś, kto nie
    # odpalił `audyt_podstaw --bramka`, mógłby podpowiadać martwą nazwę
    # (audyt 2026-09-08, N4).
    if (z_kanonu and z_kanonu != nazwa
            and getattr(_LinguaLanguage, z_kanonu, None) is not None):
        return [z_kanonu]
    kandydaci: list[str] = [
        n for n in _LINGUA_ALIASY.get(nazwa, ())
        if getattr(_LinguaLanguage, n, None) is not None
    ]
    if kandydaci:
        return kandydaci
    if not nazwa[:1].isalpha():
        return []
    wszystkie = [n for n in dir(_LinguaLanguage) if n.isupper()]
    return [
        n for n in difflib.get_close_matches(nazwa, wszystkie, n=3, cutoff=0.7)
        if n[:1] == nazwa[:1]
    ]


def _zbuduj_mapowanie_lingua() -> dict[str, Any]:
    """Skanuje ``dictionaries/<kod>/podstawy.yaml`` i zwraca mapę ISO → ``Language``.

    Pomija języki, których ``podstawy.yaml`` nie deklaruje pola ``lingua``,
    deklaruje je pustym stringiem albo wartością nieznaną dla aktualnej
    wersji ``lingua-language-detector`` (np. literówka, nowsze enum-y, jeszcze
    nieobsługiwany przez paczkę). Wynik jest cache'owany — pierwszy skan
    woła się przy budowie detektora, kolejne wywołania są O(1).

    Te dwa pominięcia różnią się jednak stopniem winy i od v18.26.1 różnią się
    też widocznością. BRAK pola to świadoma decyzja autora paczki, której
    `lingua` nie obsługuje (szablon Managera Reguł każe wtedy pole
    zakomentować) — zostaje ciche. Wartość, której detektor NIE ZNA, jest
    usterką i trafia do rejestru `PominietyPlik`, czyli do raportu, który
    użytkownik zobaczy — razem z podpowiedzią najbliższych poprawnych nazw.

    Wynik ``{}`` (np. brak ``lingua-py`` w środowisku albo żaden
    ``podstawy.yaml`` nie ma pola ``lingua``) prowadzi do całkowitego wyłączenia
    detektora — :func:`_wykryj_jezyk_fragmentu` zwróci wtedy każdorazowo
    ``fallback`` (czyli język aktywny w GUI).
    """
    global _LINGUA_MAPOWANIE_CACHE
    if _LINGUA_MAPOWANIE_CACHE is not None:
        return _LINGUA_MAPOWANIE_CACHE
    if _LinguaLanguage is None:
        _LINGUA_MAPOWANIE_CACHE = {}
        return _LINGUA_MAPOWANIE_CACHE

    mapa: dict[str, Any] = {}
    for kod in _jezyki_obecne_w_dictionaries():
        wartosc = _zaladuj_podstawy(kod).get("lingua")
        if not isinstance(wartosc, str) or not wartosc.strip():
            continue
        nazwa_enuma = wartosc.strip().upper()
        # `getattr` zamiast `Language[...]`, żeby nieznana nazwa nie wyrzucała
        # KeyError na każdym imporcie modułu — defensywnie pomijamy.
        kandydat = getattr(_LinguaLanguage, nazwa_enuma, None)
        if kandydat is None:
            # Do v18.26.0 szedł tu wyłącznie `_dev_log`, czyli konsola
            # dewelopera — w paczce release NIEISTNIEJĄCA. Użytkownik, który
            # dodał język Managerem Reguł i wpisał nazwę nieznaną detektorowi,
            # nie dostawał ŻADNEGO sygnału: paczka po prostu nie brała udziału
            # w detekcji. Rejestr `PominietyPlik` (v18.24.2) jest tym kanałem.
            podpowiedzi = _podpowiedz_nazwe_lingua(wartosc, kod)
            szczegol = f"lingua: {wartosc.strip()}"
            if podpowiedzi:
                szczegol += " -> " + ", ".join(podpowiedzi)
            zglos_pominiecie(
                os.path.join(DICTIONARIES_DIR, kod, "podstawy.yaml"),
                POWOD_LINGUA,
                szczegol,
            )
            continue
        mapa[kod] = kandydat

    _LINGUA_MAPOWANIE_CACHE = mapa
    return _LINGUA_MAPOWANIE_CACHE


def jezyki_w_detekcji() -> list[str]:
    """Kody ISO paczek, które BIORĄ UDZIAŁ w automatycznej detekcji języka.

    Publiczne wejście dla diagnostyki (``gui_diagnostyka.przeskanuj_reguly``):
    wywołanie wymusza skan WSZYSTKICH paczek, więc rejestr powodów dowiaduje
    się o niezmapowanym polu ``lingua:`` niezależnie od tego, w które narzędzia
    użytkownik zdążył wejść. Różnica wobec reguł Reżysera jest tu istotna:
    tamte są per język interfejsu, a detektor jest JEDEN dla całej aplikacji,
    więc pytanie „czy moje pliki są dobre" musi obejmować każdą paczkę.

    Paczka poza wynikiem nadal działa — traci tylko rozpoznawanie po treści
    (język wybiera się wtedy w Poligloci ręcznie, z wymuszeniem na cały
    dokument).
    """
    return sorted(_zbuduj_mapowanie_lingua())


def _zbuduj_mapowanie_lingua_to_iso() -> dict[str, str]:
    """Odwrócone mapowanie ``Language.name → ISO 639-1`` na bazie tej samej mapy."""
    return {lang.name: iso for iso, lang in _zbuduj_mapowanie_lingua().items()}


def _jezyki_obecne_w_dictionaries() -> list[str]:
    """Zwraca listę kodów języków, które mają chociaż ``podstawy.yaml``.

    Rozluźniona wersja :func:`dostepne_jezyki_bazowe` — nie wymaga ``szyfry/``
    ani ``akcenty/``, a jedynie obecności pliku ``podstawy.yaml``. Używana
    tylko do nakarmienia ``LanguageDetectorBuilder`` zestawem języków, który
    chcemy rozpoznawać; rzeczywista weryfikacja kompletności reguł odbywa
    się dopiero w dyspozytorach (``_przetworz_rezyser`` / ``_przetworz_szyfrant``)
    przy pomocy :class:`BrakRegulyDlaJezykaError`.
    """
    # 19.21 (audyt F7): listdir + isfile przy KAŻDYM wyniku detekcji lingua
    # kosztowały 5,3 s z 14 s profilu (10 502 wywołania na 1500 akapitów) —
    # ta sama klasa co N5. Cache per katalog słowników, zerowany przez
    # `wyczysc_cache` („Odśwież” w Managerze Reguł).
    zapamietane = _CACHE_OBECNYCH.get(DICTIONARIES_DIR)
    if zapamietane is not None:
        return list(zapamietane)
    if not os.path.isdir(DICTIONARIES_DIR):
        return []
    wynik: list[str] = []
    for nazwa in sorted(os.listdir(DICTIONARIES_DIR)):
        folder = os.path.join(DICTIONARIES_DIR, nazwa)
        if not os.path.isdir(folder):
            continue
        if os.path.isfile(os.path.join(folder, "podstawy.yaml")):
            wynik.append(nazwa)
    _CACHE_OBECNYCH[DICTIONARIES_DIR] = tuple(wynik)
    return wynik


#: {katalog słowników: kody z `podstawy.yaml`} — patrz `_jezyki_obecne_w_dictionaries`.
_CACHE_OBECNYCH: dict[str, tuple[str, ...]] = {}


_LINGUA_DETEKTOR: Any = None       # cache singletona; budowa leniwa
_LINGUA_DETEKTOR_BLD_FAILED = False  # flaga, by nie powtarzać próby budowy


def _zbuduj_detektor_lingua() -> Any:
    """Lazy singleton ``LanguageDetector`` z lingua.

    Buduje detektor przy pierwszym wywołaniu, używając zestawu języków
    z :func:`_zbuduj_mapowanie_lingua` (czyli tych ``dictionaries/<kod>/``,
    których ``podstawy.yaml`` deklaruje pole ``lingua: <NAZWA_ENUMA>``).

    Lingua wymaga ≥ 2 języków w builderze – gdy w ``dictionaries/`` jest tylko
    jeden (lub zero) język z poprawnym polem ``lingua``, zwracamy ``None``
    i wywołujący spada na ``fallback``. Zwroty ``None`` są cache'owane przez
    flagę ``_LINGUA_DETEKTOR_BLD_FAILED``, żeby nie powtarzać prób budowy
    przy każdej detekcji fragmentu.
    """
    global _LINGUA_DETEKTOR, _LINGUA_DETEKTOR_BLD_FAILED

    if _LINGUA_DETEKTOR is not None:
        return _LINGUA_DETEKTOR
    if _LINGUA_DETEKTOR_BLD_FAILED:
        return None
    if _LinguaBuilder is None:
        _LINGUA_DETEKTOR_BLD_FAILED = True
        return None

    mapowanie = _zbuduj_mapowanie_lingua()
    if len(mapowanie) < 2:
        _LINGUA_DETEKTOR_BLD_FAILED = True
        return None

    _LINGUA_DETEKTOR = _LinguaBuilder.from_languages(*mapowanie.values()).build()
    return _LINGUA_DETEKTOR


def _alfabety_wdrozone(kody: list[str] | None = None) -> dict[str, str]:
    """``{kod: alfabet}`` paczek z ``podstawy.yaml`` (albo tylko ``kody``).

    Cache czyszczony w :func:`wyczysc_cache` (Odśwież w Managerze Reguł).
    """
    klucz = None if kody is None else tuple(kody)
    if klucz not in _CACHE_ALFABETOW_PACZEK:
        lista = _jezyki_obecne_w_dictionaries() if kody is None else kody
        _CACHE_ALFABETOW_PACZEK[klucz] = {
            kod: str(_zaladuj_podstawy(kod).get("alfabet") or "") for kod in lista}
    return _CACHE_ALFABETOW_PACZEK[klucz]


# Tylko POPRAWNA liczba rzymska (audyt 19.23): samo `[IVXLCDM]+` zjadało
# łacińskie skróty i słowa z tych liter (CIVIL, DVD, LCD, MIDI, XML), a akapit
# „DVD LCD MIDI XML монитор” stawał się cyrylicą. MD/MDC zostają (to liczby).
_RE_LICZBA_RZYMSKA = re.compile(
    r"(?<![^\W\d_])(?=[IVXLCDM])"
    r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
    r"(?![^\W\d_])")


def _jezyk_cyrylicy_wdrozony(tekst: str,
                             kody: list[str] | None = None) -> str | None:
    """Akapit pisany cyrylicą → język z alfabetów paczek; inaczej ``None`` (v19.17).

    Pierwszeństwo przed lingua i BEZ progu długości: pismo widać po jednej
    literze (moduł :mod:`detektor_pism`, bliźniak ATA). Zmierzone 2026-11-09:
    „Мы ждём вас завтра." (19 znaków) spadało pod próg i dostawało język
    dokumentu, więc oczyszczenie stemplowało je ``pl``, a szyfr przepuszczał
    je jawnym tekstem przez polski alfabet. ``None`` także wtedy, gdy żadna
    paczka nie pisze cyrylicą — wtedy decyduje dotychczasowa ścieżka.
    """
    if not isinstance(tekst, str):
        return None
    # 19.23: liczba rzymska to nie łacinka. Seria świadectwa „II-МЮ № 889700”
    # dawała remis 2:2, remis wygrywała pierwsza litera, więc akapit
    # dziedziczył `pl` i NVDA czytał „МЮ” polskim głosem.
    bez_rzymskich = _RE_LICZBA_RZYMSKA.sub(" ", tekst)
    if detektor_pism.dominujace_pismo(bez_rzymskich) != detektor_pism.CYRYLICA:
        return None
    alfabety = _alfabety_wdrozone(kody)
    if not detektor_pism.jezyki_cyrylickie(alfabety):
        return None
    return detektor_pism.jezyk_cyrylicy(tekst, alfabety)


def _wykryj_jezyk_fragmentu(tekst: str, fallback: str) -> str:
    """Wykrywa kod ISO języka pojedynczego fragmentu (akapitu).

    Zasady (każda w innym warunku):
      1. Tekst pusty / krótszy niż ``_MIN_TEKST_DLA_DETEKCJI`` → ``fallback``
         (dla A11y: pojedyncze „OK." nie powinno przerywać przetwarzania).
      2. Brak instancji lingua (import się nie udał, < 2 języki w
         ``dictionaries/``) → ``fallback``.
      3. ``detect_language_of`` zwraca ``None`` (lingua nie jest pewna) →
         ``fallback``.
      4. Wynik mapowany przez :func:`_zbuduj_mapowanie_lingua_to_iso`. Gdy
         ``Language.name`` nie ma odpowiednika w ``dictionaries/`` (teoretycznie
         nie powinno się zdarzyć — ten sam zestaw karmił builder) → ``fallback``.
    """
    cyrylica = _jezyk_cyrylicy_wdrozony(tekst)
    if cyrylica:
        return cyrylica
    if not isinstance(tekst, str) or len(tekst.strip()) < _MIN_TEKST_DLA_DETEKCJI:
        return fallback

    detektor = _zbuduj_detektor_lingua()
    if detektor is None:
        return fallback

    wynik = detektor.detect_language_of(tekst)
    if wynik is None:
        return fallback

    iso = _zbuduj_mapowanie_lingua_to_iso().get(wynik.name)
    if not iso:
        return fallback
    return iso if iso in _jezyki_obecne_w_dictionaries() else fallback


# ---------------------------------------------------------------------------
# Języki WEWNĄTRZ akapitu (19.21): pismo najpierw, lingua z progiem słów
# ---------------------------------------------------------------------------
# Decyzja maintainera 2026-11-22. Prezentacja z wycinkami slajdów („organy
# pojednawcze — примирительного характера; mediacja") dawała cały akapit pod
# jednym językiem, więc rosyjska połowa szła regułami polskimi albo odwrotnie.
# Wzór logiki: dodatek NVDA Enhanced Language Detection (`minWordsForLanguage
# Change`, domyślnie 3) — odcinek krótszy niż próg nie przełącza języka.
# Różnice wobec wzoru, zmierzone na 335 akapitach tej prezentacji:
#   * granica PISMA dzieli zawsze i bez progu (pismo widać po jednej literze,
#     a `detect_multiple_languages_of` doklejał „mediacja" do odcinka
#     rosyjskiego); próg dotyczy tylko zmiany języka w obrębie jednego pisma;
#   * słowa liczymy sami: lingua liczyła „Commerce - ICC)" jako 3 słowa i dawała
#     `fr`. Słowo = co najmniej 2 litery, nie skrót wersalikami, nie adres URL;
#   * łacinka bez ani jednego takiego słowa („N 4-", „III.", „ICC RUSSIA") jest
#     NEUTRALNA i dziedziczy język sąsiada — inaczej szum w rosyjskich
#     akapitach dawał `it`/`en` i przestawiał język krótkich odcinków.
# Krótki odcinek łacinki (1–2 słowa) dostaje „łaciński język dokumentu":
# ostatni wykryty z pewnością, a na starcie wynik lingua dla całej łacinki
# dokumentu. Greka jest neutralna (brak paczki `el`; pre-pass paczki akapitu
# ją transliteruje, jak dotąd).

#: Minimalna liczba słów odcinka, żeby zmienił język w obrębie jednego pisma.
PROG_SLOW_ZMIANY_JEZYKA = 3

_RE_ADRES = re.compile(r"\S*(?:://|www\.|@)\S*")
_RE_SLOWO_DETEKCJI = re.compile(r"[^\W\d_]{2,}")


def _liczba_slow_detekcji(tekst: str) -> int:
    """Słowa, które coś mówią o języku: >= 2 litery, nie skrótowiec, nie adres.

    Skrótowiec = słowo WERSALIKAMI do :data:`MAX_DLUGOSC_SKROTOWCA` liter
    (`ICC`, `UE`, `PDF`). Do audytu 19.21 (F8) każde słowo wersalikami było
    skrótowcem, więc nagłówek „ŁÓDŹ JEST PIĘKNYM MIASTEM” w rosyjskim akapicie
    nie miał ani jednego słowa i dziedziczył rosyjski — a nagłówki wersalikami
    to codzienność skanów, które czyta ten cykl. Słowa wersalikami liczą się
    jednak dopiero RAZEM, gdy jest ich co najmniej :data:`PROG_SLOW_ZMIANY_JEZYKA`:
    pojedyncza nazwa („ICC RUSSIA” w rosyjskim akapicie) zostaje neutralnym
    szumem i nie dostaje głosu języka łacinki dokumentu.
    """
    slowa = _RE_SLOWO_DETEKCJI.findall(_RE_ADRES.sub(" ", tekst))
    zwykle = sum(1 for s in slowa if not s.isupper())
    wersaliki = sum(1 for s in slowa if s.isupper() and len(s) > MAX_DLUGOSC_SKROTOWCA)
    return zwykle + (wersaliki if wersaliki >= PROG_SLOW_ZMIANY_JEZYKA else 0)


#: Słowo wersalikami do tylu liter to skrótowiec, a nie słowo języka.
MAX_DLUGOSC_SKROTOWCA = 3


def _iso_wyniku_lingua(jezyk: Any) -> str | None:
    """`Language` lingua → kod paczki obecnej w ``dictionaries/`` albo ``None``."""
    if jezyk is None:
        return None
    iso = _zbuduj_mapowanie_lingua_to_iso().get(jezyk.name)
    return iso if iso and iso in _jezyki_obecne_w_dictionaries() else None


def _jezyk_lacinki(tekst: str) -> str | None:
    """Język odcinka łacinki z co najmniej ``PROG_SLOW_ZMIANY_JEZYKA`` słowami."""
    if _liczba_slow_detekcji(tekst) < PROG_SLOW_ZMIANY_JEZYKA:
        return None
    detektor = _zbuduj_detektor_lingua()
    if detektor is None:
        return None
    return _iso_wyniku_lingua(detektor.detect_language_of(_RE_ADRES.sub(" ", tekst)))


def _kawalki_lacinki(tekst: str, baza: str) -> list[tuple[str, str]]:
    """Odcinek łacinki języka ``baza``: wydziela pododcinki innego języka.

    Pododcinek musi mieć próg słów i przejść weryfikację: w ocenie samego
    pododcinka jego język ma co najmniej 2× pewność języka ``baza``.
    """
    detektor = _zbuduj_detektor_lingua()
    if detektor is None or _liczba_slow_detekcji(tekst) <= PROG_SLOW_ZMIANY_JEZYKA:
        return [(baza, tekst)]
    kawalki: list[tuple[str, str]] = []
    pozycja = 0
    for wynik in detektor.detect_multiple_languages_of(tekst):
        iso = _iso_wyniku_lingua(wynik.language)
        fragment = tekst[wynik.start_index:wynik.end_index]
        if (iso is None or iso == baza or wynik.start_index < pozycja
                or _liczba_slow_detekcji(fragment) < PROG_SLOW_ZMIANY_JEZYKA):
            continue
        pewnosc = {_iso_wyniku_lingua(p.language): p.value
                   for p in detektor.compute_language_confidence_values(fragment)}
        if pewnosc.get(iso, 0.0) < 2 * pewnosc.get(baza, 0.0):
            continue
        kawalki.append((baza, tekst[pozycja:wynik.start_index]))
        kawalki.append((iso, fragment))
        pozycja = wynik.end_index
    kawalki.append((baza, tekst[pozycja:]))
    return [(k, t) for k, t in kawalki if t]


def _jezyk_lacinki_dokumentu(czesci: list[str], fallback: str) -> str | None:
    """Startowy język krótkich odcinków łacinki: lingua na całej łacince tekstu."""
    lacinka = " ".join(c[s:e] for c in czesci
                       for s, e, pismo in detektor_pism.odcinki_pism(c)
                       if pismo == detektor_pism.LACINKA)
    wykryty = _jezyk_lacinki(lacinka)
    if wykryty:
        return wykryty
    alfabety = _alfabety_wdrozone()
    if fallback in alfabety and \
            detektor_pism.dominujace_pismo(alfabety[fallback]) == detektor_pism.LACINKA:
        return fallback
    return None


_RE_ENCJA_HTML = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")


def _kawalki_jezykow(akapit: str, stan: dict) -> list[tuple[str | None, str]]:
    """Akapit jako ``(kod | None, kawałek)``; ``None`` = cały akapit neutralny.

    ``stan["lacinka"]`` to łaciński język dokumentu — aktualizowany, gdy
    odcinek łacinki ma próg słów. Kawałki pokrywają akapit bez reszty
    i sąsiednie kawałki mają różne kody.
    """
    odcinki = detektor_pism.odcinki_pism(akapit)
    alfabety: dict[str, str] | None = None
    surowe: list[tuple[str | None, int, int]] = []
    for start, koniec, pismo in odcinki:
        kod: str | None = None
        tekst = akapit[start:koniec]
        if pismo == detektor_pism.CYRYLICA:
            if alfabety is None:
                alfabety = _alfabety_wdrozone()
            if detektor_pism.jezyki_cyrylickie(alfabety):
                kod = detektor_pism.jezyk_cyrylicy(tekst, alfabety)
        elif pismo == detektor_pism.LACINKA and _liczba_slow_detekcji(tekst):
            baza = _jezyk_lacinki(tekst)
            if baza:
                stan["lacinka"] = baza
                for k, t in _kawalki_lacinki(tekst, baza):
                    surowe.append((k, start, start + len(t)))
                    start += len(t)
                continue
            kod = stan.get("lacinka")
        surowe.append((kod, start, koniec))
    # Neutralne odcinki i przerwy dziedziczą po poprzedniku (początek: po następniku).
    pierwszy = next((k for k, _, _ in surowe if k), None)
    if pierwszy is None:
        return [(None, akapit)]
    # Audyt 19.23 A1: granica pism wypadała WEWNĄTRZ encji HTML
    # („Шубина&nbsp;określenie” → „Шубина&</span>nbsp;”), więc czytnik dostawał
    # dosłowne „nbsp;”. Granica w encji cofa się na jej początek.
    encje = [(m.start(), m.end()) for m in _RE_ENCJA_HTML.finditer(akapit)]

    def poza_encja(pozycja: int) -> int:
        for poczatek, koniec in encje:
            if poczatek < pozycja < koniec:
                return poczatek
        return pozycja

    kawalki: list[tuple[str | None, str]] = []
    biezacy, od = pierwszy, 0
    for kod, start, _ in surowe:
        start = max(od, poza_encja(start))
        if kod and kod != biezacy:
            kawalki.append((biezacy, akapit[od:start]))
            biezacy, od = kod, start
    kawalki.append((biezacy, akapit[od:]))
    return [(k, t) for k, t in kawalki if t]


def _scal_kawalki_akapitow(segmenty: list[Segment]) -> list[Segment]:
    """Kawałki jednego akapitu (sąsiednie segmenty tekstowe) → jeden segment.

    Kod segmentu = język GŁOSU z największą liczbą liter; kawałek innego głosu
    dostaje ``<span lang>`` (linia po linii — zapis `.docx` buduje akapit
    Worda z każdej linii). Akcent ma wspólne ``iso`` celu, więc tu nic nie
    owija; oczyszczenie i szyfr owijają wtręty obcego języka.
    """
    wynik: list[Segment] = []
    grupa: list[Segment] = []

    def domknij() -> None:
        # Białe znaki po ostatnim kawałku tekstu nie należą do grupy.
        ogon: list[Segment] = []
        while grupa and not grupa[-1][2]:
            ogon.insert(0, grupa.pop())
        tekstowe = [g for g in grupa if g[2]]
        if len(tekstowe) == 1 and len(grupa) == 1:
            wynik.append(grupa[0])
        elif tekstowe:
            litery: dict[str, int] = {}
            for kod, tresc, _ in tekstowe:
                litery[kod] = litery.get(kod, 0) + sum(z.isalpha() for z in tresc)
            kolejnosc = [g[0] for g in tekstowe]
            glowny = max(litery, key=lambda k: (litery[k], -kolejnosc.index(k)))
            czesci = []
            for kod, tresc, czy_tekst in grupa:
                if kod == glowny or not czy_tekst:
                    czesci.append(tresc)
                    continue
                czesci.append("\n".join(
                    _owin_span(linia, kod) for linia in tresc.split("\n")))
            wynik.append((glowny, "".join(czesci), True))
        grupa.clear()
        wynik.extend(ogon)

    for seg in segmenty:
        if seg[2]:
            grupa.append(seg)
        elif grupa and _czy_biel_kawalka(seg[1]):
            grupa.append(seg)
        else:
            domknij()
            wynik.append(seg)
    domknij()
    return wynik


def _czy_biel_kawalka(tresc: str) -> bool:
    """Biały znak na granicy kawałków akapitu — nie separator akapitów ani tag."""
    return bool(tresc) and not tresc.strip() and not re.fullmatch(r"\n\s*\n", tresc)


def _owin_span(linia: str, kod: str) -> str:
    """``<span lang>`` wokół treści linii; białe znaki brzegowe zostają poza."""
    if not linia.strip():
        return linia
    lewy = len(linia) - len(linia.lstrip())
    prawy = len(linia.rstrip())
    return f'{linia[:lewy]}<span lang="{kod}">{linia[lewy:prawy]}</span>{linia[prawy:]}'


_RE_SPAN_LANG = re.compile(r'<span lang="([\w-]+)">(.*?)</span>')
_RE_SPAN_OTWARCIE = re.compile(r'<span\s+lang="([\w-]+)"', re.IGNORECASE)


def _kawalki_spanow(linia: str) -> list[tuple[str | None, str]] | None:
    """Linia z ``<span lang>`` od :func:`_owin_span` → ``(kod | None, tekst)``.

    ``None`` = w linii nie ma takiego spana (zwykła ścieżka zapisu). Białe
    znaki poza spanem nie tworzą osobnego kawałka „języka" akapitu, jeśli
    poza nimi cała linia jest jednym spanem.
    """
    if '<span lang="' not in linia:
        return None
    kawalki: list[tuple[str | None, str]] = []
    pozycja = 0
    for m in _RE_SPAN_LANG.finditer(linia):
        if m.start() > pozycja:
            kawalki.append((None, linia[pozycja:m.start()]))
        kawalki.append((m.group(1), m.group(2)))
        pozycja = m.end()
    if pozycja < len(linia):
        kawalki.append((None, linia[pozycja:]))
    if not any(k for k, _ in kawalki):
        return None
    tresciwe = [kt for kt in kawalki if kt[0] or kt[1].strip()]
    if len(tresciwe) == 1:
        return [(tresciwe[0][0], "".join(t for _, t in kawalki))]
    return kawalki


# ---------------------------------------------------------------------------
# Detektor PEŁNEGO kanonu Lingui — wyłącznie jako OPINIA dla użytkownika
# ---------------------------------------------------------------------------

_LINGUA_DETEKTOR_PELNY: Any = None      # cache singletona; budowa leniwa
_LINGUA_PELNY_BLD_FAILED = False        # flaga, by nie powtarzać próby budowy


def _zbuduj_detektor_pelny() -> Any:
    """Lazy singleton detektora znającego WSZYSTKIE języki z `jezyki_lingua`.

    Różnica wobec :func:`_zbuduj_detektor_lingua` jest różnicą ROLI, nie
    optymalizacji. Tamten detektor WYBIERA REGUŁY, więc musi być zawężony do
    paczek obecnych w ``dictionaries/`` — kod języka, dla którego nie ma
    reguł, byłby dla silnika bezużyteczny. Ten detektor niczego nie wybiera:
    jest OPINIĄ pokazywaną użytkownikowi w dialogu „Kody języka per akapit"
    Naprawiacza Tagów, a Naprawiacz istnieje właśnie dla języków, których
    paczki NIE MA (wstrzykuje sam tag, bez reguł fonetycznych). Zawężenie do
    dziewięciu paczek dawałoby tu opinię pewną i błędną: akapit islandzki
    w pliku bez paczki `is` zostałby nazwany niemieckim.

    Zmierzone 2026-09-12 na `lingua-language-detector`: build jest darmowy
    (modele ładują się leniwie, przy pierwszej detekcji), a koszt rośnie
    z LICZBĄ RÓŻNYCH języków, które detektor realnie dotknie. Na 30 akapitach
    w 5 językach: 2.8 ms/akapit i ~52 MB RSS ponad import; po 200 detekcjach
    w 15 językach: 2.4 ms/akapit i ~105 MB (dalej już nie rośnie). Rozmiar
    paczki nie rośnie ani o bajt — modele siedzą w rozszerzeniu Rust, które
    i tak jest w bundlu. Tryb ``with_low_accuracy_mode`` (1.0 ms, ~23 MB)
    odrzucony świadomie: patrzy tylko na trigramy, a akapit to często
    jedno–dwa zdania.

    Ten singleton NIE jest czyszczony przez :func:`wyczysc_cache_regul` —
    i to jest zamierzone. Tamten cache unieważnia stan czytany z
    ``dictionaries/``, a kanon Lingui jest statycznym lustrem biblioteki:
    zmienia się przy aktualizacji zależności, nie przy edycji paczki.
    """
    global _LINGUA_DETEKTOR_PELNY, _LINGUA_PELNY_BLD_FAILED

    if _LINGUA_DETEKTOR_PELNY is not None:
        return _LINGUA_DETEKTOR_PELNY
    if _LINGUA_PELNY_BLD_FAILED:
        return None
    if _LinguaBuilder is None or _LinguaLanguage is None:
        _LINGUA_PELNY_BLD_FAILED = True
        return None

    jezyki = []
    for nazwa_enuma, _ in jezyki_lingua.KANON.values():
        kandydat = getattr(_LinguaLanguage, nazwa_enuma, None)
        if kandydat is not None:
            jezyki.append(kandydat)
    if len(jezyki) < 2:                                     # pragma: no cover
        # Kanon rozjechany z biblioteką — pilnuje tego `audyt_podstaw --bramka`,
        # a tutaj po prostu nie ma z czego zbudować detektora.
        _LINGUA_PELNY_BLD_FAILED = True
        return None

    _LINGUA_DETEKTOR_PELNY = _LinguaBuilder.from_languages(*jezyki).build()
    return _LINGUA_DETEKTOR_PELNY


def opinia_detektora(tekst: str) -> str | None:
    """Kod ISO języka fragmentu w opinii detektora; ``None`` gdy brak opinii.

    ``None`` (a nie „jakiś kod") dostajesz w każdym przypadku, w którym
    opinia byłaby udawaniem wiedzy: fragment krótszy niż
    ``_MIN_TEKST_DLA_DETEKCJI`` znaków, brak ``lingua`` w środowisku,
    detektor niepewny, albo wykryty enum bez odpowiednika w kanonie. GUI
    pokazuje wtedy myślnik — użytkownik ma widzieć różnicę między „detektor
    mówi: fiński" a „detektor nie ma zdania".

    To funkcja WYŁĄCZNIE informacyjna: nie zasila wyboru reguł ani nie
    wchodzi do pliku wynikowego bez jawnej decyzji użytkownika (kanon 19.1:
    język wyniku jest danymi, nie zgadywaniem).
    """
    if not isinstance(tekst, str) or len(tekst.strip()) < _MIN_TEKST_DLA_DETEKCJI:
        return None

    detektor = _zbuduj_detektor_pelny()
    if detektor is None:
        return None

    wynik = detektor.detect_language_of(tekst)
    if wynik is None:
        return None

    return jezyki_lingua.iso_dla_enuma(wynik.name)


def nazwa_dla_opinii(kod: str) -> str:
    """Nazwa języka do POKAZANIA obok kodu ISO (bez wycieku polszczyzny).

    Kolejność źródeł jest kolejnością jakości:
      1. natywna nazwa z ``<kod>/podstawy.yaml`` (``Suomi``, ``Русский``) —
         dostępna dla dziewięciu paczek i z definicji w dobrym języku,
      2. nazwa enuma z kanonu Lingui, w formie tytułowej (``Icelandic``) —
         dla pozostałych 66 języków, których paczki nie ma.

    Dlaczego NIE `jezyki_lingua.nazwa_polska`: ta jest identyfikatorem dla
    dev-toolingu (nazwy plików akcentów) i po polsku. W interfejsie
    niemieckim czy rosyjskim „islandzki" byłoby wyciekiem PL, a runtime
    używa z kanonu wyłącznie `nazwa_enuma` (tak samo robi
    `manager_regul_szablony`).
    """
    if not kod:
        return ""
    if kod in _jezyki_obecne_w_dictionaries():
        natywna = natywna_nazwa(kod)
        if natywna and natywna != kod:
            return natywna
    enum = jezyki_lingua.nazwa_enuma(kod)
    if enum:
        return enum.replace("_", " ").title()
    return kod


# ---------------------------------------------------------------------------
# Wyjątek: brak reguły dla wykrytego języka fragmentu
# ---------------------------------------------------------------------------

class BrakRegulyDlaJezykaError(RuntimeError):
    """Lingua wykryła w tekście język, dla którego brakuje żądanej reguły.

    Podnoszony przez :func:`_przetworz_rezyser` / :func:`_przetworz_szyfrant`,
    gdy w tekście wejściowym znajdzie się akapit w języku ``L``, a w
    ``dictionaries/L/<podfolder>/<wariant>.yaml`` nie istnieje plik z regułą.
    GUI łapie ten wyjątek osobno i wyświetla **długi techniczny komunikat
    w ``wx.Dialog`` z ``TextCtrl`` ``TE_READONLY``** (zgodnie z konwencją
    A11y: krótkie powiadomienia → ``wx.MessageBox``, długie techniczne →
    ``wx.Dialog`` z polem do skopiowania).

    Atrybuty:
        jezyk_kod:        Kod ISO 639-1 wykrytego języka (np. ``"ru"``).
        jezyk_natywna:    Nazwa języka w jego natywnym brzmieniu
                          (np. ``"Русский"``); jeżeli nie ma ``podstawy.yaml``
                          — równe ``jezyk_kod``.
        tryb:             ``"Rezyser"`` lub ``"Szyfrant"``.
        wariant:          ``id`` wariantu (np. ``"jakanie"``).
        oczekiwany_folder: Względna ścieżka brakującej reguły, np.
                          ``"dictionaries/ru/szyfry"``. Pomaga użytkownikowi
                          natychmiast trafić do miejsca, w którym powinien
                          dorzucić plik YAML.
    """

    def __init__(self, jezyk_kod: str, jezyk_natywna: str, tryb: str,
                 wariant: str, oczekiwany_folder: str) -> None:
        self.jezyk_kod = jezyk_kod
        self.jezyk_natywna = jezyk_natywna
        self.tryb = tryb
        self.wariant = wariant
        self.oczekiwany_folder = oczekiwany_folder
        komunikat = (
            f"Wykryto fragment w języku {jezyk_natywna} (kod '{jezyk_kod}'), "
            f"ale brakuje reguły '{wariant}' w folderze {oczekiwany_folder}.\n\n"
            f"Utwórz plik {oczekiwany_folder}/{wariant}.yaml przed "
            f"kontynuowaniem przetwarzania, albo usuń fragmenty w tym "
            f"języku z tekstu wejściowego."
        )
        super().__init__(komunikat)


# ---------------------------------------------------------------------------
# Segmentacja tekstu na akapity z ochroną tagów HTML
# ---------------------------------------------------------------------------

# Segment to trójka ``(jezyk_iso, tresc, czy_przetwarzac)``:
#   * ``jezyk_iso``       – kod języka (sticky-fallback dla krótkich akapitów),
#   * ``tresc``           – dosłowny fragment tekstu (akapit, separator, tag),
#   * ``czy_przetwarzac`` – ``True`` tylko dla właściwych akapitów tekstowych;
#                            ``False`` dla tagów HTML i separatorów ``\n\n``,
#                            które należy przepisać 1:1 do wyniku.
#
# UWAGA (v19.1) — ``jezyk_iso`` znaczy CO INNEGO na wejściu i na wyjściu:
#   * lista z :func:`_segmentuj_z_ochrona_tagow` (WEJŚCIE) niesie język
#     ŹRÓDŁA akapitu — tym wybieramy reguły (alfabet Cezara, plik akcentu);
#   * lista w side-channelu ``opcje["_segmenty_wynikowe"]`` (WYJŚCIE) niesie
#     język GŁOSU, który ma przeczytać wynik, czyli pole ``iso`` wariantu
#     zastosowanego do tego akapitu. Dla akcentu to język CELU (``pl`` → ``fi``),
#     dla szyfru i oczyszczenia — własny język paczki, więc równy źródłowemu.
#     Zamiana tych dwóch znaczeń miejscami była defektem do v19.0: akcent
#     fiński zapisywał ``<html lang="fi">`` i 30 × ``<p lang="pl">``, czyli
#     kasował własny efekt (czytnik wracał na polski głos w każdym akapicie).
Segment = tuple[str, str, bool]


def _segmentuj_z_ochrona_tagow(
    tekst: str,
    fallback_jezyk: str,
    wymus_jezyk: str | None = None,
    w_akapicie: bool = True,
) -> list[Segment]:
    """Dzieli tekst na segmenty z wykrytym językiem; chroni tagi HTML i separatory.

    ``w_akapicie=False`` (Szyfrant, audyt 19.21 F4): jeden język na akapit,
    jak do 19.20. Szyfr przekształca CAŁY akapit — Odwracacz obracał osobno
    każdy kawałek mieszanego akapitu, a Cezar bez wymuszenia języka przestał
    się odwracać, bo szyfrogram dzielił się przy deszyfracji na inne kawałki
    niż tekst jawny (0/3 wobec 3/3 w 19.20). Podział w akapicie służy
    GŁOSOWI (oczyszczenia, akcenty), a szyfrogram nie ma głosu.

    Algorytm dwuwarstwowy:
      1. ``re.split(r"(<[^>]+>)", tekst)`` → naprzemienne pozycje tekst/tag.
         Tagi (indeksy nieparzyste) trafiają do wyniku z flagą ``False``
         i nie są nigdy poddawane detekcji ani transformacjom.
      2. Każdy fragment-tekst (indeksy parzyste) dzielimy ponownie:
         ``re.split(r"(\\n\\s*\\n)", ...)`` → akapity i pomiędzy nimi
         dosłowne separatory ``\\n\\s*\\n``. Separatory zachowujemy 1:1.
      3. Dla każdego niepustego akapitu wywołujemy
         :func:`_wykryj_jezyk_fragmentu` z fallbackiem na język poprzedniego
         akapitu – tym samym krótka linia („Tak.", „OK.") dziedziczy język
         po sąsiadach zamiast wymuszać reset na ``fallback_jezyk``.

    Pierwszy akapit (gdy nie ma jeszcze „poprzedniego") używa
    ``fallback_jezyk`` – zwykle parametr ``jezyk`` przekazany do
    :func:`przetworz`, czyli język aktywny w GUI.

    ``wymus_jezyk`` (18.11): kod języka WYŁĄCZAJĄCY detekcję — każdy akapit
    dostaje wskazany język bez pytania lingua. Zasilany przez
    ``opcje["wymus_jezyk"]`` z checkboxa „wymuś język" w GUI Poligloty;
    kluczowy dla odwracalnego szyfrowania wielowarstwowego (jeden alfabet
    Cezara na cały dokument zamiast alfabetu per wykryty język akapitu).

    Zwraca listę gotową do iteracji w dyspozytorach – wszystko jest tam
    gotowe: kod języka per akapit, dosłowna treść, flaga „przetwarzaj".
    """
    if not isinstance(tekst, str) or not tekst:
        return []

    if wymus_jezyk:
        fallback_jezyk = wymus_jezyk

    czesci = re.split(r"(<[^>]+>)", tekst)
    wynik: list[Segment] = []
    poprzedni_jezyk = fallback_jezyk
    # 19.21: języki wewnątrz akapitu (patrz `_kawalki_jezykow`).
    stan = {} if wymus_jezyk or not w_akapicie else {
        "lacinka": _jezyk_lacinki_dokumentu(czesci[::2], fallback_jezyk)}

    jezyk_spanu: str | None = None
    w_tytule = False
    obecne = _jezyki_obecne_w_dictionaries()
    for i, czesc in enumerate(czesci):
        if i % 2 == 1:
            # Tag HTML – zachowaj 1:1, nie analizuj.
            wynik.append((poprzedni_jezyk, czesc, False))
            # 19.22.1: `<title>` to tekst bez znaczników — podział na kawałki
            # językowe wstawiał tam `<span lang>`, który przeglądarka pokazuje
            # dosłownie w tytule okna („Свид. о закл. брака_<span lang="pl">…”).
            # Tylko domknięty tytuł: dosłowne „<title>” w zwykłym tekście
            # (.txt, .md) bez `</title>` wyłączałoby podział do końca pliku.
            # Samozamykające `<title/>` (inline SVG) nie otwiera tytułu (audyt 19.23 A6).
            if re.match(r"<title[\s>]", czesc, re.IGNORECASE) and \
                    not czesc.rstrip(">").rstrip().endswith("/") and any(
                    c.lower().startswith("</title") for c in czesci[i + 2::2]):
                w_tytule = True
            elif czesc.lower().startswith("</title"):
                w_tytule = False
            # 19.21 (audyt F9): wstawka `<span lang>` (np. z naszego wyniku
            # przetwarzanego drugi raz) już ZNA swój język — bez ponownej
            # detekcji i podziału, które zagnieżdżały wstawki.
            m_span = _RE_SPAN_OTWARCIE.match(czesc)
            if m_span:
                jezyk_spanu = m_span.group(1) if m_span.group(1) in obecne else None
            elif czesc.lower().startswith("</span"):
                jezyk_spanu = None
            continue
        if not czesc:
            continue
        # Drugi poziom: akapity (\n\n) z zachowaniem separatora.
        akapity = re.split(r"(\n\s*\n)", czesc)
        for j, akapit in enumerate(akapity):
            if j % 2 == 1:
                # Separator między akapitami – nie tłumaczymy.
                wynik.append((poprzedni_jezyk, akapit, False))
                continue
            if not akapit:
                continue
            # 19.21 (audyt F9): kawałek tekstu stykający się ze znacznikiem w linii
            # (`<b>`, `<span>`) traci przy przetwarzaniu brzegi — transformacje
            # przycinają akapit — więc spacja przy znaczniku idzie osobno,
            # NIEPRZETWARZANA („jest<b>bardzo</b>ważny” po drugim przebiegu).
            lewy = prawy = ""
            if j == 0 and i > 0:
                lewy = akapit[:len(akapit) - len(akapit.lstrip())]
            if j == len(akapity) - 1 and i < len(czesci) - 1:
                prawy = akapit[len(akapit.rstrip()):]
            if not akapit.strip():
                lewy = prawy = ""
            if lewy:
                wynik.append((poprzedni_jezyk, lewy, False))
            akapit = akapit[len(lewy):len(akapit) - len(prawy)]
            if w_tytule:
                # Tytuł: jeden język na całość i bez wpływu na język „lepki”
                # treści dokumentu.
                _segment_akapitu(akapit, wynik, wymus_jezyk, False,
                                 jezyk_spanu, stan, poprzedni_jezyk)
            else:
                poprzedni_jezyk = _segment_akapitu(akapit, wynik, wymus_jezyk, w_akapicie,
                                                   jezyk_spanu, stan, poprzedni_jezyk)
            if prawy:
                wynik.append((poprzedni_jezyk, prawy, False))

    return wynik


def _segment_akapitu(akapit: str, wynik: list, wymus_jezyk: str | None, w_akapicie: bool,
                     jezyk_spanu: str | None, stan: dict, poprzedni_jezyk: str) -> str:
    """Segmenty jednego akapitu (bez separatorów) dopisane do ``wynik``.

    Zwraca nowy język „lepki”. Wydzielone z :func:`_segmentuj_z_ochrona_tagow`
    przy audycie 19.21 (F9), gdy brzegi kawałka przy znaczniku zaczęły iść
    osobno — sama logika akapitu się nie zmieniła.
    """
    if jezyk_spanu and not wymus_jezyk:
        wynik.append((jezyk_spanu, akapit, True))
        return poprzedni_jezyk
    if not wymus_jezyk and w_akapicie:
        kawalki = _kawalki_jezykow(akapit, stan)
        if len(kawalki) > 1:
            # Akapit wielojęzyczny: każdy kawałek dostaje reguły
            # własnego języka; dyspozytory scalają je z powrotem
            # (`_scal_kawalki_akapitow`). Język „lepki" = kawałek
            # z największą liczbą słów.
            # Białe znaki na brzegach kawałka idą osobno, NIEPRZETWARZANE:
            # oczyszczenie przycina brzegi, więc ginęła spacja między
            # językami („определение<span>ochrona prawna</span>существенно").
            for k, t in kawalki:
                rdzen = t.strip()
                lewy, prawy = t[:len(t) - len(t.lstrip())], t[len(t.rstrip()):]
                if lewy:
                    wynik.append((k, lewy, False))
                if rdzen:
                    wynik.append((k, rdzen, True))
                if prawy and rdzen:
                    wynik.append((k, prawy, False))
            return max(kawalki, key=lambda kt: _liczba_slow_detekcji(kt[1]))[0]
    jez = wymus_jezyk or _wykryj_jezyk_fragmentu(akapit, fallback=poprzedni_jezyk)
    wynik.append((jez, akapit, True))
    # v19.17 (audyt W1): krótki akapit cyrylicy dostaje język z alfabetu
    # paczki BEZ progu długości, ale NIE przestawia języka „lepkiego" —
    # inaczej krótkie polskie akapity po cytacie „Да." dziedziczyły `ru`
    # (pre-pass, akcent i pierścień Cezara paczki ru na polskim tekście).
    # Do v19.16 krótki akapit cyrylicy sam dziedziczył i niczego nie
    # przestawiał; długi przestawia jak dawniej (wtedy robiła to lingua).
    if wymus_jezyk or not (
            len(akapit.strip()) < _MIN_TEKST_DLA_DETEKCJI
            and detektor_pism.dominujace_pismo(akapit) == detektor_pism.CYRYLICA):
        return jez
    return poprzedni_jezyk


def wykryj_jezyk_zrodlowy(
    tekst: str,
    *,
    fallback: str = "pl",
    dostepne: list[str] | None = None,
) -> str:
    """Wykrywa kod języka tekstu; waliduje wynik wobec ``dictionaries/``.

    Funkcja jest „konserwatywna" – zwraca ``fallback`` w każdym z wypadków,
    w których wynik detekcji byłby niemiarodajny:

      1. ``lingua`` nie zostało zainstalowane (brak importu na starcie),
      2. ``tekst`` jest za krótki (<``_MIN_TEKST_DLA_DETEKCJI`` znaków
         po strip),
      3. detektor zwraca ``None`` (zbyt mało sygnału do klasyfikacji),
      4. wykryty kod NIE występuje w liście ``dostepne`` – nawet jeśli
         lingua trafiła, GUI musi pozostać przy języku, który ma komplet
         działających słowników (``szyfry/`` + ``akcenty/`` + ``gui/``).

    Dzięki punktowi (4) funkcja jest „multi-language ready": dziś zawsze
    zwraca ``"pl"`` (bo to jedyny *kompletny* język), ale gdy
    ``dictionaries/en/`` dostanie szyfry, zacznie zwracać ``"en"`` dla
    angielskich tekstów.

    Args:
        tekst:    Tekst do zbadania (zwykle wczytana zawartość pliku).
        fallback: Co zwrócić, gdy detekcja się nie powiedzie lub wynik nie
                  ma swojego folderu w ``dictionaries/`` (domyślnie ``"pl"``).
        dostepne: Opcjonalna lista dozwolonych kodów. Jeśli ``None`` – funkcja
                  sama zawoła :func:`dostepne_jezyki_bazowe`. Zdefiniowanie
                  pozwala GUI odfiltrować języki, które akurat są wyłączone.

    Returns:
        Dwuliterowy kod ISO 639-1 (np. ``"pl"``, ``"en"``, ``"de"``).

    Example:
        >>> wykryj_jezyk_zrodlowy("Ala ma kota, a kot ma Alę i wychodzą razem.")
        'pl'
        >>> wykryj_jezyk_zrodlowy("???")          # za krótki + brak liter
        'pl'
        >>> wykryj_jezyk_zrodlowy("The quick brown fox jumps over the lazy dog.",
        ...                       dostepne=["pl"])  # zawężone do PL
        'pl'
    """
    if dostepne is None:
        dostepne = dostepne_jezyki_bazowe()
    # v19.17: cyrylica rozstrzygana po alfabetach paczek, przed lingua.
    cyrylica = _jezyk_cyrylicy_wdrozony(tekst, list(dostepne))
    if cyrylica:
        return cyrylica if cyrylica in dostepne else fallback
    # Szybka ścieżka: za krótki tekst → fallback (bez budowania detektora).
    if not isinstance(tekst, str) or len(tekst.strip()) < _MIN_TEKST_DLA_DETEKCJI:
        return fallback

    detektor = _zbuduj_detektor_lingua()
    if detektor is None:
        return fallback

    wynik = detektor.detect_language_of(tekst)
    if wynik is None:
        return fallback

    kod_wykryty = _zbuduj_mapowanie_lingua_to_iso().get(wynik.name)
    if not kod_wykryty:
        return fallback

    if dostepne is None:
        dostepne = dostepne_jezyki_bazowe()

    return kod_wykryty if kod_wykryty in dostepne else fallback


# =============================================================================
# Tryb Reżysera – pipeline akcentu fonetycznego z pliku YAML
# =============================================================================

def _aplikuj_akcent_z_yaml(tekst: str, cfg: dict, podstawy: dict,
                           jezyk: str = "pl") -> str:
    """Uruchamia pięcioetapowy pipeline akcentu wg flag w ``cfg``.

    Etapy (wykonywane w stałej kolejności):
        0. nazwy samotnych liter greckich — BEZWARUNKOWO (v19.17)
        1. ``czysc_tekst_tts``
        2. ``normalizuj_liczby``      (gdy nie użyto pełnego czyszczenia)
        3. pre-pass diakrytyków — BEZWARUNKOWY (v19.6)
        4. ``zamiany`` (właściwe reguły fonetyczne akcentu)
        5. ``skleja_pojedyncze_litery``

    13.3: ``jezyk`` decyduje o locale ``num2words`` — domyślnie ``"pl"``
    dla backward-compat, ale wywołujący (``_przetworz_rezyser``) przekazuje
    rzeczywisty język tekstu źródłowego.
    """
    tekst = _rozwin_nazwy_liter(tekst, podstawy)
    if cfg.get("czysc_tekst_tts"):
        tekst = oczysc_tekst_tts(
            tekst,
            z_normalizacja=cfg.get("normalizuj_liczby", False),
            jezyk=jezyk,
        )
    elif cfg.get("normalizuj_liczby"):
        tekst = normalizuj_liczby(tekst, jezyk)

    # v19.6: pre-pass BEZ FLAGI — dawne `usun_polskie_znaki: false` było
    # jedynym sposobem, by akcent zobaczył diakrytyk źródła, i płaciło się za
    # nie przepuszczeniem CAŁEJ reszty łacinki (zmierzone: 170–188 znaków ze
    # 190 na akcent, w tym łacinka lecąca prosto do głosu cyrylickiego).
    # Realnych beneficjentów flagi były w danych DWA (`fr` cedylla), a oba
    # zamyka przestrojenie celu w tablicy paczki — decyzja „jak brzmi ten
    # znak dla TEGO głosu" należy do `zamiany:` akcentu albo do tablicy,
    # nigdy do wyłącznika całego pre-passu. Narzędzia (`oczyszczenie`,
    # `naprawiacz`) tu nie docierają: `_przetworz_rezyser` zawraca je
    # wcześniej, a `core_rezyser.rozwiaz_nazwe_akcentu` filtruje po
    # `kategoria == "akcent"`.
    tekst = _usun_polskie_znaki(tekst, podstawy)

    tekst = _zastosuj_zamiany(tekst, cfg.get("zamiany", []))

    if cfg.get("skleja_pojedyncze_litery"):
        tekst = sklej_pojedyncze_litery(tekst)

    return tekst


# ---------------------------------------------------------------------------
# Silnik fonetyczny akcentów (publiczne API trybu Reżysera)
# ---------------------------------------------------------------------------
# ``zastosuj_reguly_fonetyczne`` stosuje WYŁĄCZNIE reguły fonetyczne wybranego
# akcentu (normalizacja liczb + transliteracja + zamiany + scalanie
# pojedynczych liter), bez pełnego oczyszczania TTS. Dzięki temu moduł
# Reżysera może wywoływać ją punktowo na pojedynczych kwestiach dialogowych
# bez ryzyka usunięcia ich zawartości (np. gwiazdek z didaskaliów). Od v17.5
# tryb Reżysera woła tę funkcję DYNAMICZNIE po id akcentu (= jego nazwie z
# Księgi Świata) — statyczne wrappery ``akcent_*`` oraz generator
# ``odswiez_rezysera.py`` zostały zlikwidowane (działały tylko ze źródła; w
# paczce frozen były martwe). Patrz [[reguly_architektury]].

def zastosuj_reguly_fonetyczne(tekst: str, wariant: str,
                               jezyk: str = "pl") -> str:
    """Stosuje reguły fonetyczne wybranego akcentu – bez czyszczenia TTS.

    Równoważne staremu ``akcent_*`` z pre-refaktorowej wersji: zachowuje
    gwiazdki, hashtagi i nawiasy kwadratowe (didaskalia), zmieniając
    wyłącznie fonetykę.
    """
    cfg = wariant_po_id(TRYB_REZYSER, jezyk, wariant) or {}
    podstawy = _zaladuj_podstawy(jezyk)
    # Audyt 18.12 (W-5): flagi YAML honorowane jak w `_aplikuj_akcent_z_yaml`
    # (ścieżka Poligloty) — dawniej normalizacja i sklejanie szły tu
    # BEZWARUNKOWO, więc ten sam akcent brzmiał inaczej w Reżyserze
    # i Poliglocie. Jedyna zamierzona różnica ścieżek to brak etapu
    # `czysc_tekst_tts` (Reżyser zachowuje didaskalia). Pre-pass jest od
    # v19.6 bezwarunkowy w obu — patrz `_aplikuj_akcent_z_yaml`.
    # v19.17: nazwy samotnych liter PRZED liczbami — patrz `_rozwin_nazwy_liter`.
    tekst = _rozwin_nazwy_liter(tekst, podstawy)
    if cfg.get("normalizuj_liczby"):
        tekst = normalizuj_liczby(tekst, jezyk)
    tekst = _usun_polskie_znaki(tekst, podstawy)
    tekst = _zastosuj_zamiany(tekst, cfg.get("zamiany", []))
    if cfg.get("skleja_pojedyncze_litery"):
        tekst = sklej_pojedyncze_litery(tekst)
    return tekst


#: Pierwszy zastępnik encji: płaszczyzna 15 (Supplementary PUA-A) — żadna
#: reguła paczki, detektor pism ani `num2words` go nie dotyka.
_ZASTEPNIK_ENCJI = 0xF0000


def _przetworz_rezyser(tekst: str, jezyk: str, cfg: dict, opcje: dict) -> str:
    """:func:`_przetworz_rezyser_tekst` z encjami HTML wyjętymi spod przekształceń.

    Audyt 19.23: encja to znacznik, nie tekst — a chroniliśmy tylko ``<…>``.
    Akcent rosyjski cyrylizował nazwę („&nbsp;” → „&нбсп;”), normalizacja
    liczb rozpisywała numer („&#160;” → „&#sto sześćdziesiąt;”), a podział na
    języki rozcinał ją spanem. Wtedy czytnik dostaje dosłowne śmieci. Każda
    encja dostaje na czas przetwarzania własny znak z prywatnego obszaru
    Unicode (nie litera, nie cyfra, granica słowa jak spacja) i wraca po nim
    także w segmentach wynikowych. Tekst, który już ma znaki z tego obszaru,
    idzie bez ochrony — lepiej stara ścieżka niż pomylona encja.
    """
    encje = sorted(set(_RE_ENCJA_HTML.findall(tekst)))
    if not encje or len(encje) > 0xFFFD or any(
            _ZASTEPNIK_ENCJI <= ord(z) <= 0x10FFFF for z in tekst):
        return _przetworz_rezyser_tekst(tekst, jezyk, cfg, opcje)
    zastepniki = {e: chr(_ZASTEPNIK_ENCJI + i) for i, e in enumerate(encje)}
    wzor = re.compile("|".join(map(re.escape, zastepniki.values())))
    odwrotnie = {z: e for e, z in zastepniki.items()}

    def przywroc(s: str) -> str:
        return wzor.sub(lambda m: odwrotnie[m.group()], s)

    schowany = _RE_ENCJA_HTML.sub(lambda m: zastepniki[m.group()], tekst)
    wynik = przywroc(_przetworz_rezyser_tekst(schowany, jezyk, cfg, opcje))
    if opcje.get("_segmenty_wynikowe"):
        opcje["_segmenty_wynikowe"] = [
            (k, przywroc(t), f) for k, t, f in opcje["_segmenty_wynikowe"]]
    return wynik


def _przetworz_rezyser_tekst(tekst: str, jezyk: str, cfg: dict, opcje: dict) -> str:
    """Rezyser: akcent / oczyszczenie / naprawiacz – z dynamiczną detekcją języka.

    13.5: silnik segmentuje wejście na akapity (z ochroną tagów HTML),
    wykrywa język każdego osobno i pobiera dla niego *własną* konfigurację
    wariantu. Brak reguły dla wykrytego języka → :class:`BrakRegulyDlaJezykaError`.

    Side-channel: do ``opcje["_segmenty_wynikowe"]`` zapisywana jest lista
    krotek ``(jezyk_iso, fragment_wynikowy, czy_przetwarzany)`` zachowująca
    kolejność z wejścia. :func:`zapisz_wynik` używa jej do wstrzyknięcia
    tagu ``lang`` per akapit bez konieczności ponownej detekcji.
    """
    kategoria = cfg.get("kategoria", "")
    wariant_id = cfg.get("id", "")

    # Naprawiacz tagów nie modyfikuje treści – tylko wstrzykiwanie ISO
    # w :func:`zapisz_wynik`. Tam też dzieje się detekcja per akapit.
    if kategoria == "naprawiacz":
        return tekst

    # Oczyszczenie: pipeline TTS niezależny od reguł YAML konkretnego języka.
    # Detekcja per akapit potrzebna tylko dla locale ``num2words``.
    # Języka WYNIKU nie przeliczamy: oczyszczenie nie zmienia języka tekstu,
    # a niezmiennik paczek („``iso`` = język głosu, który ma przeczytać
    # wynik") daje tu wprost język akapitu — `<kod>/akcenty/oczyszczenie*.yaml`
    # deklaruje `iso: <kod>` w każdej z dziewięciu paczek. Pilnuje tego bramka
    # `test_lang_wyniku.py` (klasa „iso wariantu niezmieniającego języka").
    if kategoria == "oczyszczenie":
        segmenty_in = _segmentuj_z_ochrona_tagow(
            tekst, fallback_jezyk=jezyk,
            wymus_jezyk=opcje.get("wymus_jezyk"))
        wyniki: list[str] = []
        zapisane: list[Segment] = []
        # 19.23: `czysc_tekst_tts: false` (`oczyszczenie_bez_zmian.yaml`) =
        # TA SAMA detekcja języków co oczyszczenie, ale tekst zostaje co do
        # znaku. Odczyt skanu dawał „(фамилия): Шубина”, a oczyszczenie
        # wycinało nawias jako didaskalia — zostawały same dwukropki; jedyną
        # drogą do poprawnego `lang` bez przeróbki był naprawiacz, który zna
        # tylko pismo i ręczny kod, więc dwa języki łacinki dostałyby jeden.
        bez_zmian = not cfg.get("czysc_tekst_tts", True)
        for jez_seg, fragment, czy_przetwarzac in segmenty_in:
            if not czy_przetwarzac or bez_zmian:
                wyniki.append(fragment)
                zapisane.append((jez_seg, fragment, czy_przetwarzac))
                continue
            # v19.17: pełny pre-pass paczki PRZED liczbami (jak w akcencie:
            # „2π" → „2 pi") — patrz `_prepass_dla_glosu`.
            fragment = _prepass_dla_glosu(fragment, _zaladuj_podstawy(jez_seg))
            wynik_fr = oczysc_tekst_tts(
                fragment,
                z_normalizacja=cfg.get("normalizuj_liczby", True),
                jezyk=jez_seg,
            )
            wyniki.append(wynik_fr)
            zapisane.append((jez_seg, wynik_fr, True))
        zapisane = _scal_kawalki_akapitow(zapisane)
        opcje["_segmenty_wynikowe"] = zapisane
        return "".join(s[1] for s in zapisane)

    # Zwykły akcent – per fragment szukamy YAML-a dla wykrytego języka.
    segmenty_in = _segmentuj_z_ochrona_tagow(
        tekst, fallback_jezyk=jezyk,
        wymus_jezyk=opcje.get("wymus_jezyk"))
    wyniki = []
    zapisane = []
    iso_wariantu = str(cfg.get("iso") or "").strip()
    iso_sticky = iso_wariantu or jezyk
    for jez_seg, fragment, czy_przetwarzac in segmenty_in:
        if not czy_przetwarzac:
            wyniki.append(fragment)
            zapisane.append((iso_sticky, fragment, False))
            continue

        cfg_jez = wariant_po_id(TRYB_REZYSER, jez_seg, wariant_id)
        if cfg_jez is None and jez_seg == iso_wariantu:
            # AKAPIT JUŻ JEST W JĘZYKU CELU — poprawną operacją jest NIC (v19.4.2).
            # Akcent znaczy „przygotuj tekst dla głosu X", więc fragment, który
            # po X-owemu już jest napisany, niczego nie potrzebuje. Reguły
            # `<iso>/akcenty/<ten sam akcent>.yaml` nie ma i mieć nie będzie:
            # zasada natywności wyklucza akcent własnego języka (paczka `fi` nie
            # ma `finski.yaml`, `en` nie ma `angielski.yaml` — stąd N-1 plików).
            # Do v19.4.1 leciał tu wyjątek ubijający CAŁY dokument, także jego
            # polskie akapity, a jedyne obejście („wymuś język") przepuszczało
            # fiński akapit pre-passem paczki pl i zjadało mu ä/å — czyli
            # zmieniało słowa. Podręcznik do nauki języka i angielski cytat
            # w polskim tekście to nie egzotyka, tylko typowe wejście Poligloty.
            # v19.17: „nic" znaczy „żadnych reguł akcentu", ale pre-pass paczki
            # TAK — głos nie czyta obcych liter także we własnym tekście
            # (pomiar maintainera 2026-11-09), patrz `_prepass_dla_glosu`.
            # Pre-pass paczki tego samego języka nie rusza jej alfabetu, więc
            # błąd z v19.4.1 (pre-pass pl zjadający fińskie ä/å) nie wraca.
            iso_sticky = jez_seg
            fragment = _prepass_dla_glosu(fragment, _zaladuj_podstawy(jez_seg))
            wyniki.append(fragment)
            zapisane.append((iso_sticky, fragment, True))
            continue
        if cfg_jez is None:
            raise BrakRegulyDlaJezykaError(
                jezyk_kod=jez_seg,
                jezyk_natywna=natywna_nazwa(jez_seg),
                tryb=TRYB_REZYSER,
                wariant=wariant_id,
                oczekiwany_folder=f"dictionaries/{jez_seg}/akcenty",
            )
        podstawy_jez = _zaladuj_podstawy(jez_seg)
        wynik_fr = _aplikuj_akcent_z_yaml(fragment, cfg_jez, podstawy_jez, jez_seg)
        # v19.1: do side-channelu idzie ``iso`` WARIANTU (język głosu), nie
        # ``jez_seg`` (język źródła). Akcent po to istnieje, żeby wynik
        # przeczytał głos docelowy — ``pl/akcenty/finski.yaml`` i
        # ``ru/akcenty/finski.yaml`` deklarują oba ``iso: fi``, więc dokument
        # mieszany językowo i tak wychodzi jednojęzyczny dla czytnika.
        iso_sticky = str(cfg_jez.get("iso") or jez_seg).strip() or jez_seg
        wyniki.append(wynik_fr)
        zapisane.append((iso_sticky, wynik_fr, True))

    zapisane = _scal_kawalki_akapitow(zapisane)
    opcje["_segmenty_wynikowe"] = zapisane
    return "".join(s[1] for s in zapisane)


# =============================================================================
# Tryb Szyfranta – algorytmy (parametryzowane YAML-em)
# =============================================================================
# Każdy algorytm dostaje (tekst, cfg, podstawy, opcje) i zwraca string.
# `cfg`      – słownik wczytany z <szyfr>.yaml,
# `podstawy` – słownik wczytany z <język>/podstawy.yaml,
# `opcje`    – kwargs przekazane przez GUI do :func:`przetworz` (np. przesuniecie).

# Regex łapiący pojedyncze słowa we WSZYSTKICH alfabetach Unicode (łacińskim,
# kirylickim, greckim, …). Klasa `[^\W\d_]+` to "litery dowolnego skryptu" — bez
# cyfr i bez `_`. Granice słów są implicit (klasa nie obejmuje spacji ani
# interpunkcji). 13.5: zmiana z `[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]+` była konieczna,
# żeby `_algo_typoglikemia` i `_algo_jakanie` zadziałały na rosyjskim
# (cyrylica). Łatka analogiczna do tej w `core_rezyser.py` z 13.3.
_REGEX_SLOWA = r"[^\W\d_]+"


def _algo_odwracanie(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Rozwija skrótowce z YAML-a, a potem odwraca każde zdanie wspak.

    Kolejność:
      1. aplikuje listę ``rozwiniecia`` (regex, case-insensitive),
      2. usuwa powtórzenia słów (np. „bardzo bardzo” → „bardzo”),
      3. dzieli tekst na zdania i każde odwraca znak po znaku,
      4. zachowuje znak interpunkcyjny na końcu i kapitalizację pierwszej
         litery nowego (odwróconego) zdania.
    """
    for para in cfg.get("rozwiniecia", []):
        tekst = re.sub(para.get("wzor", ""), para.get("zamiana", ""),
                       tekst, flags=re.IGNORECASE)

    tekst = re.sub(r"\b(\w{2,})\s+\1\b", r"\1", tekst, flags=re.IGNORECASE)
    tekst = re.sub(r" +", " ", tekst)

    def odwracaj_zdanie(zdanie: str) -> str:
        if not zdanie.strip():
            return zdanie
        znak = ""
        if zdanie[-1] in ".?!":
            znak = zdanie[-1]
            zdanie = zdanie[:-1]
        odwrocone = zdanie[::-1].lower()
        if odwrocone:
            odwrocone = odwrocone[0].upper() + odwrocone[1:]
        return odwrocone + znak

    fragmenty = re.split(r"(?<=[.!?])(\s+)", tekst)
    wynik: list[str] = []
    for frag in fragmenty:
        if frag.isspace() or not frag:
            wynik.append(frag)
        else:
            wynik.append(odwracaj_zdanie(frag))
    return "".join(wynik)


def _algo_typoglikemia(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Miesza środek każdego słowa; pierwsza i ostatnia litera pozostaje.

    Słowa krótsze niż ``cfg['min_dlugosc_slowa']`` nie są zmieniane.
    """
    min_len = int(cfg.get("min_dlugosc_slowa", 4))

    def wymieszaj(match: re.Match[str]) -> str:
        slowo = match.group(0)
        if len(slowo) < min_len:
            return slowo
        srodek = list(slowo[1:-1])
        random.shuffle(srodek)
        return slowo[0] + "".join(srodek) + slowo[-1]

    return re.sub(_REGEX_SLOWA, wymieszaj, tekst)


def _algo_samogloskowiec(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Zamienia samogłoski na ``o``, zachowując polskie zmiękczenia."""
    # Krok 1 – zmiękczenia PRZED samogłoską (regex z lookahead)
    for para in cfg.get("zmiekszenia_przed_samogloska", []):
        tekst = re.sub(para.get("wzor", ""), para.get("zamiana", ""), tekst)

    # Krok 2 – zmiękczenia PRZED spółgłoską (plain string replace)
    for para in cfg.get("zmiekszenia_przed_spolgloska", []):
        tekst = tekst.replace(para.get("wzor", ""), para.get("zamiana", ""))

    # Krok 3 – samogłoski → 'o' / 'O'
    male  = cfg.get("samogloski_male", "aeiyuąęó")
    duze  = cfg.get("samogloski_wielkie", "AEIYUĄĘÓ")
    tekst = re.sub(f"[{male}]", cfg.get("zamiana_samogloski_male", "o"),    tekst)
    tekst = re.sub(f"[{duze}]", cfg.get("zamiana_samogloski_wielkie", "O"), tekst)
    return tekst


def _algo_jakanie(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Dokleja losowe zająknięcia przed każdym dłuższym słowem.

    Parametry z YAML-a:
      ``min_dlugosc_slowa`` – krótsze słowa są pomijane,
      ``min_powtorzen`` / ``max_powtorzen`` – liczba „k-k-k” dla słowa,
      ``samogloski`` – jeśli drugi znak to samogłoska → jąkamy jedną literę,
                       w przeciwnym razie → dwie (np. „pr-pr-prysznic”).
    """
    min_len  = int(cfg.get("min_dlugosc_slowa", 3))
    min_pow  = int(cfg.get("min_powtorzen", 1))
    max_pow  = int(cfg.get("max_powtorzen", 3))
    samogl   = cfg.get("samogloski", "aeiouyąęóAEIOUYĄĘÓ")

    def zacinaj(match: re.Match[str]) -> str:
        slowo = match.group(0)
        if len(slowo) < min_len:
            return slowo
        ile_powtorzen = random.randint(min_pow, max_pow)
        prefiks = slowo[:2] if len(slowo) > min_len and slowo[1] not in samogl else slowo[0]
        powtorzenia = "-".join([prefiks.lower()] * ile_powtorzen)
        if slowo[0].isupper():
            powtorzenia = powtorzenia.capitalize()
            reszta_slowa = slowo[len(prefiks):]
            return f"{powtorzenia}-{prefiks.lower()}{reszta_slowa}"
        return f"{powtorzenia}-{slowo}"

    return re.sub(_REGEX_SLOWA, zacinaj, tekst)


def _algo_waz(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Wydłuża ``s``/``z``/``sz`` w losowy długi syk (efekt „Snecko”)."""
    min_syk = int(cfg.get("min_syk", 4))
    max_syk = int(cfg.get("max_syk", 8))
    wzor    = cfg.get("wzor_syku", "(?i)(sz|s|z)")

    def sycz(match: re.Match[str]) -> str:
        znak = match.group(0)
        ile  = random.randint(min_syk, max_syk)
        if znak.lower() == "sz":
            syk = "s" * ile + "z"
            return syk.capitalize() if znak[0].isupper() else syk
        syk = znak[0].lower() * ile
        return syk.capitalize() if znak.isupper() else syk

    return re.sub(wzor, sycz, tekst)


def _algo_cezar(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str:
    """Klasyczny szyfr Cezara na alfabecie z ``cfg['alfabet']`` lub ``podstawy``.

    Wartość przesunięcia pobierana jest w kolejności:
      1. ``opcje['przesuniecie_faktyczne']`` (użyteczne, gdy GUI wylosowało
         przesunięcie i chce odtworzyć ten sam wynik),
      2. ``opcje['przesuniecie']`` (pole z SpinCtrl),
      3. domyślnie 0.

    Jeśli wynikowe przesunięcie wynosi 0 – losowane jest z zakresu
    ``1..len(alfabet)-1``.
    """
    alfabet = cfg.get("alfabet") or podstawy.get("alfabet") or \
              "AĄBCĆDEĘFGHIJKLŁMNŃOÓPQRSŚTUVWXYZŹŻ"
    n = len(alfabet)

    przes = int(opcje.get("przesuniecie_faktyczne",
                          opcje.get("przesuniecie", 0)))
    if przes == 0:
        przes = random.randint(1, n - 1)
    # Zapisz faktyczne przesunięcie z powrotem do opcji – GUI użyje tego
    # do zbudowania nazwy pliku wynikowego (patrz :func:`sufiks_nazwy_pliku`).
    opcje["przesuniecie_faktyczne"] = przes

    def przesun_znak(char: str) -> str:
        upper = char.upper()
        idx = alfabet.find(upper)
        if idx == -1:
            return char
        nowy = alfabet[(idx + przes) % n]
        return nowy if char.isupper() else nowy.lower()

    return "".join(przesun_znak(c) for c in tekst)


# =============================================================================
# Dispatcher szyfrów
# =============================================================================
_ALGORYTMY_SZYFROW: dict[str, Callable[[str, dict, dict, dict], str]] = {
    "odwracanie":     _algo_odwracanie,
    "typoglikemia":   _algo_typoglikemia,
    "samogloskowiec": _algo_samogloskowiec,
    "jakanie":        _algo_jakanie,
    "waz":            _algo_waz,
    "cezar":          _algo_cezar,
}


def _przetworz_szyfrant(tekst: str, jezyk: str, cfg: dict, opcje: dict) -> str:
    """Szyfrant: dispatcher na algorytm ALBO listę zamian – z detekcją per akapit.

    Dwie gałęzie, rozstrzygane polem ``algorytm``: jest → funkcja Pythona
    z :data:`_ALGORYTMY_SZYFROW`; nie ma → lista ``zamiany`` (szyfr „czyste
    zamiany", v19.6). Pre-pass diakrytyków i ``oczysc_tekst_tts`` biegną
    BEZWARUNKOWO przed obiema — flagi pipeline z YAML-a szyfru nie są tu
    czytane w ogóle (to pola akcentu).

    13.5: dla każdego akapitu pobierane są reguły z ``dictionaries/<jezyk>/
    szyfry/<wariant>.yaml`` (gdzie ``<jezyk>`` = wynik detekcji lingua,
    ``<wariant>`` = id wybrane przez użytkownika w GUI). Brak pliku dla
    wykrytego języka → :class:`BrakRegulyDlaJezykaError`.

    Cezar: pole ``opcje["przesuniecie_faktyczne"]`` (zapisywane przez
    :func:`_algo_cezar` po pierwszym losowaniu) jest współdzielone między
    fragmentami przez referencję ``opcje`` – dzięki temu pierwszy akapit
    losuje, a kolejne reużywają tego samego przesunięcia. Każdy język ma
    własny alfabet (mod ``len(alfabet)`` różny), więc finalny shift na
    rosyjskim akapicie przy ``n=33`` da inny wynik niż na polskim akapicie
    przy ``n=32`` – to spójne z założeniem multi-language szyfrowania.
    """
    wariant_id = cfg.get("id", "")
    nazwa_algo_glob = cfg.get("algorytm", "")
    if nazwa_algo_glob and nazwa_algo_glob not in _ALGORYTMY_SZYFROW:
        raise ValueError(
            f"Nieznany algorytm szyfru: „{nazwa_algo_glob}”. "
            f"Dostępne: {sorted(_ALGORYTMY_SZYFROW)}"
        )

    segmenty_in = _segmentuj_z_ochrona_tagow(
        tekst, fallback_jezyk=jezyk,
        wymus_jezyk=opcje.get("wymus_jezyk"), w_akapicie=False)
    wyniki: list[str] = []
    zapisane: list[Segment] = []
    iso_sticky = str(cfg.get("iso") or jezyk).strip() or jezyk

    for jez_seg, fragment, czy_przetwarzac in segmenty_in:
        if not czy_przetwarzac:
            wyniki.append(fragment)
            zapisane.append((iso_sticky, fragment, False))
            continue

        cfg_jez = wariant_po_id(TRYB_SZYFRANT, jez_seg, wariant_id)
        if cfg_jez is None:
            raise BrakRegulyDlaJezykaError(
                jezyk_kod=jez_seg,
                jezyk_natywna=natywna_nazwa(jez_seg),
                tryb=TRYB_SZYFRANT,
                wariant=wariant_id,
                oczekiwany_folder=f"dictionaries/{jez_seg}/szyfry",
            )
        podstawy_jez = _zaladuj_podstawy(jez_seg)

        # 13.3: normalizacja diakrytyki PRZED czyszczeniem i algorytmem.
        # 13.5: per fragment, używając podstaw języka FRAGMENTU – inaczej
        # rosyjski akapit dostałby polskie mapowania znaków.
        fragment_norm = _usun_polskie_znaki(fragment, podstawy_jez)
        fragment_czysty = oczysc_tekst_tts(fragment_norm, z_normalizacja=True,
                                            jezyk=jez_seg)

        nazwa_algo = cfg_jez.get("algorytm", "")
        funkcja = _ALGORYTMY_SZYFROW.get(nazwa_algo)
        if funkcja is not None:
            wynik_fr = funkcja(fragment_czysty, cfg_jez, podstawy_jez, opcje)
        elif not nazwa_algo and cfg_jez.get("zamiany"):
            # v19.6: szyfr „czyste zamiany" — bez pola `algorytm`, cała treść
            # w liście `zamiany` (dokładnie to, co wystawia Manager Reguł jako
            # typ `szyfr_zamiany`). Do 19.5.0 taki plik ładował się do GUI
            # i dopiero przy użyciu rzucał „Nieznany algorytm szyfru: „””,
            # bo dispatcher znał WYŁĄCZNIE gałąź algorytmiczną — czyli jeden
            # z dziewięciu typów kreatora produkował plik martwy z definicji.
            wynik_fr = _zastosuj_zamiany(fragment_czysty, cfg_jez["zamiany"])
        else:
            brak = ("plik nie ma ani pola `algorytm`, ani niepustej listy "
                    "`zamiany`" if not nazwa_algo
                    else f"nieznany algorytm szyfru: „{nazwa_algo}”")
            raise ValueError(
                f"Szyfr nie do uruchomienia — {brak} "
                f"(plik dictionaries/{jez_seg}/szyfry/{wariant_id}.yaml). "
                f"Dostępne algorytmy: {sorted(_ALGORYTMY_SZYFROW)}"
            )
        # v19.1: język WYNIKU z pola ``iso`` wariantu — ta sama reguła co
        # w akcencie. Dla szyfrów `iso` = własny język paczki, więc dziś
        # wychodzi na to samo co ``jez_seg``; reguła jest jedna po to, żeby
        # szyfr o innym celu (np. transliteracja na inny alfabet) nie musiał
        # dopisywać wyjątku w ścieżce zapisu.
        iso_sticky = str(cfg_jez.get("iso") or jez_seg).strip() or jez_seg
        wyniki.append(wynik_fr)
        zapisane.append((iso_sticky, wynik_fr, True))

    zapisane = _scal_kawalki_akapitow(zapisane)
    opcje["_segmenty_wynikowe"] = zapisane
    return "".join(s[1] for s in zapisane)


# =============================================================================
# Publiczne API – punkt wejścia dla GUI
# =============================================================================

def przetworz(
    tekst: str,
    tryb: str,
    jezyk: str = "pl",
    wariant: str | None = None,
    opcje: dict[str, Any] | None = None,
) -> str:
    """Uruchamia wybrane przetwarzanie i zwraca gotowy tekst.

    Args:
        tekst:   Tekst źródłowy (dowolnej długości).
        tryb:    ``"Rezyser"`` lub ``"Szyfrant"``.
        jezyk:   Kod ISO 639-1 języka bazowego (domyślnie ``"pl"``).
        wariant: ``id`` z YAML-a (np. ``"islandzki"``, ``"odwracanie"``),
                 ewentualnie etykieta widoczna w GUI.
        opcje:   MUTOWALNY słownik parametrów zależnych od algorytmu, np.
                 ``przesuniecie`` – int, dla szyfru Cezara (0 = losuj);
                 ``wymus_jezyk`` – str (18.11), pomija detekcję lingua per
                 akapit i przetwarza cały dokument regułami wskazanego
                 języka. To zarazem kanał ZWROTNY: silnik dopisuje do niego
                 ``_segmenty_wynikowe`` (mapa języków per akapit dla
                 :func:`zapisz_wynik`) oraz ``przesuniecie_faktyczne``
                 (wylosowany shift Cezara). Do v18.7.x parametry szły przez
                 ``**opcje`` — Python repakował je do nowego słownika i
                 mutacje silnika NIGDY nie wracały do GUI (side-channel był
                 martwy od 13.5; skutek: tag ``lang`` liczony ponownie na
                 tekście już zniekształconym transformacją).

    Returns:
        Przetworzony tekst jako string.

    Raises:
        ValueError: gdy tryb jest nieznany lub wariantu nie odnaleziono.
    """
    if opcje is None:
        opcje = {}
    if not wariant:
        raise ValueError("Parametr `wariant` jest wymagany.")

    cfg = wariant_po_id(tryb, jezyk, wariant)
    if cfg is None:
        cfg = wariant_po_etykiecie(tryb, jezyk, wariant)
    if cfg is None:
        raise ValueError(
            f"Nie znaleziono wariantu „{wariant}” dla trybu „{tryb}” "
            f"i języka „{jezyk}”."
        )

    if tryb == TRYB_REZYSER:
        return _przetworz_rezyser(tekst, jezyk, cfg, opcje)
    if tryb == TRYB_SZYFRANT:
        return _przetworz_szyfrant(tekst, jezyk, cfg, opcje)

    raise ValueError(f"Nieznany tryb: „{tryb}”. Oczekiwano „Rezyser” lub „Szyfrant”.")


# =============================================================================
# Pomocnicze – kod ISO i nazwa pliku wynikowego
# =============================================================================

def kod_iso(tryb: str, jezyk: str, wariant: str, opcje: dict | None = None) -> str:
    """Zwraca kod języka dla pliku wynikowego (ISO 639-1 lub BCP-47).

    Dla naprawiacza tagów ``iso`` jest podawane ręcznie przez użytkownika
    (w ``opcje["iso_reczne"]``; od v17.2.1 może zawierać podtag regionu/pisma,
    np. ``pt-BR``). Dla pozostałych wariantów pochodzi z YAML-a.
    """
    cfg = wariant_po_id(tryb, jezyk, wariant) or wariant_po_etykiecie(tryb, jezyk, wariant)
    if cfg is None:
        return jezyk

    if cfg.get("kategoria") == "naprawiacz":
        return (opcje or {}).get("iso_reczne", jezyk) or jezyk

    iso = cfg.get("iso") or jezyk
    return str(iso).strip() or jezyk


# Polskie defaulty członów nazw plików wynikowych — zachowane 1:1 z nazewnictwem
# sprzed lokalizacji (fallback dla wywołań bez ``slowa``, np. headless/testy).
SLOWA_NAZW_DOMYSLNE = {
    "naprawiony":  "naprawiony",
    "oczyszczony": "oczyszczony",
    "oznaczony":   "oznaczony",
    "akcent":      "akcent",
    "szyfr":       "szyfr",
}

# Znaki zakazane w nazwach plików — unia cross-platform (Windows + sterujące);
# ten sam zestaw co ``tlumacz_ai._RE_ZNAKI_ZAKAZANE``.
_RE_ZNAKI_ZAKAZANE_NAZW = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def bezpieczny_czlon_nazwy(slowo: Any, fallback: str) -> str:
    """Sanityzuje przetłumaczony człon nazwy pliku (Unicode-safe).

    Zachowuje litery Unicode (ä, þ, cyrylica — syntezatory czytają je
    natywnie, systemy plików akceptują), usuwa znaki zakazane w nazwach
    plików, zwija białe znaki do ``_`` i normalizuje do lowercase. Zwraca
    ``fallback`` (polski default), gdy wejście nie jest użytecznym stringiem —
    w tym dla nieprzetłumaczonego placeholdera i18n ``[sekcja.klucz]``.
    """
    if not isinstance(slowo, str):
        return fallback
    s = slowo.strip()
    if not s or (s.startswith("[") and s.endswith("]")):
        return fallback
    s = _RE_ZNAKI_ZAKAZANE_NAZW.sub("", s)
    s = re.sub(r"\s+", "_", s).strip("._")
    return s.lower() or fallback


def sufiks_nazwy_pliku(
    tryb: str,
    jezyk: str,
    wariant: str,
    oryginalna_nazwa: str,
    opcje: dict | None = None,
    *,
    slowa: dict[str, str] | None = None,
) -> str:
    """Buduje bazową nazwę pliku wynikowego (bez rozszerzenia).

    Schemat nazewnictwa (człony ``<...>`` lokalizowane od v18.8 przez GUI —
    klucze ``poliglota.filename_*`` w ``ui.yaml``, przekazywane w ``slowa``;
    bez ``slowa`` obowiązują polskie defaulty ``SLOWA_NAZW_DOMYSLNE``):
      * ``<oczyszczony>_<oryginał>``                  – oczyszczanie
      * ``<oznaczony>_<oryginał>``                    – tylko oznaczenie języków
        (oczyszczenie z ``czysc_tekst_tts: false``, od 19.23)
      * ``<oryginał>_<akcent>_<id akcentu>``          – akcent fonetyczny
      * ``<naprawiony>_<oryginał>_<iso>``             – naprawiacz tagów
        (przy kodach per akapit ``<iso>`` to zbiór użytych kodów, np.
        ``de-en-fi``, do czterech pozycji plus licznik nadwyżki ``+N``)
      * ``<oryginał>_<szyfr>_<id>[<±przesunięcie>]``  – szyfry

    ``id`` wariantu pozostaje techniczne (wspólny klucz wszystkich paczek).
    Nie ma kropki w przyrostku – GUI doda ją razem z rozszerzeniem.
    """
    opcje = opcje or {}
    slowa = slowa or {}
    cfg   = wariant_po_id(tryb, jezyk, wariant) or wariant_po_etykiecie(tryb, jezyk, wariant)
    if cfg is None:
        return oryginalna_nazwa

    def slowo(klucz: str) -> str:
        return bezpieczny_czlon_nazwy(slowa.get(klucz), SLOWA_NAZW_DOMYSLNE[klucz])

    kategoria = cfg.get("kategoria", "")
    wariant_id = cfg.get("id", wariant)

    if kategoria == "naprawiacz":
        iso = (opcje.get("iso_reczne") or jezyk).strip()
        # v19.2 (audyt): przy kodach per akapit jeden kod w nazwie KŁAMAŁBY
        # o zawartości — `naprawiony_x_pl.html` z akapitami `en`/`de`/`fi` to
        # dokładnie to, czego 19.1 miało nie robić. Bierzemy więc zbiór użytych
        # kodów (do czterech, dalej licznik nadwyżki); przy jednym kodzie
        # nazwa zostaje bez zmian.
        kody = [k for k in (opcje.get("kody_jednostek") or []) if k]
        unikalne = sorted(set(kody))
        if len(unikalne) > 1:
            iso = "-".join(unikalne[:4])
            if len(unikalne) > 4:
                iso = f"{iso}+{len(unikalne) - 4}"
        return f"{slowo('naprawiony')}_{oryginalna_nazwa}_{iso}"

    if kategoria == "oczyszczenie":
        if not cfg.get("czysc_tekst_tts", True):      # 19.23: tylko oznaczenie języków
            return f"{slowo('oznaczony')}_{oryginalna_nazwa}"
        return f"{slowo('oczyszczony')}_{oryginalna_nazwa}"

    if kategoria == "akcent":
        return f"{oryginalna_nazwa}_{slowo('akcent')}_{wariant_id}"

    if kategoria == "szyfr":
        base = f"{oryginalna_nazwa}_{slowo('szyfr')}_{wariant_id}"
        # Cezar dopisuje informację o przesunięciu (np. +7, -12)
        if cfg.get("algorytm") == "cezar":
            przes = int(opcje.get("przesuniecie_faktyczne", opcje.get("przesuniecie", 0)))
            if przes != 0:
                base = f"{base}{przes:+d}"
        return base

    return f"{oryginalna_nazwa}_{wariant_id}"


# =============================================================================
# Zapis pliku wynikowego (HTML / DOCX / TXT z tagiem lang)
# =============================================================================

# Rozszerzenia, dla których ścieżka zapisu ma JAWNĄ gałąź (czyli takie, gdzie
# wiemy, co zrobić z treścią). Wszystko inne `zapisz_wynik` zapisuje surowo,
# a GUI musi o tym uprzedzić — patrz `gui_poliglota._on_load`. Jedno źródło
# prawdy dla silnika, wildcardu w `ui.yaml` i ostrzeżenia w GUI.
EXT_OBSLUGIWANE: tuple[str, ...] = (".txt", ".md", ".html", ".htm", ".docx")

# Rozszerzenia, które GUI WCZYTUJE bez ostrzeżenia (19.13): zapisywane plus
# `.pdf`, którego warstwa tekstu (`core_pdf`) wchodzi do pipeline'u jako `.txt`
# — wynik jest `.html`, bo PDF-a nie zapisujemy. Źródło wildcardu w `ui.yaml`
# i listy w ostrzeżeniu o nieobsługiwanym rozszerzeniu.
# 19.21: plik-obraz (zdjęcie dokumentu, zrzut). Jego jedyną treścią jest
# odczyt modelem AI (`core_skany.odczytaj_obrazy`, ta sama ścieżka co obrazy
# z `.docx`); wynik jest `.html`, obrazu nie zapisujemy — jak PDF-a.
EXT_OBRAZOW: tuple[str, ...] = (".jpg", ".jpeg", ".png")

EXT_WEJSCIA: tuple[str, ...] = EXT_OBSLUGIWANE + (".pdf",) + EXT_OBRAZOW

# Lista tagów blokowych, dla których ma sens lokalny atrybut ``lang``.
# Wybrane spośród elementów HTML5, które typowo zawierają samodzielną
# jednostkę tekstu (czytniki ekranu przełączają silnik mowy na granicy
# zmiany ``lang`` właśnie tutaj). Inline'y (``span``, ``a``) celowo poza
# listą — generowałyby setki krótkich detekcji o niskiej wiarygodności.
_PARA_TAGS_LANG = (
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "li", "blockquote", "dt", "dd",
    "td", "th", "caption", "figcaption", "summary",
)


class _KodyPerJednostka:
    """Kursor po liście kodów ISO nadawanych jednostkom PO KOLEI.

    Kontrakt: liczba i kolejność jednostek widzianych przez
    :func:`jednostki_jezykowe` (czyli lista, którą użytkownik miał przed
    sobą w GUI) musi się ZGADZAĆ z liczbą i kolejnością stempli nakładanych
    przez :func:`zapisz_wynik`. Rozjazd choćby o jedną pozycję znaczy, że
    kod nr 7 wylądował na akapicie nr 8 — i jest to defekt NIEWIDOCZNY
    w pliku wynikowym, bo plik pozostaje poprawnym HTML-em czy DOCX-em.
    Dlatego kursor pilnuje obu kierunków rozjazdu i zamiast cicho spaść na
    wartość domyślną — podnosi wyjątek (standard „zero ciszy").
    """

    def __init__(self, kody: list[str]) -> None:
        self._kody = list(kody)
        self._i = 0

    def nastepny(self) -> str:
        if self._i >= len(self._kody):
            raise ValueError(
                f"Too few per-unit language codes: {len(self._kody)} given, "
                f"but the file has more units — the caller's unit list drifted "
                f"from the one the writer walks (see `jednostki_jezykowe`)."
            )
        kod = self._kody[self._i]
        self._i += 1
        return kod

    def zamknij(self) -> None:
        """Sprawdza, że zużyto WSZYSTKIE kody (nadwyżka = ten sam rozjazd)."""
        if self._i != len(self._kody):
            raise ValueError(
                f"Too many per-unit language codes: {len(self._kody)} given, "
                f"{self._i} consumed — the caller's unit list drifted from the "
                f"one the writer walks (see `jednostki_jezykowe`)."
            )


def _zbuduj_soup(html_text: str) -> Any | None:
    """Parsuje HTML do ``BeautifulSoup``; ``None`` gdy ``bs4`` nie ma w środowisku.

    Parser: ``lxml`` (szybki i tolerancyjny dla niedomkniętego HTML, w
    ``requirements.txt`` od 13.4.3), fallback na wbudowany ``html.parser``.
    ``None`` jest stanem WYŁĄCZNIE deweloperskim — paczka release zawsze ma
    ``bs4``, więc wywołujący może na tej ścieżce zejść do regexa albo, gdy
    obietnica wymaga DOM-u, głośno odmówić.
    """
    try:
        from bs4 import BeautifulSoup
    except ImportError:                                     # pragma: no cover
        return None
    try:
        return BeautifulSoup(html_text, "lxml")
    except Exception:                                       # pragma: no cover
        return BeautifulSoup(html_text, "html.parser")


def _tekst_bezposredni(el: Any) -> str:
    """Tekst WŁASNY elementu — bez treści zagnieżdżonych w nim bloków.

    Inline'y (``<b>``, ``<a>``) należą do tekstu własnego, bo nie są osobną
    jednostką języka; blok w bloku ma swój wiersz na liście, więc jego treść
    tu nie wchodzi.
    """
    czesci: list[str] = []
    for tekst in el.find_all(string=True):
        rodzic = tekst.parent
        wlasny = True
        while rodzic is not None and rodzic is not el:
            if rodzic.name in _PARA_TAGS_LANG:
                wlasny = False
                break
            rodzic = rodzic.parent
        if wlasny:
            czesci.append(str(tekst))
    return re.sub(r"\s+", " ", "".join(czesci)).strip()


def _tekst_jednostki(el: Any) -> str:
    """Tekst jednostki do POKAZANIA: całość dla liścia, własny dla bloku z blokiem."""
    if el.find(list(_PARA_TAGS_LANG)) is None:
        return el.get_text(separator=" ", strip=True)
    return _tekst_bezposredni(el)


def _bloki_jednostki(soup: Any) -> list[Any]:
    """Blokowe JEDNOSTKI języka z niepustym tekstem, w kolejności dokumentu.

    Jednostką jest element z :data:`_PARA_TAGS_LANG`, który ma własny tekst:
      * liść (nie zawiera innego takiego elementu) — całą swoją treścią,
      * blok zawierający inne bloki — o ile ma tekst BEZPOŚREDNI.

    Drugi warunek jest poprawką z audytu v19.2. Sama „liściowość" wycinała
    z listy tekst, który użytkownik widzi w pliku: zagnieżdżona lista
    Markdowna daje ``<li>Punkt pierwszy<ul><li>Podpunkt</li></ul></li>``,
    więc „Punkt pierwszy" nie był żadną jednostką i po cichu dostawał kod
    globalny. Tak samo ``<blockquote>Własny tekst<p>…</p></blockquote>``.
    Lista, która nie zawiera całego tekstu pliku, łamie standard „zero ciszy";
    HTML na tym nie traci, bo ``lang`` potomka nadpisuje przodka dla treści
    potomka.

    Kolejność jest DOKUMENTOWA, bo ``find_all`` z listą nazw przechodzi drzewo
    raz. Do v19.1 zapis iterował ``for tag_name in _PARA_TAGS_LANG:``, czyli
    grupami po nazwie tagu (wszystkie ``<p>``, potem wszystkie ``<h1>``…).
    Dopóki język brał się z mapy PO TREŚCI, było to nieszkodliwe; przy kodach
    nadawanych PO INDEKSIE byłoby zabójcze.
    """
    wynik: list[Any] = []
    for el in soup.find_all(list(_PARA_TAGS_LANG)):
        if _tekst_jednostki(el):
            wynik.append(el)
    return wynik


def _wstrzyknij_lang_w_pelnym_html(html_text: str, iso_fallback: str,
                                   *, mapa_iso: dict[str, str] | None = None,
                                   kody: _KodyPerJednostka | None = None,
                                   pisma: bool = False) -> str:
    """Parsuje pełnoprawny HTML i ustawia atrybut ``lang`` per element blokowy.

    13.4.3: zastępuje wcześniejszy regex (działający tylko na ``<html>``).
    BeautifulSoup buduje DOM; każdy element z :data:`_PARA_TAGS_LANG` dostaje
    własny ``lang``, a ``<html>`` — wartość globalną.

    **v19.1: ta funkcja NIE WYKRYWA JĘZYKA.** Dostaje tekst JUŻ przetworzony,
    więc detekcja pytała tu o język zapisu fonetycznego albo szyfrogramu.
    Zmierzone na `skrypty/audyt_starego_modelu.md`: akcent włoski (`iso: it`)
    dawał akapity otagowane ``pl``×25, ``en``×3, ``es``×1, ``fi``×1 — czytnik
    przełączał syntezator na cztery języki i ani razu na docelowy. Język
    wyniku jest teraz DANYMI, nie zgadywaniem:

      * ``iso_fallback`` – wartość obowiązująca (``iso`` wariantu, ręczny kod
        naprawiacza albo język docelowy Tłumacza AI); dla dokumentu
        jednojęzycznego w wyniku to jedyna użyta wartość,
      * ``mapa_iso`` – opcjonalna mapa ``tekst akapitu → iso`` z side-channelu
        ``opcje["_segmenty_wynikowe"]``. Potrzebna tylko wtedy, gdy wariant
        daje RÓŻNE ``iso`` dla różnych akapitów (dokument mieszany językowo
        + oczyszczenie lub szyfr). Dopasowanie: najpierw dokładne, potem
        „zawiera" (element blokowy zawierający inline'y jest na wejściu
        pociętym na kilka segmentów), na końcu ``iso_fallback``.

    Parser: ``lxml`` (preferowany — szybki i tolerancyjny dla niedomkniętego
    HTML, a w środowisku 13.4.3 gwarantowany w ``requirements.txt``). Fallback
    na wbudowany ``html.parser`` w razie braku ``lxml`` w środowisku
    deweloperskim.
    """
    soup = _zbuduj_soup(html_text)
    if soup is None:                                        # pragma: no cover
        # bs4 niedostępne — wracamy do prostego ustawienia lang w <html>.
        if kody is not None:
            raise RuntimeError(
                "Per-paragraph language codes require `bs4` (missing in this "
                "environment) — without a DOM there are no units to stamp."
            )
        if "lang=" in html_text.lower():
            return re.sub(
                r'(<html[^>]*?)lang=["\'][^"\']+["\']',
                fr'\1lang="{iso_fallback}"',
                html_text, flags=re.IGNORECASE,
            )
        return re.sub(
            r"(<html[^>]*)>", fr'\1 lang="{iso_fallback}">',
            html_text, flags=re.IGNORECASE,
        )

    if soup.html is not None:
        soup.html["lang"] = iso_fallback

    if kody is None:
        for el in soup.find_all(list(_PARA_TAGS_LANG)):
            tekst = el.get_text(separator=" ", strip=True)
            if not tekst:
                continue
            el["lang"] = _iso_dla_tekstu(tekst, mapa_iso, iso_fallback)
    else:
        # v19.2: Naprawiacz z kodami per akapit. Każda JEDNOSTKA z listy w GUI
        # dostaje swój kod, w kolejności dokumentu — tej samej, w której
        # użytkownik ją zobaczył. Blok bez własnego tekstu (sam kontener dla
        # innych bloków) jednostką nie jest i dostaje kod globalny.
        jednostki = _bloki_jednostki(soup)
        id_jednostek = {id(el) for el in jednostki}
        for el in soup.find_all(list(_PARA_TAGS_LANG)):
            if id(el) in id_jednostek:
                continue
            if el.get_text(separator=" ", strip=True):
                el["lang"] = iso_fallback
        for el in jednostki:
            el["lang"] = kody.nastepny()

    if pisma:
        # v19.17: Naprawiacz — obce pismo w jednostce dostaje własny `lang`.
        _owin_obce_pisma_w_soup(soup)
    return str(soup)


def _iso_dla_tekstu(tekst: str, mapa_iso: dict[str, str] | None,
                    iso_fallback: str) -> str:
    """Szuka ``iso`` akapitu w mapie z side-channelu; NIE wykrywa języka.

    Kolejność: dopasowanie dokładne → pierwszy klucz zawarty w ``tekst``
    (element blokowy z inline'ami jest na wejściu pocięty na kilka segmentów,
    więc jego ``get_text()`` jest dłuższy niż którykolwiek pojedynczy klucz)
    → ``iso_fallback``. Brak mapy = jednorodny dokument: sam fallback.
    """
    if not mapa_iso:
        return iso_fallback
    tekst = re.sub(r"\s+", " ", tekst).strip()
    trafienie = mapa_iso.get(tekst)
    if trafienie:
        return trafienie
    for klucz, iso in mapa_iso.items():
        if klucz and klucz in tekst:
            return iso
    return iso_fallback


def _ustaw_lang_runa_xml(r_el: Any, iso: str) -> None:
    """Wstrzykuje ``<w:lang w:val=iso>`` do biegu (element ``w:r``)."""
    rPr = r_el.get_or_add_rPr()
    lang_el = rPr.find(qn("w:lang"))
    if lang_el is None:
        lang_el = OxmlElement("w:lang")
        rPr.append(lang_el)
    lang_el.set(qn("w:val"), iso)


def _ustaw_lang_runa(run: Any, iso: str) -> None:
    """Wstrzykuje ``<w:lang w:val=iso>`` do biegu Word, tworząc ``rPr`` jeśli brak."""
    _ustaw_lang_runa_xml(run._r, iso)


def _ustaw_lang_akapitu(para: Any, iso: str) -> None:
    """Stempluje ``w:lang`` na KAŻDYM biegu akapitu — także wewnątrz hiperlinku.

    Poprawka z audytu v19.2. ``Paragraph.runs`` w python-docx 1.2.0 NIE zwraca
    biegów zagnieżdżonych w ``w:hyperlink``, a ``Paragraph.text`` je liczy —
    więc akapit będący samym linkiem był jednostką na liście, zużywał swój kod
    i nie dostawał ŻADNEGO tagu (plik pozostawał poprawnym DOCX-em, liczba
    jednostek się zgadzała, więc nic nie krzyczało). Iterujemy po ``w:r``
    w drzewie akapitu, co obejmuje oba przypadki naraz.
    """
    for r_el in para._p.iter(qn("w:r")):
        _ustaw_lang_runa_xml(r_el, iso)


# ---------------------------------------------------------------------------
# Naprawiacz Tagów: obce pismo w jednostce = własny segment `lang` (v19.17)
# ---------------------------------------------------------------------------
# Decyzja maintainera 2026-11-09. Naprawiacz nie zmienia treści, więc greka
# i cyrylica w akapicie innego pisma nie mogą zostać przetransliterowane jak
# w akcencie — dostają więc własny kod, po którym czytnik przełączy głos:
# greka zawsze ``el`` (jedno pismo, jeden język), cyrylica z alfabetów paczek
# (``detektor_pism.jezyk_cyrylicy``, dziś ``ru``). Łacinka w akapicie innego
# pisma zostaje pod kodem akapitu: łacinką pisze tuzin języków i żaden alfabet
# ich nie rozróżni na kilku literach — to byłoby zgadywanie.

def _pismo_bazowe(kod: str | None, tekst: str) -> str | None:
    """Pismo, którym pisze ``kod`` jednostki; nieznane → pismo większości liter.

    Znane = paczka z ``podstawy.yaml`` (pismo jej alfabetu) albo ``el``.
    Bez tego akapit w całości cyrylicki, któremu użytkownik dał ``pl``,
    zostawał ``pl`` — przecież cała jego treść jest „obcym pismem".
    """
    if kod == detektor_pism.KOD_GREKI:
        return detektor_pism.GREKA
    alfabety = _alfabety_wdrozone()
    if kod and kod in alfabety:
        pismo = detektor_pism.dominujace_pismo(alfabety[kod])
        if pismo:
            return pismo
    return detektor_pism.dominujace_pismo(tekst)


def _odcinki_obcego_pisma(tekst: str, baza: str | None) -> list[tuple[int, int, str]]:
    """Odcinki ``(start, koniec, kod)`` greki i cyrylicy, gdy pismo ≠ ``baza``."""
    wynik: list[tuple[int, int, str]] = []
    alfabety: dict[str, str] | None = None
    for start, koniec, pismo in detektor_pism.odcinki_pism(tekst):
        if pismo == baza:
            continue
        if pismo == detektor_pism.GREKA:
            kod = detektor_pism.KOD_GREKI
        elif pismo == detektor_pism.CYRYLICA:
            if alfabety is None:
                alfabety = _alfabety_wdrozone()
            kod = detektor_pism.jezyk_cyrylicy(tekst[start:koniec], alfabety)
        else:
            continue
        wynik.append((start, koniec, kod))
    return wynik


def _kawalki_pism(tekst: str, baza: str | None) -> list[tuple[str, str | None]]:
    """Tekst jako ``(kawałek, kod | None)``; ``None`` = kod jednostki."""
    kawalki: list[tuple[str, str | None]] = []
    pozycja = 0
    for start, koniec, kod in _odcinki_obcego_pisma(tekst, baza):
        if start > pozycja:
            kawalki.append((tekst[pozycja:start], None))
        kawalki.append((tekst[start:koniec], kod))
        pozycja = koniec
    if pozycja < len(tekst):
        kawalki.append((tekst[pozycja:], None))
    return kawalki


def _podziel_biegi_po_pismach(para: Any, kod_akapitu: str | None = None) -> None:
    """DOCX: bieg z obcym pismem rozcięty na biegi z własnym ``w:lang``.

    Woła się PO :func:`_ustaw_lang_akapitu`, więc kopia biegu dziedziczy kod
    akapitu, a kawałek obcego pisma dostaje swój. Rozcinamy wyłącznie biegi
    z jednym ``w:t`` (plus ``w:rPr``): bieg z tabulatorem, łamaniem albo polem
    zostaje cały pod kodem akapitu, bo kopiowanie tych elementów
    zduplikowałoby je w treści. Wyjątek: ``w:lastRenderedPageBreak`` (Word
    wstawia go do pierwszego biegu każdej strony, audyt N4) to znacznik bez
    treści — zostaje tylko w pierwszej kopii.
    """
    znacznik_strony = qn("w:lastRenderedPageBreak")
    baza = _pismo_bazowe(kod_akapitu, _tekst_akapitu(para))
    for r_el in list(para._p.iter(qn("w:r"))):
        dzieci = [c for c in r_el if c.tag not in (qn("w:rPr"), znacznik_strony)]
        if len(dzieci) != 1 or dzieci[0].tag != qn("w:t"):
            continue
        kawalki = _kawalki_pism(dzieci[0].text or "", baza)
        if not any(kod for _, kod in kawalki):
            continue
        rodzic = r_el.getparent()
        indeks = rodzic.index(r_el)
        for n, (kawalek, kod) in enumerate(kawalki):
            nowy = copy.deepcopy(r_el)
            if n > 0:
                for zn in [c for c in nowy if c.tag == znacznik_strony]:
                    nowy.remove(zn)
            t_el = next(c for c in nowy if c.tag == qn("w:t"))
            t_el.text = kawalek
            t_el.set(qn("xml:space"), "preserve")
            if kod:
                _ustaw_lang_runa_xml(nowy, kod)
            rodzic.insert(indeks + n, nowy)
        rodzic.remove(r_el)


def _owin_obce_pisma_w_soup(soup: Any) -> None:
    """HTML z DOM-em: kawałek obcego pisma w ``<span lang>``.

    Pismo bazowe z ``lang`` najbliższego przodka (:func:`_pismo_bazowe`) —
    dlatego drugi przebieg Naprawiacza po własnym wyniku nic nie dokłada
    (w ``<span lang="el">`` bazą jest już greka).
    """
    from bs4 import Comment, NavigableString

    bazy: dict[int, str | None] = {}
    for napis in list(soup.find_all(string=True)):
        if isinstance(napis, Comment) or napis.parent is None:
            continue
        # textarea/option/noscript/template/iframe (audyt N3): treść surowa,
        # span pokazałby się jako widoczny tekst albo złamał kod.
        if napis.parent.name in ("script", "style", "title", "head", "textarea",
                                 "option", "noscript", "template", "iframe"):
            continue
        przodek = napis.find_parent(lambda el: el.has_attr("lang"))
        if przodek is None:
            continue
        if id(przodek) not in bazy:
            bazy[id(przodek)] = _pismo_bazowe(str(przodek["lang"]),
                                              przodek.get_text())
        kawalki = _kawalki_pism(str(napis), bazy[id(przodek)])
        if not any(kod for _, kod in kawalki):
            continue
        nowe = []
        for kawalek, kod in kawalki:
            if kod:
                span = soup.new_tag("span")
                span["lang"] = kod
                span.string = kawalek
                nowe.append(span)
            else:
                nowe.append(NavigableString(kawalek))
        napis.replace_with(*nowe)


def _owin_obce_pisma_w_akapicie(body: str, kod: str | None = None) -> str:
    """Fragment HTML / tekst: kawałek obcego pisma w ``<span lang>``.

    Tagi zostają nietknięte. Stos otwartych tagów (audyt N2): pismo bazowe
    bierzemy z NAJBLIŻSZEGO otwartego elementu z ``lang`` (więc tekst w
    ``<span lang="el">…<b>…</b></span>`` nie dostaje drugiego spana, a drugi
    przebieg po własnym wyniku nic nie dokłada), ``data-lang=`` to nie
    ``lang=``, a treści ``script``/``style``/``textarea``/``title`` itp. nie
    ruszamy w ogóle.
    """
    surowe = {"script", "style", "textarea", "title", "option", "noscript",
              "template", "iframe"}
    puste = {"br", "hr", "img", "input", "meta", "link", "wbr", "col", "area",
             "base", "embed", "source", "track", "param"}
    baza_dok = _pismo_bazowe(kod, _bez_tagow(body))
    stos: list[tuple[str, str | None]] = []      # (nazwa tagu, kod lang | None)
    czesci = re.split(r"(<[^>]+>)", body)
    for i, czesc in enumerate(czesci):
        if i % 2 == 1:
            m = re.match(r"<\s*(/)?\s*([a-zA-Z][\w-]*)", czesc)
            if not m:
                continue
            nazwa = m.group(2).lower()
            if m.group(1):
                for k in range(len(stos) - 1, -1, -1):
                    if stos[k][0] == nazwa:
                        del stos[k:]
                        break
            elif nazwa not in puste and not czesc.rstrip().endswith("/>"):
                lang = re.search(r"(?<![\w-])lang\s*=\s*[\"']?([\w-]+)", czesc,
                                 re.IGNORECASE)
                stos.append((nazwa, lang.group(1) if lang else None))
            continue
        if not czesc or any(n in surowe for n, _ in stos):
            continue
        kod_lang = next((k for _, k in reversed(stos) if k), None)
        # Kod bez paczki (np. ręczne `uk`): pismo z samego tekstu, jak w soup.
        baza = _pismo_bazowe(kod_lang, czesc) if kod_lang else baza_dok
        kawalki = _kawalki_pism(czesc, baza)
        if any(kod for _, kod in kawalki):
            czesci[i] = "".join(f'<span lang="{kod}">{k}</span>' if kod else k
                                for k, kod in kawalki)
    return "".join(czesci)


def _iteruj_akapity_docx(kontener: Any) -> Any:
    """Akapity dokumentu Word w KOLEJNOŚCI DOKUMENTU, wchodząc do tabel.

    ``Document.paragraphs`` z python-docx zwraca wyłącznie akapity leżące
    bezpośrednio w ``<w:body>`` — każdy akapit z komórki tabeli jest poza tą
    listą. Do v19.1 płaciły za to dwie rzeczy naraz: podgląd wczytanego
    ``.docx`` gubił całą treść tabel, a Naprawiacz Tagów nie wstrzykiwał
    ``w:lang`` do ani jednej komórki, więc czytnik ekranu czytał tabelę
    głosem poprzedniego języka. Zmierzone na dokumencie z tabelą 2×2,
    scaleniem poziomym i tabelą zagnieżdżoną: ``doc.paragraphs`` widziało
    2 akapity z 8.

    Chodzimy więc po XML-u: ``w:p`` → akapit, ``w:tbl`` → tabela, do której
    wchodzimy rekurencyjnie po ``tr_lst``/``tc_lst``. Iteracja po SUROWYCH
    ``w:tc`` (a nie po ``row.cells``) rozwiązuje przy okazji scalenia —
    komórka scalona poziomo jest w XML-u jedna, a ``row.cells`` pokazałoby
    ją tyle razy, ile kolumn obejmuje, i tyle razy nadałoby jej kod.
    """
    from docx.document import Document as _DocxDocument
    from docx.table import _Cell

    if isinstance(kontener, _DocxDocument):
        rodzic = kontener.element.body
    elif isinstance(kontener, _Cell):
        rodzic = kontener._tc
    else:                                                   # pragma: no cover
        raise TypeError(f"Unsupported paragraph container: {type(kontener)!r}")

    yield from _iteruj_akapity_xml(rodzic, kontener)


def _iteruj_akapity_xml(rodzic: Any, kontener: Any) -> Any:
    """Akapity spod elementu XML — rekurencyjnie przez tabele i kontrolki treści.

    Wydzielone z :func:`_iteruj_akapity_docx`, żeby dało się zejść pod element,
    który KONTENEREM python-docx nie jest: ``w:sdtContent`` (kontrolka
    zawartości, np. pole formularza). Znalezisko z audytu v19.2 — taki akapit
    nie trafiał ani do podglądu, ani do listy jednostek, ani pod stempel,
    a liczniki po obu stronach się zgadzały, więc nic nie krzyczało.
    """
    from docx.table import Table, _Cell
    from docx.text.paragraph import Paragraph

    for dziecko in rodzic.iterchildren():
        if dziecko.tag == qn("w:p"):
            yield Paragraph(dziecko, kontener)
            # 19.21 (audyt ATA F3, wspólna polityka bliźniaków): pole tekstowe
            # czytane W MIEJSCU, zaraz po akapicie, w którym jest zakotwiczone.
            # python-docx go nie widzi, a jego treść ginęła bez słowa.
            for pole in _pola_tekstowe(dziecko):
                yield from _iteruj_akapity_xml(pole, kontener)
        elif dziecko.tag == qn("w:tbl"):
            tabela = Table(dziecko, kontener)
            for komorka_xml in _komorki_tabeli(dziecko):
                yield from _iteruj_akapity_docx(_Cell(komorka_xml, tabela))
        elif dziecko.tag in (qn("w:sdt"), qn("w:customXml")):
            # `w:customXml` (audyt ATA F4) to taki sam przezroczysty kontener.
            for wnetrze in _wnetrza(dziecko):
                yield from _iteruj_akapity_xml(wnetrze, kontener)


def _wnetrza(el: Any) -> list[Any]:
    """Treść kontenera przezroczystego: `w:sdt` → `w:sdtContent`, `w:customXml` → on sam."""
    if el.tag == qn("w:sdt"):
        return list(el.iterchildren(qn("w:sdtContent")))
    return [el]


def _komorki_tabeli(tbl: Any) -> Any:
    """Komórki tabeli w kolejności, także w wierszach i komórkach owiniętych
    kontrolką zawartości albo `w:customXml` (audyt ATA F4: `tr_lst` widzi tylko
    bezpośrednie `w:tr`, więc taki wiersz ginął). Wiersz usunięty przy
    śledzeniu zmian (`w:trPr/w:del`) pomijamy — jak każdą treść usuniętą."""
    def _wiersze(rodzic: Any) -> Any:
        for el in rodzic.iterchildren():
            if el.tag == qn("w:tr"):
                trpr = el.find(qn("w:trPr"))
                if trpr is not None and trpr.find(qn("w:del")) is not None:
                    continue
                yield el
            elif el.tag in (qn("w:sdt"), qn("w:customXml")):
                for wnetrze in _wnetrza(el):
                    yield from _wiersze(wnetrze)

    def _komorki(rodzic: Any) -> Any:
        for el in rodzic.iterchildren():
            if el.tag == qn("w:tc"):
                yield el
            elif el.tag in (qn("w:sdt"), qn("w:customXml")):
                for wnetrze in _wnetrza(el):
                    yield from _komorki(wnetrze)

    for wiersz in _wiersze(tbl):
        yield from _komorki(wiersz)


#: Poddrzewa akapitu, których treść NIE należy do jego tekstu: usunięte przy
#: śledzeniu zmian, wariant zastępczy (`mc:Fallback` powtarza `mc:Choice`) i pole
#: tekstowe (czytane jako osobne akapity, patrz :func:`_pola_tekstowe`).
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_POMIJANE_W_AKAPICIE = (qn("w:del"), qn("w:moveFrom"), _MC + "Fallback", qn("w:txbxContent"))


def _pola_tekstowe(p_el: Any) -> list[Any]:
    """`w:txbxContent` zakotwiczone BEZPOŚREDNIO w akapicie, raz (bez `mc:Fallback`).

    Pole w polu tekstowym należy do akapitu wewnątrz tamtego pola — dojdzie
    do niego rekurencja, więc tu go pomijamy (inaczej pojawiłoby się dwa razy).
    """
    wynik = []
    for pole in p_el.iter(qn("w:txbxContent")):
        przodek, dobre = pole.getparent(), True
        while przodek is not None and przodek is not p_el:
            if przodek.tag in _POMIJANE_W_AKAPICIE:
                dobre = False
                break
            przodek = przodek.getparent()
        if dobre:
            wynik.append(pole)
    return wynik


def _tekst_akapitu(para: Any) -> str:
    """Tekst akapitu `.docx` tak, jak go widzi czytelnik (19.21, audyt ATA F5).

    `Paragraph.text` z python-docx czyta wyłącznie bezpośrednie `w:r`
    i `w:hyperlink`, więc gubił tekst wstawiony przy śledzeniu zmian (`w:ins`,
    `w:moveTo`), kontrolki zawartości w linii, `w:fldSimple` i `w:smartTag`.
    Tu schodzimy do każdego kontenera, a bieg mapujemy TĄ SAMĄ funkcją
    python-docx (`CT_R.text`: tabulator, łamanie, twardy dywiz). Pomijamy
    treść usuniętą, `mc:Fallback` i pola tekstowe (osobne akapity).
    """
    czesci: list[str] = []

    def _zejdz(el: Any) -> None:
        for dziecko in el.iterchildren():
            if not isinstance(dziecko.tag, str) or dziecko.tag in _POMIJANE_W_AKAPICIE:
                continue
            if dziecko.tag == qn("w:r"):
                czesci.append(dziecko.text)
            elif dziecko.tag not in (qn("w:pPr"), qn("w:sdtPr")):
                _zejdz(dziecko)

    _zejdz(para._p)
    return "".join(czesci)


def tekst_docx(sciezka: str) -> str:
    """Cała treść tekstowa dokumentu Word, akapit na linię, w kolejności czytania.

    Publiczne wejście dla GUI (podgląd wczytanego pliku i licznik znaków).
    Różnica wobec naiwnego ``"\n".join(p.text for p in doc.paragraphs)``
    jest różnicą KOMPLETNOŚCI: tamta forma pomija każdą komórkę tabeli
    (patrz :func:`_iteruj_akapity_docx`), więc do v19.1 podgląd `.docx`
    z tabelą pokazywał ułamek treści, a użytkownik nie miał sygnału, że
    czegoś nie widzi.
    """
    return tekst_docx_z_licznikami(sciezka)[0]


_VML = "{urn:schemas-microsoft-com:vml}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


_O_RELID = "{urn:schemas-microsoft-com:office:office}relid"
_R_EMBED = qn("r:embed")
_GRAFIKI_BEZ_OBRAZU = ("chart", "diagram")   # `a:graphicData uri` wykresu i SmartArt


@dataclass
class ObrazDocx:
    """Obraz wstawiony w `.docx` (19.21): bajty, tekst alternatywny, numer od 1.

    ``klucz`` — nazwa części pakietu (ten sam obraz wstawiony kilka razy ma
    ten sam klucz i jest czytany raz). ``rodzaj`` — ``"obraz"`` albo
    ``"wykres"`` (wykres lub SmartArt: model go nie dostaje, zostaje tekst
    alternatywny albo powód).
    """
    numer: int
    dane: bytes
    opis: str = ""
    klucz: str = ""
    rodzaj: str = "obraz"


def _w_poddrzewie_pomijanym(el: Any, granica: Any) -> bool:
    """Czy ``el`` leży (między sobą a ``granica``) w poddrzewie z `_POMIJANE_W_AKAPICIE`."""
    przodek = el.getparent()
    while przodek is not None and przodek is not granica:
        if przodek.tag in _POMIJANE_W_AKAPICIE:
            return True
        przodek = przodek.getparent()
    return False


def _opis_kontenera(el: Any) -> str:
    docpr = el.find(qn("wp:docPr"))
    if docpr is None:
        return ""
    return (docpr.get("descr") or docpr.get("title") or "").strip()


def _obrazy_akapitu(para: Any) -> list[tuple[str | None, str, str]]:
    """Obrazy akapitu jako ``(rid, opis, rodzaj)`` w kolejności dokumentu.

    Audyt 19.21 (F1, F2, F12 ATA): wariant `mc:Fallback` (VML powtarzający
    DrawingML) dawał drugi odczyt tego samego obrazu, a z grupy obrazów
    (`wpg:wgp`) brany był tylko pierwszy. Teraz: każdy `a:blip` osobno,
    tekst alternatywny = własny `pic:cNvPr` obrazu, a przy jego braku —
    kontenera (`wp:docPr`, czyli grupy); poddrzewa pomijane jak w tekście
    akapitu (usunięte przy śledzeniu zmian, `mc:Fallback`, pola tekstowe —
    ich obrazy należą do akapitów pola).
    """
    p_el = para._p
    wynik: list[tuple[str | None, str, str]] = []
    for el in p_el.iter():
        if not isinstance(el.tag, str) or _w_poddrzewie_pomijanym(el, p_el):
            continue
        if el.tag in (qn("wp:inline"), qn("wp:anchor")):
            opis_kontenera = _opis_kontenera(el)
            bloby = [b for b in el.iter(qn("a:blip"))
                     if not _w_poddrzewie_pomijanym(b, el)]
            if not bloby:
                dane_graf = el.find(".//" + qn("a:graphicData"))
                uri = (dane_graf.get("uri") or "") if dane_graf is not None else ""
                if any(k in uri for k in _GRAFIKI_BEZ_OBRAZU):
                    wynik.append((None, opis_kontenera, "wykres"))
                continue
            for blip in bloby:
                pic = blip.getparent()
                while pic is not None and pic.tag != qn("pic:pic") and pic is not el:
                    pic = pic.getparent()
                opis = ""
                if pic is not None and pic.tag == qn("pic:pic"):
                    cnv = pic.find(".//" + qn("pic:cNvPr"))
                    if cnv is not None:
                        opis = (cnv.get("descr") or cnv.get("title") or "").strip()
                wynik.append((blip.get(_R_EMBED), opis or opis_kontenera, "obraz"))
        elif el.tag == _VML + "imagedata":
            ksztalt = el.getparent()
            opis = (ksztalt.get("alt") or "").strip() if ksztalt is not None else ""
            wynik.append((el.get(_R_ID) or el.get(_O_RELID), opis, "obraz"))
    return wynik


def elementy_docx(sciezka: str) -> list[str | ObrazDocx]:
    """Treść `.docx` w KOLEJNOŚCI DOKUMENTU: teksty akapitów i obrazy (19.21).

    Ten sam iterator co :func:`tekst_docx` (komórki tabel też), a obraz stoi
    tuż po tekście akapitu, w którym jest zakotwiczony. Do 19.20 Poliglota
    znała wyłącznie tekst: prezentacja z 46 slajdami wklejonymi jako obrazy
    wczytywała się jako jedno zdanie i 48 pustych linii, z komunikatem
    o sukcesie. Obraz bez danych (link zewnętrzny, zepsuta relacja) i tak
    trafia do listy — z pustymi bajtami, żeby wołający go policzył i zgłosił.
    Teksty akapitów są surowe; czyszczenie po konwersji PDF→Word robi
    :func:`tekst_docx_z_licznikami`.
    """
    doc = docx.Document(sciezka)
    elementy: list[str | ObrazDocx] = []
    numer = 0
    for para in _iteruj_akapity_docx(doc):
        elementy.append(_tekst_akapitu(para))
        for rid, opis, rodzaj in _obrazy_akapitu(para):
            dane, klucz = b"", ""
            if rid:
                try:
                    czesc = para.part.related_parts[rid]
                    dane, klucz = czesc.blob, str(czesc.partname)
                except (KeyError, AttributeError):
                    pass                     # link zewnętrzny albo zepsuta relacja
            numer += 1
            elementy.append(ObrazDocx(numer, dane, opis, klucz, rodzaj))
    return elementy


def czesci_pominiete_docx(sciezka: str) -> int:
    """Liczba nagłówków i stopek z tekstem albo obrazem (19.21, wspólna polityka
    bliźniaków): nie wchodzą do treści — powtarzają się na każdej stronie — ale
    użytkownik ma wiedzieć, że są. Część dzielona przez sekcje liczy się raz."""
    doc = docx.Document(sciezka)
    widziane: set[str] = set()
    liczba = 0
    for sekcja in doc.sections:
        for nazwa in ("header", "footer", "first_page_header", "first_page_footer",
                      "even_page_header", "even_page_footer"):
            czesc_hf = getattr(sekcja, nazwa)
            if czesc_hf.is_linked_to_previous:
                continue
            el = czesc_hf._element
            klucz = str(czesc_hf.part.partname)
            if klucz in widziane:
                continue
            widziane.add(klucz)
            tekst = "".join(t.text or "" for t in el.iter(qn("w:t"))).strip()
            if tekst or next(el.iter(qn("a:blip")), None) is not None \
                    or next(el.iter(_VML + "imagedata"), None) is not None:
                liczba += 1
    return liczba


def tekst_docx_z_licznikami(sciezka: str) -> tuple[str, dict[str, int]]:
    """`tekst_docx` + liczniki czyszczenia (`oczysc_akapity_docx`) dla GUI:
    przepisany tekst to przetworzenie, o którym użytkownik ma wiedzieć (M2)."""
    doc = docx.Document(sciezka)
    akapity = [_tekst_akapitu(para) for para in _iteruj_akapity_docx(doc)]
    wynik, liczniki = oczysc_akapity_docx(akapity)
    return "\n".join(wynik), liczniki


# ---------------------------------------------------------------------------
# Czyszczenie `.docx` z konwersji PDF→Word (19.15). Cała logika żyje we
# wspólnym module `czyszczenie_tekstu` — bliźniaku bajt w bajt z ATA — a tu
# zostaje wyłącznie to, czego moduł mieć nie może: alfabety paczek z dysku.
# ---------------------------------------------------------------------------

#: (klucz z czasów modyfikacji paczek, {kod: litery}) — patrz `alfabety_paczek`.
_CACHE_ALFABETOW: list = []


def alfabety_paczek() -> dict[str, frozenset[str]]:
    """Litery, którymi pisze KAŻDA paczka językowa (obie wielkości).

    Z danych, nie z listy pism w kodzie: `podstawy.yaml::alfabet` kompletnej
    paczki plus litery jej `gui/ui.yaml` (tekst natywny). Sam alfabet to
    alfabet SZYFRÓW (fr: A–Z bez „é”); cały `podstawy.yaml` odpada, bo opisy
    fonetyki mają IPA („ɛ”, „ɲ”). Cache po czasach modyfikacji `ui.yaml`
    (Menedżer Reguł edytuje paczki w trakcie działania): ok. 0,2 s na każde
    wczytanie pliku bez niego (zmierzone).
    """
    zrodla: list[tuple[str, str, float | None]] = []
    for kod in dostepne_jezyki_bazowe():
        alfabet = str(_zaladuj_podstawy(kod).get("alfabet") or "")
        sciezka = os.path.join(DICTIONARIES_DIR, kod, "gui", "ui.yaml")
        try:
            zrodla.append((kod, alfabet, os.path.getmtime(sciezka)))
        except OSError:
            zrodla.append((kod, alfabet, None))
    if _CACHE_ALFABETOW and _CACHE_ALFABETOW[0] == zrodla:
        return _CACHE_ALFABETOW[1]
    wynik: dict[str, frozenset[str]] = {}
    for kod, alfabet, mtime in zrodla:
        tekst = alfabet
        if mtime is not None:
            try:
                with open(os.path.join(DICTIONARIES_DIR, kod, "gui", "ui.yaml"),
                          encoding="utf-8") as fh:
                    tekst += fh.read()
            except OSError:
                pass
        litery: set[str] = set()
        for z in set(tekst):
            if z.isalpha():
                litery.add(z)
                litery.update(z.upper())
                litery.update(z.lower())
        wynik[kod] = frozenset(litery)
    _CACHE_ALFABETOW[:] = [zrodla, wynik]
    return wynik


def oczysc_akapity_docx(akapity: list[str]) -> tuple[list[str], dict[str, int]]:
    """`czyszczenie_tekstu.oczysc_akapity_docx` z alfabetami paczek.

    Kolejność wspólna z ATA: U+F020, mojibake (per akapit), rozstrzelenia,
    przeniesienia. Liczba akapitów się nie zmienia (Naprawiacz tagów nakłada
    kody po indeksie akapitu oryginału).
    """
    return czyszczenie_tekstu.oczysc_akapity_docx(akapity, alfabety_paczek().values())


def _iso_per_linia(tresc: str, segmenty: list[Segment] | None,
                   iso_fallback: str) -> list[str]:
    """Mapuje każdą linię ``tresc.split('\\n')`` na kod ISO języka.

    Strategia:
      1. Jeśli ``segmenty`` są dane (z side-channel ``opcje['_segmenty_wynikowe']``)
         i ich konkatenacja zgadza się z ``tresc`` – używamy ich. To jedyne
         wiarygodne źródło, bo niesie ``iso`` wariantu (język GŁOSU), a nie
         wynik detekcji na tekście już przemielonym przez akcent czy szyfr.
      2. W przeciwnym razie dzielimy ``tresc`` na akapity Z WYMUSZONYM
         ``iso_fallback`` — **bez detekcji** (v19.1). Wywołujący zawsze wie,
         jaki język zadeklarował: ``iso`` wariantu, ręczny kod naprawiacza
         albo język docelowy Tłumacza AI.
      3. Buduemy mapę offset→iso ze sticky-fallbackiem: separatory ``\\n\\s*\\n``
         dziedziczą iso po ostatnim segmencie tekstowym.
      4. Iterujemy linie, przesuwając kursor o ``len(linia)+1`` (znak ``\\n``).
    """
    if segmenty is None or "".join(s[1] for s in segmenty) != tresc:
        segmenty = _segmentuj_z_ochrona_tagow(
            tresc, fallback_jezyk=iso_fallback, wymus_jezyk=iso_fallback)

    # Mapa offset → iso (długość mapy == len(tresc))
    iso_per_offset: list[str] = []
    ostatni_iso = iso_fallback
    for jez, fr, czy_tekst in segmenty:
        if czy_tekst:
            ostatni_iso = jez
        iso_per_offset.extend([ostatni_iso] * len(fr))

    wynik: list[str] = []
    cursor = 0
    for linia in tresc.split("\n"):
        if 0 <= cursor < len(iso_per_offset):
            wynik.append(iso_per_offset[cursor])
        else:
            wynik.append(ostatni_iso)
        cursor += len(linia) + 1  # +1 za znak '\n'
    return wynik


def _bez_tagow(fragment: str) -> str:
    """Tekst akapitu bez tagów HTML, ze zwiniętymi białymi znakami (do LISTY).

    Służy WYŁĄCZNIE prezentacji: użytkownik ma w liście usłyszeć treść
    akapitu, nie jego znaczniki. Zapis operuje na oryginalnym fragmencie.
    """
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def jednostki_jezykowe(tresc: str, ext: str,
                       sciezka_oryginalu: str | None = None) -> list[str]:
    """Teksty jednostek, którym :func:`zapisz_wynik` nadaje ``lang``.

    **Kolejność jest kolejnością stemplowania** — to cały sens tej funkcji.
    GUI buduje z niej listę akapitów w dialogu „Kody języka per akapit", a
    zwróconą listę kodów oddaje do ``zapisz_wynik(kody_jednostek=...)``,
    które nakłada je PO INDEKSIE. Obie strony muszą więc liczyć jednostki
    tak samo, a „jednostka" znaczy co innego na każdej ścieżce zapisu:

      * ``.docx`` z istniejącym oryginałem — akapit Worda w kolejności
        dokumentu, **wliczając komórki tabel** (:func:`_iteruj_akapity_docx`),
      * ``.docx`` bez oryginału (plik zniknął między wczytaniem a zapisem) —
        linia treści, tak jak buduje ją wtedy ``zapisz_wynik``,
      * ``.html``/``.htm`` z ``<html>`` (tu wpada też wyrenderowany ``.md``) —
        blokowy element z własnym tekstem (:func:`_bloki_jednostki`),
      * fragment HTML / ``.txt`` / ``.md`` — akapit rozdzielony PUSTĄ LINIĄ,
      * każde inne rozszerzenie — **lista pusta**: zapis jest surowy, żadna
        jednostka nie dostaje tagu, więc nie ma czego wypełniać.

    Jednostki puste (sam biały znak) są pomijane PO OBU stronach: dostają
    kod globalny i nie zaśmiecają listy, którą użytkownik przesłuchuje.

    KONTRAKT WYWOŁANIA: ``sciezka_oryginalu`` podawaj tylko wtedy, gdy zapis
    też pójdzie po oryginale z dysku — czyli dla NAPRAWIACZA TAGÓW. Dla
    pozostałych wariantów ``zapisz_wynik`` buduje dokument z treści wynikowej,
    więc lista policzona z pliku źródłowego opisywałaby co innego.

    Returns:
        Teksty jednostek do POKAZANIA (bez tagów, białe znaki zwinięte).
        Zapis nie polega na tych stringach — wyłącznie na ich liczbie
        i kolejności.
    """
    ext = (ext or "").lower()

    if ext == ".docx":
        if sciezka_oryginalu and os.path.exists(sciezka_oryginalu):
            doc = docx.Document(sciezka_oryginalu)
            return [_tekst_akapitu(p).strip() for p in _iteruj_akapity_docx(doc)
                    if _tekst_akapitu(p).strip()]
        return [linia.strip() for linia in tresc.split("\n") if linia.strip()]

    if ext in (".html", ".htm") and "<html" in tresc.lower():
        soup = _zbuduj_soup(tresc)
        if soup is None:                                    # pragma: no cover
            raise RuntimeError(
                "Per-paragraph language codes require `bs4` (missing in this "
                "environment) — without a DOM there are no units to stamp."
            )
        return [_tekst_jednostki(el) for el in _bloki_jednostki(soup)]

    if ext in (".txt", ".md", ".html", ".htm"):
        # ``iso_fallback="und"`` (BCP-47: język nieokreślony) jest tu wartością
        # ATRAPĄ — interesuje nas wyłącznie PODZIAŁ na akapity, a niepusty kod
        # wyłącza detekcję lingua, której liczenie jednostek nie potrzebuje.
        return [_bez_tagow(body)
                for body, _ in _podziel_na_akapity_html(tresc, None, "und")]

    return []


def zapisz_wynik(
    tresc_wynikowa: str,
    katalog_wyjscia: str,
    base_name: str,
    ext: str,
    iso_code: str,
    tryb: str,
    wariant_cfg: dict | None,
    oryginalny_content: str,
    sciezka_oryginalu: str | None = None,
    *,
    segmenty_wynikowe: list[Segment] | None = None,
    kody_jednostek: list[str] | None = None,
) -> str:
    """Zapisuje wynik do pliku i zwraca jego ścieżkę.

    13.5: tag ``lang`` jest wstrzykiwany **per akapit / per paragraf**, a nie
    globalnie. Dla trybów Reżysera i Szyfranta używana jest mapa
    ``segmenty_wynikowe`` (side-channel z :func:`przetworz`).

    **v19.1: ta funkcja NIE WYKRYWA JĘZYKA — ani razu, na żadnej ścieżce.**
    Język wyniku pochodzi wyłącznie z danych: ``iso`` wariantu (przez
    side-channel), ręczny kod naprawiacza albo język docelowy Tłumacza AI —
    wszystkie trzy docierają tu jako ``iso_code``. Detekcja na TREŚCI
    WYNIKOWEJ pytała o język zapisu fonetycznego albo szyfrogramu i zwracała
    losowe kody (dowód → :func:`_wstrzyknij_lang_w_pelnym_html`); detekcja
    per akapit ma sens tylko PRZED operacją, gdzie wybiera reguły, i tam
    została (patrz :func:`_segmentuj_z_ochrona_tagow`).

    Obsługiwane rozszerzenia:
      * ``.docx`` – dokument Word z tagiem ``<w:lang w:val=iso>`` per paragraf,
      * ``.html`` / ``.htm`` – HTML; jeżeli wejście ma ``<html>``, atrybut
        ``lang`` ustawiany na ``iso_code`` (jak dotąd); w pozostałych
        przypadkach budujemy nowy dokument z ``<p lang="...">`` per akapit
        (rozdzielany ``\\n\\s*\\n``),
      * ``.txt`` / ``.md`` – konwertowane do HTML; każdy akapit dostaje
        własny ``<p lang="...">``,
      * każde inne – surowy zapis tekstu z oryginalnym rozszerzeniem.

    Args:
        tresc_wynikowa:       Przetworzony tekst do zapisu.
        katalog_wyjscia:      Katalog docelowy (zwykle: katalog pliku źródłowego).
        base_name:            Nazwa pliku bez rozszerzenia
                              (wynik :func:`sufiks_nazwy_pliku`).
        ext:                  Rozszerzenie źródła (np. ``".docx"``) – decyduje
                              o formacie wyjścia.
        iso_code:             Zadeklarowany kod języka wyniku — ``<html lang>``
                              oraz każdy akapit, dla którego ``segmenty_wynikowe``
                              nie mówią czegoś innego. NIE jest już „fallbackiem
                              detekcji", bo detekcji tu nie ma (v19.1).
        tryb:                 ``"Rezyser"`` / ``"Szyfrant"`` / ``"Tlumacz"``.
        wariant_cfg:          Konfiguracja wariantu (z YAML) – potrzebna,
                              by rozpoznać „naprawiacz tagów".
        oryginalny_content:   Treść źródłowa (wykorzystywana przez naprawiacza
                              tagów, gdy ``sciezka_oryginalu`` nie istnieje).
        sciezka_oryginalu:    Pełna ścieżka oryginału (tylko dla naprawiacza
                              ``.docx`` – kopiujemy oryginalny dokument,
                              tylko wstrzykując tag ``w:lang``).
        segmenty_wynikowe:    *Keyword-only.* Side-channel z
                              :func:`przetworz` (``opcje['_segmenty_wynikowe']``).
                              Lista krotek ``(iso, fragment, czy_tekst)`` w
                              kolejności wynikowej, gdzie ``iso`` to język
                              GŁOSU (pole ``iso`` wariantu). ``None`` → cały
                              dokument dostaje ``iso_code`` (przypadek
                              naprawiacza tagów i Tłumacza AI, gdzie jeden
                              zadeklarowany kod obowiązuje wszędzie).
        kody_jednostek:       *Keyword-only.* v19.2 — kody ISO nadawane
                              jednostkom PO INDEKSIE, w kolejności
                              i liczbie z :func:`jednostki_jezykowe`.
                              Zasilane dialogiem „Kody języka per akapit"
                              Naprawiacza Tagów. ``None`` → cały dokument
                              dostaje ``iso_code`` (zachowanie sprzed 19.2).
                              Rozjazd liczby jednostek podnosi
                              ``ValueError`` — patrz :class:`_KodyPerJednostka`.

    Returns:
        Pełna ścieżka zapisanego pliku.
    """
    jest_naprawiacz = bool(wariant_cfg and wariant_cfg.get("kategoria") == "naprawiacz")
    kody = _KodyPerJednostka(kody_jednostek) if kody_jednostek is not None else None

    # v19.1: mapa ``tekst akapitu → iso`` dla ścieżki pełnego HTML. Budujemy ją
    # WYŁĄCZNIE wtedy, gdy wariant dał różne ``iso`` różnym akapitom (dokument
    # mieszany językowo + oczyszczenie albo szyfr). Przy jednorodnym wyniku —
    # a taki daje każdy akcent, bo `iso` akcentu jest wspólne dla wszystkich
    # paczek — mapa jest zbędna: wystarczy ``iso_code``. Naprawiacz zawsze
    # stempluje ręcznym kodem, więc mapy nie dostaje.
    mapa_iso: dict[str, str] | None = None
    if segmenty_wynikowe and not jest_naprawiacz:
        # 19.21: klucz bez znaczników — akapit wielojęzyczny niesie `<span lang>`,
        # a blok HTML porównujemy po `get_text()`.
        pary = {_bez_tagow(s[1]): s[0] for s in segmenty_wynikowe
                if s[2] and _bez_tagow(s[1])}
        if len(set(pary.values())) > 1:
            mapa_iso = pary

    # -------- DOCX ---------------------------------------------------------
    if ext == ".docx":
        out_path = os.path.join(katalog_wyjscia, f"{base_name}.docx")

        if jest_naprawiacz and sciezka_oryginalu and os.path.exists(sciezka_oryginalu):
            # Otwieramy oryginał i wstrzykujemy RĘCZNY kod w każdy bieg.
            # v19.1: bez detekcji per paragraf — naprawiacz dostaje kod od
            # użytkownika. v19.2: kod może być RÓŻNY per akapit (dialog
            # z listą akapitów), a iteracja idzie `_iteruj_akapity_docx`,
            # czyli wchodzi też do komórek tabel — `doc.paragraphs` pomijało
            # je co do jednej.
            doc = docx.Document(sciezka_oryginalu)
            for para in _iteruj_akapity_docx(doc):
                if not _tekst_akapitu(para).strip():
                    continue
                kod = kody.nastepny() if kody is not None else iso_code
                _ustaw_lang_akapitu(para, kod)
                _podziel_biegi_po_pismach(para, kod)
        else:
            # Nowy dokument: side-channel (tryb Rezyser/Szyfrant) lub live-detect
            # (naprawiacz bez pliku źródła, Tlumacz, inne wywołania).
            doc = docx.Document()
            zawartosc = oryginalny_content if jest_naprawiacz else tresc_wynikowa

            sgm = None if jest_naprawiacz else segmenty_wynikowe
            iso_lista = _iso_per_linia(zawartosc, sgm, iso_code)

            linie = zawartosc.split("\n")
            for linia, iso_lin in zip(linie, iso_lista):
                kawalki = None if jest_naprawiacz else _kawalki_spanow(linia)
                kod = iso_lin
                if kody is not None and linia.strip():
                    kod = kody.nastepny()
                if kawalki is None:
                    p = doc.add_paragraph(linia)
                    _ustaw_lang_akapitu(p, kod)
                else:
                    # 19.21: akapit wielojęzyczny — `<span lang>` z dyspozytora
                    # staje się biegiem z własnym `w:lang`. Linia w całości
                    # w jednym spanie dostaje jego język jako język akapitu.
                    if len(kawalki) == 1 and kawalki[0][0]:
                        kod = kawalki[0][0]
                    p = doc.add_paragraph()
                    _ustaw_lang_akapitu(p, kod)
                    for kod_kaw, tekst_kaw in kawalki:
                        _ustaw_lang_runa(p.add_run(tekst_kaw), kod_kaw or kod)
                if jest_naprawiacz:
                    _podziel_biegi_po_pismach(p, kod)
        if kody is not None:
            kody.zamknij()
        doc.save(out_path)
        return out_path

    # -------- HTML / HTM ---------------------------------------------------
    if ext in (".html", ".htm"):
        out_path = os.path.join(katalog_wyjscia, f"{base_name}{ext}")
        tekst = tresc_wynikowa
        ma_html = "<html" in tekst.lower()

        if ma_html:
            # 13.4.3: pełnoprawny HTML — bs4 + lxml wstrzykują ``lang``
            # per element blokowy (paragraf, nagłówek, lista, komórka),
            # zachowując resztę DOM-u. Globalny ``<html lang>`` to fallback.
            tekst = _wstrzyknij_lang_w_pelnym_html(tekst, iso_code,
                                                   mapa_iso=mapa_iso,
                                                   kody=kody,
                                                   pisma=jest_naprawiacz)
        else:
            # Fragment HTML / czysty tekst — owijamy akapity (``\n\s*\n``) w
            # ``<p lang="...">`` z dynamicznym językiem.
            tekst = _zbuduj_html_z_akapitow(
                tekst,
                segmenty_wynikowe if not jest_naprawiacz else None,
                iso_code,
                kody=kody,
                pisma=jest_naprawiacz,
            )

        if kody is not None:
            kody.zamknij()
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(tekst)
        return out_path

    # -------- TXT / MD → HTML (z tagiem lang per akapit) ------------------
    if ext in (".txt", ".md"):
        out_path = os.path.join(katalog_wyjscia, f"{base_name}.html")
        linie = tresc_wynikowa.split("\n")
        # Audyt 19.23 A2: pierwsza linia wyniku niesie już `<span lang>`
        # wtrętów, a `<title>` to RCDATA — tytuł okna czytał znaczniki dosłownie.
        # Tytuł = tekst linii bez znaczników (encje zostają, jak w treści).
        tytul = (_bez_tagow(linie[0]) if linie else "") or "Dokument"
        body = _zbuduj_html_z_akapitow(
            tresc_wynikowa,
            segmenty_wynikowe if not jest_naprawiacz else None,
            iso_code,
            kody=kody,
            pisma=jest_naprawiacz,
        )
        if kody is not None:
            kody.zamknij()
        html = (
            f'<!DOCTYPE html>\n<html lang="{iso_code}">\n'
            f'<head>\n<meta charset="utf-8">\n<title>{tytul}</title>\n</head>\n'
            f"<body>\n{body}\n</body>\n</html>"
        )
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(html)
        return out_path

    # -------- Inne – zapis surowy -----------------------------------------
    # Żadna jednostka nie dostaje tu tagu, więc kody per akapit są sprzeczne
    # z tą ścieżką — `zamknij()` podnosi ValueError, jeśli ktoś je podał.
    if kody is not None:
        kody.zamknij()
    out_path = os.path.join(katalog_wyjscia, f"{base_name}{ext if ext else '.txt'}")
    # 19.21 (audyt F3): wstawki języka w akapicie dyspozytory owijają w
    # `<span lang>`, który format surowy (`.srt`, `.csv`…) przeczytałby na głos
    # jako treść. Zostaje sam tekst wstawki — jak do 19.20.
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(_RE_SPAN_LANG.sub(r"\2", tresc_wynikowa))
    return out_path


def _podziel_na_akapity_html(tresc: str,
                             segmenty: list[Segment] | None,
                             iso_fallback: str) -> list[tuple[str, str]]:
    """Dzieli treść na akapity: lista ``(body, iso)`` w KOLEJNOŚCI WYNIKOWEJ.

    Jedno źródło prawdy dla dwóch stron tej samej umowy:
    :func:`_zbuduj_html_z_akapitow` (zapis) i :func:`jednostki_jezykowe`
    (lista w GUI) muszą widzieć te same jednostki w tej samej kolejności.
    Wydzielone z ciała buildera w v19.2 właśnie dlatego — dopóki podział
    siedział w środku pętli budującej HTML, GUI musiałoby go POWTÓRZYĆ,
    a powtórzony podział to podział, który kiedyś się rozjedzie.

    Akapity rozdziela pusta linia; pojedynczy ``chr(10)`` zostaje w treści
    akapitu. Tag HTML trafia do bieżącego akapitu, separator go domyka.
    Akapit z samych białych znaków jest pomijany.
    """
    if segmenty is None or "".join(s[1] for s in segmenty) != tresc:
        segmenty = _segmentuj_z_ochrona_tagow(
            tresc, fallback_jezyk=iso_fallback, wymus_jezyk=iso_fallback)

    akapity: list[tuple[str, str]] = []
    biezacy: list[str] = []
    biezacy_iso = iso_fallback

    def flush() -> None:
        if not biezacy:
            return
        body = "".join(biezacy)
        biezacy.clear()
        if body.strip():
            akapity.append((body, biezacy_iso))

    for jez, fr, czy_tekst in segmenty:
        if czy_tekst:
            biezacy_iso = jez
            biezacy.append(fr)
        else:
            # Separator pustej linii domyka akapit; tag HTML w środku akapitu
            # zachowujemy w jego treści.
            if re.fullmatch(r"\n\s*\n", fr):
                flush()
            else:
                biezacy.append(fr)
    flush()
    return akapity


def _zbuduj_html_z_akapitow(tresc: str,
                            segmenty: list[Segment] | None,
                            iso_fallback: str,
                            *,
                            kody: _KodyPerJednostka | None = None,
                            pisma: bool = False) -> str:
    """Buduje HTML, owijając każdy akapit w ``<p lang="...">``.

    Akapity są oddzielane wzorcem ``\\n\\s*\\n``. Wewnątrz akapitu pojedyncze
    ``\\n`` zostaje konwertowane na ``<br>`` (tak jak we wcześniejszym
    zachowaniu ``zapisz_wynik``). HTML-special chars (``<``, ``>``, ``&``)
    NIE są ekranowane — wynik często zawiera już własne tagi z naprawiacza
    lub akcentu, a wejście do trybów Poligloty pochodzi z zaufanego źródła
    (lokalny plik użytkownika).

    Mapowanie iso → akapit czerpie z ``segmenty`` (side-channel) gdy są
    dostępne; w przeciwnym razie dzieli ``tresc`` na akapity z WYMUSZONYM
    ``iso_fallback`` — **bez detekcji** (v19.1, patrz
    :func:`_wstrzyknij_lang_w_pelnym_html`).
    """
    czesci_html: list[str] = []
    for body, iso in _podziel_na_akapity_html(tresc, segmenty, iso_fallback):
        if kody is not None:
            iso = kody.nastepny()
        if pisma:
            # v19.17: Naprawiacz — obce pismo w akapicie dostaje własny `lang`.
            body = _owin_obce_pisma_w_akapicie(body, iso)
        czesci_html.append(f'<p lang="{iso}">{body.replace(chr(10), "<br>")}</p>')
    return "\n".join(czesci_html)
