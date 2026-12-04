"""
manager_regul_szablony.py – Szablony i prompty dla Managera Reguł.

Moduł trzyma gotowe teksty YAML-i do utworzenia (szablony) oraz prompty
(po angielsku — język roboczy agentów kodujących) dla agentów AI, które
wygenerują trudne merytorycznie reguły zamiast zwykłego Kowalskiego.

Szablony (``yaml``) i prompty (``prompt``) są budowane bezpośrednio tutaj.
Jedyny element lokalizowany to ``uwagi`` (notatka „Dalsze kroki" widoczna
w GUI) — od E2 składana z kluczy ``manager.uwagi.*`` w
``dictionaries/<kod>/gui/ui.yaml`` przez :func:`_uwagi`, więc moduł importuje
:mod:`i18n` (i podąża za językiem UI aplikacji).

Używany przez ``gui_manager_regul.ManagerRegulPanel`` podczas akcji
„Nowy…". Dla każdego typu reguły funkcja zwraca słownik:

    {
        "tryb":     "SZABLON" | "PROMPT" | "SZABLON_I_PROMPT",
        "yaml":     "<tekst szablonu YAML>"     (gdy dostępny),
        "prompt":   "<tekst promptu dla AI>"    (gdy dostępny),
        "docelowy": "<ścieżka względna w dictionaries/>",
        "uwagi":    "<krótki opis dla użytkownika>",
    }

Teksty bazowe są wzorowane NA POLSKICH PLIKACH z ``dictionaries/pl/``
(stan na wersję 13.0). Jeśli zmieniasz polskie reguły – warto
zsynchronizować szablony tutaj.
"""

from __future__ import annotations

import re
import sys

import yaml

import core_poliglota
import i18n
import jezyki_lingua
import przepisy_rezysera as pr
import sciezki
from przepisy_rezysera import (
    POWOD_KSZTALT,
    POWOD_PARSE,
    opis_bledu_yaml,
    zglos_pominiecie,
)


# =============================================================================
# Pomocnicze: składanie notatki „Dalsze kroki" (uwagi) z kluczy i18n
# =============================================================================
def _czy_frozen() -> bool:
    """``True`` w paczce PyInstaller (zainstalowana apka), ``False`` ze źródła.

    Wzorzec spójny z ``sciezki._wyznacz_baze`` i ``main._on_aktualizacja_dostepna``
    — jedynym wiarygodnym sygnałem „to skompilowana paczka" jest ``sys.frozen``.
    """
    return bool(getattr(sys, "frozen", False))


def _uwagi(klucz_typu: str, **kwargs: str) -> str:
    """Składa lokalizowaną notatkę „Dalsze kroki" dla :class:`WynikKreatoraDialog`.

    Trzy akapity (klucze ``manager.uwagi.*`` w ``ui.yaml``):
      1. nota specyficzna dla typu reguły (``klucz_typu``),
      2. ``jezyk_agenta`` — prompt jest po angielsku, język wyjścia natywny,
      3. akapit środowiskowy: ``srodowisko_frozen`` (zainstalowana paczka) albo
         ``srodowisko_zrodlo`` (uruchomienie ze źródła repo) — wg :func:`_czy_frozen`.

    ``kwargs`` (``jezyk_bazowy``, ``id_pliku``) trafiają do ``str.format`` w
    :func:`i18n.t`; nadmiarowe klucze są ignorowane, więc bezpiecznie podajemy
    je do wszystkich trzech wywołań.
    """
    srodowisko = "srodowisko_frozen" if _czy_frozen() else "srodowisko_zrodlo"
    return "\n\n".join((
        i18n.t(f"manager.uwagi.{klucz_typu}", **kwargs),
        i18n.t("manager.uwagi.jezyk_agenta", **kwargs),
        i18n.t(f"manager.uwagi.{srodowisko}", **kwargs),
    ))


# =============================================================================
# Marker miejsca do uzupełnienia — JEDNO źródło wzorca (v19.4)
# =============================================================================
# Szablony niżej oznaczają każde miejsce, którego nie potrafią wypełnić same,
# markerem `<FILL …>` (wariant `<FILL NATIVELY in <język>: …>` dla treści, która
# ma być natywna, oraz `<FILL IN: …>` dla listy do dopisania). Marker rozciąga
# się na wiele linii, bo instrukcja dla wykonawcy bywa akapitem.
#
# DLACZEGO TO MA DETEKTOR. Niewypełniony szablon NIE JEST martwy: `szablon_akcent`
# zapisuje dwie realne reguły (`ch → h`, `Ch → H`), a silnik dispatchuje warianty
# po polu `kategoria`, nie po nazwie — więc taki plik wchodzi do paczki jako
# ŻYWY akcent robiący jedną bezsensowną zamianę, pod etykietą od użytkownika
# (zmierzone 2026-09-17, test bojowy 3). Do v19.3.1 nie ścigał tego NIKT: `grep`
# po „FILL" w całym repozytorium trafiał wyłącznie w ten plik, czyli w producenta.
#
# Wzorzec jest tutaj, a nie w detektorach, bo tutaj są markery — a że jest
# wzorcem, nie literałem wplecionym w dziewięć f-stringów, jego zgodność
# z szablonami pilnuje `test_manager_kontrakt.test_kazdy_szablon_ma_marker`.
_RE_MARKER_SZKICU = re.compile(r"<\s*FILL\b[^>]*>", re.IGNORECASE)


def znajdz_markery_szkicu(tekst: str) -> list[str]:
    """Zwraca wszystkie markery `<FILL …>` z tekstu pliku, w kolejności.

    Pracuje na SUROWYM tekście, nie na sparsowanym YAML-u, bo większość markerów
    siedzi w KOMENTARZACH (nagłówek pliku, opis pipeline'u), które `yaml.safe_load`
    wyrzuca. Pusta lista = plik nie jest niewypełnionym szablonem.

    Wołają to dwa światy: :func:`gui_diagnostyka.przeskanuj_szkice` (rejestr
    pominięć w aplikacji, żeby autor paczki zobaczył swój szkic) oraz
    `audyt_podstaw` (bramka — szkic nie ma prawa wejść do wydania).
    """
    if not isinstance(tekst, str):
        return []
    return [m.group(0) for m in _RE_MARKER_SZKICU.finditer(tekst)]


# Podfolder, którego skan szkiców NIE obejmuje. Nie jest to wyjątek „bo się nie
# zgadza", ale ZAKRES: żadna ścieżka aplikacji nie zapisuje tam szablonu —
# `gui/ui.yaml` generuje `buduj_wielojezyczne_ui.py`, a `gui/dokumentacja/*.yaml`
# `buduj_wielojezyczne_docs.py`; kreator nie ma dla `gui/` ani jednego typu
# (świadoma decyzja: paczka end-usera nie zawiera autotłumaczy).
#
# Bez tego wykluczenia bramka blokuje wydanie na WSZYSTKICH dziewięciu paczkach,
# i to słusznie z jej punktu widzenia: `ui.yaml` MUSI móc mówić o markerze, bo
# nota „Dalsze kroki" dla nowego języka bazowego brzmi „szablon `podstawy.yaml`
# ma markery `<FILL NATIVELY>`" (zmierzone 2026-09-17, pierwszy przebieg bramki
# = 9 trafień). Bramka `audyt_podstaw` nie ma baseline'u, więc cytat markera
# w podręczniku też zatrzymywałby build bez drogi wyjścia poza przepisaniem
# prozy — a to jest dokładnie anty-wzorzec „hałaśliwej bramki".
_FOLDER_POZA_SKANEM_SZKICOW = "gui"


def pliki_do_skanu_szkicow(folder_paczki) -> list:
    """Pliki paczki, w które kreator Managera Reguł potrafi zapisać szablon.

    Obchód jest REKURENCYJNY (minus :data:`_FOLDER_POZA_SKANEM_SZKICOW`), a nie
    oparty na liście podfolderów językowych — lista byłaby lustrem
    `core_poliglota._PODFOLDERY_JEZYKOWE` do synchronizowania przy każdej
    zmianie struktury, czyli tym samym długiem, co każda inna tabela
    odwzorowująca zawartość `dictionaries/`. Nowy podfolder paczki wchodzi więc
    w zakres sam. Koszt zmierzony 2026-09-17: 342 pliki, 4 MiB na dziewięć
    paczek — bez znaczenia dla naciśnięcia przycisku.

    Args:
        folder_paczki: ``Path`` do `dictionaries/<kod>/`.

    Returns:
        Posortowana lista ``Path`` (pusta, gdy folderu nie ma).
    """
    if not folder_paczki.is_dir():
        return []
    return sorted(
        p for p in folder_paczki.rglob("*.yaml")
        if p.is_file()
        and _FOLDER_POZA_SKANEM_SZKICOW not in p.relative_to(folder_paczki).parts
    )


def opis_markerow(markery: list[str], limit: int = 110) -> str:
    """Szczegół techniczny do raportu: ile markerów i jak zaczyna się pierwszy.

    Marker jest po angielsku (to instrukcja dla modelu albo lingwisty) i taki
    trafia do raportu — użytkownik ma go ODNALEŹĆ w pliku, więc tłumaczenie
    uniemożliwiłoby dopasowanie.
    """
    if not markery:
        return ""
    pierwszy = " ".join(markery[0].split())
    if len(pierwszy) > limit:
        pierwszy = pierwszy[:limit].rstrip() + "…"
    return f"{len(markery)} × <FILL …>, pierwszy: {pierwszy}"


# =============================================================================
# Pomocnicze stałe – lista typów obsługiwanych przez kreator
# =============================================================================
TYP_JEZYK_BAZOWY         = "jezyk_bazowy"
TYP_AKCENT               = "akcent"             # fonetyczny cross-language
TYP_AKCENT_OCZYSZCZENIE  = "akcent_oczyszczenie"  # preprocessor bez fonetyki
TYP_AKCENT_NAPRAWIACZ    = "akcent_naprawiacz"    # wstrzykuje ISO do HTML/DOCX
TYP_SZYFR_ZAMIANY        = "szyfr_zamiany"
TYP_SZYFR_ALGORYTM       = "szyfr_algorytm"
TYP_TRYB_REZYSERA        = "tryb_rezysera"
TYP_TRYB_OPOWIESCI       = "tryb_opowiesci"   # PROMPT-only: wymaga okablowania w Pythonie
TYP_POSTPRODUKCJA        = "postprodukcja"

# Kolejność typów w ComboBox-ie kreatora (= priorytet A11y). Etykiety i opisy
# NIE są tu hardkodowane — rezydują w i18n pod kluczami `manager.typ.<id>.etykieta`
# i `manager.typ.<id>.opis` (patrz dictionaries/<kod>/gui/ui.yaml). GUI rozwija je
# przez `t()` w momencie budowy dialogu, gdy język jest już załadowany (lista jest
# stałą modułową, więc `t()` na poziomie importu byłoby przedwczesne).
LISTA_TYPOW: list[str] = [
    TYP_AKCENT,
    TYP_AKCENT_OCZYSZCZENIE,
    TYP_AKCENT_NAPRAWIACZ,
    TYP_SZYFR_ZAMIANY,
    TYP_TRYB_REZYSERA,
    TYP_TRYB_OPOWIESCI,
    TYP_POSTPRODUKCJA,
    TYP_JEZYK_BAZOWY,
    TYP_SZYFR_ALGORYTM,
]


# =============================================================================
# KANON TRANSLITERACJI ŁACINKI — jedno źródło pre-passu (od v19.5)
# =============================================================================
# `podstawy.yaml::polskie_znaki` jest BEZWARUNKOWYM pre-passem każdego akcentu
# paczki (flaga zniesiona w v19.6) oraz każdego szyfru, więc dziura w tej liście
# zostawia diakrytyk w tekście podanym syntezatorowi — naraz we WSZYSTKICH
# parach akcentowych paczki. Do v19.4.2 dziura była realna i identyczna
# w dziewięciu paczkach: Latin-1 pokryte, a 99 znaków Latin Extended-A
# (`č ď ě ğ ı ň ő ř š ţ ů ű ž …`) przechodziło jawnym tekstem — także przez
# szyfr Cezara (`Škoda → Šmqfc`).
#
# Tabela niżej zamyka to jedną enumeracją dla DWÓCH stron umowy:
#   * `szablon_podstawy` renderuje ją jako gotowy pre-pass nowej paczki
#     (wykonawca tylko USUWA wzorce natywne dla swojego języka),
#   * `audyt_podstaw._sprawdz_pokrycie_lacinki` liczy nią pokrycie paczek
#     już wdrożonych.
# Dwie kopie tej listy rozjechałyby się przy pierwszym nowym znaku — patrz
# ten sam wzorzec przy `ZAKRESY_DOZWOLONE` (v19.4.2).
#
# TABELA JEST DOMYŚLNĄ, NIE PRZYMUSEM. Paczka ma prawo do świadomego
# odstępstwa, bo transliteracja jest fonetyką, nie matematyką: `fi` czyta
# `ā → aa` (długa samogłoska), `fr` czyta `ç → ss`, `pl` romanizuje `ą → on`.
# Bramka pokrycia pyta „czy znak w ogóle wychodzi z pre-passu", nie „czy
# wychodzi dokładnie tak jak tutaj".
#
# ZAKRES: U+00C0–U+017F, czyli Latin-1 Supplement + Latin Extended-A. Wyżej
# (Extended-B, IPA) nie schodzimy świadomie — to już nie są znaki pisowni
# języków, dla których ktokolwiek zamawia głos w tej aplikacji.
ZAKRES_LACINKI: tuple[int, int] = (0x00C0, 0x017F)

# Klucz = mała litera, wartość = cel w ASCII. Wersaliki DERYWUJEMY niżej,
# żeby nie utrzymywać dwóch równoległych list (pre-pass jest dosłownym
# `str.replace`, więc brak wariantu wielkiej litery to dziura tej samej klasy).
_LACINKA_MALE: dict[str, str] = {
    # -- Latin-1 Supplement ---------------------------------------------------
    "à": "a", "á": "a", "â": "a", "ã": "a", "ä": "a", "å": "a", "æ": "ae",
    "ç": "c",
    "è": "e", "é": "e", "ê": "e", "ë": "e",
    "ì": "i", "í": "i", "î": "i", "ï": "i",
    "ð": "d", "ñ": "n",
    "ò": "o", "ó": "o", "ô": "o", "õ": "o", "ö": "o", "ø": "o",
    "ù": "u", "ú": "u", "û": "u", "ü": "u",
    "ý": "y", "ÿ": "y", "þ": "th", "ß": "ss",
    # -- Latin Extended-A -----------------------------------------------------
    "ā": "a", "ă": "a", "ą": "a",
    "ć": "c", "ĉ": "c", "ċ": "c", "č": "c",
    # `đ → d`, nie `dj`: cel ma być LITERĄ, którą głos przeczyta w miejscu
    # oryginału. `dj` jest transkrypcją serbską i w chorwackim „Đakovo"
    # dałoby „Djakovo" — poprawnie, ale już nie w wietnamskim „đông".
    "ď": "d", "đ": "d",
    "ē": "e", "ĕ": "e", "ė": "e", "ę": "e", "ě": "e",
    "ĝ": "g", "ğ": "g", "ġ": "g", "ģ": "g",
    "ĥ": "h", "ħ": "h",
    # `ı` (tureckie bezkropkowe i) ma wersalik zwykłe ASCII `I`, więc pary
    # nie potrzebuje; `İ` stoi w `_LACINKA_DUZE_JAWNE` niżej.
    "ĩ": "i", "ī": "i", "ĭ": "i", "į": "i", "ı": "i",
    "ĳ": "ij", "ĵ": "j",
    # `ĸ` (grenlandzka kra) nie ma wersalika w Unicode — `.upper()` zwraca ją
    # samą, więc derywacja jej nie zduplikuje.
    "ķ": "k", "ĸ": "k",
    "ĺ": "l", "ļ": "l", "ľ": "l", "ŀ": "l", "ł": "l",
    # `ŋ → ng`: to fonem, nie ozdobnik — „ng" czyta się tak, jak wygląda.
    # `ŉ` jest znakiem przestarzałym (n z apostrofem) i wersalika nie ma.
    "ń": "n", "ņ": "n", "ň": "n", "ŉ": "n", "ŋ": "ng",
    "ō": "o", "ŏ": "o", "ő": "o", "œ": "oe",
    "ŕ": "r", "ŗ": "r", "ř": "r",
    # `ſ` (długie s) to wariant typograficzny `s`; jego `.upper()` to ASCII `S`.
    "ś": "s", "ŝ": "s", "ş": "s", "š": "s", "ſ": "s",
    "ţ": "t", "ť": "t", "ŧ": "t",
    "ũ": "u", "ū": "u", "ŭ": "u", "ů": "u", "ű": "u", "ų": "u",
    "ŵ": "w", "ŷ": "y",
    "ź": "z", "ż": "z", "ž": "z",
    # -- POGRANICZE poza zakresem (v19.17) -------------------------------------
    # Litery pisowni ŻYWYCH języków, które leżą w Latin Extended-B, więc
    # `ZAKRES_LACINKI` ich nie widzi: rumuńskie ș ț z PRZECINKIEM (poprawna
    # forma od Unicode 3.0 — cedylla ş ţ to jej dawna podróbka, oba warianty
    # spotyka się w tekstach) i saamskie inari/skolt (mniejszość w Finlandii).
    # Lista jest jawna, nie zakresowa: Extended-B to w większości znaki
    # historyczne i afrykańskie, a ʒ (U+0292) jest zarazem symbolem IPA,
    # więc nie trafia tu celowo. Mierzy ją `audyt_podstaw` (`lacinka-dziura`).
    "ș": "s", "ț": "t",
    "ǥ": "g", "ǧ": "g", "ǩ": "k", "ǯ": "dz",
}

# Litery pogranicza łacinki spoza `ZAKRES_LACINKI` (małe; wersaliki derywuje
# bramka). Źródło: wpis „POGRANICZE" w `_LACINKA_MALE` wyżej — ta krotka jest
# jego wyliczeniem dla `audyt_podstaw`, żeby bramka nie musiała zgadywać,
# które klucze tabeli leżą poza zakresem.
ZNAKI_POGRANICZA_LACINKI: tuple[str, ...] = ("ș", "ț", "ǥ", "ǧ", "ǩ", "ǯ")

# Cyrylica POGRANICZA (v19.17): litery sąsiednich alfabetów cyrylickich,
# których nie ma w rosyjskim. Detektor języków zna tylko języki paczek, więc
# akapit ukraiński, białoruski, serbski czy kazachski trafia do paczki
# cyrylickiej (dziś `ru`) i jej akcentów — a do v19.17 te litery przechodziły
# przez pre-pass nietknięte („Kiїw є stolicieiu Ukraїni" w akcencie polskim).
# Wymagane od KAŻDEJ paczki, której `alfabet` zawiera cyrylicę, z wyjątkiem
# liter, które ta paczka deklaruje jako własne (przyszła paczka `uk` ma
# і ї є ґ w alfabecie i ich NIE spłaszcza). Celu nie podajemy: zależy od
# pisma paczki, a szablon kreatora jest łaciński. Kolejność = grupy z
# `ru/podstawy.yaml`: uk/be/bg, sr/mk, języki tureckie i ugrofińskie
# Rosji oraz Azji Środkowej.
#
# CZEGO TA LISTA NIE ZAŁATWIA: homografów — ta sama litera, inne czytanie
# (ukraińskie и = rosyjskie ы, е = э, г = /ɦ/; bułgarskie ъ, щ). To decyzja
# na poziomie słowa albo akapitu, nie znaku → `przeglad_tlumaczen.py`.
ZNAKI_POGRANICZA_CYRYLICY: tuple[str, ...] = (
    "і", "ї", "є", "ґ", "ў", "ѝ",
    "ђ", "ћ", "ј", "љ", "њ", "џ", "ѓ", "ќ", "ѕ",
    "ә", "ө", "ү", "ұ", "ң", "ғ", "қ", "һ", "җ", "ӣ", "ӯ", "ҳ", "ҷ",
    "ҡ", "ҙ", "ҫ", "ӑ", "ӗ", "ӳ", "ҕ", "ҥ", "ӕ",
    # v19.21: cyrylica sprzed reformy 1918 i cerkiewnosłowiańska — skany PDF
    # zrobiły z niej zwykłe wejście. Kryterium w `ru/podstawy.yaml`: litera
    # z czytaniem ustalonym normą (dekret 1918, tradycja czytania ksiąg).
    "ѣ", "ѳ", "ѵ", "ѿ", "ѡ", "ѻ", "ѯ", "ѱ", "ꙋ", "ѹ", "ѫ", "ѧ", "ѩ",
    "ꙗ", "ѭ", "ѥ", "ꙑ",
)

# Wersaliki, których derywacja z małej litery nie wyprodukuje.
#   * `ẞ` — `ß`.upper() to dwuznak „SS", więc pętla ją pomija; cel wielkimi,
#     bo ten znak pojawia się wyłącznie w tekście już złożonym wersalikami.
#     (Leży poza `ZAKRES_LACINKI` — jest w Latin Extended Additional — ale
#     do pre-passu należy, bo jest parą znaku, który w zakresie stoi.)
#   * `İ` — tureckie I z kropką; jego `.lower()` to dwa znaki (i + U+0307),
#     więc z żadnej małej litery nie powstanie.
_LACINKA_DUZE_JAWNE: dict[str, str] = {"ẞ": "SS", "İ": "I"}


def _zbuduj_tabele_lacinki() -> list[tuple[str, str]]:
    """Rozwija `_LACINKA_MALE` o warianty wersalikowe i domyka jawnymi."""
    pary: list[tuple[str, str]] = []
    for mala, cel in _LACINKA_MALE.items():
        pary.append((mala, cel))
        duza = mala.upper()
        # Pomijamy litery puchnące pod `.upper()` (`ß` → „SS") i te, których
        # wersalik jest zwykłym ASCII (`ı` → „I") — pierwsze mają wpis jawny,
        # drugie nie potrzebują reguły, bo transliterować nie ma czego.
        if len(duza) == 1 and duza != mala and not duza.isascii():
            pary.append((duza, cel.capitalize() if len(cel) > 1 else cel.upper()))
    pary.extend(_LACINKA_DUZE_JAWNE.items())
    return pary


TABELA_LACINKI: list[tuple[str, str]] = _zbuduj_tabele_lacinki()

# Greka (v19.17): domyślne pary dla szablonu nowej paczki i nazwy liter.
# Litery budowane z kodów (α–ω bez końcowej ς, Α–Ω bez pustego U+03A2), cele
# NEUTRALNE — klasyczna łacińska romanizacja (th, ph, ch, ps), którą wykonawca
# przestraja na pisownię swojego języka jak każdą parę łacinki. Warianty
# (tonos, politonik, ϕ, znak mikro) sprowadza wcześniej silnik:
# `core_poliglota.MAPA_WARIANTOW_GREKI`, więc tabela ma tylko 48 liter.
_GRECKIE_MALE = "".join(chr(c) for c in range(0x03B1, 0x03CA) if c != 0x03C2)
_GRECKA_ROMANIZACJA = ("a b g d e z e th i k l m n x o p r s t y ph ch ps o").split()
TABELA_GREKI: list[tuple[str, str]] = [
    para
    for mala, cel in zip(_GRECKIE_MALE, _GRECKA_ROMANIZACJA)
    for para in ((mala, cel), (mala.upper(), cel.capitalize()))
]
# Nazwy liter w pisowni międzynarodowej — PUNKT WYJŚCIA szablonu, który
# wykonawca przepisuje na pisownię swojego języka (pl „mi", it „csi",
# fi „myy", ru „мю"). Samotna litera w akcencie staje się tą nazwą.
NAZWY_LITER_GRECKICH: list[tuple[str, str]] = list(zip(
    _GRECKIE_MALE,
    ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
     "omicron pi rho sigma tau upsilon phi chi psi omega").split()))


# =============================================================================
# Natywne dane językowe — ODCZYT DYNAMICZNY z dictionaries/ (od v18.5)
# =============================================================================
# Do v18.4 te wartości żyły jako zhardkodowane słowniki (`_NATYWNE_*`,
# `_PACZKI_WDROZONE`), które trzeba było SYNCHRONIZOWAĆ RĘCZNIE w Pythonie przy
# każdym nowym języku. Okazało się, że WSZYSTKIE są wyłącznie cache danych
# leżących już w paczce na dysku:
#   * endonim (np. „Deutsch")     → <kod>/podstawy.yaml::etykieta (prefiks),
#   * forma odmieniona („polsku")  → <kod>/rezyser/*.yaml::jezyk_odpowiedzi,
#   * słowa „streszczenie"         → <kod>/rezyser/tryb_audiobook.yaml::
#                                     slowa_wyzwalajace.streszczenie,
#   * lista paczek referencyjnych  → skan dictionaries/.
# Czytamy je więc w locie (spójnie z dynamicznym dispatchem akcentów od v17.5).
# Dodanie języka NIE wymaga już edycji tego pliku.
#
# Gdy danej nie ma jeszcze na dysku (świeża paczka) — zwracamy marker
# „<FILL NATIVELY…>", dokładnie jak wcześniej dla niewdrożonych kodów; wykonawca
# (AI/lingwista) go uzupełnia, a każdy KOLEJNY szablon czyta już realną wartość
# zapisaną w YAML-u (samo-naprawa chicken-and-egg).
#
# Moduł jest importowany przez GUI także w zamrożonej apce — odczyt idzie przez
# `sciezki.KATALOG_BAZOWY` (= katalog exe), więc działa offline i bez API.
# =============================================================================
_DICT_DIR = sciezki.KATALOG_BAZOWY / "dictionaries"

# Separator endonimu w `etykieta` (np. „Suomi – foneettiset perusteet”) —
# en-dash / em-dash / zwykły myślnik z otaczającymi spacjami (jak w
# `core_poliglota.natywna_nazwa` i `refresh_languages`).
_RE_SEPARATOR_ETYKIETY = re.compile(r"\s+[–—-]\s+")


def _wczytaj_yaml(sciezka) -> dict:
    """Wczytuje plik YAML jako dict; pusty dict przy braku pliku ALBO awarii.

    Awaria nie jest jednak cicha (v18.28.0): powód idzie do wspólnego rejestru
    pominięć, czyli tam, gdzie użytkownik już szuka odpowiedzi na „dlaczego to
    nie działa". Bez tego szablon dla AI dostawał marker
    ``<FILL NATIVELY…>`` w miejscu danych, które NA DYSKU SĄ — tylko w pliku,
    którego parser nie zrozumiał. Wykonawca (agent albo lingwista) wypełniał
    wtedy pole od zera, mając obok siebie poprawną, zrecenzowaną wartość.

    Twardego stopu tu NIE MA, bo to ścieżka GUI: Manager Reguł ma zbudować
    szablon także wtedy, gdy jedna z dziewięciu paczek jest w remoncie.

    BRAK pliku jest tu stanem NORMALNYM i celowo NIE trafia do rejestru:
    kreator nowego języka bazowego czyta dane paczki, której jeszcze nie ma
    (`_natywna_nazwa_jezyka` degraduje wtedy do kodu ISO), a wpis „niepoprawna
    składnia YAML" o nieistniejącym pliku byłby dla użytkownika komunikatem
    wprost fałszywym — złapane audytem v18.28.0, w tym samym wydaniu, które tę
    ścieżkę rozgadało.
    """
    if not sciezka.is_file():
        return {}
    try:
        dane = yaml.safe_load(sciezka.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        # Plik JEST, ale nie da się go odczytać (uprawnienia, zły zapis
        # znakowy). `UnicodeDecodeError` to podklasa `ValueError`, więc nie
        # wpada do `OSError` — bez tego przewracał budowanie szablonu wbrew
        # obietnicy z docstringa wyżej.
        zglos_pominiecie(str(sciezka), POWOD_PARSE, str(exc).replace("\n", " "))
        return {}
    except yaml.YAMLError as exc:
        zglos_pominiecie(str(sciezka), POWOD_PARSE, opis_bledu_yaml(exc))
        return {}
    if not isinstance(dane, dict):
        zglos_pominiecie(str(sciezka), POWOD_KSZTALT, type(dane).__name__)
        return {}
    return dane


def _pliki_rezyser(kod: str) -> list:
    """Pliki trybów Reżysera danej paczki — `tryb_audiobook.yaml` na początku.

    Audiobook jest kanonicznym źródłem `jezyk_odpowiedzi` i listy słów
    streszczenia, ale każdy tryb paczki niesie tę samą natywną formę — więc
    pozostałe pliki służą jako fallback, gdy audiobooka jeszcze nie ma.
    """
    rez = _DICT_DIR / kod / "rezyser"
    if not rez.is_dir():
        return []
    audiobook = rez / "tryb_audiobook.yaml"
    reszta = sorted(p for p in rez.glob("*.yaml") if p.name != "tryb_audiobook.yaml")
    return ([audiobook] if audiobook.is_file() else []) + reszta


def _natywne_jezyk_odpowiedzi(kod: str) -> str:
    """Natywna wartość pola ``jezyk_odpowiedzi`` (np. ``"polsku"``, ``"Deutsch"``).

    Czyta pierwszy dostępny ``<kod>/rezyser/*.yaml::jezyk_odpowiedzi``
    (audiobook w pierwszej kolejności). Gdy żaden tryb jeszcze nie istnieje
    (świeża paczka) — zwraca marker do uzupełnienia.

    Returns:
        ``"polsku"``, ``"Deutsch"``, ``"по-русски"`` itp. dla wdrożonych paczek
        lub ``"'<FILL NATIVELY: …>'"`` dla świeżych. Marker jest owinięty w
        apostrofy YAML, żeby ``<...>`` nie zostało wzięte za tag YAML i żeby
        parsowanie szablonu nie wybuchało (real-world: user i tak go zastąpi).
    """
    for p in _pliki_rezyser(kod):
        v = _wczytaj_yaml(p).get("jezyk_odpowiedzi")
        if isinstance(v, str) and v.strip():
            return v.strip()
    return "'<FILL NATIVELY: the form appropriate for the prompt, e.g. polsku / Deutsch / italiano>'"


def _natywne_streszczenie_yaml(kod: str) -> str:
    """Zwraca blok YAML z natywnymi słowami wyzwalającymi streszczenie.

    Czyta ``slowa_wyzwalajace.streszczenie`` z pierwszego trybu Reżysera, który
    je ma (audiobook w pierwszej kolejności). Format dopasowany do
    bezpośredniego wstrzyknięcia w ``szablon_tryb_rezysera``. Dla świeżej paczki
    (brak trybów na dysku) zwraca pojedynczy marker do uzupełnienia.
    """
    for p in _pliki_rezyser(kod):
        sw = _wczytaj_yaml(p).get("slowa_wyzwalajace")
        if isinstance(sw, dict):
            streszcz = sw.get("streszczenie")
            if isinstance(streszcz, list) and streszcz:
                return "\n".join(f"    - {slowo}" for slowo in streszcz)
    return "    - <FILL NATIVELY: 4 words like 'streszcz'/'summarize'/'fasse zusammen'>"


def _natywna_nazwa_jezyka(kod: str) -> str:
    """Endonim języka — np. ``"Deutsch"`` dla ``"de"``.

    Czyta prefiks ``<kod>/podstawy.yaml::etykieta`` (jak
    ``core_poliglota.natywna_nazwa``, ale samowystarczalnie — bez importu
    ciężkiego silnika). Fallback na sam kod ISO, gdy paczka nie ma jeszcze
    ``podstawy.yaml`` (świeży język) — identycznie jak dawny słownik zwracał
    kod dla nieznanego wpisu.
    """
    etyk = _wczytaj_yaml(_DICT_DIR / kod / "podstawy.yaml").get("etykieta", "")
    if isinstance(etyk, str) and etyk.strip():
        nazwa = _RE_SEPARATOR_ETYKIETY.split(etyk.strip(), maxsplit=1)[0].strip()
        if nazwa:
            return nazwa
    return kod


def _blok_lingua(kod_jezyka: str) -> str:
    """Komentarz + pole ``lingua:`` do szablonu ``podstawy.yaml``, z kanonu.

    Od v18.29.0 o granicy detektora nie musi już wiedzieć człowiek: dla języka
    z :data:`jezyki_lingua.KANON` szablon przychodzi WYPEŁNIONY właściwą nazwą
    enuma, a dla języka poza kanonem — z polem zakomentowanym i wyjaśnieniem
    dlaczego. Zdejmuje to z autora paczki cztery pułapki nazewnicze
    (``NORWEGIAN`` → ``BOKMAL``/``NYNORSK``, ``SLOVENIAN`` → ``SLOVENE``,
    ``FLEMISH`` → ``DUTCH``, ``FILIPINO`` → ``TAGALOG``), w których wpisana
    „oczywista" nazwa daje paczkę wyglądającą na poprawnie skonfigurowaną,
    a w rzeczywistości wypadającą z detekcji.
    """
    nazwa = jezyki_lingua.nazwa_enuma(kod_jezyka)
    if nazwa:
        return (
            "# The `lingua.Language` enum name for the language detector — "
            "ALREADY FILLED IN\n"
            "# from the canonical list of the 75 languages the detector knows "
            "(`jezyki_lingua.py`,\n"
            "# checked 1:1 against the installed library by "
            "`audyt_podstaw.py --bramka`). Do NOT\n"
            "# replace it with a name that looks more obvious: NORWEGIAN is "
            "BOKMAL or NYNORSK,\n"
            "# SLOVENIAN is SLOVENE, FLEMISH is DUTCH, FILIPINO is TAGALOG.\n"
            f"lingua: {nazwa}"
        )
    return (
        f"# The detector does NOT support this language: ISO `{kod_jezyka}` is "
        f"not among the 75\n"
        "# languages of `lingua` (Faroese, Maltese, Luxembourgish, Khmer, Lao "
        "and others are\n"
        "# absent too), so the field STAYS COMMENTED OUT — that is the correct "
        "state, not a gap\n"
        "# to fill. Do not substitute a related language: a wrong name has the "
        "same effect as\n"
        "# no field (the pack is never recognized FROM THE TEXT and you pick it "
        "by hand in\n"
        "# Polyglot, with forcing for the whole document), but it also makes "
        "the pack LOOK\n"
        "# correctly configured to whoever reads it next.\n"
        "# lingua: <THE DETECTOR DOES NOT SUPPORT THIS LANGUAGE — LEAVE THIS "
        "LINE COMMENTED OUT>"
    )


def _wskazowka_lingua(kod_jezyka: str) -> str:
    """Punkt o polu ``lingua:`` w promptcie nowego języka bazowego (z kanonu).

    Prompt i szablon muszą mówić JEDNYM głosem, inaczej agent „poprawia"
    wypełnione pole na nazwę z własnej pamięci — a to dokładnie ta klasa
    wpadki, którą kanon likwiduje. Dlatego oba wyprowadzają treść z tego
    samego źródła (:mod:`jezyki_lingua`), a nie z dwóch opisów tej samej
    reguły.
    """
    nazwa = jezyki_lingua.nazwa_enuma(kod_jezyka)
    if nazwa:
        return (
            f"2. **`lingua:`** — ALREADY SET to `{nazwa}` in the template, taken "
            f"from the canonical list of the 75 languages the detector knows "
            f"(`jezyki_lingua.py`, verified 1:1 against the installed library). "
            f"Leave it exactly as it is: do not \"double-check\" it against your "
            f"own memory of the enum and do not swap it for a name that looks "
            f"more natural. Four names people reach for do not exist in the enum "
            f"at all — NORWEGIAN (it is BOKMAL or NYNORSK), SLOVENIAN (SLOVENE), "
            f"FLEMISH (DUTCH), FILIPINO (TAGALOG)."
        )
    return (
        f"2. **`lingua:`** — the detector does NOT support this language: ISO "
        f"`{kod_jezyka}` is absent from lingua's 75 (so are Faroese, Maltese, "
        f"Luxembourgish, Khmer, Lao and more). The template therefore keeps the "
        f"field COMMENTED OUT and that is the correct final state. Leave it "
        f"commented out and say so plainly in your reply instead of substituting "
        f"a related language: a wrong name and a missing field have the SAME "
        f"effect on the engine (the pack stays out of automatic detection and is "
        f"selected by hand in Polyglot), but a wrong name also makes the pack "
        f"look correctly configured to whoever reads it next."
    )


def _paczki_referencyjne(jezyk_bazowy: str) -> str:
    """Zwraca CSV kodów paczek obecnych na dysku (z ``podstawy.yaml``) BEZ bazowej.

    Podpowiedź dla agenta „otwórz `dictionaries/<jedna z tych>/<typ>/<plik>.yaml`,
    żeby zobaczyć konwencję stylu". Wykluczamy paczkę bazową, bo gdyby agent miał
    ją czytać, mógłby trafić na pustą/powstającą strukturę. Skan zastąpił dawną
    ręcznie synchronizowaną krotkę `_PACZKI_WDROZONE`.
    """
    inne = [k for k in _kody_paczek() if k != jezyk_bazowy]
    return ", ".join(inne) if inne else "(brak — projekt ma tylko tę paczkę)"


def _kody_paczek() -> list[str]:
    """Kody paczek OBECNYCH na dysku (kryterium: mają `podstawy.yaml`)."""
    if not _DICT_DIR.is_dir():
        return []
    return [p.name for p in sorted(_DICT_DIR.iterdir())
            if p.is_dir() and (p / "podstawy.yaml").is_file()]


def _ile_paczek(jezyk_bazowy: str = "") -> int:
    """Liczba wdrożonych paczek — LICZONA, nie wpisana.

    Lekcja 2026-09-20: trzy prompty i docstring mówiły „all 7 deployed packs"
    jeszcze przy dziewięciu na dysku, a dwa z nich renderowały tuż obok
    policzoną listę `{inne_paczki}` — czyli sprzeczały się same ze sobą
    w jednym akapicie. Liczebnik to też wyliczenie (§ „fakty o silniku
    WYLICZANE Z KODU" wyżej).
    """
    return len([k for k in _kody_paczek() if k != jezyk_bazowy])


def _etykiety_paczek() -> str:
    """Wzorce pola `etykieta` z paczek na dysku — po jednej linii na paczkę.

    Jedno źródło zamiast listy przepisanej do promptu: dawna wersja wyliczała
    siedem paczek i nie znała `es` ani `fr`.
    """
    linie = [f"- {kod}: „{_wczytaj_yaml(_DICT_DIR / kod / 'podstawy.yaml').get('etykieta', '')}\""
             for kod in _kody_paczek()]
    return "\n".join(linie)


# =============================================================================
# Fakty o silniku WYLICZANE Z KODU — prompt nie ma prawa się zestarzeć
# =============================================================================
# Lekcja 2026-09-19 (przegląd edge-case'ów): prompt postprodukcji wyliczał legalne
# wartości `zakres:` własnym literałem i utknął na DWÓCH z v18.12, choć silnik od
# v18.13 zna trzy. Agent, który zobaczył w paczce `zakres: rekoncyliacja`, miał
# więc w ręku instrukcję mówiącą, że to wartość nielegalna — czyli że gotowe
# narzędzie Pamięci Długotrwałej jest stubem do obejścia własnym trybem. Ta sama
# klasa błędu siedziała w promptcie języka bazowego (wyliczał `gui/` zamiast
# `opowiesci/`, więc paczka wychodziła niekompletna i silnik ją filtrował).
#
# Odtąd KAŻDE wyliczenie wartości pola w promptach pochodzi z modułu, który je
# egzekwuje, a nie z tekstu obok. Pilnuje tego `test_manager_kontrakt.py`.
def _csv_kodu(wartosci) -> str:
    """``a, b, c`` w backtickach — wspólny format wyliczeń w promptach."""
    return ", ".join(f"`{w}`" for w in wartosci)


def _zakresy_postprodukcji() -> str:
    """Legalne wartości `zakres:` — z :data:`przepisy_rezysera.ZAKRESY_DOZWOLONE`."""
    return _csv_kodu(pr.ZAKRESY_DOZWOLONE)


def _podfoldery_jezykowe() -> str:
    """Podfoldery wymagane przez ``core_poliglota._jezyk_kompletny`` (≥1 plik każdy)."""
    return _csv_kodu(f"{p}/" for p in core_poliglota._PODFOLDERY_JEZYKOWE)


def _algorytmy_szyfrow() -> str:
    """Nazwy algorytmów, które silnik REALNIE zna — z `_ALGORYTMY_SZYFROW`.

    Prompty wyliczały tę szóstkę literałem w dwóch miejscach naraz, a jest to
    mapa w kodzie: dołożenie siódmego algorytmu zostawiłoby oba teksty
    kłamiące, i to kłamiące wybiórczo (agent nie zobaczyłby wzorca, który ma
    pod ręką). Ta sama klasa co `_sklad_rezysera` i `_regexy_rozdzialow`.
    """
    return _csv_kodu(sorted(core_poliglota._ALGORYTMY_SZYFROW))


def _szyfry_wdrozone() -> str:
    """Ile szyfrów leży w paczkach i ile z nich ma pole `algorytm:`.

    Prompt „czystych zamian" opiera na tym całą swoją radę o modelach
    strukturalnych („nie bierz ich za wzór, wszystkie są algorytmiczne"),
    więc zdanie musi znać STAN DYSKU, a nie stan z dnia, w którym je
    napisano — pierwszy wdrożony szyfr zamian ma je unieważnić sam.

    **Funkcja oddaje CAŁĄ radę, nie jej pierwszą połowę.** Audyt przed
    v19.7.0 zmierzył, że do tego wyliczenia doklejony był w szablonie
    literał („they have an `algorytm:` field and do NOT contain a `zamiany:`
    list… The only files using that format are ACCENTS"), więc po wdrożeniu
    pierwszego szyfru zamian prompt mówiłby w jednym zdaniu, że ten plik JEST
    modelem struktury i że NIM NIE JEST — a tuż po wymienieniu go z nazwy, że
    żaden szyfr tego formatu nie używa. Obie gałęzie mają odtąd własne
    brzmienie i własne wskazanie modelu.
    """
    algo, zamiany = set(), set()
    for plik in sorted(_DICT_DIR.glob("*/szyfry/*.yaml")) if _DICT_DIR.is_dir() else []:
        # `_wczytaj_yaml` melduje awarię do rejestru pominięć zamiast milczeć
        # (standard „zero ciszy") i zwraca `{}` — plik nie do odczytania nie
        # jest więc ani algorytmem, ani zamianami, a użytkownik dowiaduje się
        # dlaczego.
        dane = _wczytaj_yaml(plik)
        if not dane:
            continue
        (algo if dane.get("algorytm") else zamiany).add(plik.stem)
    ogon = ("The only files in the project using the `kategoria` + `zamiany:` "
            "list format are ACCENTS (`akcenty/*.yaml`) — and those are your "
            "STRUCTURE model for this cipher.")
    if not algo and not zamiany:
        return ("no cipher is deployed in the packs yet, so there is nothing "
                f"to copy a structure from. {ogon}")
    if not zamiany:
        return (f"all {len(algo)} cipher(s) deployed in the packs "
                f"({', '.join(sorted(algo))}) are ALGORITHMIC — they have an "
                f"`algorytm:` field and do NOT contain a `zamiany:` list, so "
                f"do NOT take them as a structure model. {ogon}")
    return (f"{len(algo)} of the ciphers deployed in the packs "
            f"({', '.join(sorted(algo))}) are ALGORITHMIC — they have an "
            f"`algorytm:` field and no `zamiany:` list, so they are NOT a "
            f"structure model for you. But {len(zamiany)} "
            f"{'already uses' if len(zamiany) == 1 else 'already use'} the "
            f"`zamiany:` branch ({', '.join(sorted(zamiany))}) and "
            f"{'IS' if len(zamiany) == 1 else 'ARE'} the right model — copy "
            f"the structure from the closest one, and fall "
            f"back to ACCENTS (`akcenty/*.yaml`) only if none fits.")


def _regexy_rozdzialow(wciecie: str = "     ") -> str:
    """Realne `regex_podzial_rozdzialow` wdrożonych paczek, po jednym na linię.

    Prompt postprodukcji wyliczał te wzorce LITERAŁEM i wyliczał je źle: znał
    pięć języków (PL/DE/IT/EN/RU), gdy paczek jest dziewięć — autor nowej
    postprodukcji dla `es` albo `fr` nie widział więc wzorca swojej własnej
    paczki, choć ten leży na dysku. Ta sama klasa co `_sklad_rezysera`: prompt
    nie powtarza tego, co kod umie policzyć.

    Paczka bez `postprod_tytuly.yaml` po prostu nie wchodzi na listę — to
    przykłady, nie kontrakt, więc brak jednej pozycji nie może wywalić
    kreatora. Plik, który JEST, ale się nie parsuje, melduje się w rejestrze
    pominięć przez :func:`_wczytaj_yaml` (standard „zero ciszy").
    """
    linie = []
    if _DICT_DIR.is_dir():
        for folder in sorted(_DICT_DIR.iterdir()):
            plik = folder / "rezyser" / "postprod_tytuly.yaml"
            if not plik.is_file():
                continue
            # Jak wyżej: awaria parsera idzie do rejestru pominięć, nie
            # w próżnię — paczka wypada wtedy z listy przykładów, ale
            # użytkownik wie, która i dlaczego.
            dane = _wczytaj_yaml(plik)
            wzor = str(dane.get("regex_podzial_rozdzialow") or "").strip()
            if wzor:
                linie.append(f"{wciecie}- {folder.name.upper()}: `{wzor}`")
    return chr(10).join(linie) or f"{wciecie}- (no deployed pack to read it from)"


# Sondy dla :func:`_ksztalty_odrzucane_wzorca` — po jednej na kontrolę
# w `przepisy_rezysera._blad_wzorca_rozdzialow`. Opis jest po naszej stronie,
# WERDYKT po stronie silnika: zdjęcie kontroli usuwa wiersz z promptu samo.
_SONDY_WZORCA = (
    (r"", "an EMPTY pattern — `re.split` then cuts between every character, "
          "i.e. one paid AI call per character of the project file"),
    (r"(Rozdzial", "a pattern that DOES NOT COMPILE — without this check the "
                   "`re.error` surfaces in the post-production thread, where "
                   "the safety net reports it as an AI error"),
    (r"Rozdzial \d+", "a pattern with NO capturing group — `re.split` keeps the "
                      "headers only when they are captured, so every title "
                      "would describe the wrong fragment"),
    (r"(Rozdzial (\d+))",
     "a pattern with MORE THAN ONE capturing group — `re.split` returns one "
     "entry per group, while the chapter loop reads every second entry as a "
     "header; wrap everything except the header itself in `(?:…)`"),
    (r"(Rozdzial \d+)?",
     "a pattern that can MATCH THE EMPTY STRING — a trailing `|` in the list "
     "of chapter names, or the whole pattern made optional, does this, and the "
     "cost is the same as for an empty pattern"),
)


def _ksztalty_odrzucane_wzorca(wciecie: str = "   ") -> str:
    """Kształty `regex_podzial_rozdzialow`, które loader ODRZUCA — sprawdzone wykonaniem.

    Prompt nie powtarza tego, co kod umie rozstrzygnąć: każda sonda idzie przez
    :func:`przepisy_rezysera._blad_wzorca_rozdzialow`, więc wiersz pojawia się
    wyłącznie wtedy, gdy kontrola naprawdę stoi w silniku. Ta sama klasa co
    :func:`_regexy_rozdzialow`.

    **Powód istnienia jest zmierzony.** Do audytu przed v19.7.0 oba teksty
    kreatora mówiły wyłącznie „it MUST contain a capturing group", a silnik
    odrzucał wtedy trzy kształty — a po audycie pięć. Autor paczki, który
    czytał zdanie dosłownie, pisał naturalne ``(Prolog|Rozdział (\\d+)|Epilog)``
    i dostawał plik POMINIĘTY przez silnik, bez zdania o tym w tekście, który
    właśnie przeczytał.
    """
    linie = []
    for sonda, opis in _SONDY_WZORCA:
        if pr._blad_wzorca_rozdzialow(sonda):
            linie.append(f"{wciecie}- {opis}.")
    return chr(10).join(linie) or f"{wciecie}- (the loader rejects nothing here)"


def _sklad_rezysera(jezyk_bazowy: str) -> str:
    """Realny skład `rezyser/` paczki referencyjnej, np. „7 files: `baza.yaml` + …".

    Liczby idą z DYSKU (loader przepisów + `os.listdir`), bo prompt podaje je
    agentowi jako punkt odniesienia „tak wygląda wdrożona paczka". Wersja
    literałowa mówiła „4 files (3 modes + 1 postproduction)" jeszcze w v19.4.1,
    gdy paczki miały ich siedem. Brak paczki referencyjnej (świeży projekt
    z jedną paczką) → zdanie bez liczb, zamiast zmyślonych zer.
    """
    wzorcowa = _DICT_DIR / "pl" / "rezyser"
    kod = "pl" if jezyk_bazowy != "pl" and wzorcowa.is_dir() else ""
    if not kod:
        for p in sorted(_DICT_DIR.iterdir()) if _DICT_DIR.is_dir() else []:
            if p.name != jezyk_bazowy and (p / "rezyser").is_dir():
                kod = p.name
                break
    if not kod:
        return ("`baza.yaml` (shared LLM-context wrappers) + `tryb_*.yaml` modes "
                "+ `postprod_*.yaml` tools")
    tryby = [p.id for p in pr.lista_trybow(kod)]
    postprod = [p.id for p in pr.lista_postprodukcji(kod)]
    pliki = len([n for n in (_DICT_DIR / kod / "rezyser").glob("*.yaml")])
    return (
        f"{pliki} files — `baza.yaml` (shared LLM-context wrappers, tags 1:1 "
        f"across packs) + {len(tryby)} modes ({', '.join(tryby) or 'none'}) + "
        f"{len(postprod)} postproductions ({', '.join(postprod) or 'none'})"
    )


# =============================================================================
# SZABLON 1: Akcent fonetyczny (wzorowany na dictionaries/pl/akcenty/finski.yaml)
# =============================================================================
def szablon_akcent(id_pliku: str, etykieta: str, iso: str,
                   jezyk_bazowy: str = "pl") -> str:
    """Zwraca tekst YAML szablonu akcentu – gotowy do zapisu na dysk.

    Format trzymany 1-do-1 z istniejącymi plikami, żeby silnik
    (``core_poliglota.py``) bez modyfikacji wciągnął akcent. Komentarze
    pozostawione w neutralnej formie z markerami ``<FILL NATIVELY>``
    — finalna wersja powinna mieć je w języku paczki bazowej (DE, IT itd.).
    """
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: AKZENT {etykieta} / ACCENTO {etykieta} / ...>
#  <A short header describing the accent's purpose; model:
#   dictionaries/{jezyk_bazowy}/akcenty/<any>.yaml>
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
opis: |
  <FILL NATIVELY in {natywna_baza}: 2-4 sentences on which TTS synthesizer
  this accent targets and which phonetic phenomena it forces (devoicing,
  sibilant softening, transliteration, etc.).>
iso: {iso}
kategoria: akcent
kolejnosc: 100

# --- Processing pipeline (true/false) ---
# czysc_tekst_tts        – removes parenthetical asides, markup, dot runs
# normalizuj_liczby      – turns digits into words (per {natywna_baza} grammar)
# skleja_pojedyncze_litery – joins dangling single letters („w y s" → „wys")
#
# NOT a flag: the diacritic PRE-PASS from
# `dictionaries/{jezyk_bazowy}/podstawy.yaml::polskie_znaki` runs before the
# `zamiany` list of EVERY accent and before every cipher. Write the patterns
# below for the text AFTER it (the pack's own letters — those standing in
# `alfabet` — survive it; everything else arrives transliterated, either to
# ASCII or to one of those own letters, whichever `podstawy.yaml` chose).
czysc_tekst_tts: true
normalizuj_liczby: true
skleja_pojedyncze_litery: true

# --- The actual phonetic replacements ---
# GOLDEN RULE #1 (size): trigraphs/digraphs (sch, tsch, ch, cz, sz, rz) BEFORE
# single letters (c, s, z, r), otherwise „c → ts" breaks the „ch", „cz" spellings.
#
# GOLDEN RULE #2 (sequencing — CRITICAL): the engine applies the `zamiany:`
# list SEQUENTIALLY via `str.replace` (or `re.sub` when `regex: true`); each
# rule operates on the OUTPUT of the previous one. If rule A introduces a
# character that a later rule B has as its `wzor`, B WILL EAT A's result.
# Classic trap: `ñ → nj` BEFORE `j → x` yields `ñ → nx` (not `nj`!), because
# the new „j" introduced by the first rule gets caught by the second.
# Ordering rule: FIRST replace the TARGET (a letter later used as a `zamiana`
# in other rules) with something safe, ONLY THEN introduce the SOURCE that
# produces that target. For ES: first `j → x`, then `ñ → nj`. Test: a sentence
# containing BOTH letters must show both accents in the result (for ES
# „Niño de paja juega" → must carry both the ñ and the j accent).
#
# For regex patterns add `regex: true`.
zamiany:
  - {{ wzor: "ch", zamiana: "h"  }}
  - {{ wzor: "Ch", zamiana: "H"  }}
  # <FILL IN: further pairs specific to the target language.
  # Copy the prompt from Manager Reguł to an AI for the full replacement list
  # — the prompt knows the {jezyk_bazowy} pack context and produces native comments.>
"""


# =============================================================================
# PROMPT 1: Akcent fonetyczny – poproś AI o pełną listę zamian
# =============================================================================
def prompt_akcent(id_pliku: str, etykieta: str, iso: str,
                  jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project (wxPython + Anthropic). You have file tools (read / write / edit /
glob / grep — whatever your host provides). Your job: create a phonetic
rule inside the project tree.

# PROJECT CONTEXT
- `core_poliglota.py` — the phonetic engine. Accents are loaded from
  `dictionaries/<code>/akcenty/*.yaml` DYNAMICALLY (since v17.5): the
  Director mode dispatches by accent id on the fly, with no
  code-generation step — dropping in a YAML file is enough.
- Deployed packs (scanned from `dictionaries/`): {inne_paczki} — these are
  your reference for style and phonetics for similar goals (e.g. the
  Finnish accent exists in each of them).
- Base pack for this task: `dictionaries/{jezyk_bazowy}/`
  (language {natywna_baza}). Manager Reguł already created the structure.

# TASK
Create the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml` —
a phonetic accent **{etykieta}** that makes text written in
**{natywna_baza}** resemble the pronunciation of the language with ISO
code **{iso}** (the target TTS synthesizer).

# SCENARIO VALIDATION (before you write anything)
Check that `iso` ({iso}) differs from `jezyk_bazowy` ({jezyk_bazowy}).
If `iso == jezyk_bazowy` or `iso` is empty — this file is NOT a phonetic
accent but a utility preprocessor (`kategoria: oczyszczenie`) or a tag
fixer (`kategoria: naprawiacz`). STOP and ask the user to run Manager
Reguł with the right subtype („Akcent czyszczący" or „Naprawiacz tagów"
instead of „Akcent fonetyczny"). You cannot meaningfully write a
`zamiany:` list that makes a language resemble itself.

# REFERENCE FILES (open before writing)
1. `dictionaries/{jezyk_bazowy}/podstawy.yaml` — the alphabet and the
   `polskie_znaki` diacritics map of the base pack. That map is an
   unconditional PRE-PASS, so your replacement patterns MUST operate on the
   text after it (i.e. after the transliteration described in that file).
2. `dictionaries/<another pack>/akcenty/<any>.yaml` — a style reference.
   Pick the pack whose base is closest in character to {natywna_baza}
   (Latin/Cyrillic alphabet, presence/absence of diacritics). The glob
   `dictionaries/*/akcenty/*.yaml` shows everything you have at hand.
3. (Optional) `dictionaries/<any>/akcenty/<same id>.yaml` — if an accent
   with the same `id` exists in another pack, check how its `zamiany`
   list was adapted to that pack's base. Useful for identifiers like
   `finski`, `szwedzki`, `oczyszczenie` that usually exist in every
   deployed pack.

# STRUCTURE REQUIREMENTS
1. Fields `id`, `etykieta`, `iso`, `kategoria: akcent`, `kolejnosc`.
2. Pipeline (boolean): `czysc_tekst_tts`, `normalizuj_liczby`,
   `skleja_pojedyncze_litery`. Default `true` for typical phonetic accents.
   There is NO flag for the diacritic pre-pass — it always runs (see 5).
3. The `zamiany:` list ordered: TRIGRAPHS → DIGRAPHS → SINGLE LETTERS
   (otherwise `c → ts` breaks the `ch` / `cz` spellings). Every rule of
   two letters or more needs THREE case variants — `sz`, `Sz`, `SZ` —
   because the engine matches with case-sensitive `str.replace`, so a rule
   written only as `Sz` walks straight past a heading typed in capitals.
   This is a hard requirement, not a preference for shouty languages.
   You do NOT need to do anything about the case of the RESULT: since 18.22
   the engine lifts the replacement to capitals whenever the match sits in
   an all-caps word, so a single-letter rule with a multi-letter result
   (`Ж → Zh`) yields „ZHDAT" for „ЖДАТЬ" on its own.
4. Regex: add `regex: true` on the replacement row.
5. **The diacritic PRE-PASS** (`dictionaries/{jezyk_bazowy}/podstawy.yaml::
   polskie_znaki`, historical field name) runs before the `zamiany` list of
   every accent and before every cipher, and it CANNOT be switched off per
   accent. Your patterns MUST work ON THE TEXT AFTER it: the pack's own
   letters — the ones standing in `alfabet` — come through untouched, and
   everything else arrives flattened. A rule written on a flattened
   character is dead code, and the release gate rejects it.
   If a character reaches you flattened to a letter that SOUNDS DIFFERENT
   (French `ç` → `c`, which then reads /k/), the defect is in the MAP, not
   in your accent: flatten it to the letter carrying the sound, choosing a
   target that serves EVERY accent of the pack at once (`fr: ç → ss`, so
   that the German voice does not read the intervocalic `s` as /z/).
   The target does NOT have to be ASCII — it has to be readable by THIS
   pack, so a letter standing in `alfabet` is fair game and usually better
   (`pl: š → sz`, `ru: ž → ж`). Written that way the character arrives at
   your list as something you already have a rule for, instead of as a bare
   `s`/`z` that lost the distinction on the way in.
   The old per-accent switch existed until v19.6 and bought one character
   at the price of letting 170–188 Latin characters through to the
   synthesizer untouched.

# NATIVE-LANGUAGE REQUIREMENTS
- `etykieta`, `opis`, the file header, the YAML comments — everything in
  **{natywna_baza}**. Mixing Polish with the native language is an ERROR
  (e.g. for the FR pack „Akcent finski" is wrong; it should be
  „Accent finlandais" or equivalent).

# PROCEDURE
1. Open the reference files (Read).
2. Design a `zamiany:` list appropriate to the {etykieta} accent, using the
   style convention of the pack you take as a model.
3. Save the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml`
   (Write).
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. (Optional) Enable the sequential-`zamiany:` loop check: run the app from
   source with `REZYSER_VALIDATE_ZAMIANY=1` — the engine prints warnings to
   the console if rules feed into each other through `str.replace`. No code
   regeneration is needed — the accent is detected dynamically once the
   file is added.
6. In your reply report: how many pairs `zamiany:` has and which pack you
   took as the style model.
"""


# =============================================================================
# SZABLON 1B: Akcent oczyszczający (preprocessor — bez fonetyki)
# =============================================================================
def szablon_oczyszczenie(id_pliku: str, etykieta: str,
                         jezyk_bazowy: str) -> str:
    """Szablon dla `kategoria: oczyszczenie`.

    Struktura jest stała we wszystkich wdrożonych paczkach: pipeline ON
    (czysc_tekst_tts + normalizuj_liczby), pozostałe OFF, brak listy zamian.
    Zmienne między paczkami: tylko etykieta, opis i komentarze (natywne).
    """
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    # Heurystyka: oczyszczenie_bez_liczb wyłącza normalizację cyfr na słowa,
    # oczyszczenie_bez_zmian (19.23) wyłącza całe czyszczenie — zostaje samo
    # oznaczenie języków, tekst nietknięty.
    bez_zmian = "bez_zmian" in id_pliku
    bez_liczb = bez_zmian or "bez_liczb" in id_pliku
    normalizuj_liczby = "false" if bez_liczb else "true"
    czysc = "false" if bez_zmian else "true"
    kolejnosc = 30 if bez_zmian else 20
    if bez_zmian:
        opis_wariantu = ("does NOT change the text at all (no cleaning, no number "
                         "normalization) and only marks the language of each "
                         "paragraph and in-paragraph passage, so the screen reader "
                         "switches voices — for text that must stay intact, such "
                         "as the reading of a scanned document")
    else:
        opis_wariantu = ("only runs TTS cleaning (removes parenthetical director's "
                         "notes, asterisks, hashtags, dot runs) "
                         + ("and turns digits into words" if not bez_liczb else
                            "(WITHOUT number normalization — useful for books "
                            "with many dates/numbers)"))
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: file header, e.g. for DE:
#   „TEXTBEREINIGUNG MIT ZAHLENNORMALISIERUNG"; for IT: „PULIZIA DEL TESTO
#   CON NORMALIZZAZIONE DEI NUMERI">
#  Default „no accent" variant — cleans the text for a screen reader.
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
opis: |
  <FILL NATIVELY in {natywna_baza}: 2-4 sentences explaining that this
  „accent" applies no phonetics and {opis_wariantu}.>
iso: {jezyk_bazowy}
kategoria: oczyszczenie
kolejnosc: {kolejnosc}
czysc_tekst_tts: {czysc}
normalizuj_liczby: {normalizuj_liczby}
skleja_pojedyncze_litery: false
# `zamiany:` stays empty in every shipped package. The engine cleans by
# SHAPE only (markup, parenthetical asides, punctuation) and carries no
# word list for any language — if THIS language needs a filler phrase
# cut, add it here as a rule with `regex: true` and an empty `zamiana`.
zamiany: []
"""


# =============================================================================
# PROMPT 1B: Akcent oczyszczający — tłumaczenie etykiety/opisu na natywny
# =============================================================================
def prompt_oczyszczenie(id_pliku: str, etykieta: str,
                        jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    ile_paczek = _ile_paczek(jezyk_bazowy)
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep —
whatever your host provides). Task: adapt a
„cleaning accent" file (a TTS preprocessor) to a new language pack.

# PROJECT CONTEXT
- „Cleaning" accents (`kategoria: oczyszczenie`) apply NO phonetics — they
  run only the `czysc_tekst_tts` pipeline plus optionally
  `normalizuj_liczby` (digits → words). The `zamiany:` list is empty.
- The structure of these files is IDENTICAL across all {ile_paczek} other
  deployed packs ({inne_paczki}); ONLY the label, description and YAML
  comments differ — all native.
- Each pack ships three variants: `oczyszczenie.yaml` (with number
  normalization), `oczyszczenie_bez_liczb.yaml` (without — for books
  with many dates, page numbers etc.) and `oczyszczenie_bez_zmian.yaml`
  (no cleaning at all — the text stays byte-for-byte intact and only the
  language tags are added).

# TASK
Create the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml` —
a cleaning accent in the {natywna_baza} pack, GUI-visible label:
**{etykieta}**.

# REFERENCE FILES (open before writing)
1. `dictionaries/<any deployed>/akcenty/{id_pliku}.yaml` — a ready-made
   style model (structure, kolejnosc, pipeline). The only things you change
   are the label + description + comments translated into {natywna_baza}.
2. `dictionaries/{jezyk_bazowy}/podstawy.yaml` — to check the YAML comment
   style convention of the base pack.

# STRUCTURE REQUIREMENTS
1. `id: {id_pliku}` — the identifier the engine and the GUI use; keep the
   value the creator put in the template, and keep it unique in the pack.
   `kategoria: oczyszczenie` (the engine treats such files as a
   preprocessor, not a phonetic accent).
2. `iso: {jezyk_bazowy}` (operates on the base-pack text).
3. Pipeline:
   - `oczyszczenie` (with number normalization): `czysc_tekst_tts: true`,
     `normalizuj_liczby: true`, `skleja_pojedyncze_litery: false`.
   - `oczyszczenie_bez_liczb`: as above but `normalizuj_liczby: false`.
   - `oczyszczenie_bez_zmian`: `czysc_tekst_tts: false`,
     `normalizuj_liczby: false`, `skleja_pojedyncze_litery: false`,
     `kolejnosc: 30`.
4. `zamiany: []` (empty list — this is not a phonetic accent).
5. `kolejnosc: 20` (`30` for `oczyszczenie_bez_zmian`) — places it above
   the phonetic accents in the GUI.

# NATIVE-LANGUAGE REQUIREMENTS
`etykieta`, `opis`, the file header, the YAML comments — everything in
{natywna_baza}. Note the label convention of the deployed packs:
- PL: „Żaden (Czyszczenie Z normalizacją liczb)"
- DE: „Keiner (Bereinigung MIT Zahlennormalisierung)"
- IT: „Nessuno (Pulizia CON normalizzazione numeri)"
The first word is „no accent" in {natywna_baza}, with a short note in
parentheses describing exactly what the pipeline does.

# PROCEDURE
1. Open `dictionaries/<deployed>/akcenty/{id_pliku}.yaml` (Read).
2. Open `dictionaries/{jezyk_bazowy}/podstawy.yaml` to see the comment
   convention of the base pack.
3. Save the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml`
   (Write) with the same structure but native text in the text fields.
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. Done — the cleaning accent is detected dynamically on app start, with no
   code regeneration.
6. In your reply report: which pack you took as the model.
"""


# =============================================================================
# SZABLON 1C: Naprawiacz tagów (wstrzykuje ISO do HTML/DOCX, bez modyfikacji)
# =============================================================================
def szablon_naprawiacz(id_pliku: str, etykieta: str,
                       jezyk_bazowy: str) -> str:
    """Szablon dla `kategoria: naprawiacz`.

    Tryb specjalny: wszystkie flagi pipeline OFF, `zamiany: []`,
    `iso: ""` (kod podaje user w GUI). Plik istnieje raz na paczkę.
    """
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: file header, e.g. for DE:
#   „TAG-REPARATEUR (Sondermodus)"; for IT: „RIPARATORE DI TAG (modalità
#   speciale)"; for RU: „ВОССТАНОВИТЕЛЬ ТЕГОВ (специальный режим)">
#  Does NOT modify the content — it ONLY injects the language ISO code into
#  the output file (HTML <html lang>, DOCX <w:lang>).
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
opis: |
  <FILL NATIVELY in {natywna_baza}: 2-4 sentences:
  - This „accent" does NOT modify the text content or phonetics.
  - It injects the language ISO code into the output file:
      HTML: the lang="..." attribute on the <html> tag
      DOCX: a <w:lang w:val="..."/> element for every text run
  - A screen reader (NVDA/JAWS) then switches the synthesizer voice correctly.
  - The ISO code is supplied by the user in the „Kod ISO" GUI field — `iso:` is empty.>
iso: ""
kategoria: naprawiacz
kolejnosc: 100

# Special mode — runs NO text-processing stage. The engine returns the text
# untouched for `kategoria: naprawiacz`, before any pipeline stage.
czysc_tekst_tts: false
normalizuj_liczby: false
skleja_pojedyncze_litery: false
zamiany: []
"""


# =============================================================================
# PROMPT 1C: Naprawiacz tagów — tłumaczenie etykiety/opisu na natywny
# =============================================================================
def prompt_naprawiacz(id_pliku: str, etykieta: str,
                      jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    ile_paczek = _ile_paczek(jezyk_bazowy)
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep —
whatever your host provides). Task: adapt a
„tag fixer" file to a new language pack.

# PROJECT CONTEXT
- The tag fixer (`kategoria: naprawiacz`) is a SPECIAL MODE: it does NOT
  modify the text content or its phonetics. It only injects the language
  ISO code into the output files:
    * HTML: the `lang="..."` attribute on the `<html>` tag
    * DOCX: a `<w:lang w:val="..."/>` element for every text run
  This lets a screen reader (NVDA/JAWS) switch the synthesizer voice to the
  correct language.
- The ISO code is supplied by the user in the GUI (the „Kod ISO" field) —
  the `iso:` value in the file is empty (`iso: ""`).
- The file structure is IDENTICAL across all {ile_paczek} other deployed
  packs ({inne_paczki}); ONLY the label, description and YAML comments
  differ — all native.

# TASK
Create the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml` —
a tag fixer in the {natywna_baza} pack, GUI-visible label:
**{etykieta}**.

# REFERENCE FILES (open before writing)
1. `dictionaries/<any deployed>/akcenty/naprawiacz_tagow.yaml` — a
   ready-made style model. The only things you change: label + description
   + comments translated into {natywna_baza}.

# STRUCTURE REQUIREMENTS (engine)
1. `id: {id_pliku}` — the identifier the engine and the GUI use; keep the
   value the creator put in the template, and keep it unique in the pack.
   `kategoria: naprawiacz` — the engine detects the special mode by this
   value.
2. `iso: ""` (empty string — the code is supplied by the user in the GUI).
3. All pipeline flags `false`: `czysc_tekst_tts`, `normalizuj_liczby`,
   `skleja_pojedyncze_litery`.
4. `zamiany: []` (empty list — the engine applies no replacements).
5. `kolejnosc: 100` (at the end of the GUI list).

# NATIVE-LANGUAGE REQUIREMENTS
`etykieta`, `opis`, the file header, the YAML comments — everything in
{natywna_baza}. The label convention of the deployed packs (with the 🔧
emoji):
- PL: „🔧 Naprawiacz Tagów (Tylko wstrzyknięcie kodu ISO)"
- DE: „🔧 Tag-Reparateur (Nur ISO-Code-Injektion)"
- IT: „🔧 Riparatore di tag (solo iniezione del codice ISO)"

# PROCEDURE
1. Open `dictionaries/<deployed>/akcenty/naprawiacz_tagow.yaml` (Read).
2. Save the file `dictionaries/{jezyk_bazowy}/akcenty/{id_pliku}.yaml`
   (Write) with the same structure and native text in the text fields.
3. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
4. Done — the tag fixer is detected dynamically on app start, with no code
   regeneration.
5. In your reply report: which pack you took as the model.
"""


# =============================================================================
# SZABLON 2: Szyfr „czyste zamiany" (wzorowany na akcencie, bez algorytmu)
# =============================================================================
def szablon_szyfr_zamiany(id_pliku: str, etykieta: str,
                          jezyk_bazowy: str = "pl") -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: file header, e.g. „CHIFFRE: {etykieta}"
#   (DE) / „CIFRARIO: {etykieta}" (IT) / „ШИФР: {etykieta}" (RU)>
#  „Pure replacements" template – needs no Python code.
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
opis: |
  <FILL NATIVELY in {natywna_baza}: describe the text effect this cipher
  produces (e.g. „every »a« becomes »@«, every »o« becomes »0«").
  Ciphers of this kind work like an accent but without the phonetic
  pipeline — they use only the `zamiany` list.>
iso: {jezyk_bazowy}
kategoria: szyfr
kolejnosc: 100

# NO pipeline flags here — the cipher path does not read them. The engine runs
# the diacritic pre-pass (`podstawy.yaml::polskie_znaki`) and the full TTS
# cleaning WITH number normalization before every cipher, algorithmic or not.
# Two consequences for the list below: a pattern containing a character the
# pre-pass transliterates is DEAD (that character is already gone), and digits
# never reach it („2" arrives as the word). Worth checking WHAT it turns into,
# not only that it goes: since v19.7 the target may be one of this pack's own
# letters (`pl: š → sz`, `ru: ž → ж`), so the useful pattern is the one the
# pre-pass PRODUCES. Deployed ciphers carry no pipeline flags either.

# The actual replacements. The list is applied SEQUENTIALLY (str.replace) —
# each rule operates on the OUTPUT of the previous one. Two consequences:
#   1. digraphs/trigraphs BEFORE single letters (e.g. „ch" before „c"),
#      otherwise the single-letter rule breaks the digraph spelling;
#   2. watch for chains — if a rule introduces a character that a LATER rule
#      has as its `wzor`, that character will be replaced too.
# The leet pairs below (a→@, o→0) are order-independent (disjoint single
# letters); order only starts to matter with multi-character patterns. For
# regex patterns add `regex: true`.
zamiany:
  - {{ wzor: "a", zamiana: "@" }}
  - {{ wzor: "o", zamiana: "0" }}
  # <FILL IN: further pairs producing the effect described in the `opis:` field.
  # Copy the prompt from Manager Reguł to an AI for the full list and native description.>
"""


# =============================================================================
# PROMPT 4: Szyfr „czyste zamiany" — opis efektu + lista par + natywne komentarze
# =============================================================================
def prompt_szyfr_zamiany(id_pliku: str, etykieta: str,
                         jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    szyfry_wdrozone = _szyfry_wdrozone()
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep —
whatever your host provides). Task: create
a „pure replacements" cipher file inside the project tree.

# PROJECT CONTEXT
- `core_poliglota.py` — the phonetic engine. „Pure replacements" ciphers
  work like accents without the phonetic pipeline: the cipher dispatcher
  (`_przetworz_szyfrant`) branches on the `algorytm:` field — present means
  a Python algorithm, absent means YOUR `zamiany:` list is applied instead.
- WHAT RUNS BEFORE YOUR LIST (and is NOT configurable): the diacritic
  pre-pass from `podstawy.yaml::polskie_znaki` and the full TTS cleaning with
  number normalization. Both are unconditional on the cipher path — the four
  pipeline flags of an accent file are not read here at all.
- CRITICAL about reference models: {szyfry_wdrozone}
- Deployed packs (scanned from `dictionaries/`): {inne_paczki}. Their
  `cezar.yaml` files are useful ONLY as a model of the LANGUAGE STYLE of the metadata
  (native label/description/comments), not of the structure.
- Pack for this task: `dictionaries/{jezyk_bazowy}/`
  (language {natywna_baza}).

# TASK
Create the file `dictionaries/{jezyk_bazowy}/szyfry/{id_pliku}.yaml` —
a „pure replacements" cipher named **{etykieta}**.

# REFERENCE FILES (open before writing)
1. `dictionaries/<another pack>/akcenty/<any phonetic>.yaml` — the STRUCTURE
   model for the `zamiany:` list (`wzor`→`zamiana` pairs, digraphs before
   single letters, optional `regex: true`). An accent has the phonetic
   pipeline ENABLED — in a cipher you leave it disabled (see below).
   Glob: `dictionaries/*/akcenty/*.yaml`.
2. `dictionaries/{jezyk_bazowy}/szyfry/cezar.yaml` — the model for the
   metadata STYLE of a cipher in the base pack (native
   label/description/comments, file header). Do NOT copy its body — it is
   an algorithmic cipher (`algorytm: cezar`), with no `zamiany:` list.
3. `dictionaries/{jezyk_bazowy}/podstawy.yaml` — the alphabet and
   diacritics of the base pack (useful if the cipher effect should also act
   on letters with diacritics).

# STRUCTURE REQUIREMENTS
1. Fields: `id`, `etykieta`, `opis`, `iso: {jezyk_bazowy}`,
   `kategoria: szyfr`, `kolejnosc`.
2. NO `algorytm:` field (its absence is what selects the `zamiany:` branch)
   and NO pipeline flags — the cipher path ignores them.
3. The `zamiany:` list ordered: digraphs/trigraphs BEFORE single letters.
   For each pattern consider a `lowercase` and a `Capitalized` variant.
   Do NOT write patterns on characters the pre-pass removes: check
   `dictionaries/{jezyk_bazowy}/podstawy.yaml::polskie_znaki` and assume every
   `wzor` listed there is already gone before your list runs. Read the
   `zamiana` column too — since v19.7 a pair may land on one of this pack's
   OWN letters (`pl: š → sz`, `ru: ž → ж`), and THAT is the character your
   rule can catch. The letters the pack keeps (its own, the ones standing in
   `alfabet`) are fair game — for a Cyrillic or Greek pack that is the whole
   native script.

# NATIVE-LANGUAGE REQUIREMENTS
`etykieta`, `opis`, the file header, the YAML comments — in
**{natywna_baza}**. The model for the deployed packs is visible in each
pack's `cezar.yaml` (German / Italian / Russian etc. comments).

# PROCEDURE
1. Open the reference files (Read).
2. Design a `zamiany:` list that produces the {etykieta} effect.
3. Save the file `dictionaries/{jezyk_bazowy}/szyfry/{id_pliku}.yaml`
   (Write).
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. Ciphers are loaded dynamically — there is no extra script to run.
   „Odśwież drzewo" in the Manager GUI + restart the app.
6. In your reply report: how many pairs `zamiany:` has and which pack you
   took as the style model.
"""


# =============================================================================
# SZABLON 3: Tryb Reżysera (wzorowany na dictionaries/pl/rezyser/tryb_audiobook.yaml)
# =============================================================================
def szablon_tryb_rezysera(id_pliku: str, etykieta: str,
                          jezyk_bazowy: str = "pl") -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    natywny_jezyk_odp = _natywne_jezyk_odpowiedzi(jezyk_bazowy)
    natywne_streszcz = _natywne_streszczenie_yaml(jezyk_bazowy)
    model_domyslny = pr.MODEL_DOMYSLNY
    struktury = _csv_kodu(pr.STRUKTURY)
    formaty = _csv_kodu(pr.FORMATY_WYJSCIA)
    temp_min, temp_max = pr.TEMPERATURA_MIN, pr.TEMPERATURA_MAX
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: file header, e.g. „MODUS HÖRBUCH"
#   (DE) / „MODALITÀ AUDIOLIBRO" (IT) / „РЕЖИМ АУДИОКНИГА" (RU)>
#  Template based on the Audiobook mode – fill in the role, rules and prompt.
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
kategoria: tryb
kolejnosc: 40

# --- Mode behavior (data-driven; REUSING an existing value needs NO Python) ---
# struktura: how the project .txt is segmented into memory anchor points AND
#   which structure buttons appear in the GUI. The engine accepts exactly
#   {struktury} (read from `przepisy_rezysera.STRUKTURY`):
#     rozdzialy  – flat chapter list (prose; like Audiobook)  ← default here
#     akty_sceny – Acts with nested Scenes (read-theatre; like Skrypt)
#     brak       – no file structure (planning / ephemeral modes)
#   A NEW header type (beyond Prolog/Akt/Scena/Rozdział/Epilog) needs CODE.
# format_wyjscia: how the engine parses the AI reply. The engine accepts
#   exactly {formaty} (read from `przepisy_rezysera.FORMATY_WYJSCIA`):
#     tekst       – plain prose, no JSON                       ← default here
#     skrypt_json – {{"tury":[{{mowca,tekst}}]}} (reuses the Script parser)
#     burza_json  – 3 plot options (reuses the Brainstorm parser, no file save)
#   A NEW JSON schema (other than the two above) needs CODE (a parser in
#   rezyser_ai.py) — and therefore source access, like a Story (Opowieści) mode.
#   WHY A JSON format_wyjscia MATTERS: it is what makes the engine ASK THE API
#   for a parseable reply instead of hoping the prompt is persuasive. Both
#   provider branches act on it, each with what it supports (since v18.23):
#     * Anthropic (default) — sends the mode's JSON Schema as
#       `output_config.format`, i.e. real structured outputs. The schema also
#       carries the REFUSAL branch under the `typ` discriminator, so a model
#       that will not answer has a legal shape to answer WITH.
#     * openai_compat — sends `response_format={{"type":"json_object"}}` (that
#       branch cannot take a schema), plus tolerant parsing on our side.
#   The prompt is the SECOND line of defence, not the first: `core_llm` drops
#   `output_config` and retries without it when a model or endpoint rejects the
#   format, and only then does the schema live in the prompt alone. Same for
#   the refusal: the `[ODRZUCENIE_AI]` clause (appended automatically by
#   `przepisy_rezysera.buduj_prompt_systemowy`) is the fallback for the branch
#   the schema would otherwise provide.
#   So: if this mode emits JSON, pick skrypt_json/burza_json (NOT tekst), and
#   DOUBLE the braces of any literal JSON example in prompt_systemowy — see
#   the system-prompt note below.
# A value OUTSIDE those two sets is NOT a soft fallback: since v19.7 the loader
# SKIPS the whole file and says why in the Rule Manager report („Reservations
# about rules"). Copy the values above character for character.
struktura: rozdzialy
format_wyjscia: tekst

# --- AI model parameters ---
# temperatura: the engine accepts {temp_min}–{temp_max}; a value outside that
# range skips the file (a lost dot, `85` instead of `0.85`, would otherwise
# turn every call of this mode into an API error).
model: {model_domyslny}
temperatura: 0.85
jezyk_odpowiedzi: {natywny_jezyk_odp}

# Should the response be saved to the project file (.txt)?
zapis_do_pliku: true

# --- System prompt ---
# Placeholders: {{world_context}}, {{jezyk_odpowiedzi}}
# NOTE: the entire system prompt MUST be in {natywna_baza}.
# Use `dictionaries/{jezyk_bazowy}/rezyser/tryb_audiobook.yaml` as a model.
# JSON TRAP: if this is a JSON mode (format_wyjscia above) and you paste a
# literal JSON example here, write its braces DOUBLED ({{{{ }}}}). A single {{ }}
# is read as a format field by str.format_map, which then silently returns the
# RAW template — and {{world_context}}/{{jezyk_odpowiedzi}} never reach the model.
prompt_systemowy: |
  # <FILL NATIVELY in {natywna_baza}: Rola/Rolle/Ruolo: THE AI ROLE NAME>

  <FILL NATIVELY: the first sentence with the instruction „You write ONLY
  in {{jezyk_odpowiedzi}}".>

  <FILL NATIVELY: a description of the mode and the expected output format.>

  ### 🌍 <FILL NATIVELY: a header like „Iron Rules of the World"
  / „Eiserne Regeln der Welt" / „Regole Ferree del Mondo">:
  {{world_context}}

  ### 📖 <FILL NATIVELY: a header like „Rules of this mode"
  / „Regeln des Modus" / „Regole della modalità">:
  1. <FILL NATIVELY: the first rule (style, format constraints)>.
  2. <FILL NATIVELY: the second rule>.
  3. **<FILL NATIVELY: a header „SCENE CLOSING" / „SZENENABSCHLUSS"
     / „CHIUSURA DELLE SCENE">:** - <NATIVELY: „DEFAULT (ANTI-CLOSURE):
     Cut off mid-action.">
     - <NATIVELY: „EXCEPTION (FINALE/EPILOGUE): If this is the ending, close
       the scene naturally.">

# --- Contextual suffixes (optional) ---
# Empty {{}} means „the engine appends no memory-state-dependent suffix".
# If you want to add suffixes – see tryb_burza.yaml as a model.
sufiksy: {{}}

# --- Reminder appended to the user instruction ---
# Also NATIVELY in {natywna_baza}.
przypomnienie_uzytkownika: |


  (<FILL NATIVELY: REMINDER / ERINNERUNG / RICORDO: a short recap of the
  mode's key rules in 1-2 sentences>.)

# --- Application-side validation ---
# „Summary" trigger words — native in {natywna_baza} (the comparison is
# lower-case, so usually type them in lowercase).
slowa_wyzwalajace:
  streszczenie:
{natywne_streszcz}

# Should the phonetic engine run on the response?
# true  – required if the mode generates dialogue with character tags.
# false – for literary prose without tags.
stosuj_akcenty_fonetyczne: false
"""


# =============================================================================
# PROMPT 5: Tryb Reżysera — pełne tłumaczenie/zaadaptowanie na język bazowy
# =============================================================================
def prompt_tryb_rezysera(id_pliku: str, etykieta: str,
                         jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    natywny_jezyk_odp = _natywne_jezyk_odpowiedzi(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    sklad_rezysera = _sklad_rezysera(jezyk_bazowy)
    model_domyslny = pr.MODEL_DOMYSLNY
    struktury = _csv_kodu(pr.STRUKTURY)
    formaty = _csv_kodu(pr.FORMATY_WYJSCIA)
    temp_min, temp_max = pr.TEMPERATURA_MIN, pr.TEMPERATURA_MAX
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep — whatever
your host provides). Task: create a new Director mode (system prompt +
trigger-word validation).

# PROJECT CONTEXT
- `core_rezyser.py` — the AI-mode engine (assembles the prompt from
  `world_context` + `prompt_systemowy` + the user instruction).
- `przepisy_rezysera.py` — the YAML loader for `dictionaries/<code>/rezyser/`.
  Modes are loaded dynamically; there is no extra script to run after
  adding a file.
- Deployed packs (scanned from `dictionaries/`): {inne_paczki}. Their
  `rezyser/` folder holds {sklad_rezysera}. The `tryb_*.yaml` files are your
  reference for the style and convention of prompt_systemowy; `baza.yaml`
  holds the shared context wrappers (structural anchor tags, identical in
  every pack — do NOT translate them) and is not a mode.
- Pack for this task: `dictionaries/{jezyk_bazowy}/`
  (language {natywna_baza}).

# DATA-DRIVEN VS CODE — read before you start
A Director mode has THREE axes. Two are now data-driven via YAML fields, so a
new mode that REUSES existing values is a pure YAML drop (works in the frozen
app, no source needed). Picking a value the engine does NOT already implement
needs CODE + source access — exactly like a Story (Opowieści) mode.
- `struktura` (file segmentation + structure buttons): REUSE `rozdzialy`
  (flat chapters, prose) or `akty_sceny` (acts+scenes) or `brak` (none). A NEW
  header type beyond Prolog/Akt/Scena/Rozdział/Epilog → CODE (regex in
  `core_rezyser._znajdz_naglowki`).
- `format_wyjscia` (reply parsing): REUSE `tekst` (plain prose), `skrypt_json`
  ({{"tury":…}}) or `burza_json` (plot options). A NEW JSON schema → CODE (a
  parser in `rezyser_ai.py`). A `tekst` mode that emits raw JSON is REFUSED at
  send time (the engine will not write JSON garbage to the file).
- `id` IDENTITY: the `id` MUST be unique in the pack. **NEVER reuse `skrypt`,
  `audiobook` or `burza`** — those ids carry bespoke panels (ElevenLabs bridge,
  screen-reader export, AI chapter titles, option buttons) and the project's
  `.mode` persistence keys off the id. A duplicate id is skipped by the loader.
  If you think „Script is the right base", do NOT clone its id — create a new id
  and set `format_wyjscia: skrypt_json` to reuse its parser.

# TASK
Create the file `dictionaries/{jezyk_bazowy}/rezyser/tryb_{id_pliku}.yaml` —
a creative AI mode named **{etykieta}** (id stem `{id_pliku}` — must be NEW).

# REFERENCE FILES (open before writing)
1. `dictionaries/{jezyk_bazowy}/rezyser/tryb_audiobook.yaml` — if it
   exists, the best style model for prompt_systemowy in {natywna_baza}.
   If the pack is only being created, use a model from another deployed pack.
2. `dictionaries/<another pack>/rezyser/tryb_audiobook.yaml` — a convention
   reference: section headers with emoji (🌍, 📖), the
   `**RULE TITLE:** description` format for numbered rules, a label with a
   native parenthetical („Hörbuch (Prosa, Kapitel, DATEI SCHREIBEN)" DE,
   „Аудиокнига (Проза, главы, ЗАПИСЫВАЕТ В ФАЙЛ)" RU).
3. `dictionaries/<another pack>/rezyser/tryb_burza.yaml` or
   `tryb_skrypt.yaml` — alternative models for modes other than literary
   prose.

# STRUCTURE REQUIREMENTS (engine)
1. Identifying fields: `id` (NEW, unique — see DATA-DRIVEN VS CODE),
   `etykieta`, `kategoria: tryb`, `kolejnosc` (int 10-90; 30 = audiobook,
   40 = brainstorm, 50 = script). Behavior fields: `struktura` (the engine
   accepts exactly {struktury}) and `format_wyjscia` (exactly {formaty}) —
   REUSE existing values unless you are also adding the matching code (then
   you need source access). Both lists are read from
   `przepisy_rezysera.STRUKTURY` / `.FORMATY_WYJSCIA`, so they cannot drift
   from the dispatch. Since v19.7 the loader ENFORCES them: a value outside
   the set skips the whole file (the user sees the reason in the rules
   report), so do not invent a value and do not translate these two.
2. AI model parameters: `model: {model_domyslny}`,
   `temperatura` (0.7-0.9 for literary, 0.5 for scripting; the engine
   accepts {temp_min}-{temp_max} and skips the file outside that range),
   `jezyk_odpowiedzi: {natywny_jezyk_odp}` (already matched to the pack),
   `zapis_do_pliku: true`.
3. **`prompt_systemowy:`** appended to every AI call. It MUST contain
   the placeholders `{{world_context}}` and `{{jezyk_odpowiedzi}}` (the
   engine substitutes them). The first line ALWAYS contains the phrase
   „ONLY in {{jezyk_odpowiedzi}}" in the appropriate idiom form
   (DE: „AUSSCHLIESSLICH auf"; IT: „ESCLUSIVAMENTE in"; RU: „ИСКЛЮЧИТЕЛЬНО на").
4. **`przypomnienie_uzytkownika:`** a short 1-2 sentence recap of the
   mode's key rules, appended to the user instruction.
5. **`slowa_wyzwalajace.streszczenie:`** a list of 3-5 native words
   typically used in {natywna_baza} when someone asks the AI for a summary.
   Lowercase (the engine does a lower-case comparison).
6. **`stosuj_akcenty_fonetyczne:`** `true` for modes that generate dialogue
   with character tags, `false` for literary prose.
7. `sufiksy: {{}}` (empty — unless the `tryb_burza.yaml` model shows
   memory-state-dependent suffixes that are useful for this mode).

# NATIVE-LANGUAGE REQUIREMENTS
All „human-facing" text in the file — label, header, YAML comments,
`prompt_systemowy`, `przypomnienie_uzytkownika`, the
`slowa_wyzwalajace.streszczenie` list — in **{natywna_baza}**.

# PROCEDURE
1. Open the reference files (Read).
2. Design `prompt_systemowy` — the AI role, the style rules, the
   scene-closing formula (DEFAULT anti-closure / EXCEPTION finale).
3. Save the file
   `dictionaries/{jezyk_bazowy}/rezyser/tryb_{id_pliku}.yaml` (Write).
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. Director modes are loaded dynamically — there is no extra script.
   „Odśwież drzewo" in the Manager + restart the app.
6. In your reply report: the model, the temperature, how many summary
   trigger words, and which pack you took as the model.
"""


# =============================================================================
# PROMPT 5B: Nowy tryb Opowieści — WYMAGA PROGRAMISTY (prompt-only)
# =============================================================================
# Tryby Opowieści są znacznie głębiej sprzężone z Pythonem niż tryby Reżysera:
# sama duplikacja pliku YAML to MARTWY KOD (nie pojawi się w GUI ani nie
# zadziała). Dlatego — analogicznie do szyfru algorytmicznego — Manager NIE
# zapisuje szablonu udającego, że działa; generuje kompletny prompt dla agenta
# AI / programisty z pełną listą punktów zaczepienia w kodzie.
# =============================================================================
def prompt_tryb_opowiesci(id_pliku: str, etykieta: str,
                          jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    natywny_jezyk_odp = _natywne_jezyk_odpowiedzi(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project (wxPython + Anthropic). You have file tools (read / write / edit /
glob / grep — whatever your host provides). Task: add a new INTERACTIVE
STORY mode (Opowieści). Unlike Director
modes, a Story mode is NOT data-driven — it requires BOTH a YAML file AND
several wiring changes in Python. Dropping in a YAML file alone is dead code.

# WHY THIS NEEDS CODE (the core difference vs Director modes)
Story modes are identified by hard-coded INTEGER constants and the engine
branches on them in many places. A new mode must be threaded through every
one of those places, or it will not appear in the GUI and will crash on load.

# PROJECT CONTEXT
- `opowiesci_ai.py` — the Story engine + the mode constants and per-mode
  recipe loader (`_zaladuj_przepis`, with a pl→en fallback).
- `gui_opowiesci.py` — the Story panel: the mode RadioBox, the per-turn
  loop, the model selection, the choice-buttons logic, bespoke mechanics
  (e.g. the „fiolka" in the „Mniejsze Zło" mode).
- Recipe YAMLs live in `dictionaries/<code>/opowiesci/*.yaml`
  (baza.yaml + tryb_*.yaml + zaczatki.yaml + streszczenie.yaml + …).
- Deployed packs (scanned from `dictionaries/`): {inne_paczki}.
- Pack for this task: `dictionaries/{jezyk_bazowy}/` (language {natywna_baza}).

# TASK
Add an interactive Story mode **{etykieta}** (id stem: `{id_pliku}`),
creating `dictionaries/{jezyk_bazowy}/opowiesci/tryb_{id_pliku}.yaml` AND
wiring it into the Python engine + GUI.

# REFERENCE FILES (open before writing)
1. `dictionaries/{jezyk_bazowy}/opowiesci/tryb_swobodny.yaml` — the simplest
   model (free narration, no choice buttons). Best starting point for a new
   mode without bespoke mechanics.
2. `dictionaries/{jezyk_bazowy}/opowiesci/tryb_wyborow.yaml` — model for a
   mode that presents A–E choice buttons.
3. `dictionaries/{jezyk_bazowy}/opowiesci/tryb_mniejsze_zlo.yaml` — model for
   a choice mode with a bespoke mechanic (the „fiolka").
4. `opowiesci_ai.py` — the constants block and `_NAZWA_PLIKU_PER_TRYB`.
5. `gui_opowiesci.py` — the RadioBox builder, `_model_dla_trybu`, the
   choice-area activation, and the fiolka block.

# WIRING CHECKLIST (every item is mandatory — grep to find the exact lines)
1. **New integer constant** in `opowiesci_ai.py` (near `TRYB_BURZA=0`,
   `TRYB_SWOBODNY=3`, `TRYB_WYBOROW=4`, `TRYB_MNIEJSZE_ZLO=5`). APPEND the
   next free integer (e.g. `TRYB_{id_pliku.upper()} = 6`). Do NOT renumber
   the existing constants — they are persisted verbatim in each project's
   `runtime/skrypty/<nazwa>.mode`, so changing them breaks saved games.
2. **`_NAZWA_PLIKU_PER_TRYB`** in `opowiesci_ai.py`: add
   `TRYB_{id_pliku.upper()}: "tryb_{id_pliku}"`. Missing entry → `KeyError`
   when the engine loads the recipe.
3. **`_MAPA_TRYB_RB_NA_INT`** in `gui_opowiesci.py` (RadioBox index → int):
   APPEND the new constant at the END of the tuple. Appending keeps the
   existing indices (and thus old `.mode` files) intact.
4. **RadioBox labels** in `gui_opowiesci.py` (`_zbuduj_radiobox_trybu`): add
   a `t("opowiesci.tryb_{id_pliku}")` entry, in the SAME order as
   `_MAPA_TRYB_RB_NA_INT`. Then add the key `opowiesci.tryb_{id_pliku}` to
   `dictionaries/<code>/gui/ui.yaml` for EVERY deployed pack (use
   `buduj_wielojezyczne_ui.py` for the non-pl languages, or add by hand and
   proofread).
5. **`_model_dla_trybu`** in `gui_opowiesci.py`: since v18.1 every mode runs
   on one model — the method returns `oai.MODEL_NARRACJA` (`claude-sonnet-5-5`)
   unconditionally (the per-mode OpenAI tier `MODEL_QUALITY` is gone;
   `opowiesci_ai.MODEL_DOMYSLNY` still exists, but only as the token-cost
   default from `core_tokeny`, not as a dispatch choice). A new mode needs NO change here; leave it as is unless you
   deliberately want a different model for this mode.
6. **Choice buttons** (`gui_opowiesci.py`, the `_aktywuj_obszar_wyborow` /
   visibility condition `tryb in (TRYB_WYBOROW, TRYB_MNIEJSZE_ZLO)`): if the
   new mode shows A–E option buttons, add the constant to that condition.
   Otherwise leave it — the choice area stays hidden.
7. **Bespoke mechanics**: if the mode has a special mechanic like the fiolka
   (currently gated by `if tryb == TRYB_MNIEJSZE_ZLO`), that logic is pure
   Python — model it on the fiolka block, gate it on the new constant.

# RECIPE YAML STRUCTURE (`tryb_{id_pliku}.yaml`)
Copy the field set from the model file (tryb_swobodny / tryb_wyborow):
`prompt_systemowy` (placeholders such as `{{world_context}}`,
`{{jezyk_odpowiedzi}}` — keep them DOUBLED `{{ }}` if the prompt also
contains a literal JSON example, so `str.format_map` does not eat them),
`jezyk_odpowiedzi: {natywny_jezyk_odp}`, plus any per-mode keys the model
uses. All human-facing text in **{natywna_baza}**.

# NATIVE-LANGUAGE REQUIREMENTS
`prompt_systemowy`, the RadioBox label and all human-facing strings in
**{natywna_baza}**. The English checklist above is for the agent only.

# PROCEDURE
1. Read the reference files; pick the closest model (free vs choice).
2. Write `dictionaries/{jezyk_bazowy}/opowiesci/tryb_{id_pliku}.yaml`.
3. Apply the WIRING CHECKLIST edits (constant, two maps, RadioBox, model,
   choices, mechanics). Append, never renumber.
4. Add the `opowiesci.tryb_{id_pliku}` i18n key to every pack's `ui.yaml`.
5. Validate the YAML parses (any YAML loader/linter — do not assume a
   particular shell or that Python is on PATH).
6. Sanity-check `.mode` back-compat: an old saved game with mode 3/4/5 must
   still load (the integers did not move).
7. In your reply report: which integer you assigned, the model you chose,
   whether the mode uses choice buttons / bespoke mechanics, and the list of
   files you edited.
"""


# =============================================================================
# SZABLON 4: Postprodukcja (wzorowany na postprod_tytuly.yaml)
# =============================================================================
def szablon_postprodukcja(id_pliku: str, etykieta: str,
                          jezyk_bazowy: str = "pl") -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    natywny_jezyk_odp = _natywne_jezyk_odpowiedzi(jezyk_bazowy)
    zakresy = _zakresy_postprodukcji()
    rola_pamieci = pr.ROLA_PAMIEC_DLUGOTRWALA
    model_domyslny = pr.MODEL_DOMYSLNY
    tok_rozdzial = pr.MAX_TOKENS_PER_ROZDZIAL_DOMYSLNE
    tok_calosc = pr.MAX_TOKENS_CALOSC_DOMYSLNE
    regexy = _regexy_rozdzialow("#   ")
    ksztalty_wzorca = _ksztalty_odrzucane_wzorca("#   ")
    temp_min, temp_max = pr.TEMPERATURA_MIN, pr.TEMPERATURA_MAX
    return f"""# -----------------------------------------------------------------------------
#  <FILL NATIVELY in {natywna_baza}: file header, e.g. „NACHBEARBEITUNG"
#   (DE) / „POSTPRODUZIONE" (IT) / „ПОСТОБРАБОТКА" (RU)>
#  Template based on postprod_tytuly.yaml — iteration over chapters.
# -----------------------------------------------------------------------------
id: {id_pliku}
etykieta: "{etykieta}"
kategoria: postprodukcja
kolejnosc: 20

# --- Visibility & processing (v18.12) ---
# Creative modes offering this tool (list of mode ids from tryb_*.yaml).
# Empty/omitted = every mode that writes to the project file.
dla_trybow: [audiobook]

# Processing scope — the engine accepts exactly {zakresy}:
#   per_rozdzial  – the engine iterates chapter by chapter (this template),
#   calosc        – ONE call with the whole project file (report-style
#                   tools; see the commented variant at the bottom),
#   rekoncyliacja – ONE call whose input is ASSEMBLED (previous Long-Term
#                   Memory + narration from its anchor); goes together with
#                   `rola: {rola_pamieci}` — model: postprod_streszczenie.yaml.
zakres: per_rozdzial

# Result role. Omit it for a normal tool (result → dialog and optionally
# a file). The only value the engine knows is `{rola_pamieci}`: the result IS
# the project's Long-Term Memory, saved as file + meta anchor + in-RAM state.
# Such a recipe REQUIRES a non-empty sufiks_pliku_wyniku below.
# rola: {rola_pamieci}

# Max output tokens per AI call (engine defaults: {tok_rozdzial} for
# per_rozdzial, {tok_calosc} for calosc — omit the field to take them).
max_tokens_wyjscia: {tok_rozdzial}

# Optional: save the result to skrypty/<project><suffix>.txt (the GUI asks
# before overwriting). Empty/omitted = result shown only in a dialog.
# sufiks_pliku_wyniku: "_raport"

# --- AI model parameters ---
# temperatura: the engine accepts {temp_min}–{temp_max}; outside that range
# the loader skips the file instead of letting every call fail on the API.
model: {model_domyslny}
temperatura: 0.7
jezyk_odpowiedzi: {natywny_jezyk_odp}

# --- System prompt ---
# NOTE: the entire prompt MUST be in {natywna_baza}.
prompt_systemowy: |
  <FILL NATIVELY in {natywna_baza}: the AI role + a one-sentence
  output-format instruction (e.g. „You are an audiobook editor. You reply
  with a single sentence containing only the chapter title.").>

# --- User instruction template (role=user) ---
# Placeholders: {{naglowek}}, {{probka}}
prompt_uzytkownika_szablon: |
  <FILL NATIVELY in {natywna_baza}: a fragment with the {{naglowek}}
  placeholder, then the instruction for the AI, ending with the block:
    CONTENT:
    {{probka}}>

# --- Project-file iteration parameters ---
# Regex matching chapter headers. Adapt the PATTERN to the language.
# It MUST contain EXACTLY ONE capturing group, around the header itself: the
# engine splits with `re.split`, which returns the headers only when they are
# CAPTURED, and the chapter loop then reads every second entry as a header.
# The loader SKIPS the whole file for any of these shapes:
{ksztalty_wzorca}
# The patterns the deployed packs really use (read from their own
# `postprod_tytuly.yaml`, so this list cannot drift from the packs):
{regexy}
regex_podzial_rozdzialow: '<FILL IN: regex matching chapter headers in {natywna_baza}>'
min_dlugosc_fragmentu: 50
max_dlugosc_probki: 6000

# Messages shown to the user in the results window (NATIVELY in {natywna_baza}):
etykieta_fragment_zbyt_krotki: '<FILL NATIVELY: e.g. (Fragment too short)>'
etykieta_bled_brak_kredytow: '<FILL NATIVELY: e.g. (Error – no API credits)>'

# =============================================================================
# VARIANT `zakres: calosc` (v18.12) — single call with the WHOLE project file
# (report-style tools, e.g. an audit). Replace the fields above with:
#
# zakres: calosc
# max_tokens_wyjscia: {tok_calosc}
# sufiks_pliku_wyniku: "_audyt"
#
# # User template uses the {{tresc}} placeholder (whole file) instead of
# # {{naglowek}}/{{probka}}; omit the field to send the raw file content
# # (the instruction then lives entirely in prompt_systemowy).
# prompt_uzytkownika_szablon: |
#   <FILL NATIVELY: header line, then the {{tresc}} placeholder,
#    then the closing instruction>
#
# # Optional World Book block ({{ksiega}} = skrypty/<project>.md content),
# # prepended BEFORE the content when that file exists:
# prompt_ksiegi_szablon: |
#   <FILL NATIVELY: header line for the World Book context block>
#   {{ksiega}}
#
# # Iteration fields (regex_podzial_rozdzialow, min_dlugosc_fragmentu,
# # max_dlugosc_probki, etykieta_*) are NOT used by `calosc`.
# =============================================================================
"""


# =============================================================================
# PROMPT 6: Postprodukcja — pełne tłumaczenie/zaadaptowanie na język bazowy
# =============================================================================
def prompt_postprodukcja(id_pliku: str, etykieta: str,
                         jezyk_bazowy: str) -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    natywny_jezyk_odp = _natywne_jezyk_odpowiedzi(jezyk_bazowy)
    inne_paczki = _paczki_referencyjne(jezyk_bazowy)
    zakresy = _zakresy_postprodukcji()
    rola_pamieci = pr.ROLA_PAMIEC_DLUGOTRWALA
    sklad_rezysera = _sklad_rezysera(jezyk_bazowy)
    model_domyslny = pr.MODEL_DOMYSLNY
    tok_rozdzial = pr.MAX_TOKENS_PER_ROZDZIAL_DOMYSLNE
    tok_calosc = pr.MAX_TOKENS_CALOSC_DOMYSLNE
    regexy = _regexy_rozdzialow("     ")
    ksztalty_wzorca = _ksztalty_odrzucane_wzorca("   ")
    temp_min, temp_max = pr.TEMPERATURA_MIN, pr.TEMPERATURA_MAX
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep — whatever
your host provides). Task: create a postproduction (an AI tool processing
the saved project file).

# PROJECT CONTEXT
- `core_rezyser.py` + `przepisy_rezysera.py` — the AI-mode engine; it loads
  postproductions from `dictionaries/<code>/rezyser/postprod_*.yaml`.
- A postproduction has THREE processing scopes (`zakres:`) — the engine
  accepts exactly {zakresy}:
  * `per_rozdzial` — the engine splits the project file (.txt) by
    `regex_podzial_rozdzialow` and sends each chunk to the AI with
    `prompt_systemowy` + `prompt_uzytkownika_szablon` (placeholders
    `{{naglowek}}` and `{{probka}}`);
  * `calosc` — ONE call with the whole file (`prompt_uzytkownika_szablon`
    with the `{{tresc}}` placeholder; optional `prompt_ksiegi_szablon`
    with `{{ksiega}}` prepends the World Book `skrypty/<project>.md`);
  * `rekoncyliacja` (v18.13) — ONE call whose input is ASSEMBLED from three
    parts instead of the whole file: the existing Long-Term Memory + the
    narration from its meta anchor onward + the remainder. This is the
    Long-Term Memory pattern: each new summary is INCREMENTAL, so the payload
    does not grow linearly with the project. Use it ONLY together with
    `rola: {rola_pamieci}` (below) — the scope reads the memory file, the role
    writes it.
- `rola:` (v18.13) — empty for a normal tool. The single non-empty value the
  engine knows is `{rola_pamieci}`: the result IS the project's Long-Term
  Memory, so the GUI saves it through `ProjektRezysera.zapisz_streszczenie`
  (file + meta anchor + in-RAM state + the „Pamięć" field), not as a plain
  result file. A tool that summarizes the project but omits the role produces
  a file „next to" the memory and leaves the reconciliation anchor pointing at
  the previous summary — the next run then re-sends material already
  compressed. A recipe with this role MUST set `sufiks_pliku_wyniku:` (the
  memory file name; the engine falls back to the historical `_streszczenie`).
  A pack MAY ship more than one such tool (e.g. one memory „for the author",
  one „for the AI"), each with its own suffix.
- Visibility: `dla_trybow:` (list of mode ids) decides in which creative
  modes the GUI offers the tool; empty/omitted = all modes that write to
  the project file. Optional `sufiks_pliku_wyniku:` (e.g. "_audyt") saves
  the result to `skrypty/<project><suffix>.txt` besides the dialog.
- Deployed packs (scanned from `dictionaries/`): {inne_paczki}. Their
  `rezyser/` folder holds {sklad_rezysera} — open any of them as a style
  model (`postprod_tytuly.yaml` for `per_rozdzial`, `postprod_publikacja.yaml`
  for `calosc`, `postprod_streszczenie.yaml` for `rekoncyliacja`).
- Pack for this task: `dictionaries/{jezyk_bazowy}/`
  (language {natywna_baza}).

# TASK
Create the file `dictionaries/{jezyk_bazowy}/rezyser/postprod_{id_pliku}.yaml` —
a postproduction named **{etykieta}**.

# REFERENCE FILES (open before writing)
1. `dictionaries/{jezyk_bazowy}/rezyser/postprod_tytuly.yaml` — if it
   exists, a ready-made convention model in {natywna_baza}.
2. `dictionaries/<another pack>/rezyser/postprod_tytuly.yaml` — a
   convention reference for the deployed packs ({inne_paczki}). Note the
   native `regex_podzial_rozdzialow` — every pack names its chapters its
   own way, and the real patterns are listed under point 6 below.
3. (Optional) The user's `.txt` project files — if you have access to
   examples, open one to verify how chapter headers are actually named in
   {natywna_baza}.

# STRUCTURE REQUIREMENTS (engine)
1. Fields: `id`, `etykieta`, `kategoria: postprodukcja`, `kolejnosc`
   (int 10-90, e.g. 20 for a title generator). The `id` must be unique
   among postproductions and must NOT reuse a creative-mode id
   (audiobook/skrypt/burza or any `tryb_*.yaml` id) — keep identifiers
   unambiguous across the pack.
2. **`dla_trybow:`** list of creative-mode ids the tool belongs to (e.g.
   `[audiobook]`); empty/omitted = every mode that writes to the file.
   **`zakres:`** one of {zakresy} — pick per the task's nature (short
   per-chapter output vs one report over the whole file vs incremental
   Long-Term Memory). ONLY these values are valid — a typo makes the engine
   SKIP the whole file.
   **`rola:`** omit it, unless the tool IS the project's Long-Term Memory —
   then `rola: {rola_pamieci}` plus `zakres: rekoncyliacja` plus a non-empty
   `sufiks_pliku_wyniku:`. An unknown value is ignored with a warning (the
   role only ADDS behaviour after success, so a typo cannot misroute work).
   **`max_tokens_wyjscia:`** output budget per call (engine defaults:
   {tok_rozdzial} for per_rozdzial, {tok_calosc} for calosc). Optional **`sufiks_pliku_wyniku:`**
   (e.g. "_audyt") — no path separators or Windows-special characters.
3. AI model parameters: `model: {model_domyslny}`,
   `temperatura` 0.5-0.8 (we want stability; the engine accepts
   {temp_min}-{temp_max} and skips the file outside that range),
   `jezyk_odpowiedzi: {natywny_jezyk_odp}`.
4. **`prompt_systemowy:`** the AI role, 1-2 sentences on the expected
   output format. PL model: „Jesteś redaktorem audiobooków. Twoja odpowiedź
   zawiera WYŁĄCZNIE tytuł rozdziału — jedno zdanie, bez komentarzy."
5. **`prompt_uzytkownika_szablon:`**
   - per_rozdzial: MUST contain both placeholders `{{naglowek}}` (the
     engine inserts the header) and `{{probka}}` (the chapter content);
   - calosc: uses the `{{tresc}}` placeholder (whole file); omit the field
     to send the raw file content (instruction lives in prompt_systemowy).
     Optional `prompt_ksiegi_szablon:` with `{{ksiega}}` prepends the
     World Book block when `skrypty/<project>.md` exists;
   - rekoncyliacja: same `{{tresc}}` placeholder, but the engine fills it
     with the ASSEMBLED input (previous memory + narration from the anchor),
     not with the raw file. Copy the field set from
     `postprod_streszczenie.yaml` rather than inventing one.
6. **`regex_podzial_rozdzialow:`** (per_rozdzial only) matched to how
   chapters are named in the project .txt files in {natywna_baza}.
   It MUST capture the header in EXACTLY ONE group — `re.split` keeps headers
   only when they are captured, and the chapter loop reads every second entry
   as a header. Since v19.7 the loader SKIPS the whole file for any of these
   shapes:
{ksztalty_wzorca}
   Patterns per language:
{regexy}
7. `min_dlugosc_fragmentu` (per_rozdzial; typically 50 chars — shorter
   chunks are skipped with the `etykieta_fragment_zbyt_krotki` message).
8. `max_dlugosc_probki` (per_rozdzial) — the per-chunk context budget sent
   to the API. Every deployed pack uses the SAME value, so read it from the
   reference file instead of picking a number out of a range.

# NATIVE-LANGUAGE REQUIREMENTS
All „human-facing" text in the file — label, header, YAML comments,
`prompt_systemowy`, `prompt_uzytkownika_szablon`, `prompt_ksiegi_szablon`,
the message fields (`etykieta_fragment_zbyt_krotki`,
`etykieta_bled_brak_kredytow`) — in **{natywna_baza}**.

# PROCEDURE
1. Open the reference files (Read).
2. Design `prompt_systemowy` and `prompt_uzytkownika_szablon` appropriate
   to the {etykieta} task.
3. Save the file
   `dictionaries/{jezyk_bazowy}/rezyser/postprod_{id_pliku}.yaml` (Write).
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. Postproductions are loaded dynamically — „Odśwież drzewo" in the Manager
   + restart the app.
6. In your reply report: the chosen `zakres` and `dla_trybow`, whether you
   set `rola:` and why, the model, the temperature, the
   `regex_podzial_rozdzialow` you used (per_rozdzial) and whether
   `prompt_uzytkownika_szablon` contains the placeholders required by that
   scope (`{{naglowek}}`+`{{probka}}` vs `{{tresc}}`).
"""


# =============================================================================
# SZABLON 5: podstawy.yaml dla nowego języka bazowego (minimum do startu)
# =============================================================================

def _pre_pass_domyslny(wciecie: str = "  ") -> str:
    """Renderuje `TABELA_LACINKI` jako gotowe wpisy `polskie_znaki`.

    Szablon `podstawy.yaml` dostaje pre-pass CAŁEJ łacinki wstępnie wypełniony,
    bo praca przez ODEJMOWANIE jest tu jedyną, która się skaluje: wykonawca wie,
    które litery są natywne dla JEGO języka, a nie potrafi z głowy wyliczyć
    190 znaków, których nie zna. Odwrotna kolejność (pusta lista + „uzupełnij")
    produkowała paczki pokrywające Latin-1 i gubiące Latin Extended-A —
    dokładnie tak wyglądało dziewięć wdrożonych paczek do v19.4.2.
    """
    return "\n".join(f'{wciecie}- {{ wzor: "{w}", zamiana: "{z}" }}'
                     for w, z in TABELA_LACINKI + TABELA_GREKI)


def _nazwy_liter_domyslne(wciecie: str = "  ") -> str:
    """Renderuje `NAZWY_LITER_GRECKICH` jako wpisy `nazwy_liter` (v19.17)."""
    return "\n".join(f'{wciecie}- {{ wzor: "{w}", nazwa: "{n}" }}'
                     for w, n in NAZWY_LITER_GRECKICH)


def szablon_podstawy(kod_jezyka: str, etykieta_jezyka: str) -> str:
    natywna = _natywna_nazwa_jezyka(kod_jezyka)
    blok_lingua = _blok_lingua(kod_jezyka)
    pre_pass = _pre_pass_domyslny()
    nazwy_liter = _nazwy_liter_domyslne()
    return f"""# =============================================================================
#  <FILL NATIVELY: file header in {natywna}, e.g. for DE:
#  „GRUNDLAGEN DER DEUTSCHEN SPRACHE"; for IT: „FONDAMENTI DELLA LINGUA ITALIANA">
# =============================================================================
#  Base file for `dictionaries/{kod_jezyka}/`. Manager Reguł already created
#  the four subfolders (akcenty/, szyfry/, rezyser/, gui/) — your work is
#  limited to filling in the sections below.
#
#  Sections required by the engine (`core_poliglota._jezyk_kompletny`):
#    1. lingua          – the `lingua.Language` enum name for the detector.
#                         ALREADY DECIDED for you from the canonical list of
#                         the 75 languages the detector knows: either filled
#                         in below, or commented out because this language is
#                         genuinely absent from `lingua`. Leave it as it is.
#    2. polskie_znaki   – phonetic map of diacritics FOREIGN to „{kod_jezyka}"
#                         onto letters THIS pack can read (the pre-pass of
#                         every accent and every cipher of this pack).
#    3. alfabet         – the full uppercase alphabet (used by the Caesar
#                         cipher). NOTE: letters that grow under `.upper()`
#                         (e.g. ß→SS) do NOT enter the alphabet.
#    4. slowo_akcent    – native words that trigger the accent parser in
#                         Director mode (since 13.3+).
#
#  Write the comments and descriptions in this file in {natywna} — compare
#  with `dictionaries/de/podstawy.yaml` or `dictionaries/it/podstawy.yaml`
#  if you get stuck while filling it in.
# =============================================================================

id: podstawy
jezyk: {kod_jezyka}
{blok_lingua}
# The label MUST be 100% in the native language {natywna}.
# Models from the deployed packs: PL: „Polski – podstawy fonetyczne"; DE:
# „Deutsch – phonetische Grundlagen"; IT: „Italiano – fondamenti
# fonetici"; RU: „Русский – фонетические основы"; FI: „Suomi –
# foneettiset perusteet"; IS: „Íslenska – hljóðfræðilegur grunnur".
etykieta: '<FILL NATIVELY: endonym + suffix in {natywna}, e.g. {natywna} – phonetische Grundlagen / fondamenti fonetici>'
opis: |
  <FILL NATIVELY in {natywna}: 2-4 sentences on what this file describes.
  PL model:
    Base rules for the <native name> language:
      1. Transliteration of diacritics (...) — the pre-pass of every
         accent and cipher.
      2. Alphabet (<N> letters, uppercase) — used by the Caesar cipher.>

polskie_znaki:
  # Pairs {{ wzor: "<diacritic>", zamiana: "<ASCII>" }} — lower and upper variant.
  # PRE-PASS: applied before the rules of EVERY accent of this pack and
  # before every cipher. There is no flag to switch it off.
  #
  # PRE-FILLED with the WHOLE Latin script (U+00C0–U+017F: Scandinavian,
  # Polish, Czech, Turkish, Baltic, Esperanto, Maltese, the macrons of
  # romanised Japanese…) plus the border letters above that range (Romanian
  # ș ț with a comma, Sámi ǥ ǧ ǩ ǯ), so your job here is SUBTRACTION, not
  # invention. If {natywna} is written in CYRILLIC, also add the letters of
  # the neighbouring Cyrillic alphabets your alphabet lacks (list:
  # `ZNAKI_POGRANICZA_CYRYLICY`, worked example: `ru/podstawy.yaml`) — the
  # language detector files Ukrainian or Kazakh text under your pack:
  #
  #   * DELETE every pair whose `wzor` is a NATIVE letter of {natywna}. Such
  #     a letter belongs in `alfabet` below and the target voice reads it
  #     (de keeps ä/ö/ü, fi keeps ä/å/ö, is keeps á/ð/þ, es keeps ñ). Leaving
  #     it here takes it away from EVERY accent of the pack at once.
  #   * KEEP the pairs of letters that GROW under `.upper()` (`ß` → „SS"),
  #     even when they ARE native: such a letter can never enter `alfabet`,
  #     so the pre-pass is the only place that can deal with it.
  #   * RETUNE a `zamiana` wherever this pack's phonetics can do better. This
  #     is the part of the file that pays off most. The defaults below are
  #     deliberately NEUTRAL (plain ASCII) because whoever wrote the template
  #     does not know your language — you do. The target may leave ASCII, but
  #     only for a letter standing in `alfabet` below: your OWN script, never
  #     a third language's. When a foreign letter maps STABLY onto a sound
  #     your language also writes, spell it YOUR way:
  #        pl: `š → sz`, `ž → ż`, `č → cz`, `ř → rz`
  #        ru: `š → ш`, `ž → ж`, `č → ч`
  #        fi: `ā → aa` (a long vowel Finnish really writes; Finnish has no
  #            ž/š of its own, so THERE the ASCII default is the honest answer)
  #        fr: `ç → ss` (not `s`: a German `s` between vowels reads /z/,
  #            and this one table serves every accent of the pack)
  #     Why it pays: the pre-pass runs BEFORE every accent of the pack, so
  #     `š → sz` hands the English accent a digraph it already has a rule for
  #     (`sz → sh`) and the Russian accent one it maps to `ш`. Flattening to
  #     a bare `s` throws that knowledge away before any accent sees it.
  #     When two languages pull a character in different directions, pick the
  #     spelling YOUR reader meets more often — this is one shared list for
  #     the whole pack, not a per-text decision.
  #
  # THE ONE QUESTION THIS LIST ANSWERS:
  #   „This is the best MY pack's voice can read that character."
  # Not „what is this character", not „how would a linguist transcribe it".
  # These packs are PHONETIC GROUNDWORK FOR A SCREEN READER, and neither the
  # synthesizer nor this engine reads the sentence around a word — the rules
  # are a sequential `str.replace`. Perfection is not available here and is
  # not the target; the best your voice can do IS the target.
  #
  # That question has TWO sides, and the second one is the one people miss:
  #   * the SOURCE must be stable — the character means the same sound in the
  #     languages it comes from (`š` is /ʃ/ wherever it appears; `ä` is
  #     German /ɛ/ but Finnish /æ/, so `ä` gets no native spelling here);
  #   * the TARGET must be stable — YOUR voice must read what you wrote the
  #     same way every time. A letter that your language only uses in
  #     loanwords is usually NOT stable, even when it stands in `alfabet`.
  # Worked example, measured in the `fi` pack: `C` is in the Finnish alphabet
  # (loanwords), so nothing rejects `ç ć ĉ ċ č → c` — and yet a Finnish voice
  # reads a lone `c` sometimes [k], sometimes [s], depending on the word. The
  # sound those letters carry, [ts], is one Finnish writes unambiguously as
  # the digraph `ts`. A DIGRAPH THAT FORCES THE SOUND BEATS A LETTER THAT ONLY
  # SUGGESTS IT — and the difference is audible, which is the only court of
  # appeal that counts. Same pack, same logic for `æ → ae` (two vowels) where
  # Finnish already owns `ä` = [æ] (one letter, the right sound).
  # Two traps that recur, both measured:
  #   * A DIGRAPH MUST NOT ADD A SYLLABLE. `en: ñ → ny` is safe (Spanish never
  #     ends a word in `ñ`), but the same target would turn „Poznań" into the
  #     four-syllable „Poznany", so Polish `ń` keeps a bare `n` there — and
  #     becomes `nj` in `de`, where a final `nj` adds no vowel. One letter,
  #     two right answers, one per pack.
  #   * A NEW DIGRAPH IS A DEBT THE ACCENTS OF YOUR PACK PAY. An accent that
  #     transliterates into another script has a rule per single letter, so a
  #     digraph it does not know as a unit splits („zh" reached the Russian
  #     accent as „з"+„х"). Give that accent one unit rule, placed BEFORE any
  #     shorter pattern contained in the digraph. The debt belongs to an
  #     IMPORTED spelling: aim at a digraph your own language writes and the
  #     accents usually know it already, because they had to learn it to read
  #     your own text.
  #   * LOOK THE SPELLING UP BEFORE YOU INVENT IT. A language that meets
  #     foreign names has already decided how to write the sounds it does not
  #     own: Finnish officially (Kotus: sh, zh, tsh, dzh), Icelandic in live
  #     loanwords (sjampó, djass, Tsjetsjenía), French in a century of press
  #     (Chostakovitch, Tchekhov, Jivago, Djokovic), Spanish in its own
  #     borrowings (champú: /ʃ/ arrives as /tʃ/). Ask what your language
  #     WRITES, not what a transcription table says.
  #   * A TARGET MAY NOT REWRITE THE LETTER NEXT TO IT. Measured: `fr: œ → eu`
  #     would turn „cœur" into „ceur" and the [k] into an [s], so that pack
  #     keeps `œ → oe` while `ø ö ő` do take `eu`.
  #   * YOUR ALPHABET IS ALSO THE CAESAR RING. An ASCII target outside it
  #     passes the gate and still leaves that letter in clear text inside the
  #     cryptogram (until v19.7 the `it` pack had `ĵ → j` in an alphabet
  #     of 21 letters; it now writes `gi`).
  # Expect to think hard here: settling these pairs for a new language is
  # a series of compromises, not a lookup.
  #
  #   * GREEK closes the list (since v19.17): formulas, medicine and classical
  #     quotations reach EVERY pack. The 48 letters α–ω/Α–Ω carry a neutral
  #     classical romanization (th, ph, ch, ps); retune it like any other
  #     pair (pl writes `θ → t`, `χ → ch`; is writes `θ → þ`; ru maps into
  #     Cyrillic). Tonos, polytonic marks, `ϕ ϑ ϵ` and the micro sign are
  #     reduced to these 48 by the engine, so they need no pairs.
  #
  # The defaults below come from `manager_regul_szablony.TABELA_LACINKI` and
  # `TABELA_GREKI`, the same tables the release gate measures coverage with.
{pre_pass}

# -----------------------------------------------------------------------------
# LETTER NAMES (since v19.17). A Greek letter that is the ONLY letter of its
# word (`π`, `2π`, `β-blockers`) is replaced by its name in every accent of
# this pack, so the voice reads the formula. Ciphers never use these names:
# there the letter goes through the `polskie_znaki` table above, one letter.
# Keys are lowercase; the capital letter gets the same name. The name passes
# through the pre-pass afterwards, so write it in full {natywna} spelling.
# <FILL NATIVELY in {natywna}: rewrite the 24 international names below in the
#  spelling {natywna} uses (pl „mi, ni, ksi", it „mi, ni, csi", fi „myy, nyy,
#  ksii", ru „мю, ню, кси"), then delete this line>
# -----------------------------------------------------------------------------
nazwy_liter:
{nazwy_liter}

# Full uppercase alphabet, no whitespace — the string the Caesar cipher
# shifts along. PRE-FILLED with the 26 letters of the basic Latin script,
# which is a STARTING POINT, not an answer. Tune it:
#
#   * Latin-script language → add, remove and MOVE letters until the string
#     is the NATIVE alphabet in NATIVE ORDER. An accented letter enters it
#     ONLY if the language counts it as a distinct letter, and it sits where
#     the native order puts it, NOT automatically at the end (FI
#     „...XYZÅÄÖ" — Å Ä Ö are native and close the Finnish alphabet; ES Ñ
#     sits between N and O; IT drops J K W X Y, keeping 21 letters).
#     Accented forms that are NOT distinct letters (FR é/à, IT à/è) stay
#     out: the pre-pass above reaches them first, so the cipher only ever
#     sees the letter they became, and shifts THAT. (They do not „pass
#     through" — and neither do digits, which the cipher path turns into
#     words before shifting anything.)
#   * Non-Latin ALPHABETIC script (Cyrillic, Greek, Armenian, Georgian)
#     → PREPEND the native alphabet and KEEP A–Z behind it, the way `ru`
#     does („АБВ…ЯABC…Z"). Such a pack still meets Latin names, quotations
#     and brands in real text, and a letter absent from this string passes
#     through the cipher unshifted — visible in the ciphertext as plain,
#     unencrypted words.
#   * Script with NO ALPHABET (logographic Chinese, a syllabary, an abjad)
#     → this language cannot feed the Caesar cipher at all, and leaving the
#     Latin A–Z above is a DECLARED COMPROMISE, not an answer: the cipher
#     then shifts only the Latin insertions in the text and leaves the rest
#     readable. Do not stop at this field — several other rules are hit by
#     the same gap. Read „SCRIPT CHECK" in the Manager Reguł prompt for this
#     rule type: shipping such a pack with those rules HIDDEN is a decision
#     for the maintainer, not something to settle inside this file.
#
# Letters that grow under `.upper()` (`ß` → „SS") are always omitted — they
# belong in `polskie_znaki` above.
alfabet: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'

# -----------------------------------------------------------------------------
# Words that trigger the accent parser in Director mode (since 13.3+).
# core_rezyser.zbuduj_mape_akcentow builds a regex from this list that
# catches phrases „<word> X" or „X <word>" (e.g. for PL „akcent włoski" /
# „włoski akcent"). Entries MUST be in the native language, lowercase.
# Models: PL ["akcent"]; IT ["accento", "accentato"]; RU ["акцент",
# "акцентом", "говор"]; DE ["akzent", "aussprache"].
# -----------------------------------------------------------------------------
slowo_akcent:
  - "<FILL NATIVELY: at least 1 word, e.g. 'akzent'/'accento'/'akcent'>"
"""


# =============================================================================
# PROMPT 2: Nowy język bazowy – pełny pakiet (podstawy + zestaw akcentów)
# =============================================================================
def prompt_jezyk_bazowy(kod_jezyka: str, etykieta_jezyka: str) -> str:
    natywna = _natywna_nazwa_jezyka(kod_jezyka)
    inne_paczki = _paczki_referencyjne(kod_jezyka)
    etykiety_paczek = _etykiety_paczek()
    wskazowka_lingua = _wskazowka_lingua(kod_jezyka)
    podfoldery = _podfoldery_jezykowe()
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project (wxPython + Anthropic). You have file tools (read / write / edit /
glob / grep — whatever your host provides). Your job: create the base file
for a new language and prepare the pack for engine verification.

# PROJECT CONTEXT
- `core_poliglota.py` — the phonetic engine (accents + ciphers).
  The `_jezyk_kompletny(code)` function filters packs: it requires
  `podstawy.yaml` + `gui/ui.yaml` + these subfolders: {podfoldery} — each
  with at least one `*.yaml` file. A pack missing ANY of them is dropped
  silently by `dostepne_jezyki_bazowe()`: the language simply never appears
  in the application, with no error message.
- Deployed packs (scanned from `dictionaries/`): {inne_paczki} — these are
  your style models.
- Pack being created: `dictionaries/{kod_jezyka}/` — Manager Reguł already
  created the subfolders. Your task is ONLY `podstawy.yaml`.
  You generate accents, ciphers, Director modes, Story recipes and the UI
  translation with separate Manager prompts, or copy them from existing
  packs — but until each of the subfolders above holds a file, the pack
  stays invisible.

# SCRIPT CHECK — settle this BEFORE you write anything
Polyglot works on the WRITTEN form of a language, so what it can deliver
depends on the SCRIPT, not on how widely the language is spoken. Place
{natywna} in one of the groups below.

**Ready today, data only (no Python).** Alphabetic scripts written WITH
SPACES between words, whose letters map one-to-one to sounds: Latin,
Cyrillic, Greek, Armenian, Georgian. The `ru` pack is the proof that
a non-Latin alphabet needs no engine change at all. → Carry on with the
task below.

**STOP and write a report instead** — these four groups need ENGINE work,
and part of Polyglot would have to be HIDDEN for the language rather than
shipped broken:
  * **No spaces between words** — Chinese, Japanese, Thai, Khmer, Lao. The
    word-based cipher algorithms (the stutter's minimum word length,
    Typoglycemia's „keep the first and last letter", single-letter merging)
    have nothing to cut on, so the engine would need a word segmenter — a
    heavy new dependency inside the frozen build.
  * **No written vowels** — Arabic, Hebrew, Persian, Urdu. The vowel cipher
    has nothing to replace, and the reverse-the-sentence cipher plus the
    screen-reader HTML both need right-to-left handling (`dir`), which the
    output layer does not emit yet.
  * **Syllable blocks or combining vowel marks** — Korean, Hindi, Bengali,
    Tamil. The letters exist but are composed into one character, so a rule
    for a single letter never matches until the text is decomposed first.
    The smallest of the four gaps.
  * **Logographic** — Chinese. On top of the spacing problem, the Caesar
    cipher needs an alphabet and the vowel cipher needs vowels; neither
    exists.

WHAT „STOP" MEANS HERE. Do not improvise a workaround, and above all do NOT
simply leave `alfabet: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'` standing because
nothing rejects it. A Latin alphabet in a pack whose text carries no Latin
letters is a Caesar cipher that silently ciphers nothing, and the user ends
up with a copy of the English pack wearing translated labels — a defect
they would only discover by reading their own ciphertext. Instead write the
user a short issue draft they can paste into the project's issue tracker:
the language and its ISO code, which of the four groups it falls into,
which rules would have to be hidden, and the question the maintainer has to
answer (ship the pack with those rules hidden, or wait for engine work?).
Then stop — shipping such a pack is the maintainer's call, not yours.

# TASK
Create the file `dictionaries/{kod_jezyka}/podstawy.yaml` for the language
**{etykieta_jezyka}** (ISO 639-1 code: `{kod_jezyka}`, endonym:
**{natywna}**).

# REFERENCE FILES (open before writing)
- `dictionaries/de/podstawy.yaml` — the richest model: contains ß, umlauts,
  the full set of European diacritics (á/à/â/ã/é/í/ñ/ó/ø/ú/ý/ÿ).
- `dictionaries/it/podstawy.yaml` — a Latin model with minimal diacritics.
- `dictionaries/ru/podstawy.yaml` — a model for a non-Latin alphabet.
- `dictionaries/pl/podstawy.yaml` — the minimal reference, the base pack.
Pick the model closest in character to {natywna} (Latin/Cyrillic alphabet,
presence/absence of diacritics such as ä/ö/ç/ß).

# STRUCTURE REQUIREMENTS (engine)
1. **`id: podstawy`** and **`jezyk: {kod_jezyka}`** — identifying fields.
{wskazowka_lingua}
3. **`polskie_znaki:`** — the PRE-PASS: a list of `{{ wzor, zamiana }}`
   pairs, foreign diacritic → a letter THIS pack can read, each in both
   variants (lower + upper). Despite
   the historical name it runs before the replacement table of EVERY accent
   of the pack, and before every cipher, with no flag to switch it off — so
   it answers one question: which characters must be gone BEFORE the rules
   of this pack start working?
   **The template already carries the WHOLE Latin script** (U+00C0–U+017F,
   rendered from `manager_regul_szablony.TABELA_LACINKI`, plus the border
   letters ș ț ǥ ǧ ǩ ǯ that lie above that range), so your work here
   is SUBTRACTION, not invention. A CYRILLIC-script language additionally
   needs the letters of neighbouring Cyrillic alphabets it lacks
   (`ZNAKI_POGRANICZA_CYRYLICY`; `ru/podstawy.yaml` is the worked example),
   because the language detector files Ukrainian or Kazakh text under it:
   * DELETE every pair whose `wzor` is a native letter of {natywna}. Such
     a letter is a real letter of `alfabet` and the target voice reads it
     (de keeps ä/ö/ü, fi keeps ä/å/ö, is keeps á/ð/þ, es keeps ñ); leaving
     it here takes it away from EVERY accent of the pack at once.
   * KEEP the pairs of letters that GROW under `.upper()` (`ß` → „SS") even
     when they are native — such a letter can never enter `alfabet`, so the
     pre-pass is the only place that can deal with it.
   * RETUNE a `zamiana` wherever {natywna} can do better than ASCII — this
     is where the file earns its keep. The defaults are deliberately neutral
     because the template's author does not know this language; you are
     expected to. The target MAY leave ASCII, but only for a letter standing
     in `alfabet`: this pack's own script, never a third language's.
     A foreign letter that maps STABLY onto a sound {natywna} also writes
     should be spelled the native way — `pl: š → sz, ž → ż, č → cz, ř → rz`;
     `ru: š → ш, ž → ж, č → ч`; `fi: ā → aa` (a long vowel Finnish really
     writes — Finnish has no ž/š of its own, so there the ASCII default is
     the honest answer); `fr: ç → ss` (not `s` — a German `s` between
     vowels reads /z/, and this one table serves every accent at once).
     This is not cosmetics. The pre-pass runs BEFORE the `zamiany` list of
     every accent, so `š → sz` hands the English accent a digraph it already
     maps (`sz → sh`) and the Russian accent one it maps to `ш`; measured on
     the `pl` pack, „Škoda Žižek Dvořák" goes from „Скода Зизэк Дворак" to
     „Шкода Жижэк Двожак" on that change alone. Flattening to a bare `s`
     throws the knowledge away before any accent can use it.
     Where two languages pull one character apart (a Vietnamese letter
     inside a Serbian-looking name), pick the spelling THIS pack's reader
     meets more often — the list is shared by the whole pack.
     THE ONE QUESTION THIS LIST ANSWERS: „this is the best THIS pack's voice
     can read that character". Not „what is this character", and not „how
     would a linguist transcribe it". These packs are phonetic groundwork
     for a SCREEN READER, and neither the synthesizer nor this engine reads
     the sentence around a word — the rules are a sequential `str.replace`.
     Perfection is not on the table and is not the target; the best your
     voice can do IS the target. So check BOTH sides of „stable": the SOURCE
     (does the character mean one sound across the languages it comes from?)
     and the TARGET (will your own voice read what you wrote the same way
     every time?). The second side is the one people miss. Measured in the
     `fi` pack: `C` stands in the Finnish alphabet for loanwords, so nothing
     rejects `ç ć ĉ ċ č → c` — yet a Finnish voice reads a lone `c` as [k]
     in one word and [s] in another, while the sound those letters carry,
     [ts], is one Finnish writes unambiguously as `ts`. A digraph that
     FORCES the sound beats a letter that only suggests it, and the
     difference is audible — which is the only court of appeal that counts.
     Same pack: `æ → ae` yields two vowels where Finnish already owns
     `ä` = [æ]. Two further traps, both measured: a digraph must not ADD
     A SYLLABLE (`ñ → ny` is safe in English because Spanish never ends
     a word in `ñ`, while the same target turns „Poznań" into the
     four-syllable „Poznany", so Polish `ń` keeps a bare `n` there and
     becomes `nj` in German, where a final `nj` adds no vowel); and a new
     digraph is a DEBT THE ACCENTS OF THIS PACK PAY, because an accent
     transliterating into another script maps single letters and splits
     a digraph it does not know („zh" reached the Russian accent as
     „з"+„х") — give that accent one unit rule, before any shorter
     pattern inside the digraph. That debt belongs to an IMPORTED
     spelling: aim at a digraph {natywna} writes itself and the accents
     usually know it already. Which is the same trap from the other
     side: LOOK THE SPELLING UP BEFORE YOU INVENT IT, because a language
     that meets
     foreign names has already decided how to write the sounds it lacks
     (Finnish officially — Kotus: sh, zh, tsh, dzh; Icelandic in live
     loanwords — sjampó, djass, Tsjetsjenía; French in a century of
     press — Chostakovitch, Tchekhov, Jivago, Djokovic). And two limits
     on any target: it may not REWRITE THE LETTER NEXT TO IT („cœur →
     ceur" would turn the [k] into an [s], so the French pack keeps
     `œ → oe`), and it must stand in your `alfabet` if the Caesar cipher
     is to shift it at all — an ASCII target outside that string passes
     the boundary gate and still comes out of the cryptogram in clear
     text (until v19.7 the `it` pack had `ĵ → j` in its 21-letter
     alphabet; it now writes `gi`). Expect to think hard;
     these pairs are compromises, not lookups.
   Do NOT delete a pair merely because {natywna} „does not use" that letter.
   Loanwords, quotations and foreign names arrive in real text, and every
   character missing from this list reaches the synthesizer untouched —
   including through the Caesar cipher, which leaves it unencrypted.
   **Greek closes the list** (since v19.17; `TABELA_GREKI`): the 48 letters
   α–ω/Α–Ω with a neutral classical romanization (th, ph, ch, ps). Formulas,
   medicine and quotations put Greek into every language's text. Retune the
   targets to {natywna} spelling exactly like the Latin pairs (pl `θ → t`,
   `χ → ch`; is `θ → þ`; ru into Cyrillic). Tonos, polytonic marks,
   `ϕ ϑ ϵ` and the micro sign need no pairs: the engine reduces them to the
   48 base letters first.
   **`nazwy_liter:`** (since v19.17) — 24 `{{ wzor, nazwa }}` pairs, one per
   lowercase Greek letter. In every accent of the pack, a Greek letter that
   is the ONLY letter of its word (`π`, `2π`, `β-blockers`) becomes this name,
   so the voice reads the formula; inside a word (`λόγος`, `μg`) it stays one
   transliterated letter. Ciphers never use the names: after decryption the
   reader gets the transliteration back, never a name the cipher would have
   scattered over several letters. The template ships international names;
   rewrite them as {natywna} spells them (pl „mi, ni, ksi", it „mi, ni, csi",
   fi „myy, nyy, ksii", ru „мю, ню, кси"). Write the full native spelling —
   the name goes through the pre-pass afterwards, and the gate
   (`nazwy-cel-obcy`) measures what comes out.
4. **`alfabet:`** — a string of UPPERCASE letters with no spaces: the string
   the Caesar cipher shifts along. The template pre-fills the 26 letters of
   the basic Latin script, which is a STARTING POINT, not an answer.
   * Latin-script language → add, remove and MOVE letters until the string
     is the NATIVE alphabet in NATIVE ORDER. An accented letter belongs
     there ONLY if the language counts it as a distinct letter, and it sits
     wherever the native order puts it, not automatically at the end (FI
     Å Ä Ö close the alphabet because Finnish puts them there; ES Ñ sits
     between N and O; IT drops J K W X Y and keeps 21 letters; IS keeps its
     full native sequence). Accented forms that are NOT distinct letters
     (FR é/à, IT à/è) stay out: the pre-pass reaches them first, so the
     cipher only ever sees the letter they became and shifts THAT. They do
     not „pass through" — and neither do digits, which the cipher path turns
     into words before shifting anything.
   * Non-Latin ALPHABETIC script (Cyrillic, Greek, Armenian, Georgian)
     → PREPEND the native alphabet and KEEP A–Z behind it, the way `ru`
     does („АБВ…ЯABC…Z"). Real text in such a pack still carries Latin
     names, brands and quotations, and a letter absent from this string
     passes through the cipher unshifted — plainly readable inside the
     ciphertext.
   * Script with NO alphabet → you should not be here: see SCRIPT CHECK
     above. Leaving the pre-filled A–Z is a declared compromise the
     maintainer has to accept first, not a default you may take silently.
   Any letter that grows under `.upper()` (`ß` → „SS") is omitted regardless
   of the script; it belongs in `polskie_znaki` above.
5. **`slowo_akcent:`** (13.3+ contract) — a list of native words that
   trigger the accent parser in Director mode. All entries lowercase.
   Models: PL `["akcent"]`; DE `["akzent", "aussprache"]`;
   IT `["accento", "accentato"]`; RU `["акцент", "акцентом", "говор"]`.
   For inflecting languages add the 2-3 most common forms.

# NATIVE-LANGUAGE REQUIREMENTS
You write the `etykieta:` and `opis:` fields and all YAML comments in the
file in **{natywna}**. The label model from every deployed pack:
{etykiety_paczek}
Mixing Polish phrases with native ones (e.g. „French – podstawy fonetyczne")
is a CRITICAL error.

# PROCEDURE
1. Open the reference files (Read).
2. Design the contents of `podstawy.yaml` — a complete `polskie_znaki`
   section (all diacritics of language {natywna} in both cases), the full
   `alfabet`, the `slowo_akcent` list.
3. Save the file at `dictionaries/{kod_jezyka}/podstawy.yaml` (Write).
4. Validate that the file parses as YAML using whatever YAML tooling you
   have available (any YAML loader/linter — do not assume a particular
   shell or that Python is on PATH).
5. Confirm completeness: loading `core_poliglota._jezyk_kompletny(
   '{kod_jezyka}')` returns `False` until the pack has accents/ciphers/modes.
   That is expected at this stage; report to the user that further Manager
   Reguł prompts are needed.
6. In your reply report: how many entries `polskie_znaki` has, how many
   letters `alfabet` has, and the values you set for `lingua`, `etykieta`,
   `slowo_akcent`.
"""


# =============================================================================
# PROMPT 3: Szyfr algorytmiczny – poproś AI o specyfikację + zmianę kodu
# =============================================================================
def prompt_szyfr_algorytm(id_pliku: str, etykieta: str,
                          opis_efektu: str,
                          jezyk_bazowy: str = "pl") -> str:
    natywna_baza = _natywna_nazwa_jezyka(jezyk_bazowy)
    algorytmy = _algorytmy_szyfrow()
    return f"""# ROLE
You are an AI agent with access to the files of the „Reżyser Audio GPT"
project. You have file tools (read / write / edit / glob / grep —
whatever your host provides). Task: add a
new algorithmic cipher to the project — this requires **two** changes: a
YAML file + a Python function in `core_poliglota.py`.

# BEFORE YOU START: DO YOU ACTUALLY NEED CODE?
If the effect is a fixed replacement table (letter → letter, digraph →
symbol), you do NOT need Python — that is the „pure replacements" cipher
type, a YAML file with a `zamiany:` list and no `algorytm:` field, which
works in the frozen app with no source access. Choose an algorithm only when
the effect depends on POSITION, LENGTH, RANDOMNESS or the alphabet (Caesar
shifting, word scrambling, reversal) — something a static table cannot express.

# PROJECT CONTEXT
- `core_poliglota.py` — the phonetic engine + cipher dispatcher. The
  `_ALGORYTMY_SZYFROW` map maps an algorithm NAME to the Python function
  implementing it. A `kategoria: szyfr` YAML file with an `algorytm: <name>`
  field tells the engine to call that function instead of applying
  a `zamiany:` list.
- Algorithms the engine knows (read from `_ALGORYTMY_SZYFROW`, so this list
  cannot drift): {algorytmy}. Each is a `_algo_*` function in
  `core_poliglota.py` — open one as your reference.
- WHAT RUNS BEFORE YOUR FUNCTION (unconditional, not configurable): the
  diacritic pre-pass from `podstawy.yaml::polskie_znaki` and the full TTS
  cleaning with number normalization. Your function receives text that is
  already cleaned and digit-free.
- Pack for this task: `dictionaries/{jezyk_bazowy}/`
  (language {natywna_baza}).

# TASK
Design and implement the algorithmic cipher **{etykieta}** (id: `{id_pliku}`).

EFFECT DESCRIPTION (from the user):
> {opis_efektu}

# REFERENCE FILES (open before writing)
1. `core_poliglota.py` — look for the `_algo_*` functions (e.g.
   `_algo_odwracanie`, `_algo_typoglikemia`) and the `_ALGORYTMY_SZYFROW`
   map. Note the signature
   `(tekst: str, cfg: dict, podstawy: dict, opcje: dict) -> str` — `cfg` is
   the cipher's own YAML, `podstawy` the pack's `podstawy.yaml` (alphabet!),
   `opcje` the kwargs the GUI passes to `przetworz` — and how `random`
   is used.
2. `dictionaries/pl/szyfry/odwracanie.yaml` — the model for the
   `rozwiniecia:` convention (regexes expanding abbreviations „itd." → „i
   tak dalej" BEFORE the main processing). Rules: word boundaries
   `\\b...\\b`, optional dot `\\.?`, optional comma `,?`, two variants for
   common typos („m.in." vs „mi.in."), a space after the expansion.
3. `dictionaries/{jezyk_bazowy}/szyfry/cezar.yaml` — the YAML style model
   for the base pack (native comments).

# YAML STRUCTURE REQUIREMENTS
```yaml
id: {id_pliku}
etykieta: "{etykieta}"
opis: |
  <2-4 sentences in {natywna_baza} — what the cipher does>.
iso: {jezyk_bazowy}
kategoria: szyfr
kolejnosc: 100
algorytm: {id_pliku}

# <Optional parameters read from cfg['<key>'] by the Python function>
# parametr_1: value
```

# PYTHON CODE REQUIREMENTS (`core_poliglota.py`)
1. A function `_algo_{id_pliku}(tekst: str, cfg: dict, podstawy: dict,
   opcje: dict) -> str` — the EXACT signature of the existing algorithms
   (all four parameters, even if you use only `tekst`; the dispatcher calls
   them positionally).
2. An entry in the `_ALGORYTMY_SZYFROW` map:
   `"{id_pliku}": _algo_{id_pliku}`.
3. **Idempotence**: running twice with the same seed returns the same
   result (unless randomness is intentional — then document it).
4. Operate char-by-char or word-by-word, **preserve** whitespace and
   punctuation (unless the effect requires changing them).
5. Randomness: use `random` (already imported in core_poliglota.py).
6. Do **NOT** introduce new external dependencies.

# NATIVE-LANGUAGE REQUIREMENTS
`etykieta`, `opis`, the YAML comments in {natywna_baza}. The comments and
docstring in `core_poliglota.py` stay in Polish (per the engine convention
— Polish is the project's development language).

# PROCEDURE
1. Open the reference files (Read).
2. Design the algorithm in your head + any YAML-configurable parameters.
3. Edit `core_poliglota.py` — add the `_algo_{id_pliku}` function and
   the `_ALGORYTMY_SZYFROW` entry.
4. Write `dictionaries/{jezyk_bazowy}/szyfry/{id_pliku}.yaml`.
5. Validate that the YAML file parses using whatever YAML tooling you have
   available (any YAML loader/linter — do not assume a particular shell or
   that Python is on PATH).
6. Confirm the dispatch wiring: `{id_pliku}` must be present as a key in
   `core_poliglota._ALGORYTMY_SZYFROW` (load the module with your Python
   tooling and check, or grep the map literal). A name missing from the map
   raises at the first use; a YAML file with neither `algorytm:` nor
   `zamiany:` raises too, and says which one is missing.
7. Consider writing a unit test (idempotence, whitespace preservation).
8. In your reply report: how many lines of code you added in
   `core_poliglota.py`, the algorithm parameters, and the idempotence test
   result (if you ran one).

# HINT: THE `rozwiniecia:` CONVENTION (if you use it)
If the algorithm performs text substitutions BEFORE the main processing
(e.g. expanding abbreviations „itd." into „i tak dalej"), follow
`dictionaries/pl/szyfry/odwracanie.yaml::rozwiniecia` — keep the rules
(word boundaries, optional dot/comma, specific-before-general ordering, no
`regex: true` in `rozwiniecia` — regex is the default there). Without these
rules the regex catches word fragments (e.g. „tj" inside „atakujący") and
creates artifacts.
"""


# =============================================================================
# Diagnostyka: wykrywanie liter „rosnących" przy .upper()
# =============================================================================
def problematic_letters_in_alphabet(alfabet: str) -> list[str]:
    """Zwraca listę liter, które w Unicode rosną podczas `.upper()`.

    Tło problemu
    ------------
    Szyfr Cezara (``core_poliglota.py``) operuje na wielkich literach
    alfabetu. Niektóre znaki Unicode przy ``.upper()`` rozbijają się
    na WIĘCEJ niż jeden znak (ß→SS, ĳ→ĲIJ, ﬀ→FF, ﬃ→FFI), przez co
    indeksowanie listy liter w Cezarze wywraca się. Takie litery NIE
    powinny trafiać do pola ``alfabet`` w ``podstawy.yaml`` — patrz
    punkt „``alfabet:``" w STRUCTURE REQUIREMENTS promptu
    ``prompt_jezyk_bazowy`` (oraz komentarz przy polu w ``szablon_podstawy``).

    Args:
        alfabet: ciąg znaków (np. ``"ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÜß"``).

    Returns:
        Lista liter problematycznych (w kolejności pojawiania się).
        Pusta lista = alfabet bezpieczny dla szyfru Cezara.

    Example:
        >>> problematic_letters_in_alphabet("ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÜß")
        ['ß']
        >>> problematic_letters_in_alphabet("ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖ")
        []
    """
    return [ch for ch in alfabet if len(ch.upper()) != 1]


# =============================================================================
# API: jedno wejście dla GUI
# =============================================================================
def zbuduj_wynik(
    typ: str,
    *,
    id_pliku: str,
    etykieta: str,
    iso: str = "",
    jezyk_bazowy: str = "pl",
    opis_efektu: str = "",
) -> dict:
    """Buduje pakiet (yaml + prompt + docelowa ścieżka) dla kreatora.

    Args:
        typ:           jedna ze stałych TYP_* zdefiniowanych powyżej.
        id_pliku:      identyfikator (walidacja w GUI: ASCII lower_snake).
        etykieta:      nazwa wyświetlana użytkownikowi (swobodny tekst).
        iso:           dwuliterowy kod docelowego języka (dla akcentu
                       i `podstawy`).
        jezyk_bazowy:  folder w dictionaries/, w którym ma powstać plik
                       (dla jezyk_bazowy = nowy kod).
        opis_efektu:   opis efektu dla szyfru algorytmicznego.

    Returns:
        Słownik z kluczami: tryb, yaml, prompt, docelowy, uwagi.
    """
    if typ == TYP_AKCENT_OCZYSZCZENIE:
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_oczyszczenie(id_pliku, etykieta, jezyk_bazowy),
            "prompt":   prompt_oczyszczenie(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/akcenty/{id_pliku}.yaml",
            "uwagi": _uwagi("akcent_oczyszczenie",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_AKCENT_NAPRAWIACZ:
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_naprawiacz(id_pliku, etykieta, jezyk_bazowy),
            "prompt":   prompt_naprawiacz(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/akcenty/{id_pliku}.yaml",
            "uwagi": _uwagi("akcent_naprawiacz",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_AKCENT:
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_akcent(id_pliku, etykieta, iso, jezyk_bazowy),
            "prompt":   prompt_akcent(id_pliku, etykieta, iso, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/akcenty/{id_pliku}.yaml",
            "uwagi": _uwagi("akcent",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_SZYFR_ZAMIANY:
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_szyfr_zamiany(id_pliku, etykieta, jezyk_bazowy),
            "prompt":   prompt_szyfr_zamiany(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/szyfry/{id_pliku}.yaml",
            "uwagi": _uwagi("szyfr_zamiany",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_TRYB_REZYSERA:
        # Konwencja: tryby Reżysera mają prefix `tryb_` w nazwie pliku.
        nazwa_pliku = f"tryb_{id_pliku}" if not id_pliku.startswith("tryb_") \
                      else id_pliku
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_tryb_rezysera(id_pliku, etykieta, jezyk_bazowy),
            "prompt":   prompt_tryb_rezysera(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/rezyser/{nazwa_pliku}.yaml",
            "uwagi": _uwagi("tryb_rezysera",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_TRYB_OPOWIESCI:
        # Prompt-only (jak szyfr algorytmiczny): tryb Opowieści wymaga
        # okablowania w Pythonie (stała int + dwie mapy + RadioBox + model),
        # więc Manager NIE zapisuje szablonu udającego, że działa.
        nazwa_pliku = f"tryb_{id_pliku}" if not id_pliku.startswith("tryb_") \
                      else id_pliku
        return {
            "tryb":     "PROMPT",
            "yaml":     "",
            "prompt":   prompt_tryb_opowiesci(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/opowiesci/{nazwa_pliku}.yaml",
            "uwagi": _uwagi("tryb_opowiesci",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_POSTPRODUKCJA:
        nazwa_pliku = f"postprod_{id_pliku}" if not id_pliku.startswith("postprod_") \
                      else id_pliku
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_postprodukcja(id_pliku, etykieta, jezyk_bazowy),
            "prompt":   prompt_postprodukcja(id_pliku, etykieta, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/rezyser/{nazwa_pliku}.yaml",
            "uwagi": _uwagi("postprodukcja",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_JEZYK_BAZOWY:
        return {
            "tryb":     "SZABLON_I_PROMPT",
            "yaml":     szablon_podstawy(id_pliku, etykieta),
            "prompt":   prompt_jezyk_bazowy(id_pliku, etykieta),
            "docelowy": f"{id_pliku}/podstawy.yaml",
            "uwagi": _uwagi("jezyk_bazowy",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    if typ == TYP_SZYFR_ALGORYTM:
        return {
            "tryb":     "PROMPT",
            "yaml":     "",
            "prompt":   prompt_szyfr_algorytm(id_pliku, etykieta, opis_efektu, jezyk_bazowy),
            "docelowy": f"{jezyk_bazowy}/szyfry/{id_pliku}.yaml",
            "uwagi": _uwagi("szyfr_algorytm",
                            jezyk_bazowy=jezyk_bazowy, id_pliku=id_pliku),
        }

    raise ValueError(f"Nieznany typ reguły: {typ!r}")
