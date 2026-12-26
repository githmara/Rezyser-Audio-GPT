"""
core_rezyser.py – Model i silnik modułu Reżyser Audio GPT.

Przechowuje cały **stan projektu** (historia, Księga Świata, streszczenie,
liczniki rozdziałów/aktów/scen) wraz z pełnym **I/O dyskowym** oraz
silnikiem fonetycznym (nakładającym akcenty z Księgi Świata na kwestie
dialogowe w trybie Skrypt). Nie zna wxPython ani OpenAI – komunikuje się
z GUI wyłącznie przez klasę :class:`ProjektRezysera` i z wątkiem tła
przez niezmienny :class:`SnapshotProjektu`.

Dlaczego osobny plik (wersja 13.0)?
    * Stan projektu jest używany zarówno przez GUI, jak i przez wątek
      AI – naturalne jest trzymanie go w jednym miejscu, zamiast
      rozsypywania po atrybutach ``wx.Panel``.
    * Testowalność: wszystkie metody są czysto-Pythonowe; testy
      jednostkowe nie muszą mockować ``wx.MessageBox``.
    * Lingwista / programista dostaje jasną mapę tego, co aplikacja
      naprawdę trzyma w pamięci o projekcie.

Publiczne API:

    from core_rezyser import ProjektRezysera

    proj = ProjektRezysera()          # app_dir wywnioskowany z __file__

    # Wczytanie istniejącego projektu (z liczników + Księgi Świata + trybu)
    wynik = proj.wczytaj("kroniki_arkonii")   # WynikWczytania

    # Zapis
    proj.zapisz_ksiege_swiata("[Geralt: akcent islandzki] ...")
    proj.zapisz_streszczenie("W poprzednich odcinkach...")
    proj.dopisz_do_pliku_historii("Tekst sceny.", mode="a")
    proj.zapisz_tryb_tworczy("audiobook", zapis_do_pliku=True)  # stabilne id trybu

    # Struktura – mutuje pamięć i plik na dysku
    proj.wstaw_prolog()
    akt, scena1 = proj.wstaw_akt()
    proj.wstaw_rozdzial()

    # Status pamięci modelu (wskaźnik „czy pora na streszczenie")
    status = proj.status_pamieci_modelu()     # StatusPamieciModelu
    print(status.procent, status.poziom, status.tokeny)

    # Mutacje
    proj.twardy_reset()          # wyzeruj wszystko (dysk nietknięty)

    # Snapshot dla wątku tła AI (odcina go od zmian w wątku GUI)
    snap = proj.snapshot()

Silnik fonetyczny udostępniany jest jako wolna funkcja
:func:`zastosuj_akcenty_uniwersalne` – dostęp do niej mają zarówno
``rezyser_ai.py`` (po wygenerowaniu odpowiedzi), jak i ewentualne
testy / narzędzia offline.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

import core_tokeny as ct
import i18n
import przepisy_rezysera as pr
import sciezki

# Silnik fonetyczny trybu Reżysera. Od v17.5 akcenty są dyspatchowane
# DYNAMICZNIE: nazwa akcentu z Księgi Świata jest wprost ``id`` wariantu YAML,
# a ``zastosuj_reguly_fonetyczne`` ładuje reguły z
# ``dictionaries/<jezyk>/akcenty/`` w locie — dokładnie jak tryb Poligloty.
# Dzięki temu dorzucenie nowego pliku akcentu OBOK exe działa bez regeneracji
# kodu; zniknął generator ``odswiez_rezysera.py`` i statyczne wrappery
# ``akcent_*`` (martwy whitelist niemożliwy do odświeżenia w paczce frozen).
# Patrz [[reguly_architektury]].
#   ``slowa_akcentu`` – słowa-wyzwalacze parsera akcentów (Księga Świata),
#   ``wariant_po_id`` – sprawdza, czy istnieje YAML akcentu o danej nazwie.
from core_poliglota import (
    TRYB_REZYSER,
    lista_wariantow,
    slowa_akcentu,
    wariant_po_id,
    zastosuj_reguly_fonetyczne,
)

# =============================================================================
# Wzorce nagłówków struktury — BUDOWANE Z PACZEK, nie z hardkodu (v19.3)
# =============================================================================
# Używane przez parsing liczników, rekoncyliację z dysku (anchor streszczenia
# przyrostowego), detekcję ostatniej linii i właściwości `ma_prolog`/`ma_epilog`.
#
# Do v19.2 były to cztery ręcznie wypisane alternatywy 9 języków, a `ma_prolog`
# miało własny, angielsko-polski `\bprolog\b`. Dług był PODWÓJNY: raz 6→9
# (v17.9 dopisała de/es/fr, których brakowało), a przy DZIESIĄTYM języku
# historia powtórzyłaby się w najgorszym możliwym miejscu — bez tknięcia
# Pythona `_znajdz_naglowki` zwracałoby pustą listę, więc `wytnij_od_anchora`
# oddawałby CAŁĄ narrację (payload rośnie liniowo zamiast przyrostowo),
# a wybór punktu odniesienia pamięci roboczej spadałby na cięcie znakowe.
# Cicho, bo każda z tych ścieżek ma legalny fallback.
#
# Źródłem prawdy były te regexy „na papierze" od zawsze: `rezyser.naglowek_*`
# w `dictionaries/<kod>/gui/ui.yaml` — to TYMI słowami silnik wstawia nagłówki
# (`wstaw_akt`, `wstaw_rozdzial`), więc czytamy je wprost z paczek, dokładnie
# jak `policz_naglowki_per_jezyk` robi to od v17.9 dla ostrzeżenia o języku
# nagłówków. Nowy język = nowa paczka, zero zmian w kodzie.
_KLUCZE_NAGLOWKOW: dict[str, str] = {
    "rozdzial": "rezyser.naglowek_rozdzial",
    "akt":      "rezyser.naglowek_akt",
    "scena":    "rezyser.naglowek_scena",
    "prolog":   "rezyser.naglowek_prolog",
    "epilog":   "rezyser.naglowek_epilog",
}

# Zapasowe słowa — WYŁĄCZNIE dla sytuacji „z żadnej paczki nie dało się
# wyczytać ani jednego nagłówka" (katastrofa `dictionaries/`, przy której
# aplikacja i tak pokazuje twardy alarm o `ui.yaml`). Bez tego parser struktury
# milczałby zupełnie: każdy nagłówek byłby zwykłą prozą.
#
# Po ANGIELSKU, nie po polsku — ta sama zasada, którą trzyma `i18n`
# (`JEZYK_FALLBACK = "en"`): nie-polski użytkownik nie ma powodu dostać
# polskiego przecieku w awaryjnej ścieżce. Bramka `audyt_leakow --bramka-py`
# pilnuje tego mechanicznie.
_ZAPASOWE_NAGLOWKI: dict[str, str] = {
    "rozdzial": "Chapter",
    "akt":      "Act",
    "scena":    "Scene",
    "prolog":   "Prologue",
    "epilog":   "Epilogue",
}

_CACHE_WZORCOW: dict[str, str] | None = None


def _zbierz_slowa_naglowkow() -> dict[str, list[str]]:
    """``{typ: [nagłówki ze wszystkich zainstalowanych paczek]}``, bez duplikatów.

    Bierzemy CAŁĄ wartość klucza, nie jej pierwszy token — bo silnik wstawia
    całą (``wstaw_akt``: ``f"{naglowek_akt} {licznik}"``). Gdyby autor paczki
    wpisał w Managerze Reguł „Rozdział numer", parser po pierwszym tokenie
    przestałby widzieć to, co silnik właśnie zapisał na dysk (puste liczniki
    i rekoncyliacja oddająca całą narrację — ta sama cicha degradacja, przed
    którą broni ten mechanizm). `re.escape` radzi sobie ze spacją w środku.
    Osobny kształt tych danych — słowa rozbite per język i po pierwszym
    tokenie — ma :func:`policz_naglowki_per_jezyk`; tam to jest właściwe, bo
    pyta „w jakim języku są nagłówki", a nie „czy ta linia jest nagłówkiem".

    Placeholder ``[klucz]`` z :func:`i18n.t` (brak klucza w paczce i w EN)
    odrzucamy po DOKŁADNEJ postaci, nie po nawiasie otwierającym — legalna
    wartość ``"[Prolog]"`` ma prawo działać, a `re.escape` ją zabezpiecza.

    Sortowanie malejąco po długości: alternatywa regexa jest zachłanna od
    lewej, więc dłuższy wariant („Prologue") musi stać przed krótszym
    („Prolog"), który jest jego przedrostkiem.

    Każde słowo dokładamy TAKŻE w wersji bez diakrytyków (:func:`_fold`).
    Silnik wstawia nagłówki z ogonkami, ale reżyser dopisujący „Rozdzial 7"
    czy „Naytos 2" z klawiatury bez danego układu ma prawo być rozumiany —
    zastany regex miał na to tylko jedną, ręczną poprawkę (``rozdzia[łl]``).
    """
    zebrane: dict[str, set[str]] = {typ: set() for typ in _KLUCZE_NAGLOWKOW}
    # `dostepne_jezyki_ui` nie filtruje paczek niekompletnych (w odróżnieniu od
    # `core_poliglota.dostepne_jezyki_bazowe`) — i tak ma być: nagłówek jest
    # NAPISEM GUI, nie regułą silnika, więc paczka bez akcentów czy trybów
    # nadal legalnie wstawia nagłówki i jej słowa muszą być rozpoznawane.
    for kod in i18n.dostepne_jezyki_ui():
        for typ, klucz in _KLUCZE_NAGLOWKOW.items():
            wartosc = i18n.t(klucz, jezyk_override=kod)
            if not isinstance(wartosc, str):
                continue
            naglowek = " ".join(wartosc.split())
            if not naglowek or naglowek == f"[{klucz}]":
                continue
            zebrane[typ].add(naglowek)
            bez_diakrytykow = _fold(naglowek)
            if bez_diakrytykow:
                zebrane[typ].add(bez_diakrytykow)

    wynik: dict[str, list[str]] = {}
    for typ, slowa in zebrane.items():
        if not slowa:
            slowa = {_ZAPASOWE_NAGLOWKI[typ]}
            _dev_log_naglowki(typ)
        wynik[typ] = sorted(slowa, key=lambda s: (-len(s), s))
    return wynik


def _zbuduj_wzorce() -> dict[str, str]:
    """Wzorce (jako STRINGI regexów) dla wszystkich typów nagłówków.

    Klucze: ``rozdzial``/``akt``/``scena`` (człon + ``(\\d+)`` — jedna grupa,
    bo wołający robi ``findall`` i chce samych numerów), ``akt_bez_numeru``
    (do ``re.split`` po aktach), ``prolog``/``epilog`` (człon bez numeru,
    szukany gdziekolwiek w tekście) oraz ``linia`` (CAŁA linia jest czystym
    nagłówkiem — dowolny z powyższych typów).
    """
    slowa = _zbierz_slowa_naglowkow()
    alt = {typ: "|".join(re.escape(s) for s in lista) for typ, lista in slowa.items()}
    numerowane = {
        typ: rf"(?i)\b(?:{alt[typ]})\s+(\d+)"
        for typ in ("rozdzial", "akt", "scena")
    }
    return {
        **numerowane,
        "akt_bez_numeru": rf"(?i)\b(?:{alt['akt']})\s+\d+",
        "prolog": rf"(?i)\b(?:{alt['prolog']})\b",
        "epilog": rf"(?i)\b(?:{alt['epilog']})\b",
        "linia": (
            r"(?i)^(?:"
            rf"(?:{alt['rozdzial']})\s+\d+"
            rf"|(?:{alt['akt']})\s+\d+"
            rf"|(?:{alt['scena']})\s+\d+"
            rf"|(?:{alt['prolog']})"
            rf"|(?:{alt['epilog']})"
            r")\s*$"
        ),
    }


def wzorzec_naglowka(typ: str) -> str:
    """Zwraca wzorzec nagłówka danego typu (cache modułowy).

    Cache jest budowany raz na sesję, bo jego źródło (`ui.yaml`) i tak ma
    w i18n cache do restartu — a przycisk „Odśwież" Managera Reguł świadomie
    go NIE czyści (naprawa `ui.yaml` wymaga restartu). Wyjątek, który cache tu
    unieważnia, to POJAWIENIE SIĘ NOWEJ PACZKI w trakcie sesji: dlatego
    :func:`wyczysc_cache_naglowkow` wisi obok pozostałych czyszczeń
    w ``gui_diagnostyka.przeskanuj_reguly``.
    """
    global _CACHE_WZORCOW
    if _CACHE_WZORCOW is None:
        _CACHE_WZORCOW = _zbuduj_wzorce()
    return _CACHE_WZORCOW[typ]


def wyczysc_cache_naglowkow() -> None:
    """Zapomina wzorce nagłówków — następne użycie czyta paczki od nowa."""
    global _CACHE_WZORCOW
    _CACHE_WZORCOW = None


# =============================================================================
# Stałe konfiguracyjne
# =============================================================================

# Foldery projektu (relatywne względem ``app_dir``)
SKRYPTY_DIR = "skrypty"          # pliki .txt / .md / pamięć <nazwa><sufiks>.txt
RUNTIME_DIR = "runtime"          # ukryta metadata – tam leżą .mode


def _dev_log_runtime(sciezka: str) -> None:
    """Loguje zapis do `runtime/` WYŁĄCZNIE na konsolę dewelopera.

    `runtime/` jest folderem systemowym, niewidocznym dla end-usera — w GUI
    komunikaty NIGDY nie mówią o nim wprost (używają nazwy projektu, jak
    Poliglota/Opowieści). Jedyne dozwolone miejsce na wzmiankę o `runtime` to
    konsola dewelopera: w paczce release aplikacja chodzi bez konsoli
    (``sys.stdout`` bywa None/zamknięty), więc print jest strażowany i nigdy
    nie wywróci aplikacji końcowego użytkownika.
    """
    try:
        if sys.stdout is not None:
            print(f"[runtime] zapis: {sciezka}")
    except Exception:  # noqa: BLE001 — log dev nie może nigdy ubić apki
        pass


def _dev_log_naglowki(typ: str) -> None:
    """Loguje spadnięcie na zapasowe słowo nagłówka (:data:`_ZAPASOWE_NAGLOWKI`).

    Osobny kanał od `_dev_log_runtime`, bo mówi o czymś innym: żadna paczka
    w `dictionaries/` nie dała słowa dla danego typu nagłówka. Użytkownik widzi
    wtedy twardy alarm o `gui/ui.yaml` (i18n), więc tutaj wystarczy ślad dla
    dewelopera — ale ŚLAD MUSI BYĆ, żeby „parser struktury działa na polskich
    słowach w fińskim projekcie" nie było niewidoczne.
    """
    try:
        if sys.stdout is not None:
            print(
                f"[naglowki] no '{typ}' heading word in any language pack — "
                f"falling back to: {_ZAPASOWE_NAGLOWKI[typ]}"
            )
    except Exception:  # noqa: BLE001 — log dev nie może nigdy ubić apki
        pass


# =============================================================================
# Globalny cache ISO języka treści (v17.11.1)
# =============================================================================
# Mapowanie prozaicznego `jezyk_odpowiedzi` ("fińsku") → kod ISO ("fi"),
# wyliczonego mikrorequestem LLM (`rezyser_ai.rozwiaz_kod_jezyka`). Cache jest
# GLOBALNY (nie per-projekt): „fińsku → fi" nie zależy od konkretnego projektu,
# więc trzymamy go raz dla całej aplikacji w runtime/ (root, obok metadanych
# projektów), by nie wołać API przy każdym wyborze przepisu. Plik gitignorowany
# (cały runtime/), niewidoczny dla end-usera jak reszta metadanych.
_PLIK_CACHE_ISO = "jezyki_iso.json"


def _sciezka_cache_iso() -> str:
    return os.path.join(sciezki.KATALOG_BAZOWY_STR, RUNTIME_DIR, _PLIK_CACHE_ISO)


def wczytaj_cache_iso() -> dict[str, str]:
    """Czyta cache `jezyk_odpowiedzi → ISO`. Brak pliku / uszkodzony → ``{}``.

    Nigdy nie rzuca — cache to optymalizacja, a nie źródło prawdy (źródłem jest
    mikrorequest LLM). Klucze trzymamy znormalizowane (lower) po stronie zapisu.
    """
    try:
        with open(_sciezka_cache_iso(), encoding="utf-8") as fh:
            dane = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return {}
    if not isinstance(dane, dict):
        return {}
    return {str(k): str(v) for k, v in dane.items()}


def zapisz_cache_iso(mapa: dict[str, str]) -> None:
    """Zapis atomowy (tmp + ``os.replace``) cache'u ISO; tworzy runtime/ w razie
    potrzeby. Błąd I/O połykamy — brak zapisu cache'u nie może ubić generacji
    (następnym razem po prostu zapytamy LLM jeszcze raz)."""
    sciezka = _sciezka_cache_iso()
    try:
        os.makedirs(os.path.dirname(sciezka), exist_ok=True)
        tmp = sciezka + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(mapa, fh, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, sciezka)
        _dev_log_runtime(sciezka)
    except OSError:  # noqa: BLE001 — cache best-effort
        pass


# Pamięć modelu — od v15.1 wspólne ze ścieżką Opowieści przez `core_tokeny`.
# Liczymy faktyczne tokeny payloadu (tiktoken), nie znaki — gpt-4o ma 128k
# okno, a heurystyka „~4 znaki/token" była gruba (zwłaszcza dla diakrytyków
# słowiańskich i azjatyckich), oraz mierzyła tylko `full_story` z pominięciem
# `summary_text` + `world_lore`, które również lecą w payloadzie do API.
OKNO_KONTEKSTU_MAX = ct.OKNO_KONTEKSTU_MAX
PROG_OSTRZEZENIE   = ct.PROG_OSTRZEZENIE   # 70% — ostrzeżenie + sufiks "alarm"
PROG_ALARM         = ct.PROG_ALARM         # 90% — krytyczne przeładowanie

# Poziomy statusu pamięci modelu – czytelne dla GUI (kolor + ikonka).
POZIOM_CZYSTA      = ct.POZIOM_CZYSTA
POZIOM_OK          = ct.POZIOM_OK
POZIOM_OSTRZEZENIE = ct.POZIOM_OSTRZEZENIE
POZIOM_ALARM       = ct.POZIOM_ALARM

# Rekoncyliacja narracji z dysku (v15.5; budżet od 19.24). Gdy istnieje
# streszczenie, a całość przekracza próg ostrzegawczy, `full_story` odtwarzamy
# tylko z KOŃCÓWKI `.txt`, resztę reprezentuje `summary_text`.
#   MIN_TRESC_PO_NAGLOWKU — ile znaków nie-białych musi stać PO nagłówku, żeby
#       streszczać od niego (sam nagłówek z didaskaliami to jeszcze nie scena).
#   UDZIAL_OGONA — jaka część okna zostaje dosłownie. Do 19.23 było to sztywne
#       8000 znaków, czyli skok ze 115 tys. tokenów do ok. 3 tys.
MIN_TRESC_PO_NAGLOWKU = 400
UDZIAL_OGONA          = 0.30

# Księga Świata liczona osobno od fabuły (19.24). Jest wysyłana w całości
# w każdej turze i żadne streszczenie jej nie skróci, więc od pewnego rozmiaru
# streszczanie fabuły kosztuje, a nie zwalnia miejsca.
PROG_KSIEGI_OSTRZEZENIE = 0.25   # rada: skróć Księgę
PROG_KSIEGI_BLOKADA     = 0.70   # wysyłka zablokowana, fabuła ma mieć >= 30%

# Automat streszcza tylko, gdy zwolni co najmniej tyle okna. Szacunek długości
# streszczenia: zmierzone 2,6–3,1 tys. tokenów licznika, limit przepisu 6000.
MIN_ZYSK_STRESZCZENIA  = 0.10
SZACUNEK_STRESZCZENIA  = 5000

# Polskie znaki → ASCII (do normalizacji nazw akcentów w Księdze Świata).
_PL_TO_ASCII = {
    "ą": "a", "ę": "e", "ł": "l", "ó": "o",
    "ś": "s", "ć": "c", "ń": "n", "ż": "z", "ź": "z",
}

# Audio-tagi ElevenLabs (od v16.1 v3, od v19.10 v4). Słowa w nawiasach kwadratowych, które
# model interpretuje jako dyrektywy aktorskie/dźwiękowe — NIE jako mówcę.
# `zastosuj_akcenty_uniwersalne` pomija je przy detekcji mówcy (inaczej tag
# typu [whispers] zresetowałby atrybucję akcentu). Tagi są ANGIELSKIE i wspólne
# dla wszystkich języków projektu (model honoruje je niezależnie od języka mowy).
#
# To NIE jest pełna lista i od v19.10 nie musi nią być: zestaw tagów v4 jest
# otwarty (`[softly]`, `[voice thick]`), a prompt trybu Skrypt uczy SKŁADNI,
# nie palety. O tym, czy nawias to tag, decyduje POZYCJA — w środku kwestii
# zawsze tag (`zastosuj_akcenty_uniwersalne`, `core_screen_reader`). Ten
# słownik rozstrzyga już tylko nawias na POCZĄTKU linii (stare, ręcznie pisane
# pliki, gdzie tag stoi bez mówcy) — przez `czy_audio_tag`.
AUDIO_TAGS: frozenset[str] = frozenset({
    # — emocje / ton (szeroka paleta; prompt Skryptu zaleca głównie tę grupę) —
    "happy", "joyful", "ecstatic", "cheerful", "playful", "amused",
    "sad", "sorrowful", "melancholic", "heartbroken", "wistful", "bitter",
    "angry", "furious", "indignant", "annoyed", "frustrated", "stern",
    "excited", "enthusiastic", "eager", "hopeful", "proud", "confident",
    "nervous", "anxious", "fearful", "terrified", "panicked", "desperate",
    "sarcastic", "mocking", "contemptuous", "dismissive", "scornful",
    "curious", "surprised", "confused", "suspicious", "thoughtful",
    "disappointed", "resigned", "weary", "tired", "bored",
    "ashamed", "guilty", "jealous", "disgusted",
    "calm", "gentle", "tender", "warmly", "reassuring", "sincere", "solemn",
    "coldly", "hesitant", "shy", "flirtatious", "pleading", "relieved",
    "mischievously", "dramatic", "urgent", "defensive", "awe",
    # — sposób podania —
    "whispers", "whispering", "shouts", "shouting", "yelling", "mutters",
    "murmurs", "stammers", "stuttering", "sings", "singing", "humming",
    "breathless", "trembling", "voice breaking", "through gritted teeth",
    "under breath",
    # — niewerbalne (wokalne) —
    "laughs", "laughing", "giggles", "chuckles", "snickers", "scoffs",
    "sighs", "exhales", "inhales", "gasps", "groans", "grunts", "yawns",
    "sniffs", "sniffles", "clears throat", "coughs", "gulps", "swallows",
    "snorts", "sobs", "crying", "screams", "pauses", "short pause",
    "long pause", "breathes",
    # — efekty dźwiękowe (passthrough; prompt teatru ich NIE zaleca, „zero SFX") —
    "gunshot", "applause", "clapping", "explosion", "footsteps", "thunder",
    "wind", "door slam", "knocking",
})


def czy_audio_tag(tresc: str) -> bool:
    """Czy treść nawiasu ``[...]`` to audio-tag, a nie nazwa mówcy.

    Od Eleven v4 (v19.10) tag może być ZŁOŻONY: kilka dyrektyw po przecinku,
    część w wolnej formie (``[whispers, holding back tears]``). Porównanie całej
    treści z :data:`AUDIO_TAGS` brało taki tag za mówcę — wystarczy więc, że
    JEDEN człon po przecinku jest znanym tagiem. Nazwa postaci nie zawiera
    przecinka, a kolejność członów jest dowolna (``[holding back tears,
    whispers]`` też jest tagiem). Tag w całości wolny, bez żadnego znanego
    członu, nadal nie jest rozpoznawany — degraduje się to tak jak dotąd.

    Args:
        tresc: Zawartość nawiasu BEZ ``[`` i ``]``.
    """
    return any(
        czlon.strip().lower() in AUDIO_TAGS for czlon in tresc.split(",")
    )


def czy_tag_mowcy(tresc: str) -> bool:
    """Czy nawias ``[...]`` stojący NA POCZĄTKU LINII to tag mówcy.

    Jedna reguła dla silnika akcentów i wszystkich parserów mostu
    (``core_elevenlabs.dopasuj_tag_mowcy``), żeby obsada, sieroty, budowa
    projektu i wersja dla NVDA nie rozjeżdżały się co do tego, kto mówi.
    Dwukropek rozstrzyga zawsze na korzyść mówcy — stary format
    ``[Imię: emocja, emocja]`` ma w części emocji słowa z :data:`AUDIO_TAGS`
    (audyt v19.10). Bez dwukropka mówcą jest wszystko, co nie jest znanym
    audio-tagiem (linia zaczynająca się od ``[sighs]`` to kontynuacja kwestii).

    Args:
        tresc: Zawartość nawiasu BEZ ``[`` i ``]``.
    """
    return ":" in tresc or not czy_audio_tag(tresc)


# =============================================================================
# Rekoncyliacja narracji z dysku (v15.5) — wolne funkcje, czysto-Pythonowe,
# w pełni testowalne bez I/O i bez wxPython.
# =============================================================================

def _znajdz_naglowki(tekst: str) -> list[tuple[int, str]]:
    """Zwraca listę ``(offset_startu_linii, tekst_nagłówka)`` dla linii będących
    czystymi nagłówkami struktury (Rozdział/Akt/Scena/Prolog/Epilog — słowa
    wszystkich zainstalowanych paczek, :func:`wzorzec_naglowka`).

    ``offset`` to indeks znakowy początku linii nagłówka w ``tekst`` — pozwala
    pociąć ``tekst[offset:]`` tak, by przywrócona końcówka zaczynała się
    DOKŁADNIE od nagłówka (AI dostaje „Rozdział 7\\n<treść>").
    """
    wynik: list[tuple[int, str]] = []
    offset = 0
    for linia in tekst.splitlines(keepends=True):
        rdzen = linia.strip()
        if rdzen and re.match(wzorzec_naglowka("linia"), rdzen):
            wynik.append((offset, rdzen))
        offset += len(linia)
    return wynik


def _ma_istotna_tresc(tekst: str, offset_naglowka: int) -> bool:
    """True, gdy PO linii nagłówka (od ``offset_naglowka``) jest co najmniej
    :data:`MIN_TRESC_PO_NAGLOWKU` znaków nie-białych.

    Guard przed snapowaniem do „pustego" nagłówka albo nagłówka, po którym
    reżyser wpisał ręcznie tylko didaskalia/krótką notkę — wtedy snap dałby AI
    nagłówek bez właściwej sceny.
    """
    po = tekst[offset_naglowka:]
    nl = po.find("\n")
    reszta = po[nl + 1:] if nl != -1 else ""
    niebiale = sum(1 for znak in reszta if not znak.isspace())
    return niebiale >= MIN_TRESC_PO_NAGLOWKU


# Próbki końca streszczonego tekstu (19.24): odległość od końca w znakach.
# Kilka, bo reżyser typowo wycina właśnie ostatnie linijki sceny.
ODSTEPY_PROBEK = (0, 500, 2000, 8000, 30000)
DLUGOSC_PROBKI = 200


def _probki_konca(content: str) -> list[list[Any]]:
    """``[[pozycja_konca, tekst], …]`` od najpóźniejszej — do meta streszczenia."""
    koniec = len(content.rstrip())
    return [
        [koniec - odstep, content[koniec - odstep - DLUGOSC_PROBKI:koniec - odstep]]
        for odstep in ODSTEPY_PROBEK if koniec - odstep >= DLUGOSC_PROBKI
    ]


def koniec_objetego(content: str, meta: dict[str, Any] | None) -> int | None:
    """Pozycja w DZISIEJSZYM pliku, do której na pewno sięga streszczenie.

    Sama długość z chwili streszczenia kłamie, gdy reżyser skrócił początek,
    a ciąg nagłówków, gdy usunął rozdział i przenumerował resztę: jedno
    i drugie przesuwało punkt odniesienia w głąb NOWEJ fabuły. Tekst próbki
    wędruje razem z fabułą. Wcześniejsza próbka = najwyżej więcej tekstu.
    """
    probki = meta.get("probki_konca") if meta else None
    if not isinstance(probki, list):
        return None
    for probka in probki:
        if not (isinstance(probka, list) and len(probka) == 2
                and isinstance(probka[0], int) and isinstance(probka[1], str)
                and probka[1].strip()):
            continue
        tekst = probka[1]
        trafienia = content.count(tekst)
        if trafienia == 1:
            return content.index(tekst) + len(tekst)
        if trafienia > 1:
            # Powtarzalny tekst niczego nie dowodzi — rozstrzygają nagłówki.
            return None
    return None


def _napisana_od_zera(stara: str, nowa: str) -> bool:
    """Czy ręczny zapis Pamięci to nowy tekst, a nie poprawka starego.

    Porównujemy trójki słów względem KRÓTSZEGO tekstu, więc skrót i dopisek
    pozostają poprawką. Pomyłka kosztuje najwyżej streszczenie całości.
    """
    def trojki(tekst: str) -> set[tuple[str, ...]]:
        slowa = re.findall(r"\w+", tekst.casefold())
        return set(zip(slowa, slowa[1:], slowa[2:]))

    a, b = trojki(stara), trojki(nowa)
    if not a or not b:
        return not set(stara.casefold().split()) & set(nowa.casefold().split())
    return len(a & b) < 0.3 * min(len(a), len(b))


def offset_anchora(content: str, meta: dict[str, Any] | None) -> int | None:
    """Offset nagłówka, do którego sięgało poprzednie streszczenie (19.24).

    Sam tekst nagłówka nie wystarcza: sceny numerują się od nowa w każdym
    akcie, więc „Scena 5" bywa w pliku kilka razy. Do 19.23 braliśmy OSTATNIE
    wystąpienie, czyli scenę dopisaną już PO streszczeniu, i wszystko pomiędzy
    przepadało bez komunikatu (zmierzone: 94% nowej fabuły). Rozstrzyga tekst
    z końca streszczonej części (:func:`koniec_objetego`), a gdy reżyser go
    zmienił — ciąg nagłówków aż do markera (``naglowki_do_markera``).

    Pliki sprzed 19.24 nie mają tego ciągu, mają długość narracji z chwili
    streszczenia; marker był wtedy ostatnim nagłówkiem przed tym miejscem.

    ``None`` = brak pewności. Wołający ma wtedy wziąć WIĘCEJ tekstu, nigdy mniej.
    """
    anchor = meta.get("marker_naglowek_tekst") if meta else None
    if not anchor:
        return None
    naglowki = _znajdz_naglowki(content)
    koniec = koniec_objetego(content, meta)
    if koniec is not None:
        objete = [offset for offset, _txt in naglowki if offset < koniec]
        return objete[-1] if objete else None
    trafienia = [offset for offset, txt in naglowki if txt == anchor]
    if not trafienia:
        return None

    slad = meta.get("naglowki_do_markera")
    if isinstance(slad, list) and slad:
        if [txt for _, txt in naglowki[:len(slad)]] == slad:
            return naglowki[len(slad) - 1][0]
        # Reżyser przebudował początek. Nagłówek jedyny wtedy i dziś (typowo
        # „Rozdział 7") pozostaje jednoznaczny.
        if len(trafienia) == 1 and slad.count(anchor) == 1:
            return trafienia[0]
        return None

    dlugosc = meta.get("dlugosc_full_story_przy_streszczeniu")
    if not isinstance(dlugosc, int):
        return trafienia[0] if len(trafienia) == 1 else None
    wczesniejsze = [(offset, txt) for offset, txt in naglowki if offset < dlugosc]
    if wczesniejsze and wczesniejsze[-1][1] == anchor:
        return wczesniejsze[-1][0]
    if len(trafienia) == 1 and trafienia[0] < dlugosc:
        return trafienia[0]
    return None


# ---------------------------------------------------------------------------
# Puste linie w pliku projektu — JEDNA reguła (v18.26.1)
# ---------------------------------------------------------------------------
# Plik `skrypty/<nazwa>.txt` powstaje z BLOKÓW dopisywanych po kolei: nagłówek
# struktury (Prolog/Rozdział/Akt/Scena/Epilog) albo fragment zwrócony przez
# model. Do v18.26.0 każdy z nich nosił własną obwódkę `\n\n`, a fragment
# jeszcze `\n\n` na końcu — więc obwódki się SUMOWAŁY. Zmierzony plik po dwóch
# generacjach w trybie Audiobook: 17 linii, z tego 11 PUSTYCH; dwie puste na
# samym początku, trzy z rzędu przed każdym nagłówkiem, a proza modelu (akapity
# oddzielone pustą linią) dawała stały rytm „linia tekstu — pusta — linia".
#
# Dlaczego to jest problem DOSTĘPNOŚCI, a nie estetyki: czytnik ekranu czyta
# plik linia po linii, a dłuższa seria pustych linii jest nieodróżnialna od
# końca pliku — użytkownik, który wrócił do projektu po dniu i nie pamięta,
# ile ma rozdziałów, nie ma czym zweryfikować, czy to koniec, czy przerwa.
#
# Reguła: plik to bloki rozdzielone DOKŁADNIE jedną pustą linią, bez pustej
# linii na początku, bez ciągów pustych linii wewnątrz bloku. Separator
# wyliczamy przy dopisywaniu z KOŃCÓWKI tego, co już jest (`_doklej_blok`),
# zamiast wpisywać go na sztywno w każdy blok — tylko wtedy suma bloków nie
# zależy od kolejności klikania. Tryb Skrypt renderuje własnym `renderuj_skrypt`
# ze schematu JSON i nie przechodził tędy, dlatego był wolny od tego objawu.
#
# Świadomie NIE ruszamy plików WYNIKOWYCH postprodukcji (karta publikacyjna,
# streszczenie): to osobne artefakty o własnej strukturze, w których pusta
# linia rozdziela sekcje dokumentu, a nie akapity prozy.
_RE_CIAG_PUSTYCH = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)*")


def znormalizuj_blok(tekst: str) -> str:
    """Blok gotowy do dopisania: bez obwódki i bez pustych linii wewnątrz.

    Zwija KAŻDY ciąg co najmniej dwóch złamań wiersza (także z samymi spacjami
    czy tabulatorami w środku) do jednego. Akapity prozy zostają więc osobnymi
    liniami — sąsiadującymi, nie przetykanymi pustą.
    """
    return _RE_CIAG_PUSTYCH.sub("\n", tekst.strip())


def poczatek_ogona(
    tekst: str, limit_tokenow: int, model: str = ct.MODEL_DOMYSLNY_REZYSER,
) -> int:
    """Offset, od którego ``tekst`` mieści się w ``limit_tokenow`` (0 = cały).

    Cięcie dociągamy do nagłówka w pierwszej ćwiartce ogona, a gdy go tam nie
    ma — do granicy akapitu, żeby pamięć robocza nie zaczynała się w pół zdania.
    """
    try:
        encoder = ct.kodowanie_dla_modelu(model)
        tokeny = encoder.encode(tekst, disallowed_special=())
        if len(tokeny) <= limit_tokenow:
            return 0
        start = len(tekst) - len(encoder.decode(tokeny[-limit_tokenow:]))
    except ct.BladTokenizeraOffline:
        start = len(tekst) - limit_tokenow * ct.ZNAKI_NA_TOKEN
    if start <= 0:
        return 0
    ogon = len(tekst) - start
    for offset, _txt in _znajdz_naglowki(tekst):
        if start <= offset <= start + ogon // 4:
            return offset
    for separator in ("\n\n", "\n"):
        idx = tekst.find(separator, start, start + ogon // 2)
        if idx != -1:
            return idx + len(separator)
    return start


def _trzeba_ciac(fabula: int, pamiec: int, ksiega: int) -> bool:
    """Czy pamięć robocza ma być końcówką zamiast całej fabuły (w tokenach).

    Dopóki się mieści, model ma CAŁOŚĆ. Gdy się nie mieści, ale miejsce zajęła
    Księga, a fabuła i tak nie przekracza ogona ze streszczeniem, cięcie
    niczego by nie zwolniło, tylko odebrało modelowi dosłowny tekst.
    """
    if fabula + ksiega < OKNO_KONTEKSTU_MAX * PROG_OSTRZEZENIE:
        return False
    return fabula > OKNO_KONTEKSTU_MAX * UDZIAL_OGONA + pamiec


def udzial_ksiegi(ksiega: str, model: str = ct.MODEL_DOMYSLNY_REZYSER) -> float:
    """Jaką część okna zajmuje sama Księga Świata (0.0 = pusta)."""
    if not ksiega.strip():
        return 0.0
    return ct.policz_tokeny_chat([ksiega], model) / OKNO_KONTEKSTU_MAX


def wytnij_od_anchora(
    content: str, meta: dict[str, Any] | None,
) -> tuple[str, str | None]:
    """Zwraca ``(fragment, uzyty_naglowek)`` — narrację od anchora streszczenia.

    v18.13, wejście postprodukcji ``zakres: rekoncyliacja``. Wszystko przed
    anchorem (:func:`offset_anchora`) jest już w Pamięci Długotrwałej, więc
    kolejne streszczenie dostaje tylko to, czego jeszcze nie widziało.

    Anchor niepewny albo nagłówek bez istotnej treści → CAŁY ``content``
    i ``None``: lepiej streścić za dużo niż zgubić kawałek fabuły.
    """
    offset = offset_anchora(content, meta)
    if offset is None or not _ma_istotna_tresc(content, offset):
        return content, None
    return content[offset:], content[offset:].splitlines()[0].strip()


def _rozbij_naglowek(naglowek: str) -> tuple[str, int | None]:
    """Rozbija tekst nagłówka na ``(typ, numer)``.

    ``typ`` ∈ {rozdzial, akt, scena, prolog, epilog, inny}; ``numer`` to int
    dla rozdziału/aktu/sceny, ``None`` dla prologu/epilogu/innego.
    """
    for typ in ("rozdzial", "akt", "scena"):
        m = re.search(wzorzec_naglowka(typ), naglowek)
        if m:
            return typ, int(m.group(1))
    # v19.3: prolog/epilog też po słowach z paczek. Do v19.2 stała tu lista
    # podłańcuchów wypisana ręcznie (dopisywana przy v17.9 o „prólogo"/
    # „épilogue"/„eftirorð") — ten sam dług co w regexach wyżej, tylko cichszy.
    for typ in ("prolog", "epilog"):
        if re.search(wzorzec_naglowka(typ), naglowek):
            return typ, None
    return "inny", None


def policz_naglowki_per_jezyk(
    content: str, mapa_slow: dict[str, set[str]],
) -> dict[str, int]:
    """Zlicza linie-nagłówki ``content`` per język wg ``mapa_slow``.

    v17.9 (Obszar 3b, ostrzeżenie wczytania): heurystyczna detekcja języka
    istniejącej treści projektu. ``mapa_slow`` = ``{kod_jezyka: {słowa-nagłówki
    małymi literami}}`` budowane przez GUI z ``t("rezyser.naglowek_*",
    jezyk_override=<kod>)``. Ta funkcja potrzebuje ROZBICIA na języki (mówi
    „nagłówki wyglądają na inny język niż przepis"), a :func:`wzorzec_naglowka`
    zlewa wszystkie paczki w jedną alternatywę — stąd dwa kształty tych samych
    danych, oba czytane z `ui.yaml`.

    Liczy tylko linie wyglądające na czysty nagłówek: pojedyncze słowo +
    opcjonalny numer (np. „Akt 1", „Prolog") — nie prozę zaczynającą się od
    słowa-nagłówka. Słowo dzielone między językami (np. „Akt" pl i de) zlicza
    się dla OBU — wołający interpretuje (brak trafień w języku przepisu przy
    trafieniach w innym = sygnał rozjazdu).

    Zwraca ``{kod_jezyka: liczba_trafień}`` dla każdego klucza ``mapa_slow``.
    """
    counts: dict[str, int] = {lang: 0 for lang in mapa_slow}
    for linia in content.splitlines():
        rdzen = linia.strip().lower()
        if not rdzen:
            continue
        m = re.match(r"(\w+)", rdzen, re.UNICODE)
        if not m:
            continue
        first = m.group(1)
        # tylko czysty nagłówek: słowo + opcjonalny numer, nic więcej.
        if not re.fullmatch(rf"{re.escape(first)}(\s+\d+)?", rdzen):
            continue
        for lang, slowa in mapa_slow.items():
            if first in slowa:
                counts[lang] += 1
    return counts


# =============================================================================
# Wybór punktu odniesienia pamięci roboczej (v17.6)
# =============================================================================
# Gdy historia jest za długa, by zmieścić ją w całości, pamięć robocza AI
# musi zacząć się od któregoś nagłówka struktury (wcześniejsze wydarzenia
# reprezentuje Streszczenie Długotrwałe). Do v17.5 ten punkt wybierał silnik
# automatycznie. Od v17.6 GUI może go wybrać
# interaktywnie — dla nietechnicznego reżysera — a `wyliczy_markery` dostarcza
# czytelną, zależną od trybu listę dostępnych punktów (rozdziały dla Audiobooka;
# akty z zagnieżdżonymi scenami dla Skryptu).

@dataclass
class MarkerStruktury:
    """Jeden wybieralny punkt odniesienia (nagłówek struktury) + jego pozycja.

    Attributes:
        offset:           indeks znakowy początku linii nagłówka w `.txt`
                          (do pocięcia ``content[offset:]``).
        etykieta:         czytelny tekst nagłówka (np. ``"Rozdział 7"``).
        typ:              ``"rozdzial"`` | ``"akt"`` | ``"scena"`` |
                          ``"prolog"`` | ``"epilog"`` | ``"inny"``.
        numer:            numer struktury (int) lub ``None`` (prolog/epilog/inny).
        ma_istotna_tresc: czy PO nagłówku jest ≥ ``MIN_TRESC_PO_NAGLOWKU`` znaków
                          (guard przed snapem do pustego nagłówka).
        sceny:            podrzędne markery scen — wypełnione TYLKO dla aktów
                          (tryb Skrypt); puste dla płaskiej listy Audiobooka.
    """

    offset: int
    etykieta: str
    typ: str
    numer: int | None
    ma_istotna_tresc: bool
    sceny: list["MarkerStruktury"] = field(default_factory=list)


def wyliczy_markery(content: str, struktura: str) -> list[MarkerStruktury]:
    """Buduje listę wybieralnych punktów odniesienia z treści `.txt`.

    Args:
        content:   pełna treść narracji (`skrypty/<nazwa>.txt`).
        struktura: sposób segmentacji z `PrzepisRezysera.struktura`:
                   ``"akty_sceny"`` = Akty z zagnieżdżonymi Scenami (Skrypt),
                   pozostałe (``"rozdzialy"``/``"brak"``) = płaska lista
                   wszystkich nagłówków (Audiobook i tryby bez struktury).

    Returns:
        Lista top-levelowych :class:`MarkerStruktury`. Dla ``"akty_sceny"`` akty
        niosą swoje sceny w ``sceny``; prolog/epilog oraz sceny przed pierwszym
        aktem trafiają jako top-level (gracz wciąż może od nich wystartować
        pamięć). Płaska lista zawiera wszystkie nagłówki w kolejności.
    """
    surowe = [
        (off, txt, *_rozbij_naglowek(txt))
        for off, txt in _znajdz_naglowki(content)
    ]

    def _mk(off: int, txt: str, typ: str, numer: int | None) -> MarkerStruktury:
        return MarkerStruktury(
            offset=off, etykieta=txt, typ=typ, numer=numer,
            ma_istotna_tresc=_ma_istotna_tresc(content, off),
        )

    # Skrypt (akty_sceny): zagnieżdżamy sceny pod ostatnim napotkanym aktem.
    if struktura == "akty_sceny":
        wynik: list[MarkerStruktury] = []
        biezacy_akt: MarkerStruktury | None = None
        for off, txt, typ, numer in surowe:
            if typ == "akt":
                biezacy_akt = _mk(off, txt, typ, numer)
                wynik.append(biezacy_akt)
            elif typ == "scena" and biezacy_akt is not None:
                biezacy_akt.sceny.append(_mk(off, txt, typ, numer))
            else:
                # Prolog/Epilog/inny LUB scena przed pierwszym aktem → top-level.
                wynik.append(_mk(off, txt, typ, numer))
        return wynik

    # Audiobook (rozdzialy) / tryb bez struktury: płaska lista nagłówków.
    return [_mk(off, txt, typ, numer) for off, txt, typ, numer in surowe]


# =============================================================================
# Silnik fonetyczny (dawna RezyserPanel.zastosuj_akcenty_uniwersalne)
# =============================================================================

def _usun_polskie(nazwa: str) -> str:
    """Normalizuje nazwę akcentu: 'francuski' OK, 'łotewski' → 'lotewski'."""
    for k, v in _PL_TO_ASCII.items():
        nazwa = nazwa.replace(k, v)
    return nazwa.strip()


def _fold(nazwa: str) -> str:
    """Klucz porównania nazw akcentu: bez diakrytyki, małymi literami.

    Najpierw polskie znaki (``ł`` nie rozkłada się w NFKD, więc mapa
    :data:`_PL_TO_ASCII` zostaje potrzebna), potem ogólny rozkład Unicode —
    dzięki temu niemieckie „isländisch" i hiszpańskie „Finés" porównują się
    tak samo jak wpisane bez diakrytyków. Obie strony porównania przechodzą
    przez tę samą funkcję, więc pisma nierozkładalne (``þ``, cyrylica) też są
    bezpieczne: zostają sobą po obu stronach.
    """
    bez_pl = _usun_polskie(nazwa).lower()
    rozlozone = unicodedata.normalize("NFKD", bez_pl)
    return "".join(z for z in rozlozone if not unicodedata.combining(z)).strip()


def _etykieta_akcentu(cfg: dict) -> str:
    """Natywny przymiotnik akcentu = PIERWSZY token pola ``etykieta``.

    Sprawdzone we wszystkich dziewięciu paczkach: `etykieta` akcentu ma postać
    „<przymiotnik> (np. Satu / Mikko / Heidi)" — pierwszy token to nazwa
    akcentu w języku paczki (``Finnish``, ``Finnisch``, ``Finés``,
    ``Englantilainen``, ``Venäläinen``…). Warianty NIEakcentowe
    (``oczyszczenie``, ``naprawiacz_tagow``) odsiewa wywołujący po
    ``kategoria``, więc ich etykiety („Żaden…", „🔧 Naprawiacz…") nigdy tu
    nie trafiają.
    """
    etykieta = str(cfg.get("etykieta") or "").strip()
    return _fold(etykieta.split()[0]) if etykieta.split() else ""


def rozwiaz_nazwe_akcentu(nazwa: str, jezyk_projektu: str) -> str | None:
    """Nazwa z Księgi Świata → kanoniczne ``id`` akcentu albo ``None``.

    Przyjmuje DWIE formy, bo obie są naturalne dla autora Księgi:

      1. ``id`` pliku reguł (``finski``, ``islandzki``) — polskie we
         wszystkich paczkach, bo nazwy plików są IDENTYFIKATORAMI;
      2. **natywny przymiotnik z pola ``etykieta``** (``finnish``,
         ``isländisch``, ``islandés``, ``islantilainen``).

    v19.1 — powód dodania (2): do v19.0 działała WYŁĄCZNIE forma (1), więc
    zagraniczny reżyser musiał wpisać polski identyfikator, żeby akcent się
    nałożył. Zmierzone: `[Speaker 1: Mark] - has an Icelandic accent`
    zwracało tekst NIETKNIĘTY, a `has an islandzki accent` działało. Co
    gorsza, komentarz w `dictionaries/en/podstawy.yaml` — w tym samym pliku,
    który definiuje słowa-wyzwalacze — uczył formy „Icelandic accent", czyli
    tej martwej. Cisza była podwójna: parser nie protestował, a Księga bez
    rozpoznanej nazwy po prostu nie nakładała niczego.

    Dopasowanie po :func:`_fold`, dokładne lub prefiksowe (kandydat zaczyna
    się od nazwy) — prefiks obsługuje fleksję („fińskim" → ``finski``,
    „islandzkiego" → ``islandzki``), tak jak dotychczasowa mapa w
    ``core_screen_reader``.
    """
    klucz = _fold(nazwa)
    if not klucz:
        return None

    akcenty = [cfg for cfg in lista_wariantow(TRYB_REZYSER, jezyk_projektu)
               if cfg.get("kategoria") == "akcent" and cfg.get("id")]

    # 1) `id` pliku reguł — dokładnie, potem prefiksowo (fleksja).
    for cfg in akcenty:
        if klucz == _fold(str(cfg["id"])):
            return str(cfg["id"])
    # 2) natywny przymiotnik z `etykieta` — dokładnie.
    for cfg in akcenty:
        etykieta = _etykieta_akcentu(cfg)
        if etykieta and klucz == etykieta:
            return str(cfg["id"])
    # 3) prefiksy (fleksja) — id, potem etykieta.
    for cfg in akcenty:
        id_ = _fold(str(cfg["id"]))
        if id_ and klucz.startswith(id_):
            return str(cfg["id"])
    for cfg in akcenty:
        etykieta = _etykieta_akcentu(cfg)
        if etykieta and klucz.startswith(etykieta):
            return str(cfg["id"])
    return None


def czy_znany_akcent(nazwa: str, jezyk_projektu: str) -> bool:
    """Czy ``nazwa`` wskazuje akcent, który ta paczka naprawdę potrafi nałożyć?

    Kryterium jest to samo, którym posługuje się dispatch fonetyczny (v17.5):
    istnieje ``dictionaries/<jezyk>/akcenty/<id>.yaml`` o ``kategoria:
    akcent``. Od v19.1 nazwą może być `id` pliku ALBO natywny przymiotnik
    z `etykieta` — rozstrzyga :func:`rozwiaz_nazwe_akcentu`.
    """
    return rozwiaz_nazwe_akcentu(nazwa, jezyk_projektu) is not None


def zbuduj_mape_akcentow(lore_text: str, jezyk_projektu: str = "pl") -> dict[str, dict]:
    """Parsuje Księgę Świata → ``{nazwa_postaci_lower: {"nazwa"}}``.

    ``nazwa`` to KANONICZNE ``id`` akcentu, który ta paczka naprawdę potrafi
    nałożyć. Postać bez rozpoznanego akcentu nie trafia do mapy.

    Wyłuskane z :func:`zastosuj_akcenty_uniwersalne` w v16.1, bo korzysta z tego
    również generator wersji dla czytników ekranu (``core_screen_reader``) —
    potrzebuje wiedzieć, którzy mówcy mają akcent (i jaki), by owinąć ich kwestie
    w ``<span lang="…">``. Patrz [[reguly_architektury]].

    v18.25 — SŁOWO PO WYZWALACZU LICZY SIĘ BARDZIEJ NIŻ SŁOWO PRZED NIM.
    Do v18.24.2 brany był pierwszy match jednego, alternatywnego wzorca, więc
    wygrywało najlewsze dopasowanie: „ma akcent francuski" dawało nazwę ``ma``
    i akcent NIE był nakładany. Zmierzone na kanonicznym przykładzie
    z podręcznika (``[Speaker 1: Marek] - ma akcent francuski``): tekst wracał
    znak w znak nietknięty — a to najbardziej naturalny zapis po polsku,
    hiszpańsku i francusku. Teraz sprawdzamy WSZYSTKICH kandydatów z obu stron
    słowa-wyzwalacza i bierzemy pierwszego, który jest znanym akcentem tej
    paczki (:func:`rozwiaz_nazwe_akcentu`).

    v19.3 — NIEROZPOZNANA NAZWA NIE TRAFIA DO MAPY. Do v19.2 wracaliśmy wtedy
    do pierwszego dopasowania regexa, bo obok nazwy mogły stać reguły ad-hoc
    (``'w' na 'v'``) — mechanizm zniesiony razem z tym fallbackiem (patrz
    :func:`zastosuj_akcenty_uniwersalne`). Bez niego wpis z nazwą, dla której
    nie ma pliku ``akcenty/<id>.yaml``, nie miał ANI JEDNEGO konsumenta:
    dispatch fonetyczny i generator dla czytników ekranu rozwiązują nazwę
    ponownie i milkną, więc mapa obiecywała akcent, którego nikt nie nakładał.
    """
    slowa = slowa_akcentu(jezyk_projektu)
    alt_slow = "|".join(re.escape(s) for s in slowa)
    # Dwa wzorce z jednej listy słów zbierają kandydatów („po wyzwalaczu" i
    # „przed wyzwalaczem"). Osobne wzorce są konieczne, bo alternatywa
    # KONSUMUJE słowo-wyzwalacz: w „ma akcent francuski" match „ma akcent"
    # zjada „akcent", więc kolejne `finditer` nie zobaczyłoby już
    # „akcent francuski".
    wzorzec_po = re.compile(rf"(?:{alt_slow})\s+(\w+)", re.UNICODE)
    wzorzec_przed = re.compile(rf"(\w+)\s+(?:{alt_slow})", re.UNICODE)

    def _nazwa_akcentu(opis: str) -> str | None:
        """Kandydaci z obu stron wyzwalacza → pierwszy ZNANY albo ``None``.

        v19.1: zwracamy KANONICZNE ``id`` (`rozwiaz_nazwe_akcentu`), a nie
        słowo wpisane przez autora — konsumenci mapy (dispatch fonetyczny,
        generator dla czytników ekranu, bramka przykładów w docs) dostają
        wtedy jedną postać niezależnie od tego, czy w Księdze stoi ``finski``,
        ``Finnish`` czy ``fińskim``.
        """
        for kandydat in wzorzec_po.findall(opis) + wzorzec_przed.findall(opis):
            rozwiazana = rozwiaz_nazwe_akcentu(kandydat, jezyk_projektu)
            if rozwiazana:
                return rozwiazana
        return None

    akcenty_map: dict[str, dict] = {}
    postacie_bloki = re.split(r"\[([^:\]\-]+).*?\]", lore_text)
    for i in range(1, len(postacie_bloki), 2):
        imie = postacie_bloki[i].strip().lower()
        opis = postacie_bloki[i + 1].lower() if i + 1 < len(postacie_bloki) else ""
        nazwa_akcentu = _nazwa_akcentu(opis)
        if nazwa_akcentu:
            akcenty_map[imie] = {"nazwa": nazwa_akcentu}
    return akcenty_map


def zastosuj_akcenty_uniwersalne(
    tekst: str,
    lore_text: str,
    jezyk_projektu: str = "pl",
) -> str:
    """Aplikuje akcenty fonetyczne z Księgi Świata na tekst skryptu.

    Parsuje Księgę Świata w poszukiwaniu bloków ``[Postać: akcent X]``,
    a następnie stosuje odpowiednią funkcję z ``core_poliglota`` na każdym
    fragmencie tekstu wypowiadanym przez tę postać (między tagami).

    Akcent definiuje się w Księdze JEDNYM sposobem: nazwą z listy YAML-i
    („akcent islandzki" — ``id`` pliku, natywny przymiotnik z ``etykieta``
    albo forma odmieniona). Nazwa nierozpoznana = brak akcentu.

    v19.3: usunięty drugi kanał — reguły ad-hoc („zamień 'w' na 'v'"),
    stosowane znak po znaku, gdy nazwy nie udało się rozpoznać. Powody
    (kolejność = waga): (1) spójnik ``na`` w ich wzorcu był zaszyty po
    polsku, więc w 8 z 9 paczek mechanizm nie miał jak trafić; (2) żaden
    podręcznik ani Manager Reguł tej składni nie opisywał, więc nikt nie
    mógł się jej nauczyć — a żadna bramka jej nie pilnowała; (3) reguła
    ad-hoc jest zapisana w Księdze, czyli w treści, którą model dostaje
    w ``world_context`` KAŻDEGO trybu — jako instrukcja łamania ortografii.
    Tryb z ``stosuj_akcenty_fonetyczne: true`` i bez własnego zabezpieczenia
    kusiłby model, żeby wykonał ją sam (Python nałożyłby psucie po raz drugi)
    albo odmówił payloadu. Psucie ortografii ma jedno źródło: plik
    ``akcenty/<id>.yaml``, audytowany i wersjonowany.

    Jeśli Księga nie zawiera żadnych definicji akcentów, tekst zwracany
    jest bez zmian.

    Args:
        tekst:           Skrypt audio z tagami ``[Postać: ...]`` i dialogami.
        lore_text:       Treść Księgi Świata (parsowana po blokach postaci).
        jezyk_projektu:  Kod języka, w którym napisany jest tekst skryptu
                         (13.3+). Wybiera ``dictionaries/<jezyk>/akcenty/``
                         przy aplikacji reguł fonetycznych — domyślnie
                         ``"pl"`` (zachowanie sprzed 13.3).
    """
    # ── 1. Mapa postaci → akcent z Księgi Świata ──
    # Wyłuskane do :func:`zbuduj_mape_akcentow` (v16.1), bo z tej samej mapy
    # korzysta generator wersji dla czytników ekranu (core_screen_reader).
    akcenty_map = zbuduj_mape_akcentow(lore_text, jezyk_projektu)

    if not akcenty_map:
        return tekst

    # ── 2. Podział skryptu po tagach i aplikacja akcentów ──
    fragmenty = re.split(r"(\[[^\]]+\])", tekst)
    nowe_fragmenty: list[str] = []
    current_speaker: str | None = None
    # v19.10: mówcą może być WYŁĄCZNIE nawias na początku linii (format pliku
    # `[Mówca] treść`, ta sama reguła co liniowy parser mostu). Nawias w środku
    # kwestii to zawsze audio-tag — v4 ma otwarte słownictwo (`[softly]`,
    # `[voice thick]`), którego żadna lista nie domknie.
    na_poczatku_linii = True

    for frag in fragmenty:
        if frag.startswith("[") and frag.endswith("]"):
            nowe_fragmenty.append(frag)
            byl_na_poczatku = na_poczatku_linii
            na_poczatku_linii = False
            if not byl_na_poczatku:
                continue
            m = re.match(r"^\[([^:\]\-]+)", frag)
            nazwa_w_tagu = m.group(1).strip().lower() if m else None
            # v16.1: audio-tagi ElevenLabs ([whispers], [sighs]…) mają tę samą
            # składnię co tag mówcy, ale są wplecione w treść kwestii. NIE wolno
            # ich brać za nowego mówcę — zresetowałyby atrybucję akcentu (dialog
            # po [whispers] straciłby akcent postaci). Zostają passthrough
            # (dopisane wyżej), a `current_speaker` się nie zmienia. Most
            # (`core_elevenlabs`) jest na to odporny inaczej — parsuje liniowo,
            # więc audio-tag w group(2) nigdy nie jest re-skanowany.
            # v19.10: decyduje `czy_tag_mowcy` na pełnej treści nawiasu — ta
            # sama reguła co parsery mostu (`core_elevenlabs.dopasuj_tag_mowcy`).
            # Dwukropek = mówca (`[Ewa: nervous, tired]`), bez niego znany
            # audio-tag na początku linii to kontynuacja kwestii (stare pliki).
            if not czy_tag_mowcy(frag[1:-1]):
                continue
            current_speaker = nazwa_w_tagu
        else:
            # BOM na początku pliku (odczyt `utf-8`) nie jest treścią linii —
            # inaczej pierwszy tag mówcy wypadałby „w środku linii" (audyt v19.10).
            koniec = frag.rstrip(" \t").lstrip("\ufeff")
            if koniec:
                na_poczatku_linii = koniec.endswith("\n")
            dopasowane_dane = None
            if current_speaker and frag.strip():
                dopasowane_dane = next(
                    (d for k, d in akcenty_map.items()
                     if k in current_speaker or current_speaker in k),
                    None,
                )
            if not dopasowane_dane:
                nowe_fragmenty.append(frag)
                continue
            # Fragment sięga do następnego nawiasu, więc może objąć nagłówek
            # (`Scena 2`) stojący między kwestiami. Nagłówek kończy kwestię jak
            # w moście (`buduj_chapters` zeruje mówcę) i NIE dostaje akcentu —
            # wcześniej wychodziło „Scena dva" (audyt v19.10).
            import core_elevenlabs as _ce   # leniwie: ce nie importuje nas na górze
            linie = frag.splitlines(keepends=True)
            for i, linia in enumerate(linie):
                if i > 0 and _ce._klasyfikuj_naglowek(linia.rstrip("\r\n"))[0]:
                    current_speaker = None
                    nowe_fragmenty.extend(linie[i:])
                    break
                if linia.strip():
                    # Dynamiczny dispatch (v17.5): reguły czytamy z YAML-a
                    # akcentu w języku projektu, na bieżąco. Nazwa w mapie jest
                    # już KANONICZNYM `id` (v19.1 + v19.3 — parser Księgi nie
                    # przepuszcza nierozpoznanych nazw), więc nie rozwiązujemy
                    # jej tu po raz drugi. Rozdzielenie „sprawdź nazwę" od
                    # „nałóż regułę" było miną: po dopuszczeniu form fleksyjnych
                    # i natywnych `zastosuj_reguly_fonetyczne` dostawałoby
                    # nazwę, dla której `wariant_po_id` zwraca pustkę — czyli
                    # akcent „nałożony" bez ani jednej reguły, w ciszy.
                    linia = zastosuj_reguly_fonetyczne(
                        linia, dopasowane_dane["nazwa"], jezyk_projektu
                    )
                nowe_fragmenty.append(linia)

    return "".join(nowe_fragmenty)


# =============================================================================
# Wyniki operacji (POCO przekazywane do GUI)
# =============================================================================

@dataclass
class WynikWczytania:
    """Rezultat :meth:`ProjektRezysera.wczytaj` – co i w jakiej ilości trafiło do pamięci.

    Od v17.6 osadza :class:`WynikRekoncyliacji` (``rekoncyliacja``) — wczytanie
    zawsze przepuszcza narrację przez rekoncyliację, a GUI potrzebuje jej trybu
    (calosc/snap/koncowka), użytego nagłówka i flag, by pokazać punkt odniesienia
    pamięci roboczej. Pole jest opcjonalne dla zgodności (None gdy nieustawione).
    """

    nazwa: str
    czy_historia: bool = False
    czy_streszczenie: bool = False
    czy_ksiega_swiata: bool = False
    liczba_znakow: int = 0
    saved_mode: str | None = None   # stabilne `id` trybu z `.mode` (np. "audiobook"); None=brak
    rekoncyliacja: "WynikRekoncyliacji | None" = None
    # v18.14: sufiks pliku Pamięci Długotrwałej rozstrzygnięty dla TEGO projektu
    # (GUI podaje w komunikacie rzeczywistą nazwę pliku — sufiksy są
    # lokalizowane, więc twardy napis `_streszczenie.txt` byłby nieprawdą).
    sufiks_pamieci: str = ""
    # v18.14: user anulował wybór pamięci przy kilku kandydatach — sesja jedzie
    # bez pamięci, a pliki na dysku zostały nietknięte.
    pamiec_odrzucona: bool = False


@dataclass
class WynikRekoncyliacji:
    """Rezultat rekoncyliacji narracji z dysku (v15.5; rdzeń
    :meth:`ProjektRezysera._zastosuj_rekoncyliacje`).

    Attributes:
        tryb:                   "calosc"   – cały `.txt` zmieścił się pod progiem,
                                              streszczenie skasowane (D1);
                                "snap"     – długa historia + streszczenie,
                                              końcówka zaczyna się od nagłówka;
                                "koncowka" – jak wyżej, ale końcówka zaczyna
                                              się w środku sekcji (od akapitu).
        skasowano_streszczenie: czy usunięto plik pamięci + meta (D1).
        liczba_znakow:          długość przywróconego `full_story`.
        naglowek_uzyty:         tekst nagłówka, od którego snapowano (lub None).
        sekcja_przekroczyla_limit: (v17.6) True gdy WYBRANY marker istniał, ale
                                tekst od niego nie mieści się w oknie i zostało
                                ostatnie :data:`UDZIAL_OGONA` okna. Sygnał dla GUI,
                                by JEDNORAZOWO o tym powiedzieć.
    """

    tryb: str
    skasowano_streszczenie: bool = False
    liczba_znakow: int = 0
    naglowek_uzyty: str | None = None
    sekcja_przekroczyla_limit: bool = False
    interaktywny: bool = False   # (v17.6) True gdy uruchomiono chooser (anchor był
                                 # nieaktualny) — GUI pokazuje wtedy punkt odniesienia.


@dataclass
class StatusPamieciModelu:
    """Stan wskaźnika pamięci modelu – dane dla GUI (komunikat składa GUI z i18n).

    Attributes:
        procent: 0–100, do ustawienia w ``wx.Gauge``.
        tokeny:  surowa liczba tokenów payloadu (GUI wstawia w lokalizowany
                 komunikat przez ``t("rezyser.pamiec_status_*", tokeny=…)``).
        poziom:  Jeden z ``POZIOM_*`` – GUI dobiera po nim kolor tekstu i klucz
                 treści. v17.9: pole ``komunikat`` USUNIĘTE (było hard-kodowanym
                 polskim wyświetlanym wprost przez `gui_rezyser` — przeciekał do
                 nie-polskiego usera).
        tokeny_ksiegi, procent_ksiegi: (19.24) ile z tego zajmuje Księga Świata.
        streszczenie_pomoze: (19.24) czy streszczenie fabuły zwolni co najmniej
                 :data:`MIN_ZYSK_STRESZCZENIA` okna. ``False`` przy pełnym oknie
                 znaczy, że miejsce zajmuje Księga.
    """

    procent: int
    tokeny: int
    poziom: str
    tokeny_ksiegi: int = 0
    procent_ksiegi: int = 0
    streszczenie_pomoze: bool = False


@dataclass
class SnapshotProjektu:
    """Niezmienny snapshot stanu – przekazywany do wątku tła AI (GIL-safe).

    Wątek nigdy nie dotyka bezpośrednio obiektu :class:`ProjektRezysera`;
    dostaje tylko ten snapshot i callbacki do GUI przez ``wx.CallAfter``.
    Dzięki temu równoczesne mutacje w wątku GUI nie wpływają na payload
    zapytania OpenAI, które jest już w locie.
    """

    nazwa: str
    full_story: str
    summary_text: str
    world_lore: str


def policz_tokeny_payloadu_snapshot(
    snapshot: SnapshotProjektu,
    model: str = ct.MODEL_DOMYSLNY_REZYSER,
) -> int:
    """Free-function wariant :meth:`ProjektRezysera.policz_tokeny_payloadu`.

    Bierze :class:`SnapshotProjektu` zamiast obiektu projektu — używany
    przez wątek tła (``rezyser_ai.wybierz_sufiks``), który ma dostęp tylko
    do snapshotu.
    """
    tresci = [snapshot.full_story]
    if snapshot.summary_text.strip():
        tresci.append(snapshot.summary_text)
    if snapshot.world_lore.strip():
        tresci.append(snapshot.world_lore)
    return ct.policz_tokeny_chat(tresci, model)


# =============================================================================
# Klasa główna: ProjektRezysera
# =============================================================================

class ProjektRezysera:
    """Stan projektu reżyserskiego + I/O dyskowe + zarządzanie strukturą.

    Instancja jest „właścicielem prawdy" o stanie aktualnie otwartego
    projektu. GUI przed każdą operacją I/O synchronizuje swoje kontrolki
    z atrybutami tej klasy (najlepiej przez setter lub bezpośrednie
    przypisanie), a po każdej mutacji z klasą odczytuje stan z powrotem.

    Nie nakłada ograniczeń na współbieżność: wątki w tle powinny
    pracować na :class:`SnapshotProjektu`, nie na żywej instancji.
    """

    def __init__(self, app_dir: str | None = None) -> None:
        # Katalog aplikacji – punkt odniesienia dla folderów skrypty/ i runtime/.
        # Domyślnie wyciąga się z lokalizacji tego modułu, ale dla testów
        # można wskazać dowolny katalog (np. tmp).
        self.app_dir: str = app_dir or sciezki.KATALOG_BAZOWY_STR

        # --- Stan fabuły ---
        self.full_story: str = ""        # bieżąca historia w pamięci
        self.summary_text: str = ""      # Pamięć Długotrwała (streszczenie)
        self.world_lore: str = ""        # Księga Świata – zasady i postacie

        # --- Liczniki struktury ---
        self.chapter_counter: int = 1    # następny numer Rozdziału (Audiobook)
        self.akt_counter: int = 1        # następny numer Aktu (Skrypt)
        self.scena_counter: int = 1      # następny numer Sceny (Skrypt)

        # --- Identyfikacja projektu ---
        self.nazwa_pliku: str = ""       # bez rozszerzenia, np. "kroniki_arkonii"
        self.last_response: str = ""     # ostatnia odpowiedź AI (diagnostyka)

        # --- Sufiks pliku Pamięci Długotrwałej (v18.13, kandydaci od v18.14) ---
        # Do v18.12 `_streszczenie` było hard-kodem w dwóch ścieżkach. Od v18.13
        # streszczenie powstaje jako POSTPRODUKCJA (`rola: pamiec_dlugotrwala`),
        # więc nazwę pliku deklaruje jej YAML — reżyser, który uzna, że w jego
        # projekcie plik ma się nazywać inaczej, zmienia `sufiks_pliku_wyniku`
        # i nic w kodzie.
        #
        # v18.14: sufiks JEST lokalizowany, więc jedna wartość już nie wystarcza.
        # `sufiksy_pamieci` to lista KANDYDATÓW wg priorytetu (sufiksy przepisów
        # z rolą pamięci + `_overview` + historyczny `_streszczenie`), po której
        # `_rozstrzygnij_pamiec` szuka pliku na dysku; `sufiks_streszczenia` to
        # wynik tego rozstrzygnięcia dla AKTUALNEGO projektu (i cel nowych
        # zapisów). Default z paczki `pl` (referencyjnej); GUI nadpisuje jedno
        # i drugie listą z paczki JĘZYKA PROJEKTU (`kod_jezyka` aktywnego
        # przepisu), nie języka interfejsu — plik pamięci należy do treści, nie
        # do tego, w jakim języku user ma dziś menu.
        self.sufiksy_pamieci: list[str] = pr.sufiksy_pamieci_dlugotrwalej()
        self.sufiks_streszczenia: str = self.sufiksy_pamieci[0]
        # v19.4.2: które z kandydatów są CELEM żywego narzędzia tej paczki.
        # Tylko pozostałe (plik z obcej paczki, `_overview`, historyczne
        # `_streszczenie`) wolno przemianować przy wczytaniu projektu — patrz
        # `_rozstrzygnij_pamiec`.
        self.sufiksy_narzedzi_pamieci: set[str] = set(pr.sufiksy_narzedzi_pamieci())

    def ustaw_kandydatow_pamieci(
        self,
        sufiksy: "list[str] | tuple[str, ...]",
        narzedzia: "list[str] | tuple[str, ...] | None" = None,
    ) -> None:
        """Podmienia listę kandydatów na plik Pamięci Długotrwałej (v18.14).

        Wołane przez GUI, gdy zmieni się rozstrzygnięcie języka projektu
        (``kod_jezyka`` przepisu — przy starcie z YAML-a, później po mikro-callu
        resolvera). Sufiks JUŻ rozstrzygnięty dla OTWARTEGO projektu zostaje
        nietknięty, dopóki jest wśród kandydatów: mid-sesyjna korekta języka nie
        ma prawa osierocić pliku, na którym reżyser właśnie pracuje. Nowe zapisy
        i tak celują w sufiks przepisu, który user kliknął, a kolejne wczytanie
        projektu przeliczy wszystko od nowa (razem z ewentualnym renamem).

        Gdy żaden projekt nie jest otwarty, nie ma czego chronić — wtedy sufiksem
        docelowym zostaje pierwszy kandydat nowej listy (inaczej default z paczki
        ``pl``, ustawiony w ``__init__``, przeżyłby przełączenie na inny język
        i pierwszy zapis poszedłby pod polską nazwę).

        Pusta lista jest ignorowana — bez kandydatów nie ma jak zbudować ścieżki.

        ``narzedzia`` (v19.4.2) to te sufiksy z listy, które są CELEM żywego
        przepisu z rolą pamięci (``pr.sufiksy_narzedzi_pamieci`` z tej samej
        listy postprodukcji). Pominięcie argumentu zostawia poprzedni zbiór —
        wywołujący, który zmienia kandydatów, powinien go podać razem z nimi,
        inaczej migracja przy wczytaniu projektu sądziłaby o nowej paczce po
        starej.
        """
        kandydaci = [s for s in sufiksy if s]
        if not kandydaci:
            return
        self.sufiksy_pamieci = kandydaci
        if narzedzia is not None:
            self.sufiksy_narzedzi_pamieci = {s for s in narzedzia if s}
        if not self.nazwa_pliku or self.sufiks_streszczenia not in kandydaci:
            self.sufiks_streszczenia = kandydaci[0]

    # ------------------------------------------------------------------
    # Ścieżki pomocnicze
    # ------------------------------------------------------------------
    def _sciezka_historii(self, nazwa: str) -> str:
        return os.path.join(self.app_dir, SKRYPTY_DIR, f"{nazwa}.txt")

    def _sciezka_streszczenia(self, nazwa: str, sufiks: str | None = None) -> str:
        # Sufiks z przepisu postprodukcji (v18.13) — patrz `sufiks_streszczenia`
        # w `__init__`. Argument `sufiks` służy shimowi migracyjnemu, który musi
        # zbudować ścieżkę STAREJ nazwy pliku.
        suf = self.sufiks_streszczenia if sufiks is None else sufiks
        return os.path.join(self.app_dir, SKRYPTY_DIR, f"{nazwa}{suf}.txt")

    def _sciezka_ksiegi(self, nazwa: str) -> str:
        return os.path.join(self.app_dir, SKRYPTY_DIR, f"{nazwa}.md")

    def _sciezka_mode(self, nazwa: str) -> str:
        # Plik .mode trzymany w runtime/skrypty/ – folder „runtime" na Windows
        # jest traktowany jako systemowy, więc niewidoczny dla zwykłych
        # użytkowników końcowych zainstalowanej aplikacji.
        return os.path.join(self.app_dir, RUNTIME_DIR, SKRYPTY_DIR, f"{nazwa}.mode")

    def _sciezka_brainstorm(self, nazwa: str) -> str:
        # v15.2: persystencja wyników Burzy (3 opcje + opcjonalne streszczenie).
        # Plik istnieje tylko między wygenerowaniem opcji a wysyłką prompta
        # produkcyjnego (Skrypt/Audiobook), wtedy jest kasowany. Dzięki temu
        # po wczytaniu projektu (np. nazajutrz) gracz wciąż widzi ostatnie
        # opcje wygenerowane przez Burzę — nie musi ich pamiętać.
        # Folder runtime/skrypty/ — ten sam co `.mode`, by jeden katalog
        # trzymał całą metadane projektu (DRY).
        return os.path.join(
            self.app_dir, RUNTIME_DIR, SKRYPTY_DIR, f"{nazwa}.brainstorm.json"
        )

    def _sciezka_streszczenie_meta(self, nazwa: str, sufiks: str | None = None) -> str:
        # v15.5: metadane streszczenia — ostatni nagłówek struktury wykryty
        # w momencie zapisu streszczenia. Anchor do rekoncyliacji końcówki
        # `.txt` po ręcznej edycji. runtime/skrypty/ (ukryte, gitignored) —
        # ten sam katalog co `.mode` / `.brainstorm.json`.
        # v18.13: nazwa podąża za sufiksem pliku streszczenia (para plik+meta
        # musi trzymać się razem, inaczej anchor osieroca się przy zmianie nazwy).
        suf = self.sufiks_streszczenia if sufiks is None else sufiks
        return os.path.join(
            self.app_dir, RUNTIME_DIR, SKRYPTY_DIR, f"{nazwa}{suf}_meta.json"
        )

    def _sciezka_obsada(self, nazwa: str) -> str:
        # v16.0: szkic obsady głosowej ElevenLabs (mapa postać→voice_id +
        # narrator). Trwały szkic — przeżywa reload i jest bazą dla dispatchera
        # mostu do ElevenLabs Studio. runtime/skrypty/ (ukryte, gitignored,
        # poza paczką release) — ten sam katalog co `.mode` / `.brainstorm.json`.
        return os.path.join(
            self.app_dir, RUNTIME_DIR, SKRYPTY_DIR, f"{nazwa}.obsada.json"
        )

    # ------------------------------------------------------------------
    # Wczytywanie
    # ------------------------------------------------------------------
    def wczytaj(
        self,
        nazwa: str,
        model: str = ct.MODEL_DOMYSLNY_REZYSER,
        wybor_markera: "Callable[[list[MarkerStruktury], str], int | None] | None" = None,
        wybor_pamieci: "Callable[[list[tuple[str, str]]], int | None] | None" = None,
    ) -> WynikWczytania:
        """Wczytuje projekt: historię / streszczenie / Księgę Świata / tryb .mode.

        Od v17.6 jest JEDYNYM wejściem wczytania/przeładowania z dysku — także
        „Przeładuj projekt z dysku" w GUI woła tę metodę (przelicza liczniki,
        podnosi Księgę/tryb/rekoncyliację jednym torem, eliminując desync
        liczników i meta streszczenia po ręcznej edycji `.txt`).

        Ustawia liczniki rozdziałów/aktów/scen na podstawie treści historii.

        v15.5: regułę Nieskończonej Pamięci („streszczenie → full_story=''")
        zastąpiła INTELIGENTNA REKONCYLIACJA (:meth:`_zastosuj_rekoncyliacje`):
          * cały `.txt` mieści się pod progiem ostrzegawczym (albo okno zapycha
            Księga Świata, a nie fabuła) → wczytujemy CAŁOŚĆ bez kompresji
            (nawet jeśli istnieje streszczenie — wtedy je kasujemy);
          * tekst przekracza próg i jest streszczenie → `full_story` to tylko
            KOŃCÓWKA `.txt` (ok. 30% okna, a zawsze co najmniej wszystko, czego
            streszczenie jeszcze nie objęło), streszczenie zostaje. To realnie domyka lukę „po wczytaniu z
            _streszczenie.txt AI głupiało bez kontekstu fabuły".

        Args:
            wybor_markera: (v17.6) opcjonalny callback wyboru punktu odniesienia
                pamięci roboczej, wołany TYLKO gdy historia za długa (wariant
                snap). Dostaje ``(markery, struktura)`` z :func:`wyliczy_markery`
                i zwraca wybrany ``offset`` lub ``None`` (anuluj → fallback
                budżetowy). Brak callbacku = sama końcówka (testy/headless).
            wybor_pamieci: (v18.14) opcjonalny callback wyboru pliku Pamięci
                Długotrwałej, wołany TYLKO gdy projekt ma na dysku KILKU
                kandydatów (sufiksy są lokalizowane — patrz
                :meth:`_rozstrzygnij_pamiec`). Dostaje ``[(sufiks, ścieżka), …]``
                w kolejności priorytetu i zwraca indeks lub ``None`` (anuluj →
                sesja bez pamięci). Brak callbacku = najwyższy priorytet.

        Raises:
            FileNotFoundError: gdy nie istnieje plik ``skrypty/<nazwa>.txt``.
        """
        sciezka = self._sciezka_historii(nazwa)
        if not os.path.exists(sciezka):
            raise FileNotFoundError(sciezka)

        with open(sciezka, "r", encoding="utf-8") as fh:
            content = fh.read()

        # v18.13/v18.14: nazwa pliku Pamięci Długotrwałej pochodzi z YAML-a i jest
        # lokalizowana, więc PRZED rekoncyliacją (która sprawdza obecność pliku)
        # trzeba rozstrzygnąć, który z kandydatów na dysku jest pamięcią tego
        # projektu — z ewentualnym renamem pod sufiks główny albo pytaniem
        # do usera przy kilku plikach (patrz `_rozstrzygnij_pamiec`).
        pamiec_odrzucona = self._rozstrzygnij_pamiec(nazwa, wybor_pamieci)

        # --- Liczniki: bierzemy maksimum znalezionych numerów i +1 ---
        chapter_nums = [
            int(m) for m in re.findall(wzorzec_naglowka("rozdzial"), content)
        ]
        akt_nums = [int(m) for m in re.findall(wzorzec_naglowka("akt"), content)]
        # Sceny liczymy tylko wewnątrz OSTATNIEGO aktu – numeracja
        # scen restartuje się z każdym aktem.
        ostatni_split = re.split(wzorzec_naglowka("akt_bez_numeru"), content)
        ostatni_frag = ostatni_split[-1] if ostatni_split else content
        scena_nums = [
            int(m) for m in re.findall(wzorzec_naglowka("scena"), ostatni_frag)
        ]

        self.chapter_counter = (max(chapter_nums) + 1) if chapter_nums else 1
        self.akt_counter = (max(akt_nums) + 1) if akt_nums else 1
        self.scena_counter = (max(scena_nums) + 1) if scena_nums else 1

        wynik = WynikWczytania(nazwa=nazwa)

        # --- Księga Świata (.md) ---
        sciezka_ksiegi = self._sciezka_ksiegi(nazwa)
        if os.path.exists(sciezka_ksiegi):
            try:
                with open(sciezka_ksiegi, "r", encoding="utf-8") as fh:
                    self.world_lore = fh.read()
                wynik.czy_ksiega_swiata = True
            except Exception:
                # Cichy fail – Księga nie jest krytyczna dla wczytania historii.
                pass

        # --- Tryb twórczy (.mode) ---
        # Czytany PRZED rekoncyliacją (v17.6): enumeracja markerów punktu
        # odniesienia musi znać strukturę (akty+sceny / rozdziały). Od v18.5
        # `.mode` trzyma stabilne `id` trybu — strukturę rozwiązujemy z przepisu.
        self.nazwa_pliku = nazwa
        wynik.saved_mode = self.wczytaj_tryb_tworczy(nazwa)
        struktura = pr.struktura_dla_id(wynik.saved_mode) if wynik.saved_mode else None

        # --- Inteligentna rekoncyliacja (v15.5) ---
        # nazwa_pliku MUSI być ustawiona przed rekoncyliacją — używa jej przez
        # `_wymagaj_nazwy` i ścieżkowe helpery.
        rek = self._zastosuj_rekoncyliacje(
            content, model, wybor_markera, struktura, pamiec_odrzucona,
        )
        wynik.rekoncyliacja    = rek
        wynik.czy_historia     = bool(self.full_story.strip())
        wynik.czy_streszczenie = bool(self.summary_text.strip())
        wynik.liczba_znakow    = len(self.full_story)
        wynik.sufiks_pamieci   = self.sufiks_streszczenia
        wynik.pamiec_odrzucona = pamiec_odrzucona
        return wynik

    # ------------------------------------------------------------------
    # Rekoncyliacja narracji z dysku (v15.5; rdzeń prywatny od v17.6)
    # ------------------------------------------------------------------
    def _zastosuj_rekoncyliacje(
        self,
        content: str,
        model: str = ct.MODEL_DOMYSLNY_REZYSER,
        wybor_markera: "Callable[[list[MarkerStruktury], str], int | None] | None" = None,
        struktura: str | None = None,
        pamiec_odrzucona: bool = False,
    ) -> WynikRekoncyliacji:
        """Czysta logika rekoncyliacji (oddzielona od I/O dla testowalności).

        Ustawia `self.full_story` (+ ewentualnie `self.summary_text`) na
        podstawie ``content`` (treść `.txt`) i obecności streszczenia. Zwraca
        :class:`WynikRekoncyliacji`. Wymaga ustawionej `nazwa_pliku`.

        ``pamiec_odrzucona`` (v18.14): user anulował wybór spośród kilku plików
        pamięci. Traktujemy to jak „nie ma pamięci" (nie czytamy pliku, nie
        używamy anchora, NICZEGO nie kasujemy — nie wiemy który plik miałby
        zniknąć), ale z jedną różnicą wobec projektu bez pamięci: gdy narracja
        nie mieści się pod progiem, nie wciągamy jej całej, tylko idziemy torem
        interaktywnym (ręczny punkt odniesienia → końcówka budżetowa). Reżyser
        świadomie zrezygnował z pamięci, więc daje mu to pracowalną końcówkę
        zamiast payloadu, który nie wejdzie w okno modelu.
        """
        self._wymagaj_nazwy()
        sciezka_strsz = self._sciezka_streszczenia(self.nazwa_pliku)
        # Pamięć czytamy PRZED decyzją: jej długość też liczy się do budżetu,
        # a plik nieczytelny nie może udawać pamięci, która zastąpi fabułę.
        pamiec = "" if pamiec_odrzucona else self.summary_text
        if not pamiec_odrzucona and not pamiec.strip() and os.path.exists(sciezka_strsz):
            try:
                with open(sciezka_strsz, "r", encoding="utf-8") as fh:
                    pamiec = fh.read()
            except (OSError, ValueError):
                pamiec = ""
        ma_streszczenie = bool(pamiec.strip())

        def _tokeny(tekst: str) -> int:
            return ct.policz_tokeny_chat([tekst], model) if tekst.strip() else 0

        tok_pamieci, tok_ksiegi = _tokeny(pamiec), _tokeny(self.world_lore)
        ciac = _trzeba_ciac(_tokeny(content), tok_pamieci, tok_ksiegi)

        # --- Wariant „całość": fabuła się mieści LUB nie ma czym jej zastąpić ---
        # Odrzucona pamięć (v18.14) NIE wpada tu przy długiej narracji — user wie,
        # że pamięć istnieje, i sam ją odłożył, więc dostaje tor interaktywny.
        if not ciac or not (ma_streszczenie or pamiec_odrzucona):
            self.full_story = content
            skasowano = False
            if ma_streszczenie:
                # D1: streszczenie zbędne (całość jest w pamięci) → skasuj plik+meta.
                skasowano = self._skasuj_streszczenie_i_meta()
            else:
                self.summary_text = ""
            return WynikRekoncyliacji(
                tryb="calosc",
                skasowano_streszczenie=skasowano,
                liczba_znakow=len(self.full_story),
            )

        # --- Wariant „końcówka": długa historia + istnieje streszczenie ---
        self.summary_text = pamiec
        limit_ogona = int(OKNO_KONTEKSTU_MAX * UDZIAL_OGONA)
        ogon = poczatek_ogona(content, limit_ogona, model)

        def _od(offset: int, **flagi: Any) -> WynikRekoncyliacji:
            self.full_story = content[offset:]
            pierwsza = (self.full_story.splitlines() or [""])[0].strip()
            naglowek = pierwsza if re.match(wzorzec_naglowka("linia"), pierwsza) else None
            return WynikRekoncyliacji(**{
                "tryb": "snap" if naglowek else "koncowka",
                "liczba_znakow": len(self.full_story),
                "naglowek_uzyty": naglowek, **flagi,
            })

        # Dokąd sięga streszczenie. Przy pamięci odrzuconej anchor nie ma prawa
        # działać — należy do pliku, którego user nie wybrał.
        meta = None if pamiec_odrzucona else self._wczytaj_streszczenie_meta()
        objete_do = offset_anchora(content, meta)
        if meta and not meta.get("marker_naglowek_tekst"):
            # Proza bez nagłówków. Meta sprzed próbek zna tylko długość.
            objete_do = koniec_objetego(content, meta)
            dlugosc = meta.get("dlugosc_full_story_przy_streszczeniu")
            probki = meta.get("probki_konca")
            if (objete_do is None
                    and isinstance(dlugosc, int) and 0 < dlugosc <= len(content)
                    and (not probki or content[:dlugosc].rstrip().endswith(probki[0][1]))):
                objete_do = dlugosc

        if objete_do is not None:
            # Między streszczeniem a końcówką nie ma prawa być luki: gdy od
            # streszczenia przybyło więcej niż ogon, wchodzi wszystko, co nowe
            # (przy progu alarmowym automat i tak zaraz to streści).
            return _od(min(objete_do, ogon))

        # Nie wiadomo, dokąd sięga streszczenie (reżyser przebudował nagłówki
        # albo napisał pamięć ręcznie) → pytamy, od czego zacząć (v17.6).
        if wybor_markera is not None:
            markery = wyliczy_markery(content, struktura or "rozdzialy")
            offset = wybor_markera(markery, struktura or "rozdzialy") if markery else None
            if offset is None:
                return _od(ogon, interaktywny=True)
            wybrane = _tokeny(content[offset:])
            if (wybrane > limit_ogona
                    and wybrane + tok_pamieci + tok_ksiegi
                    >= OKNO_KONTEKSTU_MAX * PROG_ALARM):
                naglowek = content[offset:].splitlines()[0].strip()
                return _od(ogon, tryb="koncowka", naglowek_uzyty=naglowek,
                           sekcja_przekroczyla_limit=True, interaktywny=True)
            return _od(offset, interaktywny=True)
        return _od(ogon)

    def zwolnij_pamiec_robocza(self, model: str = ct.MODEL_DOMYSLNY_REZYSER) -> bool:
        """Po świeżym streszczeniu zostawia w RAM samą końcówkę fabuły (19.24).

        Do 19.23 robiło to dopiero ponowne wczytanie, więc po automacie każda
        kolejna tura wysyłała pełną fabułę i dodatkowo jej streszczenie. Wołać
        TYLKO, gdy ``summary_text`` obejmuje cały plik projektu; to, co doszło
        w trakcie generowania, stoi na końcu, więc zostaje dosłownie.

        ``False`` = nie było po co ciąć (całość się mieści albo okno zajmuje
        Księga Świata). Plik ``.txt`` pozostaje nietknięty.
        """
        fabula, pamiec, ksiega = self._rozmiary(model)
        if not self.summary_text.strip() or not _trzeba_ciac(fabula, pamiec, ksiega):
            return False
        start = poczatek_ogona(
            self.full_story, int(OKNO_KONTEKSTU_MAX * UDZIAL_OGONA), model)
        self.full_story = self.full_story[start:]
        return start > 0

    def wejscie_pamieci_dlugotrwalej(
        self, content: str, nazwa: str | None = None, sufiks: str | None = None,
    ) -> tuple[str, str, str | None]:
        """Składniki wejścia postprodukcji ``rekoncyliacja`` — czytane z DYSKU.

        Zwraca ``(stare_streszczenie, fragment_narracji, uzyty_naglowek)``:

        * **stare_streszczenie** — treść ``skrypty/<nazwa><sufiks>.txt``, czyli
          dotychczasowa Pamięć Długotrwała (``""`` gdy pierwszy raz);
        * **fragment_narracji** — ``content`` od anchora z meta (:func:`wytnij_od_anchora`),
          czyli część fabuły powstała PO ostatnim streszczeniu; przy pierwszym
          streszczeniu (brak meta) — całość;
        * **uzyty_naglowek** — nagłówek, od którego cięliśmy (``None`` = całość).

        Źródłem jest dysk, nie RAM, bo postprodukcja z założenia działa na pliku
        projektu wskazanym w polu nazwy — tak samo jak tytuły rozdziałów czy
        raport całościowy. Dzięki temu narzędzie działa również dla projektu,
        którego reżyser nie wczytał do panelu.

        ``sufiks`` (v18.14): plik pamięci do scalenia. Domyślnie rozstrzygamy go
        po dysku dla PODANEJ nazwy (:meth:`rozstrzygnij_sufiks_pamieci`), a nie
        po stanie otwartego projektu — inaczej narzędzie odpalone na projekcie
        wskazanym samą nazwą scalałoby pamięć innego projektu.
        """
        nazwa = nazwa or self.nazwa_pliku
        suf = sufiks or self.rozstrzygnij_sufiks_pamieci(nazwa)
        stare = ""
        sciezka_strsz = self._sciezka_streszczenia(nazwa, suf)
        if os.path.exists(sciezka_strsz):
            try:
                with open(sciezka_strsz, "r", encoding="utf-8") as fh:
                    stare = fh.read().strip()
            except (OSError, ValueError):
                # Nieczytelne streszczenie (uprawnienia / zły kodek) NIE blokuje
                # narzędzia — degradujemy do streszczenia całości od zera.
                stare = ""

        meta = self._wczytaj_streszczenie_meta(nazwa, suf)
        # Anchor ma sens tylko razem ze streszczeniem: bez niego wszystko przed
        # nagłówkiem przepadłoby bez śladu (nie jest nigdzie skompresowane).
        fragment, uzyty = wytnij_od_anchora(content, meta if stare else None)
        return stare, fragment, uzyty

    def znajdz_pliki_pamieci(self, nazwa: str) -> list[tuple[str, str]]:
        """Kandydaci Pamięci Długotrwałej OBECNI na dysku (v18.14).

        Zwraca ``[(sufiks, ścieżka), …]`` w kolejności priorytetu z
        :attr:`sufiksy_pamieci` (sufiksy przepisów z rolą pamięci → ``_overview``
        → historyczny ``_streszczenie``). Pusta lista = projekt nie ma pamięci.

        Publiczna, bo z tej samej listy korzysta postprodukcja operująca na
        projekcie nieotwartym w panelu (patrz :meth:`rozstrzygnij_sufiks_pamieci`).
        """
        znalezione: list[tuple[str, str]] = []
        for suf in self.sufiksy_pamieci:
            sciezka = self._sciezka_streszczenia(nazwa, suf)
            if os.path.exists(sciezka):
                znalezione.append((suf, sciezka))
        return znalezione

    def rozstrzygnij_sufiks_pamieci(self, nazwa: str) -> str:
        """Sufiks pamięci dla projektu ``nazwa`` — BEZ pytania usera (v18.14).

        Pierwszy kandydat obecny na dysku, a gdy nie ma żadnego — sufiks główny.
        Wariant dla kodu, który nie ma komu zadać pytania: wątek postprodukcji
        i budowa wejścia rekoncyliacji dla projektu wskazanego samą nazwą
        (dialog wyboru pojawia się WYŁĄCZNIE przy wczytywaniu projektu do panelu,
        w wątku GUI). Deterministyczny: przy dwóch plikach bierze ten
        o wyższym priorytecie, więc nie „skacze" między wywołaniami.
        """
        znalezione = self.znajdz_pliki_pamieci(nazwa)
        return znalezione[0][0] if znalezione else self.sufiksy_pamieci[0]

    def _rozstrzygnij_pamiec(
        self,
        nazwa: str,
        wybor_pamieci: "Callable[[list[tuple[str, str]]], int | None] | None" = None,
    ) -> bool:
        """Ustala plik Pamięci Długotrwałej projektu. Zwraca ``True`` = ODRZUCONA.

        Sufiksy są od v18.14 lokalizowane, więc jeden projekt może mieć na dysku
        kilku kandydatów (reżyser przełączył język interfejsu; paczka ma dwa
        narzędzia z rolą pamięci — „pod siebie" i „pod AI"; plik przyszedł
        z innej maszyny). Reguły:

        * **brak kandydatów** → sufiks główny jako cel przyszłych zapisów;
        * **dokładnie jeden** → to jest pamięć projektu; jeśli leży pod sufiksem
          OBCYM (nie należącym do żadnego narzędzia tej paczki), a pod głównym
          nic nie ma — przenosimy parę plik + meta (v18.13 obiecywała to tylko
          dla historycznego ``_streszczenie``; od v18.14 działa dla dowolnego
          obcego sufiksu, bo każdy język ma własny). Nieudany rename → adopcja
          W MIEJSCU. **Sufiks, który JEST celem drugiego narzędzia pamięci tej
          paczki (v19.4.2), zostaje na miejscu:** paczka ma prawo mieć osobną
          pamięć „pod siebie" i „pod AI", a rename kasowałby to rozróżnienie po
          jednym wczytaniu projektu — plik świadomie zapisany drugim narzędziem
          wracałby pod nazwę pierwszego;
        * **kilku** → NIE zgadujemy i NIE zmieniamy nazw: pytamy usera
          (``wybor_pamieci``); brak callbacku (testy/headless) → najwyższy
          priorytet.

        Anulowanie wyboru = świadoma rezygnacja z pamięci na tę sesję: pliki
        zostają na dysku nietknięte (nie wiemy, który miał zniknąć, więc D1 też
        ma prawa do nich nie mieć), a rekoncyliacja jedzie torem „bez pamięci".

        ``summary_text`` zerujemy zawsze — to stan POPRZEDNIEGO projektu, a od
        v18.14 pamięć wchodzi do RAM wyłącznie z rozstrzygniętego pliku. Bez tego
        wczytanie długiego projektu bez pamięci podkładało pod niego streszczenie
        poprzednio otwartego (widoczne w polu „Pamięć Długotrwała").
        """
        self.summary_text = ""
        glowny = self.sufiksy_pamieci[0]
        znalezione = self.znajdz_pliki_pamieci(nazwa)

        if not znalezione:
            self.sufiks_streszczenia = glowny
            return False

        if len(znalezione) == 1:
            suf = znalezione[0][0]
            obcy = suf not in self.sufiksy_narzedzi_pamieci
            if suf != glowny and obcy and self._przenies_pamiec(nazwa, suf, glowny):
                suf = glowny
            self.sufiks_streszczenia = suf
            return False

        if wybor_pamieci is None:
            self.sufiks_streszczenia = znalezione[0][0]
            return False

        idx = wybor_pamieci(znalezione)
        if idx is None or not 0 <= idx < len(znalezione):
            # Odrzucenie: ścieżki celują w sufiks główny (spójność przyszłego
            # zapisu), ale rekoncyliacja dostanie sygnał „bez pamięci", a D1
            # niczego nie skasuje.
            self.sufiks_streszczenia = glowny
            return True

        self.sufiks_streszczenia = znalezione[idx][0]
        return False

    def _przenies_pamiec(self, nazwa: str, stary: str, nowy: str) -> bool:
        """Rename pary plik + meta Pamięci Długotrwałej. ``True`` = przeniesiono.

        Bez tego pamięć zapisana pod sufiksem innej paczki zostawałaby przy tej
        nazwie na zawsze, a każde kolejne narzędzie pisałoby obok — projekt miałby
        dwie „pamięci" i rekoncyliację opartą na losowej z nich.

        Nie nadpisujemy: gdy pod ``nowy`` już coś leży, mamy dwóch kandydatów,
        a o tym decyduje user (:meth:`_rozstrzygnij_pamiec` nie woła nas wtedy).
        Meta jedzie razem z plikiem, bo anchor rekoncyliacji jest parą do treści;
        gdy przeniesie się sam ``.txt`` (meta zablokowana), pamięć nadal działa —
        anchor zdegraduje się do wyboru punktu odniesienia.

        Cichy fail przy błędzie I/O (read-only nośnik, plik otwarty w Notatniku) —
        wzorzec migracji z v15.2.3 / v17.4.
        """
        if not stary or not nowy or stary == nowy:
            return False
        if os.path.exists(self._sciezka_streszczenia(nazwa, nowy)):
            return False

        przeniesiono_tresc = False
        # Flaga „to plik treści" jawnie w krotce — porównanie `buduj is
        # self._sciezka_streszczenia` byłoby zawsze False (każdy dostęp do metody
        # instancji tworzy nowy obiekt bound method).
        for buduj, czy_tresc in (
            (self._sciezka_streszczenia, True),
            (self._sciezka_streszczenie_meta, False),
        ):
            sciezka_stara = buduj(nazwa, stary)
            sciezka_nowa = buduj(nazwa, nowy)
            if not os.path.exists(sciezka_stara) or os.path.exists(sciezka_nowa):
                continue
            try:
                os.makedirs(os.path.dirname(sciezka_nowa), exist_ok=True)
                os.rename(sciezka_stara, sciezka_nowa)
                if czy_tresc:
                    przeniesiono_tresc = True
            except OSError:
                pass
        return przeniesiono_tresc

    def _skasuj_streszczenie_i_meta(self) -> bool:
        """D1: usuwa ROZSTRZYGNIĘTY plik pamięci + jego meta i zeruje
        `summary_text`. Zwraca True jeśli skasowano przynajmniej jeden plik.

        Kasuje wyłącznie parę wskazaną przez `sufiks_streszczenia` — ewentualne
        pliki pamięci pod innymi sufiksami (druga pamięć „pod siebie", pozostałość
        po innym języku) zostają: nie my je stworzyliśmy i nie my decydujemy
        o ich losie."""
        skasowano = False
        for sciezka in (
            self._sciezka_streszczenia(self.nazwa_pliku),
            self._sciezka_streszczenie_meta(self.nazwa_pliku),
        ):
            if os.path.exists(sciezka):
                try:
                    os.remove(sciezka)
                    skasowano = True
                except OSError:
                    pass
        self.summary_text = ""
        return skasowano

    def _wczytaj_streszczenie_meta(
        self, nazwa: str | None = None, sufiks: str | None = None,
    ) -> dict[str, Any] | None:
        """Wczytuje meta streszczenia lub None (brak / błąd parsowania).

        ``nazwa`` (v18.13) pozwala odczytać meta projektu, który nie jest
        załadowany — postprodukcja Pamięci Długotrwałej operuje na pliku z dysku
        wskazanym w polu nazwy, dokładnie jak pozostałe narzędzia postprodukcji.
        ``sufiks`` (v18.14) trzyma meta w parze z konkretnym plikiem pamięci
        (kandydatów może być kilku).
        """
        sciezka = self._sciezka_streszczenie_meta(nazwa or self.nazwa_pliku, sufiks)
        if not os.path.exists(sciezka):
            return None
        try:
            with open(sciezka, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) else None

    def _zapisz_streszczenie_meta(
        self, content: str, nazwa: str | None = None,
        sufiks: str | None = None,
    ) -> None:
        """Zapisuje meta JSON (anchor): dokąd sięga właśnie zapisane streszczenie.

        ``content`` to PEŁNA treść pliku projektu, z której powstało, nie
        ``full_story`` — ta po wczytaniu bywa samą końcówką, więc ciąg nagłówków
        nie zgadzałby się z plikiem.

        **Pusty anchor = brak przyrostowości, nie utrata.** Projekt bez ani
        jednego nagłówka struktury streszcza się za każdym razem w całości
        (:func:`wytnij_od_anchora`); payload rośnie z długością, ale nic nie ginie.
        ``marker_typ``/``marker_numer`` są tylko informacyjne.
        """
        cel = nazwa or self.nazwa_pliku
        naglowki = [txt for _, txt in _znajdz_naglowki(content)]
        if naglowki:
            marker_typ, marker_numer = _rozbij_naglowek(naglowki[-1])
        else:
            marker_typ, marker_numer = "brak", None
        meta = {
            "marker_typ": marker_typ,
            "marker_numer": marker_numer,
            "marker_naglowek_tekst": naglowki[-1] if naglowki else "",
            "naglowki_do_markera": naglowki,
            "dlugosc_full_story_przy_streszczeniu": len(content),
            "probki_konca": _probki_konca(content),
        }
        sciezka = self._sciezka_streszczenie_meta(cel, sufiks)
        os.makedirs(os.path.dirname(sciezka), exist_ok=True)
        with open(sciezka, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        _dev_log_runtime(sciezka)

    # ------------------------------------------------------------------
    # Zapis na dysk
    # ------------------------------------------------------------------
    def zapisz_ksiege_swiata(self, tresc: str) -> str:
        """Zapisuje Księgę Świata do pliku ``skrypty/<nazwa>.md``. Zwraca ścieżkę.

        Aktualizuje także ``self.world_lore``, by atrybut pozostawał spójny
        z plikiem na dysku.

        Raises:
            ValueError: gdy nie ustawiono jeszcze ``nazwa_pliku``.
            OSError:    problem z zapisem na dysk.
        """
        self._wymagaj_nazwy()
        skrypty = os.path.join(self.app_dir, SKRYPTY_DIR)
        os.makedirs(skrypty, exist_ok=True)
        sciezka = self._sciezka_ksiegi(self.nazwa_pliku)
        with open(sciezka, "w", encoding="utf-8") as fh:
            fh.write(tresc)
        self.world_lore = tresc
        return sciezka

    def zapisz_streszczenie(
        self,
        tresc: str,
        nazwa: str | None = None,
        content: str | None = None,
        sufiks: str | None = None,
    ) -> str:
        """Zapisuje Pamięć Długotrwałą do ``skrypty/<nazwa><sufiks>.txt``.

        Args:
            tresc:   Treść streszczenia.
            nazwa:   (v18.13) Nazwa projektu — postprodukcja Pamięci Długotrwałej
                     bierze ją z pola GUI i może dotyczyć projektu, który nie jest
                     wczytany do panelu (wzorzec :meth:`zapisz_obsada`). Wtedy NIE
                     dotykamy ``summary_text``, bo w RAM siedzi inny projekt.
            content: (v18.13) Pełna treść pliku projektu, z której powstało
                     streszczenie — patrz :meth:`_zapisz_streszczenie_meta`.
                     ``None`` (19.24) = tekst poprawiony albo napisany ręcznie:
                     nie wiemy, że objął coś nowego, więc anchor zostaje tam,
                     gdzie był, a bez poprzedniej pamięci nie powstaje wcale.
                     Do 19.23 poprawka literówki przesuwała go na koniec pliku
                     i następne streszczenie pomijało wszystko pomiędzy.
            sufiks:  (v18.14) Sufiks pliku wyniku. GUI podaje sufiks przepisu,
                     który user kliknął — to on rządzi nazwą pliku, bo paczka może
                     mieć kilka narzędzi pamięci (każde ze swoim plikiem). Bez
                     jawnej wartości: sufiks rozstrzygnięty dla otwartego projektu,
                     a dla obcej nazwy — rozstrzygnięty po dysku dla NIEJ.
        """
        cel = nazwa or self.nazwa_pliku
        if not cel:
            raise ValueError(
                "ProjektRezysera: zapis streszczenia wymaga nazwy projektu."
            )
        if sufiks:
            suf = sufiks
        elif cel == self.nazwa_pliku:
            suf = self.sufiks_streszczenia
        else:
            suf = self.rozstrzygnij_sufiks_pamieci(cel)
        skrypty = os.path.join(self.app_dir, SKRYPTY_DIR)
        os.makedirs(skrypty, exist_ok=True)
        sciezka = self._sciezka_streszczenia(cel, suf)
        poprzednia = ""
        if content is None and os.path.exists(sciezka):
            try:
                with open(sciezka, "r", encoding="utf-8") as fh:
                    poprzednia = fh.read()
            except (OSError, ValueError):
                poprzednia = ""
        with open(sciezka, "w", encoding="utf-8") as fh:
            fh.write(tresc)
        # Stan w RAM synchronizujemy TYLKO gdy zapis dotyczy otwartego projektu —
        # inaczej pole „Pamięć" pokazywałoby streszczenie cudzej historii.
        if cel == self.nazwa_pliku:
            self.summary_text = tresc
            # v18.14: świeżo zapisany plik JEST od teraz pamięcią projektu —
            # rekoncyliacja i D1 muszą celować w niego, a nie w plik sprzed
            # zapisu (inaczej narzędzie o innym sufiksie pisałoby „obok").
            self.sufiks_streszczenia = suf
        # Niekrytyczne: bez meta następne streszczenie obejmie całość, a wczytanie
        # długiego projektu zapyta o punkt odniesienia.
        try:
            if content is not None:
                self._zapisz_streszczenie_meta(content, nazwa=cel, sufiks=suf)
            elif _napisana_od_zera(poprzednia, tresc):
                # Stara meta (także osierocona po skasowanym pliku) nie opisuje
                # nowego tekstu: nie wiadomo, dokąd sięga.
                os.remove(self._sciezka_streszczenie_meta(cel, suf))
        except OSError:
            pass
        return sciezka

    def dopisz_do_pliku_historii(self, content: str, mode: str = "a") -> None:
        """Dopisuje/nadpisuje plik ``skrypty/<nazwa>.txt``.

        Args:
            content: Tekst do zapisania.
            mode:    ``"a"`` (append, domyślnie) lub ``"w"`` (nadpisz).
                     ``"w"`` używane jest przy wstawianiu Prologu – pozwala
                     mieć pewność, że plik zaczyna się czysto, bez artefaktów
                     z poprzednich sesji.

        Nie modyfikuje ``self.full_story`` – to operacja „czystego I/O".
        Do synchronizacji pamięci z dyskiem służy :meth:`dopisz_odpowiedz_ai`.
        """
        self._wymagaj_nazwy()
        skrypty = os.path.join(self.app_dir, SKRYPTY_DIR)
        os.makedirs(skrypty, exist_ok=True)
        sciezka = self._sciezka_historii(self.nazwa_pliku)
        with open(sciezka, mode, encoding="utf-8") as fh:
            fh.write(content)

    def zapisz_tryb_tworczy(
        self, id_trybu: str, zapis_do_pliku: bool = True, nazwa: str | None = None,
    ) -> None:
        """Zapisuje stabilne ``id`` trybu twórczego do pliku ``.mode`` (cichy fail).

        Od v18.5 ``.mode`` trzyma ``id`` przepisu (np. ``"audiobook"``), nie
        pozycyjny int — dzięki czemu reorder ``kolejnosc`` w RadioBox nie
        przestawia znaczeń, a stary projekt zawsze wraca do właściwego trybu.

        Args:
            id_trybu:       stabilne ``id`` przepisu (``PrzepisRezysera.id``).
            zapis_do_pliku: ``True`` tylko dla trybów produkcyjnych (zapisujących
                            ``.txt``). Tryby bez zapisu (np. Burza, planowanie)
                            są ulotne — NIE utrwalamy ich w metadanych.
            nazwa:          Opcjonalne nadpisanie nazwy projektu.
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa or not id_trybu or not zapis_do_pliku:
            return
        meta_dir = os.path.join(self.app_dir, RUNTIME_DIR, SKRYPTY_DIR)
        os.makedirs(meta_dir, exist_ok=True)
        sciezka = self._sciezka_mode(nazwa)
        try:
            with open(sciezka, "w", encoding="utf-8") as fh:
                fh.write(str(id_trybu))
            _dev_log_runtime(sciezka)
        except Exception:
            # Metadata trybu to quality-of-life, a nie coś, bez czego
            # aplikacja nie działa – milczymy w razie awarii.
            pass

    def wczytaj_tryb_tworczy(self, nazwa: str | None = None) -> str | None:
        """Odczytuje stabilne ``id`` trybu twórczego z pliku ``.mode``.

        Back-compat: pliki sprzed v18.5 trzymały pozycyjny int — mapujemy
        ``"1"`` → ``"skrypt"``, ``"2"`` → ``"audiobook"`` (stare zapisane
        projekty wracają do właściwego trybu).

        Returns:
            ``id`` trybu (np. ``"audiobook"``) gdy plik istnieje i jest niepusty,
            ``None`` w każdym innym przypadku (brak pliku, błąd odczytu, itd.).
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa:
            return None
        sciezka = self._sciezka_mode(nazwa)
        if not os.path.exists(sciezka):
            return None
        try:
            with open(sciezka, "r", encoding="utf-8") as fh:
                val = fh.read().strip()
        except Exception:
            return None
        if not val:
            return None
        return {"1": "skrypt", "2": "audiobook"}.get(val, val)

    # ------------------------------------------------------------------
    # Persystencja wyników Burzy (v15.2)
    # ------------------------------------------------------------------
    # Cel: po wczytaniu projektu (np. nazajutrz) gracz wciąż widzi ostatnie
    # opcje wygenerowane przez Burzę — nie musi ich pamiętać. Plik
    # `runtime/skrypty/<nazwa>.brainstorm.json` istnieje TYLKO między
    # wygenerowaniem Burzy a wysyłką prompta produkcyjnego (Skrypt/Audiobook)
    # — wtedy GUI woła `usun_brainstorm()` przed wywołaniem produkcyjnego
    # AI, bo opcje z Burzy stały się nieaktualne (gracz „skonsumował" je
    # przy pisaniu sceny).
    #
    # Argumenty są prymitywami (list[dict], str) — żeby uniknąć cyklicznej
    # zależności core_rezyser ↔ rezyser_ai. GUI/silnik konwertują dataclassy
    # OpcjaBurzy z `rezyser_ai` do/z prymitywów przed/po I/O.

    def zapisz_brainstorm(
        self,
        opcje: list[dict[str, str]],
    ) -> str:
        """Zapisuje wynik Burzy do `runtime/skrypty/<nazwa>.brainstorm.json`.

        Args:
            opcje: Lista dictów ``{"tytul", "opis", "cel_sceny"}``.
                   GUI tworzy je z :class:`rezyser_ai.OpcjaBurzy`
                   przez ``dataclasses.asdict`` lub ręczne mapowanie.

        v19.3: parametr ``streszczenie`` usunięty razem z kluczem JSON
        (uzasadnienie → `rezyser_ai.SCHEMA_BURZA`). Pliki zapisane wcześniej
        wczytują się dalej — :meth:`wczytaj_brainstorm` czyta wyłącznie
        ``opcje`` i nadmiarowy klucz ignoruje.

        Zwraca ścieżkę zapisanego pliku. Nadpisuje plik (overwrite, jak
        `.mode`) — każda nowa Burza zastępuje poprzednią; do historii
        Burz nie wracamy, bo gracz wybrał JEDNĄ ścieżkę dalej.
        """
        self._wymagaj_nazwy()
        meta_dir = os.path.join(self.app_dir, RUNTIME_DIR, SKRYPTY_DIR)
        os.makedirs(meta_dir, exist_ok=True)
        sciezka = self._sciezka_brainstorm(self.nazwa_pliku)

        # Filtr: tylko dictów ze wszystkimi 3 wymaganymi polami. Halucynacja
        # po stronie wywołującego (np. brak `cel_sceny`) nie powinna zapisać
        # niezdatnego do użytku rekordu na dysk.
        opcje_clean = [
            {"tytul": str(o.get("tytul", "")),
             "opis": str(o.get("opis", "")),
             "cel_sceny": str(o.get("cel_sceny", ""))}
            for o in (opcje or [])
            if o.get("tytul") and o.get("cel_sceny")
        ]
        payload = {
            "wersja": 1,
            "opcje": opcje_clean,
        }
        import json  # noqa: PLC0415  (lazy — używane tylko przy I/O brainstorm)
        with open(sciezka, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        _dev_log_runtime(sciezka)
        return sciezka

    def wczytaj_brainstorm(
        self,
        nazwa: str | None = None,
    ) -> dict[str, Any] | None:
        """Wczytuje plik `runtime/skrypty/<nazwa>.brainstorm.json`.

        Returns:
            Dict ``{"opcje": [...]}`` gdy plik istnieje i parsuje się jako
            JSON. ``None`` gdy brak pliku, błąd parsowania, albo `opcje`
            puste (uznajemy za niezdatny do GUI). Klucze spoza ``opcje``
            (m.in. ``streszczenie`` z plików do v19.2) są ignorowane.

        GUI wywołuje to po :meth:`wczytaj` żeby odbudować przyciski opcji
        — bez wymagania od gracza ponownej Burzy. Po sukcesie produkcyjnym
        (Skrypt/Audiobook) GUI woła :meth:`usun_brainstorm`.
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa:
            return None
        sciezka = self._sciezka_brainstorm(nazwa)
        if not os.path.exists(sciezka):
            return None
        try:
            import json  # noqa: PLC0415
            with open(sciezka, "r", encoding="utf-8") as fh:
                dane = json.load(fh)
        except Exception:
            return None

        opcje = dane.get("opcje") or []
        if not opcje:
            return None
        return {"opcje": list(opcje)}

    def usun_brainstorm(self, nazwa: str | None = None) -> None:
        """Usuwa plik brainstorm (cichy fail jeśli nie istnieje).

        Wołane przez GUI tuż przed wysłaniem prompta produkcyjnego
        (Skrypt/Audiobook) — opcje z Burzy „zużyły się" przy pisaniu sceny
        i nie powinny być proponowane jako wybór w następnej turze.
        Wołane też przy starcie nowej Burzy (świeży plik nadpisze stary,
        ale jawne `os.remove` przed `os.makedirs` zapobiega race-condition
        gdyby gracz przerwał wysyłkę przed zapisem).
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa:
            return
        sciezka = self._sciezka_brainstorm(nazwa)
        try:
            os.remove(sciezka)
        except FileNotFoundError:
            pass
        except Exception:
            # Jak `.mode` — metadata, cichy fail.
            pass

    # ------------------------------------------------------------------
    # Obsada głosowa ElevenLabs (v16.0) — szkic postać→voice_id + narrator
    # ------------------------------------------------------------------
    def zapisz_obsada(self, glosy: dict[str, str], nazwa: str | None = None) -> str:
        """Zapisuje szkic obsady do `runtime/skrypty/<nazwa>.obsada.json`.

        Args:
            glosy: mapa ``{nazwa_postaci_lower: voice_id, "__narrator__": voice_id}``.
                   Szkic MOŻE być niekompletny (puste/brakujące wpisy) — komplet
                   waliduje dopiero dispatcher przed budową projektu. Puste
                   wartości są odfiltrowywane (zapisujemy tylko realne ID).
            nazwa: opcjonalna nazwa projektu. Postprodukcja bierze nazwę wprost
                   z pola GUI (sztuka z dysku), więc nie wymaga załadowanego
                   projektu. Gdy None — używa ``self.nazwa_pliku``.

        Zwraca ścieżkę zapisanego pliku. Nadpisuje (overwrite, jak brainstorm).
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa:
            raise ValueError("Brak nazwy projektu — nie mogę zapisać obsady.")
        meta_dir = os.path.join(self.app_dir, RUNTIME_DIR, SKRYPTY_DIR)
        os.makedirs(meta_dir, exist_ok=True)
        sciezka = self._sciezka_obsada(nazwa)

        glosy_clean = {
            str(k): str(v).strip()
            for k, v in (glosy or {}).items()
            if k and str(v).strip()
        }
        payload = {"wersja": 1, "glosy": glosy_clean}
        import json  # noqa: PLC0415  (lazy — tylko przy I/O obsady)
        with open(sciezka, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        _dev_log_runtime(sciezka)
        return sciezka

    def wczytaj_obsada(self, nazwa: str | None = None) -> dict[str, str]:
        """Wczytuje szkic obsady. Zwraca mapę ``{nazwa: voice_id}`` (pustą gdy brak).

        Brak pliku / błąd parsowania / zła struktura → pusty dict (feature
        opcjonalny, nigdy nie wywraca panelu). Pre-fill okienka obsady i baza
        dla dispatchera.
        """
        nazwa = nazwa or self.nazwa_pliku
        if not nazwa:
            return {}
        sciezka = self._sciezka_obsada(nazwa)
        if not os.path.exists(sciezka):
            return {}
        try:
            import json  # noqa: PLC0415
            with open(sciezka, "r", encoding="utf-8") as fh:
                dane = json.load(fh)
        except Exception:
            return {}
        glosy = dane.get("glosy") if isinstance(dane, dict) else None
        if not isinstance(glosy, dict):
            return {}
        return {str(k): str(v) for k, v in glosy.items() if k and str(v).strip()}

    # ------------------------------------------------------------------
    # Zarządzanie strukturą (Prolog/Epilog/Rozdział/Akt/Scena)
    # ------------------------------------------------------------------
    # Każda z tych metod wykonuje TRZY operacje atomowo:
    #   1. Dopisuje nagłówek do ``self.full_story``.
    #   2. Dopisuje ten sam nagłówek do pliku na dysku.
    #   3. (poza Prologiem/Epilogiem) Inkrementuje odpowiedni licznik.
    # Zwracają tekst wstawionego nagłówka – GUI używa go do komunikatu
    # „Wstawiono: …".
    # ------------------------------------------------------------------

    def _doklej_blok(self, blok: str) -> None:
        """Dopisuje blok do ``full_story`` i do pliku, pilnując pustych linii.

        Separator wyliczany z końcówki historii: pierwszy blok idzie bez
        prefiksu, każdy następny poprzedza DOKŁADNIE jedna pusta linia — także
        wtedy, gdy plik pochodzi z wcześniejszej wersji i ma na końcu ciąg
        pustych linii (wtedy nie dokładamy nic, ale i nic nie usuwamy: cudzej
        treści nie przepisujemy pod nowy kanon bez wiedzy użytkownika).
        Każdy blok kończy się jednym złamaniem wiersza, więc plik nie ma ani
        pustej linii na końcu, ani „sklejonych" bloków.
        """
        blok = znormalizuj_blok(blok)
        if not blok:
            return
        ogon = self.full_story
        if not ogon:
            do_zapisu = f"{blok}\n"
        else:
            juz_ma = len(ogon) - len(ogon.rstrip("\n"))
            do_zapisu = "\n" * max(0, 2 - juz_ma) + f"{blok}\n"
        self.full_story = ogon + do_zapisu
        self.dopisz_do_pliku_historii(do_zapisu)

    def wstaw_prolog(self, *, naglowek: str = "Prolog") -> str:
        """Wstawia nagłówek prologu na początek nowej historii.

        Raises:
            FileExistsError: plik projektu zawiera już tekst.
        """
        self._wymagaj_nazwy()
        # GUI dopuszcza Prolog przy pustej historii W PAMIĘCI, a wpisana nazwa
        # niewczytanego projektu też ją daje. Do 19.23 kasowało to bez pytania
        # całą powieść z dysku.
        sciezka = os.path.join(self.app_dir, SKRYPTY_DIR, f"{self.nazwa_pliku}.txt")
        if os.path.exists(sciezka):
            with open(sciezka, "r", encoding="utf-8", errors="replace") as fh:
                if fh.read().strip():
                    raise FileExistsError(sciezka)
        self.full_story = ""
        self.dopisz_do_pliku_historii("", mode="w")
        self._doklej_blok(naglowek)
        return naglowek

    def wstaw_epilog(self, *, naglowek: str = "Epilog") -> str:
        """Wstawia nagłówek epilogu na koniec historii. Po nim dalszy zapis jest blokowany."""
        self._wymagaj_nazwy()
        self._doklej_blok(naglowek)
        return naglowek

    def wstaw_rozdzial(self, *, naglowek_bazowy: str = "Rozdział") -> str:
        """Wstawia nagłówek kolejnego rozdziału (Audiobook) i inkrementuje licznik."""
        self._wymagaj_nazwy()
        naglowek = f"{naglowek_bazowy} {self.chapter_counter}"
        self.chapter_counter += 1
        self._doklej_blok(naglowek)
        return naglowek

    def wstaw_akt(
        self,
        *,
        naglowek_akt: str = "Akt",
        naglowek_scena: str = "Scena",
    ) -> tuple[str, str]:
        """Wstawia nagłówek aktu + automatycznie sceny 1 (tryb Skrypt).

        Inkrementuje licznik aktów i ustawia licznik scen na 2 (bo Scena 1
        właśnie została wstawiona). Zwraca krotkę ``(akt, scena)``
        – dla GUI do komunikatu zwrotnego.
        """
        self._wymagaj_nazwy()
        akt = f"{naglowek_akt} {self.akt_counter}"
        scena = f"{naglowek_scena} 1"
        self.akt_counter += 1
        self.scena_counter = 2
        # Dwa osobne bloki, żeby akt i scena były rozdzielone tą samą jedną
        # pustą linią co wszystko inne (wcześniej: własna obwódka `\n\n`).
        self._doklej_blok(akt)
        self._doklej_blok(scena)
        return akt, scena

    def wstaw_scena(self, *, naglowek_bazowy: str = "Scena") -> str:
        """Wstawia kolejny nagłówek sceny w bieżącym Akcie."""
        self._wymagaj_nazwy()
        scena = f"{naglowek_bazowy} {self.scena_counter}"
        self.scena_counter += 1
        self._doklej_blok(scena)
        return scena

    # ------------------------------------------------------------------
    # Mutacje pamięci (bez bezpośredniego zapisu na dysk)
    # ------------------------------------------------------------------
    def dopisz_odpowiedz_ai(self, tekst: str) -> None:
        """Dopisuje odpowiedź AI do ``full_story`` + pliku. Używane po generacji.

        Składa to, co GUI robiło w dwóch krokach (dopisz do full_story +
        wywołaj self._dopisz_do_pliku). Ustawia także ``last_response``
        dla celów diagnostycznych.
        """
        self._wymagaj_nazwy()
        self.last_response = tekst
        self._doklej_blok(tekst)

    def twardy_reset(self) -> None:
        """Całkowicie zapomina o projekcie. Pliki na dysku zostają nietknięte."""
        self.full_story = ""
        self.summary_text = ""
        self.world_lore = ""
        self.chapter_counter = 1
        self.akt_counter = 1
        self.scena_counter = 1
        self.nazwa_pliku = ""
        self.last_response = ""

    # ------------------------------------------------------------------
    # Właściwości pochodne (używane przez _refresh_ui_state w GUI)
    # ------------------------------------------------------------------

    @property
    def pamiec_zajeta(self) -> bool:
        """True gdy w RAM jest już historia lub streszczenie (blokuje zmianę projektu)."""
        return bool(self.full_story.strip() or self.summary_text.strip())

    def _naglowki_typu(self, typ: str) -> list[int]:
        """Offsety LINII, które są czystym nagłówkiem danego typu.

        v19.3 — LICZY SIĘ LINIA, NIE SŁOWO W PROZIE. Trzy właściwości niżej
        pytały o to `re.search`iem po CAŁYM tekście: dopóki wzorzec był ręcznym
        `\\bprolog\\b`, w obcych paczkach po prostu nie trafiał. Po przejściu na
        słowa z paczek alternatywa zna „epilogue"/„epílogo"/„Эпилог"…, więc
        zdanie „She read the epilogue and closed the book." ustawiłoby
        `epilog_ma_tresc`, a `gui_rezyser._refresh_ui_state` wyłączyłby przycisk
        „Wyślij" NA STAŁE i bez komunikatu (zmierzone w audycie na 8 z 9
        paczek). Nagłówek to linia złożona WYŁĄCZNIE z nagłówka — dokładnie to,
        co rozstrzyga `_znajdz_naglowki` + `_rozbij_naglowek`.

        Drugi zysk jest wydajnościowy: te właściwości wiszą na `EVT_TEXT` pola
        Instrukcji (`_refresh_ui_state` czyta je przy każdym naciśnięciu
        klawisza), a `re.search` długą alternatywą po całej historii kosztował
        na 1 MB ~71 ms. Skan po liniach pada na pierwszym znaku linii prozy.
        """
        return [
            offset
            for offset, tekst in _znajdz_naglowki(self.full_story)
            if _rozbij_naglowek(tekst)[0] == typ
        ]

    @property
    def ma_prolog(self) -> bool:
        """True gdy pamięć zawiera LINIĘ-nagłówek Prolog (gdziekolwiek)."""
        return bool(self._naglowki_typu("prolog"))

    @property
    def ma_epilog(self) -> bool:
        """True gdy pamięć zawiera LINIĘ-nagłówek Epilog."""
        return bool(self._naglowki_typu("epilog"))

    @property
    def epilog_ma_tresc(self) -> bool:
        """True gdy po Epilogu jest już jakaś treść (historia zamknięta).

        Używane przez GUI do blokady dalszego generowania fragmentów
        po zakończeniu historii. Bierzemy PIERWSZY nagłówek epilogu (jak dawne
        `re.search`) i patrzymy, czy po jego LINII zostało cokolwiek nie-białe.
        """
        offsety = self._naglowki_typu("epilog")
        if not offsety:
            return False
        po_naglowku = self.full_story[offsety[0]:]
        nowa_linia = po_naglowku.find("\n")
        reszta = po_naglowku[nowa_linia + 1:] if nowa_linia != -1 else ""
        return bool(reszta.strip())

    @property
    def ostatnia_linia_to_naglowek(self) -> bool:
        """True gdy ostatnia niepusta linia jest czystym nagłówkiem (bez treści).

        Blokuje wstawianie kolejnego nagłówka – np. Akt po Akcie bez
        żadnej sceny między nimi, albo Scena po Scena. W GUI steruje
        ``Enable`` przycisków Rozdział / Akt / Scena / Epilog.
        """
        for linia in reversed(self.full_story.splitlines()):
            if linia.strip():
                return bool(re.match(wzorzec_naglowka("linia"), linia.strip()))
        return False

    # ------------------------------------------------------------------
    # Status pamięci modelu
    # ------------------------------------------------------------------
    def policz_tokeny_payloadu(
        self,
        model: str = ct.MODEL_DOMYSLNY_REZYSER,
    ) -> int:
        """Liczy tokeny payloadu, jaki poszedłby w kolejnym wywołaniu API.

        Sumuje pola wiadomości chat (``full_story`` + ``summary_text`` +
        ``world_lore``) bez pełnego prompta systemowego — ten różni się
        per tryb (Burza/Skrypt/Audiobook) i nie jest dostępny na poziomie
        ``ProjektRezysera`` (przepisy żyją w `prompty_rezyser`). Wynik
        jest dolnym oszacowaniem: prompt systemowy + user_text dodadzą
        zwykle 2–4k tokenów (mniej niż 3% okna 128k), więc gauge GUI
        zostaje wystarczająco dokładny do auto-alarmu.
        """
        return policz_tokeny_payloadu_snapshot(self.snapshot(), model)

    def _rozmiary(self, model: str = ct.MODEL_DOMYSLNY_REZYSER) -> tuple[int, int, int]:
        """Tokeny ``(fabuła, streszczenie, Księga)``; suma + 2 = cały payload."""
        def _licz(tekst: str) -> int:
            return ct.policz_tokeny_chat([tekst], model) - ct.NAGLOWEK_RESPONSE

        return (
            _licz(self.full_story),
            _licz(self.summary_text) if self.summary_text.strip() else 0,
            _licz(self.world_lore) if self.world_lore.strip() else 0,
        )

    def status_pamieci_modelu(self) -> StatusPamieciModelu:
        """Zwraca gotowy do wyświetlenia status pamięci modelu.

        GUI używa tego do aktualizacji ``wx.Gauge`` + pola statusu.
        Kolor (zielony/pomarańczowy/czerwony) GUI wybiera na podstawie
        pola ``poziom``.
        """
        # v17.9: tylko dane (procent/tokeny/poziom) — lokalizowany komunikat
        # składa GUI (`gui_rezyser._aktualizuj_pamiec_modelu`) z i18n. Koniec
        # hard-kodowanego polskiego przeciekającego do nie-polskiego usera.
        if not self.full_story and not self.summary_text and not self.world_lore:
            return StatusPamieciModelu(procent=0, tokeny=0, poziom=POZIOM_CZYSTA)

        fabula, pamiec, ksiega = self._rozmiary()
        tokeny = fabula + pamiec + ksiega + ct.NAGLOWEK_RESPONSE
        udzial = tokeny / OKNO_KONTEKSTU_MAX
        if udzial >= PROG_ALARM:
            poziom = POZIOM_ALARM
        elif udzial >= PROG_OSTRZEZENIE:
            poziom = POZIOM_OSTRZEZENIE
        else:
            poziom = POZIOM_OK
        po_streszczeniu = OKNO_KONTEKSTU_MAX * UDZIAL_OGONA + SZACUNEK_STRESZCZENIA
        return StatusPamieciModelu(
            procent=min(int(udzial * 100), 100), tokeny=tokeny, poziom=poziom,
            tokeny_ksiegi=ksiega,
            procent_ksiegi=int(ksiega / OKNO_KONTEKSTU_MAX * 100),
            streszczenie_pomoze=(
                fabula + pamiec - po_streszczeniu
                >= OKNO_KONTEKSTU_MAX * MIN_ZYSK_STRESZCZENIA),
        )

    # ------------------------------------------------------------------
    # Snapshot dla wątku tła
    # ------------------------------------------------------------------
    def snapshot(self) -> SnapshotProjektu:
        """Zwraca niezmienny obraz stanu – do przekazania do wątku AI.

        Wątek tła NIE powinien widzieć samej instancji :class:`ProjektRezysera`,
        bo GUI może w międzyczasie ją zmienić (np. użytkownik kliknął
        „Wyczyść bieżącą"). Snapshot jest tanim `dataclass` i zamraża
        stan w momencie wywołania.
        """
        return SnapshotProjektu(
            nazwa=self.nazwa_pliku,
            full_story=self.full_story,
            summary_text=self.summary_text,
            world_lore=self.world_lore,
        )

    # ------------------------------------------------------------------
    # Wewnętrzne: walidacja obecności nazwy projektu
    # ------------------------------------------------------------------
    def _wymagaj_nazwy(self) -> None:
        """Rzuca ``ValueError`` gdy operacja I/O wywołana bez nazwy projektu."""
        if not self.nazwa_pliku:
            raise ValueError(
                "ProjektRezysera: operacja wymaga ustawionej nazwa_pliku "
                "(ustaw self.nazwa_pliku lub najpierw wywołaj wczytaj())."
            )
