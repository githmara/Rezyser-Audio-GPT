"""
rezyser_ai.py – Warstwa Anthropic Claude dla modułu Reżyser Audio GPT.

Wydzielone z ``gui_rezyser.py`` w refaktorze wersji 13.0 — analogicznie
do ``tlumacz_ai.py`` dla Poligloty. Moduł NIE zależy od wxPython; GUI woła
go z wątku tła (``threading.Thread``) i dostaje wyniki przez callbacki
lub zwracane ``@dataclass``-y. Dzięki temu:

* Można testować logikę bez mockowania wx (użyj mock-klienta Anthropic).
* Można podmienić warstwę GUI na cokolwiek innego (web, CLI, REST API)
  bez dotykania promptów i logiki przetwarzania.

Zakres odpowiedzialności:

    * Budowa payloadu Messages API (prompt systemowy w parametrze ``system=``
      + sufiks kontekstowy + klauzula odrzucenia + kontekst pamięci złożony
      w wiadomość ``user`` — Anthropic wymaga pierwszej wiadomości ``user``).
    * Wybór sufiksu kontekstowego (``startowy``/``kontynuacja``/``alarm``)
      na podstawie stanu pamięci.
    * Wywołanie Claude (Messages API) z timeoutem (domyślnie 120 s dla
      generowania, 60 s dla tytułów) — przez ``klient.with_options(timeout=...)``.
    * Detekcja odrzucenia modelu przez uniwersalny tag
      :data:`przepisy_rezysera.TAG_ODRZUCENIA_AI`.
    * Post-processing fonetyczny (:func:`core_rezyser.zastosuj_akcenty_uniwersalne`)
      dla trybów z ``stosuj_akcenty_fonetyczne: true``.
    * Postprodukcja: iteracja po rozdziałach (``zakres: per_rozdzial``,
      np. tytuły) lub jeden call z całym plikiem (``zakres: calosc``, v18.12).

Publiczne API:

    import rezyser_ai as rai

    # Generowanie kolejnego fragmentu historii:
    wynik = rai.generuj_fragment(
        klient=anthropic_client,
        przepis=przepis_rezysera,       # PrzepisRezysera
        snapshot=proj.snapshot(),        # SnapshotProjektu
        user_text="Napisz scenę w tawernie.",
        timeout=120.0,
    )
    if wynik.odrzucone:
        # AI odmówiło – nie zapisujemy do pliku historii
        pokaz_blad("AI odrzuciło prompt.")

    # Nadawanie tytułów rozdziałom:
    wynik_tyt = rai.nadaj_tytuly_rozdzialom(
        klient=anthropic_client,
        przepis_tytuly=przepis_postprod_tytuly,
        pelny_tekst=open("skrypty/projekt.txt").read(),
        on_postep=cb_postep,
    )
    if wynik_tyt.przerwano_bledem:
        ...

Komunikacja z GUI z wątku tła: GUI przekazuje callbacki zawinięte w
``wx.CallAfter``. Przykład:

    def _cb_postep(msg, pct):
        wx.CallAfter(self._update_postep, msg, pct)

Moduł ``anthropic`` importujemy leniwie – to samo podejście co w
``tlumacz_ai.py``: pozwala uruchamiać testy jednostkowe bez instalowania
SDK, gdy test używa mock-klienta.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

import jsonschema

import core_elevenlabs as ce
import core_llm as cl
import core_poliglota as cp
import core_rezyser as cr
import i18n
import przepisy_rezysera as pr
from bledy_ai import BladDlugosciOdpowiedzi, BladStrukturyJSON


def _dev_log(msg: str) -> None:
    """Strażowany print diagnostyczny (jak `core_rezyser._dev_log_runtime`) —
    w paczce release `sys.stdout` bywa None, goły print mógłby ubić apkę."""
    try:
        if sys.stdout is not None:
            print(f"[rezyser_ai] {msg}")
    except Exception:  # noqa: BLE001 — log dev nigdy nie ubija apki
        pass

# Warstwę API LLM (budowa klienta + wywołanie + normalizacja błędów) trzyma
# `core_llm` — moduł SDK-agnostyczny (Anthropic albo OpenAI-compat). Tutaj
# wołamy wyłącznie `cl.wywolaj_llm(...)` i łapiemy `cl.BladLimituLLM`; SDK
# konkretnego providera nie jest tu importowane.


# =============================================================================
# Typy wynikowe
# =============================================================================

PostepCallback = Callable[[str, int], None]   # (komunikat, procent 0-100)


@dataclass
class WynikGeneracji:
    """Zbiorczy rezultat :func:`generuj_fragment`.

    Attributes:
        tekst_odpowiedzi:  Surowy tekst z modelu PO post-processingu:
                           aplikacja akcentów fonetycznych (w Skrypcie).
                           Gdy ``odrzucone``
                           jest ``True`` — zawiera surową odpowiedź
                           modelu (głównie sam tag, ewentualnie z
                           fragmentami, jeśli model go nie posłuchał).
        odrzucone:         True, jeśli model zwrócił
                           :data:`przepisy_rezysera.TAG_ODRZUCENIA_AI`.
                           W tym wypadku GUI NIE powinno zapisywać tekstu
                           do pliku historii.
        uzyty_sufiks:      Diagnostyczne – nazwa sufiksu, który został
                           doklejony do prompt_systemowy (``"alarm"``,
                           ``"startowy"`` itd.), lub ``None`` gdy żaden.
        ostrzezenie:       Niepusty tekst miękkiego ostrzeżenia dla reżysera,
                           gdy odpowiedź urwała się na ``max_tokens`` i NIE
                           udało się jej domknąć mikro-callem (sprawa #1).
                           GUI pokazuje go po zapisie — zapis i tak przechodzi
                           (tekst jest zachowany w obecnej postaci). Pusty =
                           wszystko OK (brak ucięcia albo domknięte czysto).
    """

    tekst_odpowiedzi: str
    odrzucone: bool = False
    uzyty_sufiks: str | None = None
    ostrzezenie: str = ""


@dataclass
class WynikTytulowania:
    """Zbiorczy rezultat :func:`nadaj_tytuly_rozdzialom`.

    Attributes:
        tytuly:           Lista stringów w formacie ``"Rozdział N: Tytuł"``.
                          Zawiera częściowe wyniki nawet gdy iteracja
                          została przerwana błędem.
        przerwano_bledem: True, jeśli iteracja nie dobiegła końca
                          (RateLimitError, timeout, inny wyjątek).
        blad:             Ludzka wersja błędu do pokazania użytkownikowi.
    """

    tytuly: list[str] = field(default_factory=list)
    przerwano_bledem: bool = False
    blad: str = ""


@dataclass
class WynikPostprodukcjiCalosc:
    """Zbiorczy rezultat :func:`wykonaj_postprodukcje_calosc` (v18.12).

    Attributes:
        tekst:            Wynik modelu (np. raport). Pusty gdy ``odrzucone``
                          lub ``przerwano_bledem``.
        odrzucone:        True, gdy model odpowiedział tagiem
                          :data:`przepisy_rezysera.TAG_ODRZUCENIA_AI` —
                          wynik NIE nadaje się do zapisu/prezentacji.
        przerwano_bledem: True przy typowanym błędzie warstwy LLM
                          (rate-limit / timeout / pusta odpowiedź) oraz przy
                          uciętej Pamięci Długotrwałej (19.24; ``tekst`` niesie
                          wtedy to, co powstało, ale nie wolno go zapisać). Inne
                          wyjątki propagują do siatki bezpieczeństwa GUI.
        blad:             Ludzka (i18n) wersja błędu do pokazania userowi.
        ostrzezenie:      Niepusty tekst miękkiego ostrzeżenia, gdy wynik
                          urwał się na ``max_tokens`` — wynik i tak jest
                          użyteczny (konwencja `generuj_fragment`: nie
                          blokujemy, ostrzegamy).
    """

    tekst: str = ""
    odrzucone: bool = False
    przerwano_bledem: bool = False
    blad: str = ""
    ostrzezenie: str = ""


# =============================================================================
# Burza Mózgów (v15.2): strukturyzowane JSON wyjście + przyciski opcji
# =============================================================================
# Do v15.1 tryb Burza zwracał plain text w formacie „OPCJA 1: ... [Krótki tytuł]
# / opis / blok kodu z [CEL SCENY], [Reżyserze: ...], [DYREKTYWA]: ..." — całość
# wpisaną przez LLM. Skutki uboczne:
# - LLM regularnie ignorował zakaz „nie wymyślaj instrukcji o uwagach od
#   reżysera" i halucynował własne zwroty ([Reżyserze, rozważ kątem...]),
#   przez co kontrakt na wpinanie się tych linijek do GUI był zawodny.
# - Parsowanie tego pseudo-formatu w GUI wymagałoby regexa nad treścią
#   LLM-a (kruche), więc nie było zrobione i gracz musiał przeklejać.
#
# v15.2: LLM zwraca STRUKTURYZOWANY JSON z 3 opcjami; każda zawiera
# `cel_sceny` (treść celowa, którą LLM wymyślił). Linijki `[Reżyserze: ...]` i
# `[DYREKTYWA]: ...` doklejane są W PYTHONIE z lokalizowanej stałej w
# `dictionaries/<jezyk>/rezyser/tryb_burza.yaml::doklejka_celu_sceny` — Python
# kontroluje treść tych instrukcji deterministycznie, LLM nie ma jak ich zepsuć.
# GUI po wynikach generacji buduje przyciski 1/2/3; klik wstawia pełny szkic
# prompta do pola Instrukcji (gracz dopisuje swoje uwagi reżyserskie).
# -----------------------------------------------------------------------------

SCHEMA_BURZA: dict[str, Any] = {
    "type": "object",
    "required": ["opcje"],
    "additionalProperties": False,
    # v19.3: klucz `streszczenie` USUNIĘTY. Był opcjonalnym polem schematu,
    # o którym prompt Burzy nie mówi ani słowa (sufiksy `streszczenie`/`alarm`
    # zniknęły w v18.13, a streszczenie robi postprodukcja `postprod_streszczenie`).
    # Do refaktoru na structured outputs (v18.23) był nieszkodliwym martwym
    # kodem — model po prostu go nie wypełniał. Po refaktorze gałąź tury
    # (`core_llm.schemat_z_dyskryminatorem`) mówi modelowi „fill in ALL fields
    # of this branch", więc pole BEZ instrukcji promptowej jest wypełniane
    # znaczeniem wymyślonym przez model. Zmierzone na projekcie użytkownika
    # (`helsinki_story.brainstorm.json`, 9/2026): model wpisywał tam wspólne
    # TŁO TRZECH OPCJI, czyli zapowiedź przyszłych zdarzeń — a pole GUI
    # zapraszało do skopiowania tego do Pamięci Długotrwałej, której zadaniem
    # jest streszczać PRZESZŁOŚĆ. Reguła ogólna: pole opcjonalne w schemacie
    # structured outputs nie jest martwym kodem, dopóki nie zniknie ze schematu.
    "properties": {
        "opcje": {
            "type": "array",
            "minItems": 1,   # liberalnie — yaml mówi 3, ale halucynacja 2 nie powinna blokować GUI
            "maxItems": 5,
            "items": {
                "type": "object",
                "required": ["tytul", "opis", "cel_sceny"],
                "additionalProperties": False,
                "properties": {
                    # Krótki tytuł opcji (max ~80 znaków). Wyświetlany na
                    # przycisku w GUI: „1. {tytul}".
                    "tytul":     {"type": "string", "minLength": 1, "maxLength": 200},
                    # Logiczny opis tego co się stanie w opcji (1-3 zdania).
                    # Trafia jako podpowiedź / tooltip + nad polem instrukcji
                    # gdy gracz wybierze opcję.
                    "opis":      {"type": "string", "minLength": 1},
                    # Konkretna treść do wpisania jako [CEL SCENY]: w polu
                    # Instrukcji. Powinna być GŁĘBSZA niż `opis` — szczegół
                    # akcji/dialogu, który LLM proponuje. To jest jedyna treść
                    # twórcza od LLM trafiająca do pola gracza.
                    "cel_sceny": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}


# Schemat wysyłany do API (v18.23): kanoniczny `SCHEMA_BURZA` okrojony do podzbioru
# structured outputs + gałąź odmowy pod dyskryminatorem `typ`. Budowany RAZ, przy
# imporcie — kompilacja schematu po stronie API jest cache'owana bajtowo (24 h),
# więc schemat nie może się różnić między wywołaniami.
SCHEMA_BURZA_API: dict[str, Any] = cl.schemat_z_dyskryminatorem(
    SCHEMA_BURZA, pr.TAG_ODRZUCENIA_AI,
)


@dataclass
class OpcjaBurzy:
    """Pojedyncza opcja wygenerowana przez Burzę.

    Attributes:
        tytul:     Krótki tytuł (do przycisku „1. {tytul}" w GUI).
        opis:      Logiczny opis co się stanie (do tooltipa / nagłówka).
        cel_sceny: Konkretny szkic celu sceny — to jedyna treść LLM-a
                   trafiająca do pola Instrukcji po kliknięciu opcji.
    """
    tytul:     str
    opis:      str
    cel_sceny: str


@dataclass
class WynikBurzy:
    """Wynik :func:`generuj_burze` — strukturyzowana odpowiedź Burzy.

    Attributes:
        opcje:             Lista 1-5 :class:`OpcjaBurzy` (yaml wymaga 3,
                           ale schemę zostawiamy liberalną — halucynacja
                           2 nie powinna blokować GUI).
        odrzucone:         True jeśli LLM zwrócił sam tag ``[ODRZUCENIE_AI]``
                           zamiast JSON-a (klauzula odmowy zadziałała).
        uzyty_sufiks:      Diagnostyczne — nazwa sufiksu doklejonego do
                           prompt_systemowy (``"optymalizacja"``/``None``).
        surowy_json:       Sucha odpowiedź modelu (do logu / debugowania).

    v19.3: pole ``streszczenie`` usunięte razem z kluczem schematu
    (patrz komentarz przy :data:`SCHEMA_BURZA`).
    """
    opcje:        list[OpcjaBurzy] = field(default_factory=list)
    odrzucone:    bool = False
    uzyty_sufiks: str | None = None
    surowy_json:  str = ""


# =============================================================================
# Wybór sufiksu kontekstowego (reguły sterujące z YAML-a)
# =============================================================================

def wybierz_sufiks(
    przepis: pr.PrzepisRezysera,
    snapshot: cr.SnapshotProjektu,
) -> str | None:
    """Zwraca nazwę sufiksu do doklejenia, lub ``None`` gdy żaden.

    Reguły (odziedziczone po logice ``_wyslij_worker`` z gui_rezyser.py,
    ale teraz opartej o flagi z YAML-a):

        * **Tryb planowania** (``zapis_do_pliku: false``, np. Burza Mózgów):
            - pamięć ``>= PROG_OSTRZEZENIE`` → doklejamy ``"alarm"``
              (kontekst „pamięć się kończy" dla przepisu, który go definiuje);
            - w przeciwnym razie (pamięć jest pojemna) → ``None``
              (brak sufiksu; dawny „optymalizacja" zniesiony — był szumem,
              instruował AI o czymś, czego i tak domyślnie nie robi).

        * **Tryby zapisu** (``zapis_do_pliku: true``, np. Skrypt):
            - gdy przepis ma zdefiniowane OBA sufiksy ``startowy``
              i ``kontynuacja``:
                * historia pusta LUB bez tagów ``[...]`` → ``"startowy"``,
                * w przeciwnym razie → ``"kontynuacja"``.
            - gdy przepis ma tylko jeden albo żaden → ``None`` (audiobook).

    Sufiks jest brany tylko gdy RZECZYWIŚCIE istnieje w ``przepis.sufiksy``
    – lingwista może w YAML-u usunąć dany sufiks, co skutecznie wyłączy
    odpowiednie zachowanie silnika (np. wyłączyć alarm dla Burzy = zawsze
    bez sufiksu).

    v19.3: gałąź ``"streszczenie"`` (sufiks po słowie wyzwalającym w trybie
    planowania) USUNIĘTA. Jej jedynym celem było wymuszenie tagu
    ``<STRESZCZENIE>``, którego silnik już nie odczytuje — zostałby prompt
    każący modelowi napisać coś, czego nikt nie odbiera, a w Burzy dodatkowo
    kolidujący ze schematem JSON. ``slowa_wyzwalajace.streszczenie`` żyje
    dalej i ma innego konsumenta: w trybach ZAPISU GUI odrzuca takie
    wysłanie, żeby streszczenie nie nadpisało historii.
    """
    # --- Tryb planowania (Burza) ---
    if not przepis.zapis_do_pliku:
        # v15.1: pamięć liczymy w tokenach przez `core_tokeny` (był len-w-znakach).
        tokeny  = cr.policz_tokeny_payloadu_snapshot(snapshot)
        udzial  = tokeny / cr.OKNO_KONTEKSTU_MAX
        if udzial >= cr.PROG_OSTRZEZENIE:
            if "alarm" in przepis.sufiksy:
                return "alarm"
        return None

    # --- Tryby zapisu (Skrypt / Audiobook) ---
    if "startowy" in przepis.sufiksy and "kontynuacja" in przepis.sufiksy:
        # Uznajemy historię za "pustą" jeśli pusta LUB bez żadnych tagów
        # [Postać:] – bo sam Prolog bez dialogu nie ustawia jeszcze
        # kontekstu dla audio-ekspozycji w Skrypcie.
        if (not snapshot.full_story.strip()) or ("[" not in snapshot.full_story):
            return "startowy"
        return "kontynuacja"

    return None


# =============================================================================
# Budowa payloadu Anthropic (Claude) + wywołanie Messages API
# =============================================================================

# Maks. tokenów wyjścia trybów narracyjnych Claude (audiobook/skrypt/burza).
# Ceiling, nie target — pod progiem non-streaming SDK (brak ryzyka HTTP-timeoutu).
MAX_TOKENS_NARRACJA = 16000

# Maks. tokenów wyjścia postprodukcji: od v18.12 per przepis z YAML
# (`max_tokens_wyjscia`, defaulty 256/8000 per `zakres` nadaje loader
# `przepisy_rezysera`). Anthropic wymaga jawnego `max_tokens` (w OpenAI był
# domyślny). Mikro-call ISO ma własny, mały ceiling (16). Dawna stała
# MAX_TOKENS_TYTUL=256 zniesiona — wartość mieszka w loaderze jako
# `MAX_TOKENS_PER_ROZDZIAL_DOMYSLNE`.

# Maks. tokenów mikro-callu domykającego urwane zdanie (sprawa #1). Jedno zdanie
# to kilkadziesiąt–kilkaset znaków; 300 z zapasem. Osobny, mały ceiling — domknięcie
# nie ma prawa znów spuchnąć do rozmiarów narracji (inaczej samo by się ucięło).
MAX_TOKENS_DOMKNIECIE = 300

# Granica długości urwanego ogona zdania, powyżej której rezygnujemy z
# automatycznego domknięcia (detekcja granicy zdania najpewniej zawiodła —
# „zdanie" na 2000+ znaków to artefakt). Lepiej miękko ostrzec reżysera niż
# przepisywać mikro-callem wielką partię tekstu (ryzyko parafrazy/utraty treści).
MAX_ZNAKOW_URWANEGO_ZDANIA = 2000

# O tyle znaków domknięte zdanie może być dłuższe od urwanego ogona. Do 19.23
# pilnował tego sam limit 300 tokenów (~1200 znaków); od 19.24 dochodzi do niego
# zapas na myślenie, więc bez tej granicy zamiast końcówki zdania mógłby wejść
# do pliku cały dopisany akapit.
MAX_ZNAKOW_DOPISANYCH = 1200


def _wywolaj_claude(
    klient:   Any,
    przepis:  pr.PrzepisRezysera,
    system:   str,
    messages: list[dict],
    timeout:  float,
    segmenty: list[dict] | None = None,
    wymusz_json: bool = False,
    schema_json: dict | None = None,
    slad: list[dict] | None = None,
) -> tuple[str, str | None]:
    """Wywołuje warstwę LLM (proza/JSON) → (tekst, stop_reason).

    Myślenie, effort i zapas tokenów ustala ``core_llm`` (jednakowo dla całego
    runtime'u). ``temperature`` z przepisu czytają już tylko endpointy spoza
    Anthropic. Timeout per-wywołanie przez
    ``with_options`` (SDK Anthropic nie przyjmuje ``timeout=`` na ``messages.create``).

    ``segmenty`` (role pre-v18 dla ``openai_compat``) przekazujemy bez zmian — na
    Anthropic są ignorowane, więc nazwa „Claude" w sygnaturze jest historyczna.
    """
    return cl.wywolaj_llm(
        klient,
        model=przepis.model,
        system=system,
        messages=messages,
        max_tokens=MAX_TOKENS_NARRACJA,
        temperature=przepis.temperatura,
        timeout=timeout,
        segmenty=segmenty,
        wymusz_json=wymusz_json,
        schema_json=schema_json,
        slad=slad,
    )


def buduj_payload(
    przepis: pr.PrzepisRezysera,
    snapshot: cr.SnapshotProjektu,
    user_text: str,
) -> tuple[str, list[dict], list[dict], str | None]:
    """Buduje ``(system_prompt, messages, segmenty, sufiks)`` dla warstwy LLM.

    Anthropic rozdziela prompt systemowy (parametr ``system=``) od ``messages``
    i wymaga, by PIERWSZA wiadomość miała ``role=user``. Kontekst poprzednich
    wydarzeń (streszczenie + dotychczasowa fabuła) składamy w JEDNĄ wiadomość
    ``user`` razem z instrukcją (``messages``) — to jest payload Anthropic, filar
    jakości, bez zmian. Kotwice (``[STRESZCZENIE...]``, ``[OBECNA FABUŁA]:``)
    zostają w treści dosłownie, więc referencje z ``tryb_burza.yaml`` działają.

    RÓWNOLEGLE budujemy ``segmenty`` z PRAWDZIWYMI rolami (streszczenie + fabuła →
    ``assistant``, instrukcja → ``user``) — czyta je wyłącznie gałąź ``openai_compat``
    w :func:`core_llm.wywolaj_llm`, przywracając rozdział ról sprzed v18 (kontekst
    jako wypowiedź modelu) na cudzych endpointach. Anthropic ``segmenty`` ignoruje.

    Returns:
        Krotka ``(system_prompt, messages, segmenty, nazwa_sufiksu)``. Czwarta
        wartość jest diagnostyczna i trafia do :class:`WynikGeneracji.uzyty_sufiks`.
    """
    sufiks_nazwa = wybierz_sufiks(przepis, snapshot)

    system_prompt = pr.buduj_pelny_prompt_systemowy(
        przepis,
        world_context=snapshot.world_lore,
        sufiks_nazwa=sufiks_nazwa,
    )

    # Wrappery kontekstu (tagi-kotwice) z `rezyser/baza.yaml` (v17.10). 1:1 we
    # wszystkich językach — `tryb_burza.yaml` referuje [OBECNA FABUŁA] dosłownie,
    # więc kotwice muszą zostać w treści. `czesci` → zwinięty `user` (Anthropic),
    # `segmenty` → te same bloki z rolą `assistant` (kontekst) / `user` (instrukcja)
    # dla compat.
    czesci: list[str] = []
    segmenty: list[dict] = []
    if snapshot.summary_text.strip():
        prefiks_streszczenia = pr.tekst_bazy(
            przepis.kod_jezyka, "wrapper_streszczenie",
            "[STRESZCZENIE POPRZEDNICH WYDARZEŃ]:",
        )
        blok_streszczenia = f"{prefiks_streszczenia}\n{snapshot.summary_text}"
        czesci.append(blok_streszczenia)
        segmenty.append({"rola": "assistant", "content": blok_streszczenia})

    if snapshot.full_story.strip():
        prefiks_fabuly = pr.tekst_bazy(
            przepis.kod_jezyka, "wrapper_fabula", "[OBECNA FABUŁA]:",
        )
        blok_fabuly = f"{prefiks_fabuly}\n{snapshot.full_story}"
        czesci.append(blok_fabuly)
        segmenty.append({"rola": "assistant", "content": blok_fabuly})

    przypom = pr.buduj_przypomnienie(przepis)
    blok_instrukcji = user_text + przypom
    czesci.append(blok_instrukcji)
    segmenty.append({"rola": "user", "content": blok_instrukcji})

    messages: list[dict] = [{"role": "user", "content": "\n\n".join(czesci)}]

    return system_prompt, messages, segmenty, sufiks_nazwa


def zloz_wejscie_rekoncyliacji(
    przepis: pr.PrzepisRezysera,
    stare_streszczenie: str,
    fragment_narracji: str,
) -> str:
    """Składa wejście postprodukcji ``zakres: rekoncyliacja`` (v18.13).

    Te same tagi-kotwice co :func:`buduj_payload` (``rezyser/baza.yaml``,
    identyczne we wszystkich paczkach) — model widzi znajomą strukturę kontekstu:

        [STRESZCZENIE POPRZEDNICH WYDARZEŃ]:
        <dotychczasowa Pamięć Długotrwała>

        [OBECNA FABUŁA]:
        <narracja od anchora, czyli to, czego streszczenie jeszcze nie objęło>

    Pusty człon jest pomijany (pierwsze streszczenie projektu nie ma jeszcze
    poprzednika). Kolejność jest istotna: streszczenie PRZED fabułą, tak jak
    w payloadzie trybów narracyjnych — prompt przepisu może się do niej odwoływać.
    """
    czesci: list[str] = []
    if stare_streszczenie.strip():
        prefiks = pr.tekst_bazy(
            przepis.kod_jezyka, "wrapper_streszczenie",
            "[STRESZCZENIE POPRZEDNICH WYDARZEŃ]:",
        )
        czesci.append(f"{prefiks}\n{stare_streszczenie.strip()}")
    if fragment_narracji.strip():
        prefiks = pr.tekst_bazy(
            przepis.kod_jezyka, "wrapper_fabula", "[OBECNA FABUŁA]:",
        )
        czesci.append(f"{prefiks}\n{fragment_narracji.strip()}")
    return "\n\n".join(czesci)


# =============================================================================
# v19.3: `wyciagnij_streszczenie` + `_RE_STRESZCZENIE` USUNIĘTE
# =============================================================================
# Druga (po kluczu JSON) droga, którą model mógł napisać do Pamięci
# Długotrwałej: tag ``<STRESZCZENIE>…</STRESZCZENIE>`` wycinany z odpowiedzi
# KAŻDEGO przepisu z `zapis_do_pliku: false`, po czym GUI nadpisywało
# `summary_text` bez pytania. Od v18.13 nic tego tagu nie zamawia (sufiksy
# zniesione), a streszczenie ma jedno źródło: postprodukcja
# `postprod_streszczenie.yaml` (rola `pamiec_dlugotrwala`), która pisze do
# pliku pamięci świadomym ruchem reżysera albo przy progu alarmowym.
# Kanał „model pisze do Pamięci Długotrwałej mimochodem" jest zamknięty.


# =============================================================================
# Pobranie doklejki [Reżyserze: ...] / [DYREKTYWA]: ... z YAML-a Burzy
# =============================================================================

def doklejka_celu_sceny(przepis: pr.PrzepisRezysera) -> str:
    """Zwraca lokalizowany blok doklejany do `cel_sceny` z YAML-a Burzy.

    Tekst pochodzi z klucza ``doklejka_celu_sceny`` w
    ``dictionaries/<jezyk>/rezyser/tryb_burza.yaml``. Po stronie GUI
    klik przycisku opcji wstawia do pola Instrukcji:

        [CEL SCENY]: <cel_sceny od LLM>

        <doklejka_celu_sceny — z YAML, lokalizowana>

    Gdzie doklejka zawiera linijki `[Reżyserze: ...]` (instrukcja do
    własnego dopisania uwag) i `[DYREKTYWA]: ...` (przypomnienie dla
    następnego tryba o domknięciu sceny). Python kontroluje treść tych
    linii deterministycznie — LLM nie ma jak ich zepsuć ani naruszyć
    zakazu wymyślania własnych „[Reżyserze, rozważ ...]" zwrotów.

    Fallback: jeśli yaml nie ma klucza ``doklejka_celu_sceny``, zwracamy
    pusty string. GUI wtedy pokaże tylko ``[CEL SCENY]: ...`` bez doklejki.
    Migracja na v15.2 wymaga dodania tego klucza do 9 yaml-ów.
    """
    # PrzepisRezysera nie ma tego pola jako dataclass attribute (kompatybilność
    # wsteczna z v15.1) — bierzemy z surowego dictu yaml. Dla DRY: ładujemy
    # raz przez `przepisy_rezysera`, ale tam dict jest filtrowany do dataclassy.
    # Najmniej inwazyjnie: dodać pole `doklejka_celu_sceny` jako attribute w
    # `PrzepisRezysera` z defaultem "" — robimy to w fazie B (yaml).
    return getattr(przepis, "doklejka_celu_sceny", "") or ""


# =============================================================================
# Burza Mózgów (v15.2): wywołanie LLM z JSON schema i walidacją
# =============================================================================

def generuj_burze(
    klient:    Any,
    przepis:   pr.PrzepisRezysera,
    snapshot:  cr.SnapshotProjektu,
    user_text: str,
    timeout:   float = 120.0,
    max_retry: int = 2,
) -> WynikBurzy:
    """Wysyła Burzę ze schematem structured outputs i waliduje JSON-schemę.

    Kształt odpowiedzi wymusza API, nie sam prompt (v18.23): gałąź Anthropic
    dostaje :data:`SCHEMA_BURZA_API` w ``output_config.format``, a gałąź
    ``openai_compat`` — ``response_format={"type": "json_object"}``, bo
    schematu nie przyjmuje. Walidacja ``jsonschema`` + retry niżej zostają
    DRUGĄ linią: wchodzą, gdy model albo endpoint odrzuci format i
    ``core_llm`` ponowi wywołanie bez ``output_config``.

    Wzorzec self-correction via error feedback — z ``opowiesci_ai.generuj_ture``.
    Przy halucynacji struktury (brak klucza, zły typ) appendujemy poprzedni
    błąd jako system message i wołamy ponownie; max ``max_retry`` powtórzeń
    (default 2 → łącznie 3 wywołania).

    Args:
        klient:    Klient Anthropic (Claude).
        przepis:   ``PrzepisRezysera`` z ``id="burza"``.
        snapshot:  Niezmienny snapshot stanu projektu.
        user_text: Instrukcja użytkownika.
        timeout:   Limit czasu pojedynczego wywołania (sekundy).
        max_retry: Maks. liczba RETRY (default 2; łącznie max 3 wywołania).

    Returns:
        :class:`WynikBurzy` z 1-5 opcjami + opcjonalnym streszczeniem.

    Raises:
        RuntimeError: wyczerpane retry (halucynacja struktury) ALBO model
                      zwrócił stop_reason="max_tokens" (ucięty JSON).
        Wyjątki Anthropic (RateLimitError, APITimeoutError, ...) — propagowane.
    """
    system, messages, segmenty, sufiks_nazwa = buduj_payload(przepis, snapshot, user_text)

    ostatni_blad: str | None = None
    surowy_text: str = ""
    # v17.11.1: osobne budżety prób struktury i języka (patrz generuj_skrypt).
    proby_struktury = 0
    jezyk_skorygowano = False
    # v18.23: metryka KAŻDEGO wywołania (nietreściowa) — po `request_id` widać,
    # czy trzy próby to ta sama pętla, czy trzy różne halucynacje.
    slad: list[dict] = []

    while True:
        # Self-correction: przy retry dołączamy wskazówkę o POPRZEDNIEJ porażce.
        # v18.23: wskazówka opisuje STRUKTURĘ, nie cytuje komunikatu parsera
        # (patrz `core_llm.RETRY_NIEPARSOWALNY` — echo `JSONDecodeError.msg`
        # wysyłało model w pogoń za nie tą winą).
        if ostatni_blad is not None:
            komunikat = {"role": "user", "content": ostatni_blad}
            messages.append(komunikat)
            segmenty.append(_segment_systemowy(komunikat))

        surowy_text, stop_reason = _wywolaj_claude(
            klient, przepis, system, messages, timeout, segmenty, wymusz_json=True,
            schema_json=SCHEMA_BURZA_API, slad=slad,
        )
        ostatni_blad = None   # zużyty — wiadomość już doklejona (jeśli była)

        if stop_reason == "max_tokens":
            raise BladDlugosciOdpowiedzi(
                "The model hit its max_tokens limit — the Brainstorm response was "
                "cut off before the JSON could be closed. Shorten the context or "
                "raise max_tokens."
            )

        # v18.23: odmowa KLASYFIKATORA (nie modelu) — treść bywa wtedy pusta,
        # więc bez tej gałęzi `json.loads("")` zużywał retry i user widział
        # „błąd struktury" tam, gdzie prawdą jest „model odmówił". Złapane żywo
        # 2026-08-29 (`stop_reason='refusal'`, zero bloków tekstu).
        if stop_reason == cl.STOP_ODRZUCENIE:
            return WynikBurzy(
                odrzucone=True,
                uzyty_sufiks=sufiks_nazwa,
                surowy_json=surowy_text,
            )

        # Detekcja odrzucenia PRZED walidacją JSON — bo klauzula odrzucenia
        # wymusza ZWROT samego tagu, NIE JSON-a. JSONDecodeError w tej linii
        # to legalny case „LLM odmówił, zwrócił tag, nie JSON". Działa też dla
        # gałęzi `typ=odrzucenie` (tag jest wtedy wartością pola) — substring
        # w surowym tekście jest tu celowo najszerszą siatką.
        if pr.wykryto_odrzucenie(surowy_text):
            return WynikBurzy(
                odrzucone=True,
                uzyty_sufiks=sufiks_nazwa,
                surowy_json=surowy_text,
            )

        try:
            # `napraw_luzny_json` to pas i szelki dla `openai_compat` (structured
            # outputs tam nie ma). Na Anthropic ze schematem nie ma czego naprawiać.
            dane = json.loads(cl.napraw_luzny_json(surowy_text))
            # Granica parsowania: zdejmujemy dyskryminator, żeby walidacja i całe
            # dalsze mapowanie widziały DOKŁADNIE kształt sprzed v18.23.
            odmowa, dane, powod = cl.rozpakuj_dyskryminator(dane)
            if odmowa:
                cl.zaloguj_odmowe(powod, "burza")
                return WynikBurzy(
                    odrzucone=True,
                    uzyty_sufiks=sufiks_nazwa,
                    surowy_json=surowy_text,
                )
            jsonschema.validate(instance=dane, schema=SCHEMA_BURZA)
        except (json.JSONDecodeError, jsonschema.ValidationError) as exc:
            proby_struktury += 1
            if proby_struktury > max_retry:
                raise BladStrukturyJSON(
                    f"The AI returned a malformed JSON structure {max_retry + 1} "
                    f"times in a row for Brainstorm mode.\n"
                    f"{cl.opisz_porazke_json(exc)}\n{cl.formatuj_slad(slad)}"
                ) from exc
            ostatni_blad = (
                cl.RETRY_NIEPARSOWALNY
                if isinstance(exc, json.JSONDecodeError)
                else cl.komunikat_retry_schema(exc)
            )
            continue

        # Struktura OK — mapujemy do dataclassy.
        opcje = [
            OpcjaBurzy(
                tytul=o["tytul"],
                opis=o["opis"],
                cel_sceny=o["cel_sceny"],
            )
            for o in dane["opcje"]
        ]
        # v17.11.1 BRAMKA JĘZYKOWA — sklejka WSZYSTKICH wartości narracyjnych
        # (tytuł + opis + cel sceny) daje Lingui dość tekstu mimo że pojedyncza
        # opcja bywa krótka. Pewny rozjazd → jeden dodatkowy strzał.
        wartosci = " ".join(
            o.tytul + " " + o.opis + " " + o.cel_sceny for o in opcje
        )
        wykryty = _wykryty_inny_jezyk(wartosci, przepis.kod_jezyka)
        if wykryty and not jezyk_skorygowano:
            jezyk_skorygowano = True
            komunikat = _komunikat_korekty_jezyka(przepis.jezyk_odpowiedzi, wykryty)
            messages.append(komunikat)
            segmenty.append(_segment_systemowy(komunikat))
            continue
        if wykryty and jezyk_skorygowano:
            _dev_log(
                f"Burza: render nadal w '{wykryty}' (oczekiwano "
                f"'{przepis.kod_jezyka}') po korekcie językowej — przepuszczam."
            )

        return WynikBurzy(
            opcje=opcje,
            odrzucone=False,
            uzyty_sufiks=sufiks_nazwa,
            surowy_json=surowy_text,
        )


# =============================================================================
# Tryb Skrypt (v16.1): strukturyzowane JSON wyjście (lista tur) + audio-tagi ElevenLabs
# =============================================================================
# Do v16.0 Skrypt zwracał plain text `[Narrator: ton]` / `[Postać: emocja]` +
# kwestia. Problem: most ElevenLabs i tak WYRZUCAŁ emocję z tagu (``_wytnij_mowce``
# bierze nazwę do pierwszego ``:``), więc słownie wyrażone emocje NIGDY nie
# docierały do TTS — a multilingual_v2 i tak ich nie czytał.
#
# v16.1: LLM zwraca STRUKTURYZOWANY JSON ``{"tury":[{"mowca","tekst"}]}``:
#   - ``mowca``  — CZYSTA nazwa (bez nawiasów). Python owija ją w ``[...]``.
#   - ``tekst``  — kwestia JUŻ sformatowana pod TTS: z audio-tagami ElevenLabs
#                  ElevenLabs (``[whispers]``, ``[sighs]``, ``[excited]``…) wplecionymi
#                  w treść. W przeciwieństwie do dawnej emocji-w-tagu, te tagi
#                  trafiają do ``tts_node.text`` i realnie sterują renderem modelu ElevenLabs.
# Nagłówków (Prolog/Akt/Scena/Epilog) LLM NIE generuje — wstawia je reżyser
# z panelu struktury (``gui_rezyser._on_wstaw_*``). Stąd schema to płaska lista
# tur, bez pola ``typ``. Wzorzec self-correction (retry+walidacja) jak w
# ``generuj_burze`` / ``opowiesci_ai.generuj_ture``.
# -----------------------------------------------------------------------------

SCHEMA_SKRYPT: dict[str, Any] = {
    "type": "object",
    "required": ["tury"],
    "additionalProperties": False,
    "properties": {
        "tury": {
            "type": "array",
            # Liberalnie ≥1 — pojedyncza tura (np. samo wejście narratora) jest
            # legalna; GUI nie powinno blokować się na „za mało" tur.
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["mowca", "tekst"],
                "additionalProperties": False,
                "properties": {
                    # Czysta nazwa mówcy / narratora — bez nawiasów, bez emocji.
                    # Python owija w [...] przy renderowaniu (``renderuj_skrypt``).
                    "mowca": {"type": "string", "minLength": 1, "maxLength": 100},
                    # Kwestia sformatowana pod TTS (może zawierać audio-tagi ElevenLabs).
                    "tekst": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}


# Schemat API dla Skryptu — patrz komentarz przy `SCHEMA_BURZA_API`.
SCHEMA_SKRYPT_API: dict[str, Any] = cl.schemat_z_dyskryminatorem(
    SCHEMA_SKRYPT, pr.TAG_ODRZUCENIA_AI,
)


@dataclass
class TuraSkryptu:
    """Pojedyncza tura skryptu: kto mówi + co (już sformatowane pod TTS).

    Attributes:
        mowca: Czysta nazwa mówcy / narratora (bez nawiasów). Renderer owija
               ją w ``[...]``; most ElevenLabs mapuje na voice_id z obsady.
        tekst: Treść kwestii, opcjonalnie z audio-tagami ElevenLabs (``[whispers]`` itd.)
               wplecionymi przez LLM. Renderer normalizuje ją do JEDNEJ linii.
    """
    mowca: str
    tekst: str


@dataclass
class WynikSkryptu:
    """Wynik :func:`generuj_skrypt`.

    Attributes:
        tekst_odpowiedzi: Wyrenderowany skrypt w formacie pliku — linie
                          ``[Mówca] treść`` (po nałożeniu akcentów fonetycznych,
                          jeśli przepis tego wymaga). To jest to, co GUI dopisuje
                          do ``skrypty/<nazwa>.txt`` i co czyta most ElevenLabs.
        tury:             Surowa lista :class:`TuraSkryptu` (diagnostyka / testy).
        odrzucone:        True, gdy LLM zwrócił sam tag ``[ODRZUCENIE_AI]``.
        uzyty_sufiks:     Diagnostyczne — nazwa doklejonego sufiksu
                          (``"startowy"`` / ``"kontynuacja"`` / ``None``).
        surowy_json:      Sucha odpowiedź modelu (log / debug).
        liczba_prob:      Ile wywołań LLM zużyto (1 = bez retry). Sygnał do
                          diagnostyki „struktura sypie się przy N% kontekstu".
        ostrzezenie:      v19.8 — niepusty, gdy odpowiedź ucięła się na
                          ``max_tokens`` i skrypt złożono z odzyskanych tur
                          (ostatnia domknięta albo wycięta). GUI pokazuje go po
                          zapisie, jak ostrzeżenie urwanej prozy audiobooka.
    """
    tekst_odpowiedzi: str = ""
    tury:             list[TuraSkryptu] = field(default_factory=list)
    odrzucone:        bool = False
    uzyty_sufiks:     str | None = None
    surowy_json:      str = ""
    liczba_prob:      int = 0
    ostrzezenie:      str = ""


def renderuj_skrypt(tury: list[TuraSkryptu]) -> str:
    """Renderuje listę tur do formatu pliku skryptu: ``[Mówca] treść`` / tura.

    KAŻDA tura to dokładnie JEDNA linia. Treść jest normalizowana do jednej
    linii (wewnętrzne ``\\n`` → spacja, scalone białe znaki), bo most
    (``buduj_chapters`` / ``wykryj_postacie``) i silnik akcentów rozpoznają
    nową turę po linii zaczynającej się od ``[``. Gdyby kwestia łamała się na
    kolejne linie, a któraś zaczynała się od audio-tagu (np. ``[sighs] …``),
    parser liniowy wziąłby ją za nowego mówcę „sighs". Trzymanie jednej linii
    na turę usuwa to ryzyko po stronie mostu u źródła (audio-tag zostaje wtedy
    w treści węzła TTS, nie jako tag mówcy).

    Tury z pustym mówcą lub pustą treścią są pomijane (defensywnie — schema
    i tak wymusza ``minLength: 1``, ale po ``strip()`` mogą zostać puste).
    """
    linie: list[str] = []
    for tura in tury:
        mowca = (tura.mowca or "").strip()
        tekst = re.sub(r"\s+", " ", (tura.tekst or "").replace("\n", " ")).strip()
        if not mowca or not tekst:
            continue
        linie.append(f"[{mowca}] {tekst}")
    return "\n".join(linie)


def generuj_skrypt(
    klient:    Any,
    przepis:   pr.PrzepisRezysera,
    snapshot:  cr.SnapshotProjektu,
    user_text: str,
    timeout:   float = 120.0,
    max_retry: int = 2,
) -> WynikSkryptu:
    """Generuje turę trybu Skrypt jako JSON (lista tur) + waliduje + renderuje.

    Wzorzec self-correction via error feedback — identyczny jak
    :func:`generuj_burze`. Przy halucynacji struktury (brak klucza / zły typ)
    dopinamy poprzedni błąd jako system message i wołamy ponownie; max
    ``max_retry`` powtórzeń (default 2 → łącznie 3 wywołania).

    WYMÓG: ``przepis.prompt_systemowy`` MUSI instruować model, by zwracał JSON
    zgodny ze :data:`SCHEMA_SKRYPT` — i to zadanie przepisu YAML (Etap E3),
    nie tego modułu. Prompt nie jest już jednak JEDYNYM egzekutorem kształtu:
    od v18.23 wysyłamy :data:`SCHEMA_SKRYPT_API` jako ``output_config.format``
    (structured outputs Anthropic; gałąź ``openai_compat`` dostaje
    ``response_format={"type": "json_object"}``, bo schematu nie przyjmuje).
    Walidacja ``jsonschema`` + retry niżej to DRUGA linia — na wypadek, gdy
    model albo endpoint odrzuci format i ``core_llm`` ponowi bez niego.

    Args:
        klient:    Klient Anthropic (Claude).
        przepis:   ``PrzepisRezysera`` z ``id="skrypt"`` (``zapis_do_pliku=True``).
        snapshot:  Niezmienny snapshot stanu projektu.
        user_text: Instrukcja użytkownika.
        timeout:   Limit czasu pojedynczego wywołania (sekundy).
        max_retry: Maks. liczba RETRY (default 2; łącznie max 3 wywołania).

    Returns:
        :class:`WynikSkryptu` z wyrenderowanym ``tekst_odpowiedzi`` (po akcentach,
        gdy ``przepis.stosuj_akcenty_fonetyczne``) i surową listą ``tury``.

    Raises:
        BladStrukturyJSON: wyczerpane retry (halucynacja struktury).
        BladDlugosciOdpowiedzi: ucięcie na ``max_tokens``, z którego nie dało
                      się odzyskać ani jednej kompletnej tury. Ucięcie z choćby
                      jedną turą (v19.8) zwraca wynik z ``ostrzezenie``.
        Wyjątki Anthropic (RateLimitError, APITimeoutError, ...) — propagowane.
    """
    system, messages, segmenty, sufiks_nazwa = buduj_payload(przepis, snapshot, user_text)

    ostatni_blad: str | None = None
    surowy_text: str = ""
    # v17.11.1: dwa NIEZALEŻNE budżety prób — struktury (JSON) i języka (Lingua).
    # Bramka językowa „resetuje licznik retry" (życzenie usera): rozjazd języka
    # daje JEDEN dodatkowy strzał, nie zżerając budżetu retry struktury.
    proby_struktury = 0
    jezyk_skorygowano = False
    wywolan = 0

    slad: list[dict] = []   # v18.23 — patrz `generuj_burze`

    while True:
        # v18.23: wskazówka opisuje STRUKTURĘ, nie cytuje parsera (patrz
        # `core_llm.RETRY_NIEPARSOWALNY`).
        if ostatni_blad is not None:
            komunikat = {"role": "user", "content": ostatni_blad}
            messages.append(komunikat)
            segmenty.append(_segment_systemowy(komunikat))

        surowy_text, stop_reason = _wywolaj_claude(
            klient, przepis, system, messages, timeout, segmenty, wymusz_json=True,
            schema_json=SCHEMA_SKRYPT_API, slad=slad,
        )
        wywolan += 1
        ostatni_blad = None   # zużyty — wiadomość już doklejona (jeśli była)

        # v18.23: odmowa klasyfikatora (pusta treść) — bez tej gałęzi zużywała
        # retry i kończyła się „błędem struktury". Patrz `generuj_burze`.
        if stop_reason == cl.STOP_ODRZUCENIE:
            return WynikSkryptu(
                odrzucone=True,
                uzyty_sufiks=sufiks_nazwa,
                surowy_json=surowy_text,
                liczba_prob=wywolan,
            )

        # Detekcja odrzucenia PRZED walidacją JSON — klauzula odrzucenia wymusza
        # ZWROT samego tagu, NIE JSON-a (JSONDecodeError byłby tu legalnym
        # skutkiem „LLM odmówił, zwrócił tag").
        if pr.wykryto_odrzucenie(surowy_text):
            return WynikSkryptu(
                odrzucone=True,
                uzyty_sufiks=sufiks_nazwa,
                surowy_json=surowy_text,
                liczba_prob=wywolan,
            )

        try:
            if stop_reason == "max_tokens":
                # v19.8: ucięcie nie wyrzuca już opłaconej generacji — patrz
                # sekcja „Odzysk uciętego Skryptu". Ostrzeżenie ustawiane per
                # przebieg pętli: korekta językowa może dać odpowiedź pełną.
                dane, ostrzezenie = _uratuj_uciety_skrypt(
                    klient, przepis, surowy_text, timeout)
            else:
                ostrzezenie = ""
                dane = json.loads(cl.napraw_luzny_json(surowy_text))
                odmowa, dane, powod = cl.rozpakuj_dyskryminator(dane)
                if odmowa:
                    cl.zaloguj_odmowe(powod, "skrypt")
                    return WynikSkryptu(
                        odrzucone=True,
                        uzyty_sufiks=sufiks_nazwa,
                        surowy_json=surowy_text,
                        liczba_prob=wywolan,
                    )
            jsonschema.validate(instance=dane, schema=SCHEMA_SKRYPT)
        except (json.JSONDecodeError, jsonschema.ValidationError) as exc:
            proby_struktury += 1
            if proby_struktury > max_retry:
                raise BladStrukturyJSON(
                    f"The AI returned a malformed JSON structure {max_retry + 1} "
                    f"times in a row for Script mode.\n"
                    f"{cl.opisz_porazke_json(exc)}\n{cl.formatuj_slad(slad)}"
                ) from exc
            ostatni_blad = (
                cl.RETRY_NIEPARSOWALNY
                if isinstance(exc, json.JSONDecodeError)
                else cl.komunikat_retry_schema(exc)
            )
            continue

        # Struktura OK — mapujemy do dataclass.
        tury = [TuraSkryptu(mowca=o["mowca"], tekst=o["tekst"]) for o in dane["tury"]]

        # v17.11.1 BRAMKA JĘZYKOWA — na surowych kwestiach, PRZED akcentami
        # (akcenty psują ortografię → myliłyby Linguę). Pewny rozjazd → jeden
        # dodatkowy strzał z jawną instrukcją tłumaczenia wartości; po nim
        # przepuszczamy z dev-logiem (NIE blokujemy reżysera w kółko — D2).
        wykryty = _wykryty_inny_jezyk(
            " ".join(t.tekst for t in tury), przepis.kod_jezyka,
        )
        if wykryty and not jezyk_skorygowano:
            jezyk_skorygowano = True
            komunikat = _komunikat_korekty_jezyka(przepis.jezyk_odpowiedzi, wykryty)
            messages.append(komunikat)
            segmenty.append(_segment_systemowy(komunikat))
            continue
        if wykryty and jezyk_skorygowano:
            _dev_log(
                f"Skrypt: render nadal w '{wykryty}' (oczekiwano "
                f"'{przepis.kod_jezyka}') po korekcie językowej — przepuszczam."
            )

        tekst = renderuj_skrypt(tury)

        # v17.9 (Obszar 3a): akcenty w języku treści przepisu (`kod_jezyka`),
        # bez pl-fallbacku — brak kodu → tekst nietknięty (patrz generuj_fragment).
        if przepis.stosuj_akcenty_fonetyczne and przepis.kod_jezyka:
            tekst = cr.zastosuj_akcenty_uniwersalne(
                tekst, snapshot.world_lore, jezyk_projektu=przepis.kod_jezyka,
            )

        return WynikSkryptu(
            tekst_odpowiedzi=tekst,
            tury=tury,
            odrzucone=False,
            uzyty_sufiks=sufiks_nazwa,
            surowy_json=surowy_text,
            liczba_prob=wywolan,
            ostrzezenie=ostrzezenie,
        )


# =============================================================================
# Guard urwanej prozy (sprawa #1): domknięcie zdania uciętego na max_tokens
# =============================================================================
# Tryby JSON (Skrypt/Burza) łapią `stop_reason=="max_tokens"` i rzucają
# `BladDlugosciOdpowiedzi`. Tryb prozy (audiobook, `generuj_fragment`) dotąd
# IGNOROWAŁ stop_reason — odpowiedź ucięta w pół zdania szła po cichu do pliku
# z doklejonym `\n\n`. Przyczyna: anti-closure w promptach Reżysera (model nie
# domyka scen) plus ceiling `MAX_TOKENS_NARRACJA`. Decyzja (2026-06-18): zapisu
# NIE blokujemy — przy `max_tokens` domykamy ostatnie zdanie jednym mikro-callem
# z minimalnym kontekstem (sam urwany ogon). Gdy się nie uda → miękkie
# ostrzeżenie dla reżysera, a tekst zapisuje się w obecnej postaci.

# Zakończenie zdania: jeden+ znak `.!?…` (+ ewentualny domykający cudzysłów /
# nawias). Po nim musi nastąpić biały znak lub koniec tekstu — dzięki temu
# „3.14" czy skrót „np." w środku zdania nie są brane za koniec (po kropce nie
# ma spacji). Heurystyka, nie pełny tokenizer — w razie pomyłki na skrócie
# domkniemy nieco dłuższy ogon, co jest nieszkodliwe.
_RE_GRANICA_ZDANIA = re.compile(r"[.!?…]+[\"'»”’\)\]]*")


def _ostatnia_granica_zdania(tekst: str) -> int:
    """Indeks tuż PO ostatnim pełnym zakończeniu zdania w ``tekst`` (0 = brak)."""
    best = 0
    for m in _RE_GRANICA_ZDANIA.finditer(tekst):
        koniec = m.end()
        if koniec >= len(tekst) or tekst[koniec] in " \n\t\r":
            best = koniec
    return best


def _domknij_urwane_zdanie(
    klient:  Any,
    przepis: pr.PrzepisRezysera,
    tekst:   str,
    timeout: float,
) -> tuple[str, bool]:
    """Domyka zdanie urwane przez ``max_tokens`` jednym mikro-callem LLM.

    Bierze ogon od ostatniej granicy zdania i prosi model o przepisanie go jako
    JEDNEGO domkniętego, naturalnego zdania w języku treści
    (``przepis.jezyk_odpowiedzi``), zachowując dotychczasowe słowa. Zwrócone
    zdanie podmienia urwany ogon (prefiks sprzed granicy + oryginalny separator
    biały zostają nietknięte). Przepisanie CAŁEGO ogona (a nie doklejanie
    „reszty") usuwa ryzyko sklejki w pół słowa — ucięcie na ``max_tokens`` pada
    na granicy tokenu, często w środku wyrazu.

    Returns:
        Krotka ``(tekst, doszyto)``:
          * ``doszyto=True``  — domknięte (albo nie było czego domykać, bo
            ucięcie wypadło dokładnie na końcu zdania);
          * ``doszyto=False`` — nie ruszamy tekstu (ogon zbyt długi, błąd API,
            mikro-call też się uciął / odmówił / nic nie zwrócił). Wołający
            ustawia wtedy miękkie ostrzeżenie, ale zapis przechodzi.
    """
    granica = _ostatnia_granica_zdania(tekst)
    reszta = tekst[granica:]
    ogon = reszta.strip()
    if not ogon:
        return tekst, True   # ucięcie dokładnie na końcu zdania — nic do roboty
    if len(ogon) > MAX_ZNAKOW_URWANEGO_ZDANIA:
        return tekst, False

    sep = reszta[: len(reszta) - len(reszta.lstrip())]
    system = (
        "A passage of prose was cut off mid-sentence. You are given only the "
        "final, incomplete sentence. Rewrite it as exactly ONE complete, natural "
        f"sentence written in {przepis.jezyk_odpowiedzi}, keeping the existing "
        "words and wording and merely continuing them to a natural end. Output "
        "ONLY that single finished sentence — no quotes, no commentary, no extra "
        "sentences, no leading or trailing whitespace."
    )
    try:
        domkniete_raw, stop_reason = cl.wywolaj_llm(
            klient,
            model=przepis.model,
            system=system,
            messages=[{"role": "user", "content": ogon}],
            max_tokens=MAX_TOKENS_DOMKNIECIE,
            temperature=przepis.temperatura,
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001 — błąd domknięcia = ostrzeżenie, nie crash
        return tekst, False

    domkniete = domkniete_raw.strip()
    # Mikro-call też się uciął / odmówił / milczy → nie ryzykujemy sklejki
    # połówek; oddajemy oryginał i sygnalizujemy ostrzeżenie.
    if (
        not domkniete
        or stop_reason == "max_tokens"
        or stop_reason == cl.STOP_ODRZUCENIE   # v18.23: odmowa klasyfikatora
        or pr.wykryto_odrzucenie(domkniete)
        or len(domkniete) > len(ogon) + MAX_ZNAKOW_DOPISANYCH
    ):
        return tekst, False

    return tekst[:granica] + sep + domkniete, True


# =============================================================================
# Odzysk uciętego Skryptu (v19.8)
# =============================================================================
# Do v19.7 `stop_reason == "max_tokens"` w Skrypcie od razu rzucał
# `BladDlugosciOdpowiedzi` — cała OPŁACONA generacja przepadała, choć structured
# outputs gwarantują kształt każdej zamkniętej tury, a ucięta bywa tylko ostatnia.
# Decyzja maintainera (2026-09-23): kompletne tury bierzemy, ostatnią domykamy
# tym samym mikro-callem co audiobook (`_domknij_urwane_zdanie`), a gdy ucięcie
# padło w nazwie mówcy albo domknięcie zawiedzie — turę wycinamy. Reżyser dostaje
# ostrzeżenie w obu przypadkach: ucięta odpowiedź najpewniej nie zrealizowała celu
# sceny do końca, niezależnie od losu ostatniej linii.
#
# Odzysk jest PRZYROSTOWY (`raw_decode` obiekt po obiekcie w tablicy `tury`),
# nie „dopisz nawiasy i spróbuj": tura, która się sparsowała, jest kompletna
# z definicji, a o losie reszty decyduje jedna, jawna reguła.

# Ucięta tura: kompletny `mowca`, a po nim początek `tekst` bez zamykającego
# cudzysłowu. Kolejność pól to kolejność schematu (structured outputs jej
# pilnuje); tura w odwrotnej kolejności albo z uciętym mówcą nie pasuje
# i zostaje wycięta — to jest fallback, nie luka.
_RE_UCIETA_TURA = re.compile(
    r'\{\s*"mowca"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"tekst"\s*:\s*"((?:[^"\\]|\\.)*)',
    re.S,
)
# Niedomknięty audio-tag na końcu uciętej kwestii (`… [whisp`) — zdejmujemy go
# PRZED domknięciem zdania, bo mikro-call przepisałby go na prozę.
_RE_URWANY_TAG = re.compile(r"\s*\[[^\]]*$")


def _dekoduj_uciety_napis(surowy: str) -> str:
    """Treść napisu JSON uciętego w środku (bez zamykającego cudzysłowu)."""
    # Ucięcie w środku sekwencji ucieczki: nieparzysta liczba `\` na końcu albo
    # niepełne `\uXXXX` — zdejmujemy niedokończoną sekwencję.
    surowy = re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", surowy)
    if (len(surowy) - len(surowy.rstrip("\\"))) % 2:
        surowy = surowy[:-1]
    try:
        return json.loads(f'"{surowy}"', strict=False)
    except json.JSONDecodeError:
        return ""


def odzyskaj_tury_ucietego_skryptu(
    surowy: str,
) -> tuple[list[dict], dict | None, bool]:
    """Z uciętego JSON-a: ``(kompletne_tury, ucieta_tura | None, urwano_ture)``.

    ``ucieta_tura`` to ``{"mowca", "tekst"}`` z częściowym tekstem — tylko gdy
    mówca jest kompletny i tekst się zaczął. ``urwano_ture`` mówi, czy ucięcie
    padło W ŚRODKU obiektu tury (a nie między turami) — od tego zależy, czy
    ostrzeżenie może twierdzić, że jakaś kwestia przepadła. Brak tablicy
    ``tury`` = ``([], None, False)``.

    Dekoder jest NIEścisły (`strict=False`): gałąź `openai_compat` bywa hojna
    w dosłownych znakach nowej linii wewnątrz napisu, a ścisły `raw_decode`
    uznawał wtedy pełną, wcześniejszą turę za uciętą i gubił wszystkie
    kolejne (audyt 19.8).
    """
    m = re.search(r'"tury"\s*:\s*\[', surowy)
    if not m:
        return [], None, False
    dekoder = json.JSONDecoder(strict=False)
    tury: list[dict] = []
    i = m.end()
    while i < len(surowy):
        while i < len(surowy) and surowy[i] in " \t\r\n,":
            i += 1
        if i >= len(surowy) or surowy[i] != "{":
            break
        try:
            obiekt, i = dekoder.raw_decode(surowy, i)
        except json.JSONDecodeError:
            reszta = _RE_UCIETA_TURA.match(surowy, i)
            if not reszta:
                return tury, None, True
            mowca = _dekoduj_uciety_napis(reszta.group(1))
            tekst = _dekoduj_uciety_napis(reszta.group(2))
            if mowca.strip() and tekst.strip():
                return tury, {"mowca": mowca, "tekst": tekst}, True
            return tury, None, True
        if isinstance(obiekt, dict):
            tury.append(obiekt)
    return tury, None, False


# Kompletne audio-tagi na POCZĄTKU uciętego ogona (`Dobrze. [whispers] Idę do`).
# Mikro-call domykający dostaje instrukcję o PROZIE, więc tag przepisałby na
# słowa albo zgubił — przenosimy go do nietykanej części kwestii (audyt 19.8).
_RE_TAGI_NA_POCZATKU = re.compile(r"\s*(?:\[[^\]\n]*\]\s*)+")


def _domknij_ucieta_kwestie(
    klient: Any, przepis: pr.PrzepisRezysera, tekst: str, timeout: float,
) -> str | None:
    """Domyka uciętą kwestię Skryptu albo ``None`` (wołający wycina turę)."""
    tekst = _RE_URWANY_TAG.sub("", tekst).rstrip()
    if not tekst:
        return None
    granica = _ostatnia_granica_zdania(tekst)
    glowa, ogon = tekst[:granica], tekst[granica:]
    tagi = _RE_TAGI_NA_POCZATKU.match(ogon)
    if tagi:
        glowa, ogon = glowa + ogon[:tagi.end()], ogon[tagi.end():]
    if not ogon.strip():
        return tekst   # kwestia kończy się pełnym zdaniem (ew. + tagiem)
    domkniety, doszyto = _domknij_urwane_zdanie(klient, przepis, ogon.strip(), timeout)
    if not doszyto or not domkniety.strip():
        return None
    if glowa and not glowa[-1].isspace():
        glowa += " "
    return glowa + domkniety.strip()


# Schemat JEDNEJ tury — odzysk przepuszcza wyłącznie tury, które go spełniają.
# `SCHEMA_SKRYPT_API` (structured outputs) nie niesie `minLength`/`maxLength`,
# więc tura z pustym tekstem jest osiągalna także na Anthropic; bez tego filtra
# trafiała do walidacji całości i spalała retry struktury — kolejne PEŁNE,
# płatne wywołania, każde znów ucięte (zmierzone: 3 zamiast 1, audyt 19.8).
_SCHEMA_TURY = SCHEMA_SKRYPT["properties"]["tury"]["items"]


def _uratuj_uciety_skrypt(
    klient: Any, przepis: pr.PrzepisRezysera, surowy: str, timeout: float,
) -> tuple[dict, str]:
    """``(dane {"tury": …}, ostrzeżenie)`` z uciętej odpowiedzi Skryptu.

    Rzuca :class:`BladDlugosciOdpowiedzi`, gdy nie ma ani jednej tury do
    zapisania — wtedy nie ma czego ratować i obowiązuje dawne zachowanie.
    """
    surowe, ucieta, urwano = odzyskaj_tury_ucietego_skryptu(surowy)
    tury = [t for t in surowe if jsonschema.Draft7Validator(_SCHEMA_TURY).is_valid(t)]
    # Klucz ostrzeżenia mówi prawdę o losie ostatniej kwestii: przepadła tylko
    # wtedy, gdy ucięcie padło W ŚRODKU tury albo odpadła tura niepoprawna.
    klucz = ("rezyser.ostrzezenie_skrypt_wycieto"
             if urwano or len(tury) < len(surowe) else
             "rezyser.ostrzezenie_skrypt_limit")
    if ucieta is not None:
        domknieta = _domknij_ucieta_kwestie(klient, przepis, ucieta["tekst"], timeout)
        if domknieta is not None:
            tury.append({"mowca": ucieta["mowca"], "tekst": domknieta})
            if len(tury) == len(surowe) + 1:
                klucz = "rezyser.ostrzezenie_skrypt_domknieto"
    if not tury:
        raise BladDlugosciOdpowiedzi(
            "The model hit its max_tokens limit — the Script response was cut "
            "off before even one complete turn. Shorten the context or raise "
            "max_tokens."
        )
    _dev_log(f"Skrypt: ucięty na max_tokens — odzyskano {len(tury)} tur(y), "
             f"ostrzeżenie: {klucz}.")
    return {"tury": tury}, i18n.t(klucz)


# =============================================================================
# Główna funkcja: generowanie fragmentu historii
# =============================================================================

def generuj_fragment(
    klient: Any,
    przepis: pr.PrzepisRezysera,
    snapshot: cr.SnapshotProjektu,
    user_text: str,
    timeout: float = 120.0,
) -> WynikGeneracji:
    """Wysyła zapytanie do Claude (Anthropic) i zwraca przetworzoną odpowiedź.

    Args:
        klient:     Klient Anthropic (``anthropic.Anthropic(api_key=...)``).
        przepis:    Tryb pracy (Burza / Skrypt / Audiobook).
        snapshot:   Niezmienny snapshot stanu projektu.
        user_text:  Instrukcja użytkownika z pola „Instrukcje".
        timeout:    Limit czasu na wywołanie Claude w sekundach.
                    Uwaga: obejmuje **cały** czas od wysłania do
                    otrzymania pełnej odpowiedzi. Dla długich generacji
                    audiobookowych można podnieść.

    Returns:
        :class:`WynikGeneracji` – GUI sprawdza ``.odrzucone`` decydując,
        co zrobić z odpowiedzią.

    Raises:
        Wyjątki Anthropic (``RateLimitError``, ``APITimeoutError``,
        ``APIError``) są propagowane – GUI pokazuje je w dialogu błędu.
    """
    system, messages, segmenty, sufiks_nazwa = buduj_payload(przepis, snapshot, user_text)

    # v17.11.1: pojedyncze wywołanie owinięte w pętlę, żeby bramka językowa
    # mogła dać JEDEN dodatkowy strzał z instrukcją tłumaczenia (D2). Struktury
    # tu nie walidujemy (proza), więc jedyny powód powtórki to rozjazd języka.
    jezyk_skorygowano = False
    while True:
        tekst, stop_reason = _wywolaj_claude(
            klient, przepis, system, messages, timeout, segmenty,
        )

        # 1) Detekcja odrzucenia — przed wszystkim innym. Tag infrastruktury
        # jest wymuszany przez KLAUZULA_ODRZUCENIA_DOMYSLNA niezależnie od
        # jezyk_odpowiedzi, więc działa tak samo dla fińskiego i japońskiego.
        # v18.23: `stop_reason == "refusal"` to ta sama sytuacja z drugiej
        # strony — odmawia KLASYFIKATOR, więc tagu nie ma, bo nie ma treści.
        if stop_reason == cl.STOP_ODRZUCENIE or pr.wykryto_odrzucenie(tekst):
            return WynikGeneracji(
                tekst_odpowiedzi=tekst,
                odrzucone=True,
                uzyty_sufiks=sufiks_nazwa,
            )

        # 2) BRAMKA JĘZYKOWA — na narracji PRZED
        # akcentami (akcenty psują ortografię → myliłyby Linguę). Pewny rozjazd
        # → jeden dodatkowy strzał z instrukcją tłumaczenia; po nim przepuszczamy
        # z dev-logiem (nie blokujemy reżysera w kółko — D2).
        wykryty = _wykryty_inny_jezyk(tekst, przepis.kod_jezyka)
        if wykryty and not jezyk_skorygowano:
            jezyk_skorygowano = True
            komunikat = _komunikat_korekty_jezyka(przepis.jezyk_odpowiedzi, wykryty)
            messages.append(komunikat)
            segmenty.append(_segment_systemowy(komunikat))
            continue
        if wykryty and jezyk_skorygowano:
            _dev_log(
                f"Fragment: render nadal w '{wykryty}' (oczekiwano "
                f"'{przepis.kod_jezyka}') po korekcie językowej — przepuszczam."
            )

        # 2c) GUARD URWANEJ PROZY (sprawa #1) — PO bramce językowej (żeby nie
        # domykać zdania, które i tak zostałoby zregenerowane przy rozjeździe
        # języka) i PRZED akcentami (akcenty psują ortografię → utrudniłyby
        # mikro-callowi pracę). Tylko `max_tokens` = realne ucięcie; inne
        # stop_reason (`end_turn` itp.) oznaczają, że model skończył sam.
        ostrzezenie = ""
        if stop_reason == "max_tokens":
            tekst, doszyto = _domknij_urwane_zdanie(klient, przepis, tekst, timeout)
            if not doszyto:
                ostrzezenie = i18n.t("rezyser.ostrzezenie_urwane_tresc")

        # 3) Akcenty fonetyczne — tylko gdy przepis tego wymaga (Skrypt).
        # v17.9 (Obszar 3a): aplikujemy w JĘZYKU TREŚCI przepisu (`kod_jezyka`),
        # nie w domyślnym „pl". Brak `kod_jezyka` → NIE aplikujemy akcentów (żaden
        # fallback — lepiej zostawić tekst nietknięty niż psuć obcą ortografię
        # polskimi/angielskimi regułami; dług z dawnego komentarza tu domknięty).
        if przepis.stosuj_akcenty_fonetyczne and przepis.kod_jezyka:
            tekst = cr.zastosuj_akcenty_uniwersalne(
                tekst, snapshot.world_lore, jezyk_projektu=przepis.kod_jezyka,
            )

        return WynikGeneracji(
            tekst_odpowiedzi=tekst,
            odrzucone=False,
            uzyty_sufiks=sufiks_nazwa,
            ostrzezenie=ostrzezenie,
        )


# =============================================================================
# Postprodukcja: nadawanie tytułów rozdziałom
# =============================================================================

# Gdy przepis nie ma `etykieta_blad_fragment` (każda z 9 paczek ją ma).
_ETYKIETA_BLEDU_AWARYJNA = "(Błąd – {blad})"


def nadaj_tytuly_rozdzialom(
    klient: Any,
    przepis_tytuly: pr.PrzepisRezysera,
    pelny_tekst: str,
    on_postep: PostepCallback | None = None,
    timeout: float = 60.0,
) -> WynikTytulowania:
    """Iteruje po rozdziałach pliku projektu i generuje tytuł dla każdego.

    Algorytm:
        1. Dzielimy ``pelny_tekst`` regexem ``regex_podzial_rozdzialow``
           z YAML-a (domyślnie: Prolog / Rozdział N / Epilog).
        2. Dla każdego fragmentu:
           - jeśli za krótki (< ``min_dlugosc_fragmentu``) → dopisujemy
             etykietę "Fragment zbyt krótki" bez wywołania AI;
           - w przeciwnym razie wysyłamy ``prompt_uzytkownika_szablon``
             z placeholderami ``{naglowek}`` i ``{probka}`` (pierwsze
             ``max_dlugosc_probki`` znaków rozdziału).
        3. Jeśli AI odpowie tagiem odrzucenia – dopisujemy "(Odrzucenie AI)".
        4. RateLimitError → wracamy wcześniej z częściowymi tytułami
           i flagą ``przerwano_bledem=True``.

    Używane tylko w trybie Audiobook (postprodukcja tekstu, bez wpływu
    na plik historii). Wynik prezentowany w dialogu, by użytkownik mógł
    skopiować tytuły do Księgi Świata / spisu treści.
    """
    wzorzec = przepis_tytuly.regex_podzial_rozdzialow
    fragmenty = re.split(wzorzec, pelny_tekst)

    if len(fragmenty) <= 1:
        return WynikTytulowania(
            tytuly=[],
            przerwano_bledem=True,
            blad=i18n.t("rezyser.tytuly_blad_brak_struktury"),
        )

    tytuly: list[str] = []
    iter_idx = list(range(1, len(fragmenty), 2))
    total = len(iter_idx)

    system_prompt = pr.buduj_prompt_systemowy(przepis_tytuly)

    for step, i in enumerate(iter_idx, start=1):
        # `re.split` wstawia None za grupę, która NIE uczestniczyła
        # w dopasowaniu — wzorzec z jedną grupą w alternatywie
        # (`(?:(Prolog)|Epilog)`) przechodzi bramkę loadera i nadal potrafi to
        # zrobić. Bez tego `.strip()` pada AttributeError w wątku
        # postprodukcji, a siatka `_tytuly_worker` pokazuje go jako BŁĄD AI.
        naglowek = (fragmenty[i] or "").strip()
        tresc = fragmenty[i + 1].strip() if i + 1 < len(fragmenty) else ""
        percent = int(step / total * 100)

        if on_postep:
            on_postep(
                i18n.t("rezyser.tytuly_postep",
                       naglowek=naglowek, step=step, total=total),
                percent,
            )

        # Fragmenty krótsze niż próg – pomijamy, nie marnujemy kredytów
        if len(tresc) < przepis_tytuly.min_dlugosc_fragmentu:
            tytuly.append(
                f"{naglowek}: {przepis_tytuly.etykieta_fragment_zbyt_krotki}"
            )
            continue

        probka = tresc[:przepis_tytuly.max_dlugosc_probki]
        user_prompt = pr.buduj_prompt_uzytkownika(
            przepis_tytuly, naglowek=naglowek, probka=probka,
        )

        try:
            tytul_raw, _stop = cl.wywolaj_llm(
                klient,
                model=przepis_tytuly.model,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
                max_tokens=przepis_tytuly.max_tokens_wyjscia,
                temperature=przepis_tytuly.temperatura,
                timeout=timeout,
            )
            tytul_raw = tytul_raw.strip()

            # Nawet model tytułujący może odrzucić prompt (szczególnie przy
            # brutalnych treściach w treści rozdziału). Honorujemy tag ORAZ
            # (v18.23) odmowę klasyfikatora, która tagu nie zwraca.
            if _stop == cl.STOP_ODRZUCENIE or pr.wykryto_odrzucenie(tytul_raw):
                tytuly.append(
                    f"{naglowek}: "
                    f"{przepis_tytuly.etykieta_odrzucenie or '(Odrzucenie AI)'}"
                )
            elif not tytul_raw:
                # Pusty tytuł wyglądałby w pliku jak „Rozdział 1: ” — mówimy wprost.
                etykieta = przepis_tytuly.etykieta_blad_fragment or _ETYKIETA_BLEDU_AWARYJNA
                tytuly.append(f"{naglowek}: " + etykieta.replace(
                    "{blad}", i18n.t("rezyser.postprod_pusta_tresc")))
            else:
                tytuly.append(f"{naglowek}: {tytul_raw}")

        except cl.BladLimituLLM:
            tytuly.append(
                f"{naglowek}: {przepis_tytuly.etykieta_bled_brak_kredytow}"
            )
            return WynikTytulowania(
                tytuly=tytuly,
                przerwano_bledem=True,
                blad=i18n.t("rezyser.err_rate_limit"),
            )
        except Exception as exc:  # noqa: BLE001
            # v18.10 (audyt): timeout dostaje natywny komunikat i18n — bez tej
            # gałęzi user widział surowe EN z SDK, choć rate-limit obok był
            # zlokalizowany od dawna. v18.13: to samo dla przepełnionego okna
            # kontekstowego (próbka rozdziału bywa duża przy małym modelu).
            if isinstance(exc, cl.BladTimeoutLLM):
                komunikat = i18n.t("rezyser.err_timeout")
            elif isinstance(exc, cl.BladKontekstuLLM):
                komunikat = i18n.t("rezyser.err_kontekst")
            else:
                komunikat = str(exc)
            etykieta_bledu = przepis_tytuly.etykieta_blad_fragment or _ETYKIETA_BLEDU_AWARYJNA
            tytuly.append(f"{naglowek}: {etykieta_bledu.replace('{blad}', komunikat)}")
            return WynikTytulowania(
                tytuly=tytuly,
                przerwano_bledem=True,
                blad=komunikat,
            )

    return WynikTytulowania(tytuly=tytuly, przerwano_bledem=False, blad="")


# =============================================================================
# Postprodukcja `zakres: calosc` (v18.12): jeden call z całym plikiem projektu
# =============================================================================

# Timeout postprodukcji całościowej — wejście to cały plik projektu, a wyjście
# potrafi mieć kilka stron (default 8000 tokenów), więc 60 s tytułów to za
# mało. 300 s sprawdzone bojowo w prywatnym pomoście `audyt_hsl.py`.
TIMEOUT_POSTPROD_CALOSC = 300.0


# --- Walidacja karty publikacyjnej (v18.14) ------------------------------------
# KOTWICE PÓL SĄ ANGIELSKIE we wszystkich 9 paczkach — to nazwy pól formularza
# platformy publikacyjnej (ElevenReader), który istnieje wyłącznie po angielsku.
# Reżyser przepisuje je 1:1, więc karta MUSI nimi operować, choć jej treść jest
# w języku projektu. Ta sama zasada co przy tagach-kotwicach `[OBECNA FABUŁA]`
# w `rezyser/baza.yaml`: strukturalny znacznik, po którym orientuje się kod, nie
# podlega lokalizacji. Zmiana którejkolwiek z tych wartości wymaga zmiany
# w 9 promptach ORAZ tutaj.
KOTWICA_TYTUL = "Title:"   # wielka litera: "Subtitle:" jej NIE zawiera
KOTWICA_OPIS = "Description"
KOTWICA_GATUNKI = "Genres:"
KOTWICA_ODBIORCA = "Target audience:"
KOTWICA_DOJRZALOSC = "Mature content:"
KOTWICA_PROBKI = "Sample chapters:"
KOTWICA_OKLADKA = "Cover image prompt"
KOTWICA_WYDAWCA = "Publisher:"
KOTWICA_ISBN = "ISBN:"
KOTWICA_AUTOR = "Author profile:"

# Licznik w nagłówku opisu („Description (612/1000 characters):"). Model nie
# umie liczyć znaków — w pierwszym bojowym teście podał 612 przy faktycznych
# 701 — więc liczbę nadpisuje Python (`_popraw_licznik_opisu`).
_RE_LICZNIK_OPISU = re.compile(r"\(\s*\d+\s*/")


def _re_naglowka_pola(nazwa: str) -> re.Pattern:
    """Linia NAGŁÓWKA pola wielolinijkowego — po KSZTAŁCIE, nie po podciągu.

    Audyt 19.8.1: tytuł „Description of Night" porywał blok opisu, bo szukaliśmy
    pierwszej linii ZAWIERAJĄCEJ słowo. Dopuszczamy ozdobniki modelu przed
    nazwą pola (`**`, `#`, numerację) i nawias z licznikiem przed dwukropkiem.
    """
    return re.compile(
        r"^[\s*_#>\d.)-]*" + re.escape(nazwa)
        + r"\b[*_]*\s*(?:\([^)]*\))?\s*[*_]*\s*:"
    )


_RE_NAGLOWEK_OPISU = _re_naglowka_pola(KOTWICA_OPIS)
_RE_NAGLOWEK_OKLADKI = _re_naglowka_pola(KOTWICA_OKLADKA)

# Ozdobniki wokół pojedynczej wartości listy („**Prolog**", „Akt 1."). Nagłówek
# struktury z definicji nie ma interpunkcji zdaniowej (`ce.czy_moze_byc_naglowkiem`),
# więc kropka na końcu wpisu to zawsze ozdobnik modelu. `-`/`=` na brzegach
# obcina już `ce.czysty_naglowek`, więc to też tylko ozdobnik (myślnik listy
# `{rozdzialy}` przepisany razem z nazwą).
_ZNAKI_OZDOBNIKOW_WPISU = " *_.\t-="

# Typografia, która nie zmienia treści napisu: apostrof drukarski vs prosty,
# półpauza/pauza vs dywiz. Model przepisuje tytuł do promptu okładki raz tak,
# raz tak — to nie jest inny tytuł.
_TYPOGRAFIA = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "–": "-", "—": "-"})

# Cudzysłowy, w które model lubi ubrać tytuł lub nazwisko — przy porównaniu
# z promptem okładki nie są częścią wartości.
_ZNAKI_CUDZYSLOWU = "\"'„”“«»"

# Wartości pola „Mature content" — radio TAK/NIE w formularzu.
_WARTOSCI_DOJRZALOSCI = ("yes", "no")

# Ciąg wyglądający jak numer ISBN (≥9 cyfr z opcjonalnymi separatorami). Model
# NIE MA PRAWA go wymyślić — ISBN jest numerem rejestrowanym, a halucynacja
# wklejona do formularza to fałszywe oświadczenie wydawnicze.
_RE_ISBN_ZMYSLONY = re.compile(r"\d[\d\s\-]{8,}")

# Separatory listy wartości w jednej linii karty („Fantasy; Horror", „A, B").
_RE_SEPARATOR_WARTOSCI = re.compile(r"[;,]")


def _fragment_po_kotwicy(tekst: str, kotwica: str) -> str | None:
    """Reszta PIERWSZEJ linii zawierającej ``kotwica`` (``None`` = brak kotwicy).

    Szukamy „zawiera", nie „zaczyna się od": model lubi ozdobić linię
    numeracją albo pogrubieniem Markdown (``**Genres:** Fantasy``), a to nie
    powód, żeby uznać pole za nieobecne.
    """
    for linia in tekst.splitlines():
        poz = linia.find(kotwica)
        if poz >= 0:
            return linia[poz + len(kotwica):].strip(" *_:\t")
    return None


def _blok_opisu(tekst: str) -> str:
    """Treść pola „Description" — od jego kotwicy do następnego pola karty.

    Opis jest jedynym polem WIELOLINIJKOWYM, którego długość pilnuje platforma,
    więc liczymy go inaczej niż pola jednolinijkowe: bierzemy wszystko do
    najbliższej kolejnej kotwicy. Nagłówek linii (``Description (947/1000
    characters):``) odcinamy — nawias z licznikiem to instrukcja formatu, nie
    treść opisu, a jego doliczenie fałszowałoby wynik przy granicznych opisach.
    Znaki nowej linii między akapitami ZOSTAJĄ w wyniku: pole formularza jest
    wielowierszowe i liczy je do limitu jak każdy inny znak.
    """
    return _blok_pola(tekst, _RE_NAGLOWEK_OPISU, (
        KOTWICA_GATUNKI, KOTWICA_ODBIORCA, KOTWICA_DOJRZALOSC,
        KOTWICA_PROBKI, KOTWICA_ISBN,
    ))


def _blok_okladki(tekst: str) -> str:
    """Treść pola „Cover image prompt" — do następnego pola karty."""
    return _blok_pola(tekst, _RE_NAGLOWEK_OKLADKI, (
        KOTWICA_WYDAWCA, KOTWICA_ISBN, KOTWICA_AUTOR,
    ))


def _blok_pola(tekst: str, naglowek: re.Pattern, kolejne: tuple[str, ...]) -> str:
    """Pole wielolinijkowe: od linii-nagłówka do linii z którąś z ``kolejne``.

    Treść po dwukropku nagłówka liczy się do pola, ale bez ozdobników
    Markdown — ``**Description (…):**`` zostawiało `**` jako „treść"
    (audyt 19.8.1: licznik zawyżony o 3).
    """
    linie = tekst.splitlines()
    for start, linia in enumerate(linie):
        m = naglowek.match(linia)
        if m:
            break
    else:
        return ""
    zebrane: list[str] = []
    reszta_naglowka = linie[start][m.end():].strip(" *_\t")
    if reszta_naglowka:
        zebrane.append(reszta_naglowka)
    for linia in linie[start + 1:]:
        if any(k in linia for k in kolejne):
            break
        zebrane.append(linia)
    return "\n".join(zebrane).strip()


def _popraw_licznik_opisu(tekst: str) -> str:
    """Nadpisuje licznik w nagłówku „Description (N/limit …)" faktyczną długością.

    Model deklaruje liczbę znaków, ale jej nie liczy — reżyser widziałby
    fałszywą wartość tuż nad polem z limitem. Zmieniamy tylko samą liczbę
    i tylko W NAGŁÓWKU (do jego dwukropka) — opis zaczęty w tej samej linii
    może mieć własny nawias z liczbą. Brak licznika = bez zmian.
    """
    linie = tekst.split("\n")
    for i, linia in enumerate(linie):
        m = _RE_NAGLOWEK_OPISU.match(linia)
        if m:
            znaki = len(_blok_opisu(tekst))
            glowa = _RE_LICZNIK_OPISU.sub(f"({znaki}/", linia[:m.end()], count=1)
            linie[i] = glowa + linia[m.end():]
            return "\n".join(linie)
    return tekst


def formatuj_liste_rozdzialow(nazwy: list[str]) -> str:
    """Lista rozdziałów mostu dla placeholdera ``{rozdzialy}`` — jeden na linię."""
    return "\n".join(f"- {n}" for n in nazwy)


def _wartosc_bez_cudzyslowu(wartosc: str) -> str:
    return wartosc.strip().strip(_ZNAKI_CUDZYSLOWU).strip()


def _wpis_listy(wartosc: str) -> str:
    """Pojedyncza wartość listy bez cudzysłowów i ozdobników Markdown."""
    return _wartosc_bez_cudzyslowu(
        wartosc.strip(_ZNAKI_OZDOBNIKOW_WPISU)).strip(_ZNAKI_OZDOBNIKOW_WPISU)


def _do_porownania(tekst: str) -> str:
    """Casefold + jednolita typografia + zwinięte białe znaki."""
    return " ".join(tekst.translate(_TYPOGRAFIA).casefold().split())


def _nieznane_probki(linia: str, rozdzialy: list[str]) -> list[str]:
    """Wartości pola „Sample chapters", których nie ma wśród rozdziałów mostu.

    Kontrakt promptu to średnik. Nazwa rozdziału nadana przez narzędzie tytułów
    może jednak sama zawierać średnik albo przecinek („Rozdział 3: Ogień, woda"),
    więc od każdej pozycji próbujemy NAJDŁUŻSZEGO sklejenia kolejnych kawałków,
    które jest znanym rozdziałem. Przecinek sprawdzamy dopiero wtedy, gdy wpis
    ze średnika nie pasuje w żaden sposób.
    """
    znane = {_do_porownania(n) for n in rozdzialy}
    kawalki = linia.split(";")
    nieznane: list[str] = []
    i = 0
    while i < len(kawalki):
        for j in range(len(kawalki), i, -1):
            if _do_porownania(_wpis_listy(";".join(kawalki[i:j]))) in znane:
                i = j
                break
        else:
            wpis = _wpis_listy(kawalki[i])
            i += 1
            if not wpis:
                continue
            czesci = [_do_porownania(_wpis_listy(c)) for c in wpis.split(",")]
            czesci = [c for c in czesci if c]
            if len(czesci) > 1 and all(c in znane for c in czesci):
                continue
            nieznane.append(wpis)
    return nieznane


def waliduj_karte_publikacji(
    przepis: pr.PrzepisRezysera, tekst: str,
    rozdzialy: list[str] | None = None,
) -> list[str]:
    """Miękka walidacja karty publikacyjnej — lista zlokalizowanych ostrzeżeń.

    Uruchamiana dla przepisów, które deklarują zamknięte zbiory wartości
    (``gatunki_dozwolone`` / ``odbiorcy_dozwoleni``) albo limit opisu
    (``limit_znakow_opisu``, od v19.8.2 także ``min_znakow_opisu``). Prompt
    podaje modelowi te same dane, ale prompt to prośba, nie kontrakt: bez
    sprawdzenia halucynowana kategoria („Epic Fantasy Saga") albo opis na
    1400 znaków wracają do reżysera jako gotowe do wklejenia,
    a formularz platformy odrzuca je dopiero po wypełnieniu całego kreatora.

    MIĘKKA celowo: wynik jest opłaconym callem i pozostaje użyteczny w całości
    (reżyser sam skróci opis albo wybierze inny gatunek). Nic nie blokujemy —
    tylko mówimy wprost, co wymaga ręcznej korekty. Pusta lista = karta zgodna.

    ``rozdzialy`` (v19.8.1) = nazwy rozdziałów mostu (:func:`ce.nazwy_rozdzialow`)
    — jedyne wartości, które formularz pokaże do wyboru jako próbkę. ``None``
    = nie sprawdzamy (wołający nie zna treści projektu).
    """
    ostrzezenia: list[str] = []

    if przepis.limit_znakow_opisu or przepis.min_znakow_opisu:
        opis = _blok_opisu(tekst)
        # Brak nagłówka pola to BRAK POLA, nie opis na 0 znaków — dolny próg
        # (v19.8.2) mówiłby wtedy „rozwiń opis", którego karta w ogóle nie ma.
        if not any(_RE_NAGLOWEK_OPISU.match(l) for l in tekst.splitlines()):
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_brak_pola", pole=KOTWICA_OPIS))
        elif przepis.limit_znakow_opisu and len(opis) > przepis.limit_znakow_opisu:
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_opis",
                znaki=len(opis), limit=przepis.limit_znakow_opisu,
            ))
        elif przepis.min_znakow_opisu and len(opis) < przepis.min_znakow_opisu:
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_opis_krotki",
                znaki=len(opis), minimum=przepis.min_znakow_opisu,
            ))

    if przepis.gatunki_dozwolone:
        linia = _fragment_po_kotwicy(tekst, KOTWICA_GATUNKI)
        if linia is None:
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_brak_pola", pole=KOTWICA_GATUNKI))
        else:
            dozwolone = {g.casefold() for g in przepis.gatunki_dozwolone}
            obce = [
                w.strip() for w in _RE_SEPARATOR_WARTOSCI.split(linia)
                if w.strip() and w.strip().casefold() not in dozwolone
            ]
            if obce:
                ostrzezenia.append(i18n.t(
                    "rezyser.publikacja_ostrz_gatunki",
                    wartosci="; ".join(obce)))

    if przepis.odbiorcy_dozwoleni:
        linia = _fragment_po_kotwicy(tekst, KOTWICA_ODBIORCA)
        if linia is None:
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_brak_pola", pole=KOTWICA_ODBIORCA))
        elif linia.casefold() not in {o.casefold() for o in przepis.odbiorcy_dozwoleni}:
            ostrzezenia.append(i18n.t(
                "rezyser.publikacja_ostrz_odbiorca",
                wartosc=linia, dozwolone="; ".join(przepis.odbiorcy_dozwoleni)))

    # Pola obowiązkowe formularza, których treści nie da się zwalidować (są
    # decyzją autora), ale ich BRAK blokuje publikację — sprawdzamy obecność.
    # Tylko dla karty, która i tak zna kanon gatunków (inne narzędzia
    # `zakres: calosc` — np. raport z audytu — nie mają tych pól).
    if przepis.gatunki_dozwolone:
        for kotwica in (KOTWICA_TYTUL, KOTWICA_DOJRZALOSC, KOTWICA_PROBKI):
            linia = _fragment_po_kotwicy(tekst, kotwica)
            if not linia:
                ostrzezenia.append(i18n.t(
                    "rezyser.publikacja_ostrz_brak_pola", pole=kotwica))
            elif (kotwica == KOTWICA_DOJRZALOSC
                    and not any(w in linia.casefold()
                                for w in _WARTOSCI_DOJRZALOSCI)):
                ostrzezenia.append(i18n.t(
                    "rezyser.publikacja_ostrz_brak_pola", pole=kotwica))
            elif kotwica == KOTWICA_PROBKI and rozdzialy is not None:
                nieznane = _nieznane_probki(linia, rozdzialy)
                if nieznane:
                    ostrzezenia.append(i18n.t(
                        "rezyser.publikacja_ostrz_probki",
                        wartosci="; ".join(nieznane),
                        rozdzialy="; ".join(rozdzialy)))

        # Napis na okładce musi być TYM tytułem, który trafia do formularza —
        # w pierwszym bojowym teście model skrócił „Kontynent Marzeń: Śledztwo
        # Gospodarcze" do „KONTYNENT MARZEŃ". Porównanie po casefold, bo
        # wersaliki na okładce są decyzją typograficzną, nie inną treścią.
        okladka = _blok_okladki(tekst)
        if okladka:
            okladka_cf = _do_porownania(okladka)
            tytul = _wartosc_bez_cudzyslowu(
                _fragment_po_kotwicy(tekst, KOTWICA_TYTUL) or "")
            if tytul and _do_porownania(tytul) not in okladka_cf:
                ostrzezenia.append(i18n.t(
                    "rezyser.publikacja_ostrz_okladka_tytul", tytul=tytul))
            autor = _wartosc_bez_cudzyslowu(
                _fragment_po_kotwicy(tekst, KOTWICA_AUTOR) or "")
            # Dopisek modelu po nazwisku („Mara (pseudonim z Księgi Świata)",
            # „Mara — autorka") nie trafia na okładkę; porównujemy samo nazwisko.
            autor = re.split(r"\s+[(—–-]", autor, maxsplit=1)[0].strip()
            # `[do uzupełnienia ręcznie]` (w każdym języku paczki) zaczyna się
            # nawiasem — wtedy nazwiska na okładce być nie może, nie sprawdzamy.
            if (autor and not autor.startswith("[")
                    and _do_porownania(autor) not in okladka_cf):
                ostrzezenia.append(i18n.t(
                    "rezyser.publikacja_ostrz_okladka_autor", autor=autor))

        isbn = _fragment_po_kotwicy(tekst, KOTWICA_ISBN)
        if isbn and _RE_ISBN_ZMYSLONY.search(isbn):
            ostrzezenia.append(i18n.t("rezyser.publikacja_ostrz_isbn"))

    return ostrzezenia


def wykonaj_postprodukcje_calosc(
    klient: Any,
    przepis: pr.PrzepisRezysera,
    pelny_tekst: str,
    ksiega: str | None = None,
    on_postep: PostepCallback | None = None,
    timeout: float = TIMEOUT_POSTPROD_CALOSC,
) -> WynikPostprodukcjiCalosc:
    """Postprodukcja ``zakres: calosc``: jeden call LLM z całym plikiem projektu.

    Generalizacja wzorca prywatnego pomostu ``audyt_hsl.py`` (raport z audytu
    całego kursu). Algorytm:

        1. Prompt user składany z bloków rozdzielonych pustą linią:
           - opcjonalny blok Księgi Świata (:func:`pr.buduj_prompt_ksiegi` —
             tylko gdy ``ksiega`` niepusta ORAZ przepis ma
             ``prompt_ksiegi_szablon``),
           - treść z ``prompt_uzytkownika_szablon`` (placeholder ``{tresc}``);
             przepis bez szablonu → sam ``pelny_tekst`` (instrukcję niesie
             wtedy wyłącznie prompt systemowy).
        2. Jeden call ``cl.wywolaj_llm`` z ``max_tokens=przepis.
           max_tokens_wyjscia`` (default 8000 z loadera).
        3. Tag odrzucenia → ``odrzucone=True`` (bez zapisu/prezentacji).
        4. ``stop_reason=="max_tokens"`` → miękkie ostrzeżenie o ucięciu,
           wynik pozostaje użyteczny (konwencja ``generuj_fragment``);
           wyjątek: Pamięć Długotrwała, tam ucięcie to błąd bez zapisu.

    Rate-limit i timeout wracają jako typowany wynik (``przerwano_bledem``);
    pozostałe wyjątki propagują — łapie je siatka bezpieczeństwa workera GUI
    (``bledy_ai.zapisz_diagnostyke`` + centralny maper komunikatów).
    """
    if on_postep:
        on_postep(i18n.t("rezyser.postprod_postep_generowanie"), 0)

    system_prompt = pr.buduj_prompt_systemowy(przepis)

    czesci: list[str] = []
    blok_ksiegi = pr.buduj_prompt_ksiegi(przepis, ksiega or "")
    if blok_ksiegi:
        czesci.append(blok_ksiegi)
    # v19.8.1: rozdziały TAK, jak podzieli je most ElevenLabs — karta
    # publikacyjna wybiera z nich próbkę (`{rozdzialy}`), a walidator sprawdza
    # wybór. Przepis bez tego placeholdera po prostu go nie używa.
    rozdzialy = ce.nazwy_rozdzialow(pelny_tekst)
    tresc = pr.buduj_prompt_uzytkownika(
        przepis, tresc=pelny_tekst,
        rozdzialy=formatuj_liste_rozdzialow(rozdzialy),
    )
    if not tresc:
        tresc = pelny_tekst
    elif pelny_tekst and pelny_tekst not in tresc:
        # Siatka bezpieczeństwa (audyt 18.12, ŚREDNIA-4): zepsuty szablon
        # (np. samotna `{` → `_format_bezpiecznie` oddaje SUROWY szablon
        # z literalnym {tresc}) wysłałby opłacony call BEZ treści projektu.
        # Doklejamy treść na końcu — prompt mniej elegancki, ale call ma sens.
        tresc = tresc + "\n\n" + pelny_tekst
    czesci.append(tresc)
    prompt_user = "\n\n".join(czesci)

    try:
        tekst, stop_reason = cl.wywolaj_llm(
            klient,
            model=przepis.model,
            system=system_prompt,
            messages=[{"role": "user", "content": prompt_user}],
            max_tokens=przepis.max_tokens_wyjscia,
            temperature=przepis.temperatura,
            timeout=timeout,
        )
    except cl.BladLimituLLM:
        return WynikPostprodukcjiCalosc(
            przerwano_bledem=True,
            blad=i18n.t("rezyser.err_rate_limit"),
        )
    except cl.BladTimeoutLLM:
        return WynikPostprodukcjiCalosc(
            przerwano_bledem=True,
            blad=i18n.t("rezyser.err_timeout"),
        )
    except cl.BladKontekstuLLM:
        # v18.13: payload przekroczył okno kontekstowe modelu. Najczęstszy
        # adresat: własny endpoint `openai_compat` z modelem 32k/64k puszczony
        # na duży projekt. Typowany wynik (nie goły wyjątek), żeby user dostał
        # instrukcję co zrobić zamiast angielskiej treści z SDK.
        return WynikPostprodukcjiCalosc(
            przerwano_bledem=True,
            blad=i18n.t("rezyser.err_kontekst"),
        )

    tekst = (tekst or "").strip()

    # v18.23: `refusal` PRZED testem pustej treści — inaczej odmowa
    # klasyfikatora (która nie zwraca tagu ani tekstu) trafiłaby w gałąź
    # „pusta treść" i user zobaczyłby błąd zamiast informacji o odmowie.
    if stop_reason == cl.STOP_ODRZUCENIE or pr.wykryto_odrzucenie(tekst):
        return WynikPostprodukcjiCalosc(odrzucone=True)

    if not tekst:
        return WynikPostprodukcjiCalosc(
            przerwano_bledem=True,
            blad=i18n.t("rezyser.postprod_pusta_tresc"),
        )

    # 19.24: Pamięć Długotrwała zastępuje poprzednią i przesuwa anchor, więc
    # ucięta skasowałaby po cichu końcówkę fabuły z pamięci modelu.
    if stop_reason == "max_tokens" and przepis.rola == pr.ROLA_PAMIEC_DLUGOTRWALA:
        return WynikPostprodukcjiCalosc(
            tekst=tekst,
            przerwano_bledem=True,
            blad=i18n.t("rezyser.pamiec_ucieta_tresc"),
        )

    ostrzezenie = ""
    if stop_reason == "max_tokens":
        ostrzezenie = i18n.t("rezyser.postprod_ucieta_tresc")

    # v18.14: miękka walidacja karty publikacyjnej. No-op dla narzędzi bez
    # zamkniętych zbiorów wartości (raport, audyt) — patrz
    # `waliduj_karte_publikacji`.
    if przepis.limit_znakow_opisu or przepis.min_znakow_opisu:
        tekst = _popraw_licznik_opisu(tekst)
    uwagi = waliduj_karte_publikacji(przepis, tekst, rozdzialy)
    if uwagi:
        blok = (
            i18n.t("rezyser.publikacja_ostrz_naglowek") + "\n\n"
            + "\n".join(f"• {u}" for u in uwagi)
        )
        ostrzezenie = f"{ostrzezenie}\n\n{blok}" if ostrzezenie else blok

    if on_postep:
        on_postep(i18n.t("rezyser.postprod_postep_gotowe"), 100)

    return WynikPostprodukcjiCalosc(tekst=tekst, ostrzezenie=ostrzezenie)


# =============================================================================
# Wnioskowanie kodu ISO języka treści (v17.9, Obszar 3b)
# =============================================================================

def wywnioskuj_kod_jezyka(
    klient:           Any,
    jezyk_odpowiedzi: str,
    dozwolone:        "set[str] | list[str]",
    timeout:          float = 30.0,
) -> str | None:
    """Wnioskuje kod ISO 639-1 języka treści z prozaicznego ``jezyk_odpowiedzi``.

    Używane, gdy lingwista zostawił ``kod_jezyka`` puste w przepisie (paczki
    shippowane mają je wypełnione, więc to ścieżka awaryjna). Mikrorequest LLM
    w stylu :mod:`tlumacz_ai`: krótki prompt, ``temperature=0``, zwraca GOŁY
    dwuliterowy kod.

    Walidacja (decyzja 2a): wynik MUSI należeć do ``dozwolone`` — zwykle
    zainstalowane pakiety UI (``i18n.dostepne_jezyki_ui()``), bo tylko dla nich
    nagłówki struktury wyrenderują się natywnie. Cokolwiek innego (halucynacja,
    kod nieobsługiwanego języka, pusta odpowiedź) → ``None``; wołający (GUI)
    pokazuje wtedy błąd reżyserowi i NIE wstawia nagłówka.

    Nigdy nie rzuca — błąd sieci/SDK także daje ``None`` (degradacja do błędu
    dla reżysera, nie crash wątku tła).
    """
    dozwolone_set = {str(k).strip().lower() for k in dozwolone}
    system = (
        "You map a natural-language description of a language (often given in a "
        "locative or otherwise inflected form, in any language) to its ISO 639-1 "
        "two-letter code. Respond with ONLY the two-letter lowercase code and "
        "nothing else. Examples: 'polsku' -> pl, 'angielsku' -> en, "
        "'fińsku' -> fi, 'suomeksi' -> fi, 'auf Deutsch' -> de, "
        "'по-русски' -> ru."
    )
    try:
        raw_txt, _stop = cl.wywolaj_llm(
            klient,
            model="claude-sonnet-5-6",
            system=system,
            messages=[{"role": "user", "content": jezyk_odpowiedzi}],
            temperature=0,
            max_tokens=16,
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001 — każdy błąd API/SDK = brak kodu, nie crash
        return None

    raw = raw_txt.strip().lower()
    m = re.search(r"[a-z]{2}", raw)
    kod = m.group(0) if m else ""
    return kod if kod in dozwolone_set else None


# =============================================================================
# v17.11.1: samowystarczalny resolver ISO (cache + retry) + bramka językowa
# =============================================================================
# Problem: lingwista/reżyser wpisywał `jezyk_odpowiedzi: fińsku`, ale `kod_jezyka`
# zostawiał „pl" (lub puste) — silnik brał wpisany kod PO CICHU, dając rozjazd
# „treść fińska / nagłówki polskie". Decyzja D1 (Wariant A): kod ISO ustalamy
# ZAWSZE z `jezyk_odpowiedzi` (przez cache, więc bez spamu API), a wpisany
# `kod_jezyka` traktujemy tylko jako fallback offline; rozjazd → jawne
# ostrzeżenie dla reżysera (uciszamy każdego, kto sądził, że sam
# `jezyk_odpowiedzi` wystarcza).


@dataclass
class RozwiazanieKodu:
    """Wynik :func:`rozwiaz_kod_jezyka` — kod ISO + skąd pochodzi + flaga rozjazdu.

    Attributes:
        kod:            Rozwiązany 2-literowy ISO 639-1, albo ``None`` gdy nie
                        udało się ustalić (brak API + brak sensownego fallbacku).
        zrodlo:         ``"cache"`` | ``"llm"`` | ``"fallback_yaml"`` | ``"brak"``
                        — diagnostyka / decyzja GUI (warn vs dialog edukacyjny).
        rozjazd_z_yaml: ``True`` gdy PEWNY kod (cache/llm) ≠ niepuste, inne
                        `kod_jezyka` wpisane w YAML → GUI pokazuje ostrzeżenie.
        yaml_kod:       Oryginalny wpisany `kod_jezyka` (do treści komunikatu).
    """

    kod: str | None
    zrodlo: str
    rozjazd_z_yaml: bool
    yaml_kod: str


def rozwiaz_kod_jezyka(
    klient:           Any,
    jezyk_odpowiedzi: str,
    kod_jezyka_yaml:  str,
    dozwolone:        "set[str] | list[str]",
    *,
    retry:            int = 2,
    timeout:          float = 30.0,
) -> RozwiazanieKodu:
    """Ustala kod ISO treści z `jezyk_odpowiedzi` — cache → LLM (2 retry) → fallback.

    Kolejność (samowystarczalność, D1 Wariant A):
      1. **Cache** ``runtime/jezyki_iso.json`` (klucz = znormalizowany
         `jezyk_odpowiedzi`) — trafienie zwraca kod bez API.
      2. **Mikrorequest LLM** (`wywnioskuj_kod_jezyka`) z maks. ``retry``
         powtórkami (domyślnie 2 → łącznie 3 próby; chroni przed transient
         network error). Sukces → zapis do cache.
      3. **Fallback offline** do wpisanego `kod_jezyka_yaml`, jeśli jest w
         ``dozwolone`` (brak API / wyczerpane próby). Inaczej ``kod=None``
         (GUI pokaże dialog edukacyjny).

    `rozjazd_z_yaml` ustawiamy tylko dla PEWNEGO kodu (cache/llm) — fallback do
    YAML z definicji się z nim zgadza, więc nie ostrzega o sobie samym.
    """
    dozwolone_set = {str(k).strip().lower() for k in dozwolone}
    yaml_kod = (kod_jezyka_yaml or "").strip().lower()
    klucz = (jezyk_odpowiedzi or "").strip().lower()

    cache = cr.wczytaj_cache_iso()
    z_cache = cache.get(klucz)
    if z_cache and z_cache in dozwolone_set:
        return RozwiazanieKodu(
            z_cache, "cache", bool(yaml_kod) and z_cache != yaml_kod, yaml_kod,
        )

    if klient is not None and klucz:
        for _ in range(max(0, retry) + 1):
            kod = wywnioskuj_kod_jezyka(klient, jezyk_odpowiedzi, dozwolone, timeout)
            if kod:
                cache[klucz] = kod
                cr.zapisz_cache_iso(cache)
                return RozwiazanieKodu(
                    kod, "llm", bool(yaml_kod) and kod != yaml_kod, yaml_kod,
                )

    if yaml_kod in dozwolone_set:
        return RozwiazanieKodu(yaml_kod, "fallback_yaml", False, yaml_kod)
    return RozwiazanieKodu(None, "brak", False, yaml_kod)


def _wykryty_inny_jezyk(tekst: str, oczekiwany_kod: str) -> str | None:
    """Bramka językowa (#1B): zwraca PEWNIE wykryty inny kod ISO albo ``None``.

    Korzysta z `core_poliglota.wykryj_jezyk_zrodlowy`, które przy niepewności
    (tekst za krótki, brak sygnału, brak Lingua) zwraca ``fallback``. Podajemy
    `fallback=oczekiwany_kod`, więc niepewna detekcja daje ``wykryty ==
    oczekiwany`` → ``None`` (D2: przy niepewności UFAMY renderowi, nie korygujemy).
    Tylko PEWNY, inny wynik → zwracamy go (sygnał do jednej korekty)."""
    if not oczekiwany_kod or not tekst or not tekst.strip():
        return None
    wykryty = cp.wykryj_jezyk_zrodlowy(tekst, fallback=oczekiwany_kod)
    return wykryty if wykryty != oczekiwany_kod else None


def _komunikat_korekty_jezyka(jezyk_odpowiedzi: str, wykryty: str) -> dict[str, str]:
    """User-message wymuszający przetłumaczenie WARTOŚCI na język treści
    (po angielsku, spójnie z resztą self-correction w tym module — D2/„po en").

    Rola ``user`` (nie ``system``): Anthropic nie przyjmuje dowolnych wiadomości
    ``system`` w ``messages`` — kolejne ``user`` API skleja w jedną turę."""
    return {
        "role": "user",
        "content": (
            f"YOUR PREVIOUS OUTPUT WAS WRITTEN IN THE WRONG LANGUAGE "
            f"(detected ISO: '{wykryty}'). The target content language is "
            f"'{jezyk_odpowiedzi}'. Regenerate the SAME content, but translate "
            f"ALL human-readable VALUES into '{jezyk_odpowiedzi}'. Keep the JSON "
            f"structure, field names, audio tags and speaker names UNCHANGED — "
            f"translate only the narrative/prose values."
        ),
    }


def _segment_systemowy(komunikat: dict) -> dict:
    """Z meta-wiadomości ``messages`` (rola ``user`` — Anthropic) robi segment
    ``system`` dla ``openai_compat``.

    Retry-walidacja i korekta języka to instrukcje meta (nie wkład użytkownika) —
    w payloadzie z rolami należą do ``system``. Anthropic dostaje je dalej jako
    kolejny ``user`` (kolejne ``user`` API i tak skleja), więc filar bez zmian."""
    return {"rola": "system", "content": komunikat["content"]}
