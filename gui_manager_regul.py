"""
gui_manager_regul.py – panel Managera Reguł (eksplorator słowników).

Czwarte narzędzie głównego okna (obok Reżysera, Poligloty, Konwertera).
Pozwala użytkownikowi BEZ Pythona:

  * przeglądać wszystkie YAML-e w ``dictionaries/`` w natywnym drzewie
    (wx.TreeCtrl – w pełni obsługiwane przez NVDA),
  * otwierać pliki w domyślnym edytorze tekstu (ta sama logika, co
    ``HomePanel._on_action_btn`` dla ``golden_key.env``),
  * tworzyć nowe reguły: szablony (akcent/szyfr/tryb/postprodukcja) oraz
    prompty dla chatbotów AI dla trudniejszych przypadków (nowy język,
    szyfr algorytmiczny) – teksty pochodzą z ``manager_regul_szablony``,
  * duplikować istniejące pliki (szybki start dla wariantu),
  * usuwać pliki z potwierdzeniem.

Bezpieczeństwo: drzewo ma zakotwiczony root w ``DICTIONARIES_DIR``,
kreator nie udostępnia wyboru dowolnej ścieżki, a każda operacja
na pliku przechodzi przez :func:`_bezpieczna_sciezka` – użytkownik nie
ma jak wyjść poza ``dictionaries/``.

Wersja 13.1: dodana czwarta kategoria ``gui/`` (tłumaczenia UI), cały
tekst widoczny dla użytkownika przechodzi przez :mod:`i18n` (klucze
``manager.*`` w ``dictionaries/<kod>/gui/ui.yaml``).
"""

from __future__ import annotations

import os
import re

import wx
import yaml

import core_poliglota
import gui_diagnostyka as gd
import i18n
import jezyki_lingua
import manager_regul_kontrakt as mrk
import manager_regul_szablony as mrs
import sciezki
from i18n import aktualny_jezyk, t
from przepisy_rezysera import (
    POWOD_KSZTALT,
    POWOD_PARSE,
    opis_bledu_yaml,
    zglos_pominiecie,
)


# 13.2: sentinel oznaczający widok bez filtra (dla autorów paczek językowych).
# Wartość nie odpowiada żadnemu kodowi języka, więc nie zderzy się z folderami
# w ``dictionaries/``. Etykieta wyświetlana w dropdownie pochodzi z i18n.
_OPCJA_WSZYSTKIE = "__all__"


# =============================================================================
# Stałe i helpery
# =============================================================================
_ROOT_DIR = sciezki.KATALOG_BAZOWY_STR
DICTIONARIES_DIR = os.path.join(_ROOT_DIR, "dictionaries")

# Nazwy podfolderów rozpoznawane przez silnik
FOLDER_AKCENTY   = "akcenty"
FOLDER_SZYFRY    = "szyfry"
FOLDER_REZYSER   = "rezyser"
FOLDER_GUI       = "gui"        # tłumaczenia UI – dodane w 13.1
FOLDER_OPOWIESCI = "opowiesci"  # tryby Opowieści (v15.0+) — dodane do drzewa
                                 # Managera Reguł, żeby autor paczki językowej
                                 # mógł edytować baza.yaml / tryb_*.yaml /
                                 # zaczatki.yaml / streszczenie.yaml bez
                                 # grzebania w Eksploratorze plików.


# Walidacja id pliku – ASCII snake_case (żeby działało wszędzie, także
# pod Windows z UAC i w nazwach z generatora wrapperów akcent_*).
_RE_ID_PLIKU        = re.compile(r"^[a-z][a-z0-9_]*$")
_RE_KOD_JEZYKA      = re.compile(r"^[a-z]{2,3}$")
_RE_KOD_ISO         = re.compile(r"^[a-z]{2,3}$")

# v19.4: typy kreatora, dla których nazwa pliku NIE jest tekstem, a wyborem
# z zamkniętej trójki narzędzi Poligloty. Wartość = prefiks, po którym
# `manager_regul_kontrakt.narzedzia_dla_typu` wybiera kanoniczne nazwy
# z `core_poliglota._NARZEDZIA_AKCENTOW` — żadnej własnej listy nazw plików.
_PREFIKS_NARZEDZIA: dict[str, str] = {
    mrs.TYP_AKCENT_OCZYSZCZENIE: "oczyszczenie",
    mrs.TYP_AKCENT_NAPRAWIACZ:   "naprawiacz",
}

# Jedyny napis tego panelu POZA i18n (v19.4) — i to jest reguła, nie wyjątek:
# zdanie „brak folderu dictionaries/" nie może czekać W folderze
# `dictionaries/`, bo wtedy `t()` zwraca `[manager.tree_brak_folderu]`, czyli
# placeholder nierozwijalny z definicji. Dwujęzycznie, jak „Zamknij / Close"
# w `gui_diagnostyka._dialog_twardy`.
_TEKST_BRAK_FOLDERU = (
    "⚠️  Brak folderu dictionaries/ obok programu — przywróć go z kopii albo "
    "zainstaluj aplikację ponownie.  /  The dictionaries/ folder is missing "
    "next to the program — restore it from a backup or reinstall the app."
)


def _etykieta_kategorii(kat: str) -> str:
    """Zwraca przyjazną etykietę kategorii drzewa (z ``manager.kategorie.*``).

    Wersja 13.1: etykiety przeniesione do i18n zamiast stałej globalnej,
    dzięki czemu przyzwyczajenie do języka polskiego można zmienić
    wyłącznie przez edycję ``dictionaries/<kod>/gui/ui.yaml`` – kod
    Pythona nie wymaga zmian.
    """
    return t(f"manager.kategorie.{kat}")


def _otworz_w_edytorze_tekstu(parent: wx.Window, sciezka: str) -> None:
    """Otwiera plik w domyślnym edytorze tekstu systemu.

    Deleguje do wspólnego :func:`sciezki.otworz_w_systemie` (cross-platform).
    Przy błędzie pokazuje ``wx.MessageBox`` ze ścieżką, żeby użytkownik mógł
    otworzyć plik ręcznie.
    """
    try:
        sciezki.otworz_w_systemie(sciezka)
    except Exception as exc:                                    # noqa: BLE001
        wx.MessageBox(
            t(
                "manager.blad_otwarcia_tresc",
                sciezka_pliku=sciezka,
                tresc_bledu=str(exc),
            ),
            t("manager.blad_otwarcia_tytul"),
            wx.OK | wx.ICON_INFORMATION,
            parent,
        )


def _bezpieczna_sciezka(sciezka: str) -> bool:
    """Sprawdza, czy ``sciezka`` leży wewnątrz ``DICTIONARIES_DIR``.

    Obrona przed nadpisaniem plików projektu (np. gdyby użytkownik
    spróbował podmienić drzewo przez manipulację path). W praktyce GUI
    nie udostępnia pola tekstowego ze ścieżką, ale ta funkcja działa
    jak drugi zawór bezpieczeństwa.
    """
    abs_path = os.path.abspath(sciezka)
    abs_root = os.path.abspath(DICTIONARIES_DIR)
    # os.path.commonpath rzuca wyjątek, gdy ścieżki są na różnych dyskach.
    try:
        return os.path.commonpath([abs_path, abs_root]) == abs_root
    except ValueError:
        return False


# =============================================================================
# Panel główny
# =============================================================================
class ManagerRegulPanel(wx.Panel):
    """
    Czwarte narzędzie głównego okna – eksplorator ``dictionaries/``.

    Struktura panelu (od góry):
        - krótki opis A11y (wx.TextCtrl TE_READONLY bez obramowania),
        - dwukolumnowy obszar roboczy:
            * lewo: wx.TreeCtrl z hierarchią języków i plików YAML,
            * prawo: kolumna przycisków akcji.
    """

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.TAB_TRAVERSAL)
        self.SetName(t("manager.panel_name"))

        self._build_ui()
        self._bind_events()
        self._zaladuj_drzewo()

    # ------------------------------------------------------------------
    # Budowa UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        # --- Opis górny (A11y) ---
        desc = wx.TextCtrl(
            self,
            value=t("manager.desc"),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.NO_BORDER,
            name=t("manager.desc_name"),
        )
        desc.SetBackgroundColour(self.GetBackgroundColour())
        main_sizer.Add(desc, flag=wx.ALL | wx.EXPAND, border=12)

        # --- 13.2: filtr języka (A11y) ---
        # Domyślny widok = język UI (czysta lista, bez mieszanki w czytniku
        # ekranu). Ostatnia opcja "Wszystkie języki" jest przeznaczona dla
        # autorów paczek językowych, którzy chcą porównywać foldery obok
        # siebie. Choice trzyma kody języków równolegle do widocznych etykiet
        # (lista ``self._kody_jezykow``), żeby selekcja mogła wprost
        # przenieść kod do filtra drzewa.
        filter_sizer = wx.BoxSizer(wx.HORIZONTAL)
        lbl_filter = wx.StaticText(self, label=t("manager.dropdown_jezyk_label"))
        self._kody_jezykow: list[str] = self._dostepne_kody_jezykow()
        etykiety_jezykow = [
            t("manager.tree_jezyk", kod_jezyka=k, nazwa_jezyka=_opis_jezyka(k))
            for k in self._kody_jezykow
        ]
        etykiety_jezykow.append(t("manager.opcja_wszystkie_jezyki"))
        self._kody_jezykow.append(_OPCJA_WSZYSTKIE)

        self._choice_jezyk = wx.Choice(
            self,
            choices=etykiety_jezykow,
            name=t("manager.dropdown_jezyk_label"),
        )
        self._choice_jezyk.SetToolTip(t("manager.dropdown_jezyk_tooltip"))

        domyslny = aktualny_jezyk()
        if domyslny in self._kody_jezykow:
            self._choice_jezyk.SetSelection(self._kody_jezykow.index(domyslny))
        else:
            # Język UI nie ma własnego folderu w dictionaries/ — pokaż wszystko.
            self._choice_jezyk.SetSelection(len(self._kody_jezykow) - 1)

        filter_sizer.Add(lbl_filter, flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=8)
        filter_sizer.Add(self._choice_jezyk, proportion=1, flag=wx.EXPAND)
        main_sizer.Add(filter_sizer, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, border=12)

        # --- Obszar roboczy (drzewo + przyciski) ---
        work_sizer = wx.BoxSizer(wx.HORIZONTAL)

        # Lewa kolumna: drzewo
        self._tree = wx.TreeCtrl(
            self,
            style=wx.TR_DEFAULT_STYLE
                  | wx.TR_HAS_BUTTONS
                  | wx.TR_HIDE_ROOT
                  | wx.TR_SINGLE
                  | wx.TR_FULL_ROW_HIGHLIGHT,
            name=t("manager.tree_name"),
        )
        self._tree.SetToolTip(t("manager.tree_tooltip"))
        work_sizer.Add(self._tree, proportion=3, flag=wx.EXPAND | wx.ALL, border=6)

        # Prawa kolumna: pionowy stos przycisków
        btn_sizer = wx.BoxSizer(wx.VERTICAL)

        self._btn_otworz = wx.Button(
            self, label=t("manager.btn_otworz_label"),
            name=t("manager.btn_otworz_name"),
        )
        self._btn_otworz.SetToolTip(t("manager.btn_otworz_tooltip"))

        self._btn_nowy = wx.Button(
            self, label=t("manager.btn_nowy_label"),
            name=t("manager.btn_nowy_name"),
        )
        self._btn_nowy.SetToolTip(t("manager.btn_nowy_tooltip"))

        self._btn_duplikuj = wx.Button(
            self, label=t("manager.btn_duplikuj_label"),
            name=t("manager.btn_duplikuj_name"),
        )
        self._btn_duplikuj.SetToolTip(t("manager.btn_duplikuj_tooltip"))

        self._btn_usun = wx.Button(
            self, label=t("manager.btn_usun_label"),
            name=t("manager.btn_usun_name"),
        )
        self._btn_usun.SetToolTip(t("manager.btn_usun_tooltip"))

        self._btn_odswiez = wx.Button(
            self, label=t("manager.btn_odswiez_label"),
            name=t("manager.btn_odswiez_name"),
        )
        self._btn_odswiez.SetToolTip(t("manager.btn_odswiez_tooltip"))

        for btn in (
            self._btn_otworz,
            self._btn_nowy,
            self._btn_duplikuj,
            self._btn_usun,
            self._btn_odswiez,
        ):
            btn_sizer.Add(btn, flag=wx.EXPAND | wx.BOTTOM, border=6)

        # Uwaga dla użytkownika na samym dole kolumny przycisków
        info = wx.StaticText(self, label=t("manager.info_stopka"))
        info.Wrap(260)
        btn_sizer.AddStretchSpacer()
        btn_sizer.Add(info, flag=wx.TOP, border=12)

        work_sizer.Add(btn_sizer, proportion=1,
                       flag=wx.EXPAND | wx.ALL, border=6)

        main_sizer.Add(work_sizer, proportion=1, flag=wx.EXPAND | wx.ALL, border=8)

        self.SetSizer(main_sizer)

    # ------------------------------------------------------------------
    # Podpięcie zdarzeń
    # ------------------------------------------------------------------
    def _bind_events(self) -> None:
        self.Bind(wx.EVT_TREE_SEL_CHANGED, self._on_sel_changed, self._tree)
        self.Bind(wx.EVT_TREE_ITEM_ACTIVATED, self._on_item_activated, self._tree)
        self.Bind(wx.EVT_BUTTON, self._on_otworz,   self._btn_otworz)
        self.Bind(wx.EVT_BUTTON, self._on_nowy,     self._btn_nowy)
        self.Bind(wx.EVT_BUTTON, self._on_duplikuj, self._btn_duplikuj)
        self.Bind(wx.EVT_BUTTON, self._on_usun,     self._btn_usun)
        self.Bind(wx.EVT_BUTTON, self._on_odswiez,  self._btn_odswiez)
        self.Bind(wx.EVT_CHOICE, self._on_zmiana_filtra_jezyka, self._choice_jezyk)

    # ------------------------------------------------------------------
    # 13.2: filtr języka
    # ------------------------------------------------------------------
    @staticmethod
    def _dostepne_kody_jezykow() -> list[str]:
        """Zwraca posortowaną listę kodów języków (folderów w ``dictionaries/``).

        Zwracamy WSZYSTKIE foldery, nie tylko kompletne (``_jezyk_kompletny``),
        bo manager służy też do tworzenia paczek od zera — autor może edytować
        język, który jeszcze nie ma akcentów ani szyfrów.
        """
        if not os.path.isdir(DICTIONARIES_DIR):
            return []
        return sorted(
            nazwa for nazwa in os.listdir(DICTIONARIES_DIR)
            if os.path.isdir(os.path.join(DICTIONARIES_DIR, nazwa))
        )

    def _aktywny_filtr_jezyka(self) -> str:
        """Zwraca kod języka z dropdownu lub ``_OPCJA_WSZYSTKIE``."""
        idx = self._choice_jezyk.GetSelection()
        if 0 <= idx < len(self._kody_jezykow):
            return self._kody_jezykow[idx]
        return _OPCJA_WSZYSTKIE

    def _on_zmiana_filtra_jezyka(self, _event: wx.CommandEvent) -> None:
        self._zaladuj_drzewo()

    # ------------------------------------------------------------------
    # Ładowanie drzewa
    # ------------------------------------------------------------------
    def _zaladuj_drzewo(self, zaznacz_sciezke: str | None = None) -> None:
        """Przebudowuje wx.TreeCtrl na podstawie aktualnej zawartości dysku.

        Wersja 13.1: oprócz ``akcenty/``, ``szyfry/`` i ``rezyser/``
        skanujemy też nowy katalog ``gui/`` (tłumaczenia UI) – dzięki temu
        lingwista pracujący nad nowym językiem widzi wszystkie warstwy
        w jednym drzewie.

        Args:
            zaznacz_sciezke: jeśli podane, po przebudowie drzewo próbuje
                             zaznaczyć element o tej ścieżce (użyteczne
                             po utworzeniu lub zmianie nazwy pliku).
        """
        self._tree.DeleteAllItems()
        root = self._tree.AddRoot(t("manager.tree_root"))

        if not os.path.isdir(DICTIONARIES_DIR):
            # Brak katalogu – ostrzeż i zakończ. Tekst jest ZASZYTY PL+EN,
            # a nie w `ui.yaml` (v19.4): komunikat o braku folderu
            # `dictionaries/` nie może mieszkać W TYM folderze, bo `t()`
            # zwróciłby wtedy `[manager.tree_brak_folderu]` — placeholder
            # nierozwijalny z definicji. Ta sama reguła, co w
            # `gui_diagnostyka._dialog_twardy` i `main._pokaz_dialog_crash`.
            wezel = self._tree.AppendItem(root, _TEKST_BRAK_FOLDERU)
            self._tree.SetItemData(wezel, {"typ": "info"})
            return

        do_zaznaczenia: wx.TreeItemId | None = None

        # 13.2: filtr języka z dropdownu — domyślnie pokazujemy tylko język UI
        # (czysty widok, bez mieszanki kodów dla NVDA), opcja „Wszystkie"
        # pokazuje cały folder dla autorów paczek.
        filtr = self._aktywny_filtr_jezyka()

        # Sortujemy języki alfabetycznie; docelowe ścieżki to foldery w
        # dictionaries/ (pomijamy ukryte i pliki na tym poziomie, np. README).
        for jezyk in sorted(os.listdir(DICTIONARIES_DIR)):
            sciezka_jezyka = os.path.join(DICTIONARIES_DIR, jezyk)
            if not os.path.isdir(sciezka_jezyka):
                continue
            if filtr != _OPCJA_WSZYSTKIE and jezyk != filtr:
                continue

            wezel_jezyka = self._tree.AppendItem(
                root,
                t("manager.tree_jezyk", kod_jezyka=jezyk, nazwa_jezyka=_opis_jezyka(jezyk)),
            )
            self._tree.SetItemData(wezel_jezyka, {
                "typ": "jezyk",
                "jezyk": jezyk,
                "sciezka": sciezka_jezyka,
            })

            # 1) podstawy.yaml
            podstawy = os.path.join(sciezka_jezyka, "podstawy.yaml")
            if os.path.isfile(podstawy):
                wezel = self._tree.AppendItem(wezel_jezyka, t("manager.tree_podstawy"))
                self._tree.SetItemData(wezel, {
                    "typ": "plik",
                    "sciezka": podstawy,
                    "kategoria": "podstawy",
                    "jezyk": jezyk,
                })
                if zaznacz_sciezke and _ta_sama_sciezka(podstawy, zaznacz_sciezke):
                    do_zaznaczenia = wezel

            # 2) kategorie (akcenty/ / szyfry/ / rezyser/ / gui/ / opowiesci/)
            # Wersja 13.1: FOLDER_GUI dołożony jako czwarta kategoria.
            # Wersja 15.2.4: FOLDER_OPOWIESCI dołożony jako piąta — tryby
            # Opowieści (baza.yaml + tryb_*.yaml + zaczatki.yaml +
            # streszczenie.yaml + cinematic_warning.yaml) edytowalne przez
            # Managera bez wychodzenia z aplikacji.
            for kat in (FOLDER_AKCENTY, FOLDER_SZYFRY, FOLDER_REZYSER,
                        FOLDER_GUI, FOLDER_OPOWIESCI):
                sciezka_kat = os.path.join(sciezka_jezyka, kat)
                if not os.path.isdir(sciezka_kat):
                    continue

                pliki = sorted(
                    p for p in os.listdir(sciezka_kat)
                    if p.endswith(".yaml") and os.path.isfile(
                        os.path.join(sciezka_kat, p),
                    )
                )
                wezel_kat = self._tree.AppendItem(
                    wezel_jezyka,
                    t(
                        "manager.tree_kategoria",
                        etykieta=_etykieta_kategorii(kat),
                        liczba_plikow=len(pliki),
                    ),
                )
                self._tree.SetItemData(wezel_kat, {
                    "typ": "kategoria",
                    "jezyk": jezyk,
                    "kategoria": kat,
                    "sciezka": sciezka_kat,
                })
                for plik in pliki:
                    pelna = os.path.join(sciezka_kat, plik)
                    wezel = self._tree.AppendItem(
                        wezel_kat,
                        t("manager.tree_plik", nazwa_pliku=plik),
                    )
                    self._tree.SetItemData(wezel, {
                        "typ": "plik",
                        "sciezka": pelna,
                        "kategoria": kat,
                        "jezyk": jezyk,
                    })
                    if zaznacz_sciezke and _ta_sama_sciezka(pelna, zaznacz_sciezke):
                        do_zaznaczenia = wezel

            # Domyślnie rozwijamy gałąź języka (UX – użytkownik od razu widzi zawartość)
            self._tree.Expand(wezel_jezyka)

        # Zaznacz wskazany plik lub (domyślnie) pierwsze dziecko pod rootem
        if do_zaznaczenia is not None:
            self._tree.SelectItem(do_zaznaczenia)
            self._tree.EnsureVisible(do_zaznaczenia)
        else:
            first_child, cookie = self._tree.GetFirstChild(root)
            if first_child.IsOk():
                self._tree.SelectItem(first_child)

        self._odswiez_stan_przyciskow()

    # ------------------------------------------------------------------
    # Handlery drzewa
    # ------------------------------------------------------------------
    def _on_sel_changed(self, _event: wx.TreeEvent) -> None:
        self._odswiez_stan_przyciskow()

    def _on_item_activated(self, _event: wx.TreeEvent) -> None:
        """Enter / dwuklik na elemencie drzewa = Otwórz (jeśli plik)."""
        meta = self._aktualny_wybor()
        if meta and meta["typ"] == "plik":
            self._otworz_plik(meta["sciezka"])

    def _odswiez_stan_przyciskow(self) -> None:
        """Włącza / wyłącza przyciski akcji w zależności od typu zaznaczenia."""
        meta = self._aktualny_wybor()
        czy_plik = bool(meta and meta["typ"] == "plik")
        self._btn_otworz.Enable(czy_plik)
        self._btn_duplikuj.Enable(czy_plik)
        self._btn_usun.Enable(czy_plik)
        # Nowy i Odśwież są zawsze dostępne.

    def _aktualny_wybor(self) -> dict | None:
        """Zwraca metadane zaznaczonego węzła lub None, jeśli brak."""
        item = self._tree.GetSelection()
        if not item.IsOk():
            return None
        data = self._tree.GetItemData(item)
        return data if isinstance(data, dict) else None

    # ------------------------------------------------------------------
    # Handlery przycisków – operacje na plikach
    # ------------------------------------------------------------------
    def _on_otworz(self, _event: wx.Event) -> None:
        meta = self._aktualny_wybor()
        if meta and meta["typ"] == "plik":
            self._otworz_plik(meta["sciezka"])

    def _otworz_plik(self, sciezka: str) -> None:
        """Opakowanie bezpieczeństwa wokół ``_otworz_w_edytorze_tekstu``."""
        if not _bezpieczna_sciezka(sciezka) or not os.path.isfile(sciezka):
            wx.MessageBox(
                t("manager.plik_wne_tresc"),
                t("manager.plik_wne_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return
        _otworz_w_edytorze_tekstu(self, sciezka)

    def _on_odswiez(self, _event: wx.Event) -> None:
        """Przeładowuje drzewo ORAZ reguły w silniku, i raportuje wynik (v18.24.2).

        Trzy rzeczy naraz, bo z punktu widzenia użytkownika to jedna czynność
        („poprawiłem plik, sprawdź"):

        1. drzewo z dysku (jak dotąd — plik mógł powstać albo zniknąć);
        2. **cache przepisów** — do v18.24.1 nikt w runtime nie wołał
           ``pr.wyczysc_cache()``, więc poprawka wymagała restartu aplikacji,
           o czym nic użytkownikowi nie mówiło. Teraz wystarczy wrócić do
           Reżysera / Opowieści: panel powstaje na nowo i czyta świeżą treść;
        3. raport pominiętych reguł — z odpowiedzią także wtedy, gdy wszystko
           jest w porządku (użytkownik nacisnął przycisk, żeby się dowiedzieć).

        v18.25 dokłada czwartą rzecz PRZED raportem: kontrolę pliku tłumaczeń
        (``gui/ui.yaml``) tej paczki. Jest z tego samego drzewa i edytuje się go
        tym samym przyciskiem „Edytuj", ale nie jest regułą silnika — jego błąd
        odbiera aplikacji zdolność mówienia, więc dostaje własny, twardy alarm
        PL+EN. Cache tłumaczeń zostaje NIETKNIĘTY (patrz
        ``i18n.sprawdz_pliki_ui``): naprawa `ui.yaml` wymaga restartu i tak
        właśnie mówi alarm — czyszczenie cache tylko zdegradowałoby napisy
        w otwartym oknie.

        v19.4 dokłada piątą rzecz: skan NIEWYPEŁNIONYCH SZABLONÓW (markery
        `<FILL …>`) w paczkach, które drzewo właśnie pokazuje. Idzie PO skanie
        reguł, bo tamten czyści rejestr, i obejmuje paczki z filtra języka,
        a nie język interfejsu — szkic jest własną, niedokończoną robotą autora
        paczki, prowadzoną tam, gdzie on patrzy.

        v19.7 rozciąga TEN SAM zakres na skan reguł. Do tej wersji jechał on po
        języku INTERFEJSU, więc dwa skany pod jednym przyciskiem odpowiadały
        o dwóch różnych zbiorach plików: autor paczki `de` z polskim UI słyszał
        o swoich szkicach, ale o literówce w polu sterującym — już nie
        (zmierzone: „brak zastrzeżeń" nad plikiem, który silnik pomija).
        Walidacja w loaderze bez odbiorcy w kreatorze jest połową roboty.
        """
        self._zaladuj_drzewo()
        gd.pokaz_alarm_ui(self, i18n.sprawdz_pliki_ui())
        kody = self._kody_do_skanu_szkicow()
        gd.przeskanuj_reguly_paczek(kody)
        wpisy = gd.przeskanuj_szkice(kody)
        gd.pokaz_raport_lub_potwierdzenie(self, wpisy)

    def _kody_do_skanu_szkicow(self) -> list[str]:
        """Paczki, których dotyczą OBA skany „Odśwież" = to, co pokazuje drzewo.

        Filtr „Wszystkie" (widok autora paczek językowych) daje wszystkie kody
        z dysku; filtr konkretnego języka — tylko jego. Dzięki temu przycisk
        „Odśwież" odpowiada o tym, na co użytkownik właśnie patrzy.
        """
        filtr = self._aktywny_filtr_jezyka()
        if filtr == _OPCJA_WSZYSTKIE:
            return self._dostepne_kody_jezykow()
        return [filtr] if filtr else []

    # ------------------------------------------------------------------
    # Duplikowanie pliku
    # ------------------------------------------------------------------
    def _on_duplikuj(self, _event: wx.Event) -> None:
        meta = self._aktualny_wybor()
        if not meta or meta["typ"] != "plik":
            return

        # v19.4: dawne, ręczne ostrzeżenie „duplikujesz tryb Opowieści,
        # kontynuować?" zniknęło stąd na rzecz `mrk.ocen_cel` niżej. Pytanie
        # zadawane PRZED nazwą nie mogło być trafne, bo werdykt zależy od nazwy
        # DOCELOWEJ: `tryb_burza` → `tryb_swobodny` (przywrócenie brakującego
        # pliku z kanonu) jest legalne, a `tryb_burza` → `tryb_horror` jest
        # martwym kodem niezależnie od zgody użytkownika.
        stary = meta["sciezka"]
        folder = os.path.dirname(stary)
        stara_nazwa = os.path.basename(stary)

        dlg = wx.TextEntryDialog(
            self,
            t("manager.dup_dlg_label", nazwa_pliku=stara_nazwa),
            t("manager.dup_dlg_tytul"),
            value=_zaproponuj_nowa_nazwe(stara_nazwa),
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            nowa_id = dlg.GetValue().strip().lower()
        finally:
            dlg.Destroy()

        if not _RE_ID_PLIKU.match(nowa_id):
            wx.MessageBox(
                t("manager.dup_nazwa_blad_tresc"),
                t("manager.dup_nazwa_blad_tytul"),
                wx.OK | wx.ICON_WARNING,
                self,
            )
            return

        nowa_sciezka = os.path.join(folder, f"{nowa_id}.yaml")
        if not _bezpieczna_sciezka(nowa_sciezka):
            wx.MessageBox(
                t("manager.dup_poza_dict_tresc"),
                t("manager.dup_poza_dict_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return
        if os.path.exists(nowa_sciezka):
            wx.MessageBox(
                t("manager.dup_istnieje_tresc", nazwa_pliku=nowa_id),
                t("manager.dup_istnieje_tytul"),
                wx.OK | wx.ICON_WARNING,
                self,
            )
            return

        # --- Kontrakt nazw (v19.4) -------------------------------------
        # Duplikat ufał wpisanej nazwie NAIWNIE (test bojowy 1, 2026-09-17):
        # kopia `rosyjski.yaml` nazwana `ucraine` dostawała `id: ucraine`,
        # zachowywała `iso: ru` i wchodziła do paczki jako akcent, którego
        # Księga Świata nigdy nie zawoła. Dlatego: dla akcentu nazwa
        # ROZSTRZYGA `iso` (obie wartości pochodzą wtedy z jednego kanonu),
        # a całość i tak przechodzi przez ocenę nazwy.
        cfg_zrodla = _wczytaj_cfg(stary)
        jest_akcentem = str(cfg_zrodla.get("kategoria") or "").strip().lower() == "akcent"
        iso_zrodla = str(cfg_zrodla.get("iso") or "").strip().lower()
        iso_docelowe = iso_zrodla
        if jest_akcentem:
            iso_docelowe = jezyki_lingua.iso_dla_pliku_akcentu(nowa_id) or iso_zrodla
        if not self._wolno_zapisac(
                os.path.relpath(nowa_sciezka, DICTIONARIES_DIR),
                {**cfg_zrodla, "id": nowa_id, "iso": iso_docelowe}):
            return

        try:
            with open(stary, "r", encoding="utf-8") as fh:
                zawartosc = fh.read()
            # Zamień `id: <stare>` na `id: <nowe>` w pierwszej linii, która pasuje.
            zawartosc_nowa = re.sub(
                r"^(\s*id:\s*).+$",
                rf"\1{nowa_id}",
                zawartosc,
                count=1,
                flags=re.MULTILINE,
            )
            # Dopisz jednorazowy komentarz na górze, żeby lingwista wiedział,
            # skąd pochodzi plik i co zmienić dalej.
            naglowek = t("manager.dup_komentarz_naglowek", nazwa_pliku=stara_nazwa) + "\n"
            if iso_docelowe != iso_zrodla:
                # Nazwa pliku jest nazwą JĘZYKA CELU, a `iso` znaczy „język
                # głosu, który ma przeczytać wynik" (kanon v19.1) — rozjazd
                # tych dwóch pól kasuje cały produkt, bo czytnik ekranu wraca
                # na głos źródłowy. Skoro nazwę już rozstrzygnął kanon,
                # rozstrzyga on i `iso`.
                zawartosc_nowa, podmienione = re.subn(
                    r"^(\s*iso:\s*).*$",
                    rf"\1{iso_docelowe}",
                    zawartosc_nowa,
                    count=1,
                    flags=re.MULTILINE,
                )
                # Notę dopisujemy TYLKO wtedy, gdy podmiana faktycznie zaszła.
                # Plik bez linii `iso:` (ręcznie okrojony) dostałby inaczej
                # komentarz mówiący o polu, którego w nim nie ma — czyli dane
                # kłamiące o własnej treści.
                if podmienione:
                    naglowek += t("manager.dup_komentarz_akcent",
                                  iso=iso_docelowe,
                                  nazwa_pliku=stara_nazwa) + "\n"
            with open(nowa_sciezka, "w", encoding="utf-8") as fh:
                fh.write(naglowek + zawartosc_nowa)
        except Exception as exc:                                # noqa: BLE001
            wx.MessageBox(
                t("manager.dup_blad", tresc_bledu=str(exc)),
                t("common.blad_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return

        wx.MessageBox(
            t("manager.dup_ok_tresc", nazwa_pliku=os.path.basename(nowa_sciezka)),
            t("manager.dup_ok_tytul"),
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
        # v18.10: duplikat w pl/ lub en/ bez lustra rozjeżdża crosscheck baz.
        self._zaproponuj_lustro_po_zapisie(nowa_sciezka)
        _otworz_w_edytorze_tekstu(self, nowa_sciezka)
        self._zaladuj_drzewo(zaznacz_sciezke=nowa_sciezka)

    # ------------------------------------------------------------------
    # Kontrakt nazw plików (v19.4)
    # ------------------------------------------------------------------
    def _wolno_zapisac(self, sciezka_rel: str, cfg: dict) -> bool:
        """Pyta :mod:`manager_regul_kontrakt` o nazwę i rozmawia z użytkownikiem.

        BLOKADA → komunikat i ``False``: operacja nie ma wykonalnego sensu, bo
        plik byłby dla silnika niewidoczny albo kłamałby nazwą. OSTRZEŻENIA →
        JEDNO pytanie „kontynuować?" z wypisanymi powodami (odmowa =
        ``False``). Brak zastrzeżeń → cisza i ``True``.

        Rozdzielenie na dwa poziomy jest tu całą treścią decyzji: paczki są
        danymi użytkownika, więc blokujemy WYŁĄCZNIE to, co dowodliwie martwe
        albo dowodliwie kłamie, a o konwencji ostrzegamy.
        """
        zastrzezenia = mrk.ocen_cel(sciezka_rel, cfg)
        if not zastrzezenia:
            return True
        tresci = [t(f"manager.kontrakt.{z.klucz}", **z.parametry)
                  for z in zastrzezenia]
        if any(z.blokuje for z in zastrzezenia):
            wx.MessageBox(
                "\n\n".join(tresci),
                t("manager.kontrakt_blokada_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return False
        odp = wx.MessageBox(
            "\n\n".join(tresci + [t("manager.kontrakt_kontynuowac")]),
            t("manager.kontrakt_ostrzezenie_tytul"),
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            self,
        )
        return odp == wx.YES

    # ------------------------------------------------------------------
    # Strażnik crosschecku pl↔en (v18.10)
    # ------------------------------------------------------------------
    # `core_poliglota._jezyk_kompletny` (15.3) wymaga IDENTYCZNEGO zestawu
    # plików w bazach referencyjnych pl i en (poza akcentami obcojęzycznymi).
    # Rozjazd → OBA języki znikają z `dostepne_jezyki_bazowe()`, czyli po
    # restarcie aplikacja traci polski i angielski (potwierdzone testem
    # bojowym 2026-08-13: kreator trybu w pl/ odfiltrował obie bazy).
    # Manager, jako jedyne GUI mutujące dictionaries/, musi więc pilnować
    # parytetu przy tworzeniu, duplikacji i usuwaniu plików w pl/ i en/.

    def _sciezka_lustra_crosschecku(self, sciezka_abs: str):
        """Zwraca ``(kod, kod_lustra, sciezka_lustra_abs)`` albo None.

        None = plik nie podlega crosscheckowi zestawów pl↔en (inny język,
        akcent obcojęzyczny). Reguły lustrzane wobec
        ``core_poliglota._zestaw_referencyjny`` — stamtąd też stałe, żeby
        semantyka nie rozjechała się z silnikiem. UWAGA (audyt v18.10):
        ``podstawy.yaml`` i ``gui/ui.yaml`` też SĄ w zestawie referencyjnym
        — bez nich strażnik milczał przy usuwaniu, choć usunięcie z jednej
        bazy odfiltrowuje OBIE (przy tworzeniu i tak wycisza go
        ``os.path.exists`` lustra, bo te pliki w pl/en zawsze istnieją).
        """
        try:
            rel = os.path.relpath(sciezka_abs, DICTIONARIES_DIR)
        except ValueError:
            return None
        czesci = rel.replace("\\", "/").split("/")
        if len(czesci) == 2:
            kod, nazwa = czesci
            if nazwa != "podstawy.yaml":
                return None
            czesci_lustra = (nazwa,)
        elif len(czesci) == 3:
            kod, pod, nazwa = czesci
            if pod == FOLDER_GUI:
                if nazwa != "ui.yaml":
                    return None
            elif pod not in core_poliglota._PODFOLDERY_JEZYKOWE:
                return None
            elif pod == FOLDER_AKCENTY and \
                    nazwa not in core_poliglota._NARZEDZIA_AKCENTOW:
                return None
            czesci_lustra = (pod, nazwa)
        else:
            return None
        if kod not in core_poliglota._JEZYKI_REFERENCYJNE:
            return None
        kod_lustra = next(
            j for j in core_poliglota._JEZYKI_REFERENCYJNE if j != kod)
        return kod, kod_lustra, os.path.join(
            DICTIONARIES_DIR, kod_lustra, *czesci_lustra)

    def _zaproponuj_lustro_po_zapisie(self, sciezka_abs: str) -> None:
        """Po utworzeniu pliku w pl/ lub en/ proponuje lustrzany stub.

        Milczy, gdy plik nie podlega crosscheckowi albo lustro już istnieje
        (np. przywracanie parytetu). Odmowa użytkownika = świadoma decyzja —
        dialog wyjaśnia skutek (oba języki bazowe odfiltrowane po restarcie).
        """
        info = self._sciezka_lustra_crosschecku(sciezka_abs)
        if not info:
            return
        kod, kod_lustra, lustro_abs = info
        if os.path.exists(lustro_abs):
            return
        odp = wx.MessageBox(
            t(
                "manager.lustro_pytanie_tresc",
                nazwa_pliku=os.path.basename(sciezka_abs),
                jezyk_zrodlowy=kod,
                jezyk_lustra=kod_lustra,
            ),
            t("manager.lustro_pytanie_tytul"),
            wx.YES_NO | wx.YES_DEFAULT | wx.ICON_WARNING,
            self,
        )
        if odp != wx.YES:
            return
        tmp_abs = lustro_abs + ".tmp"
        try:
            with open(sciezka_abs, "r", encoding="utf-8") as fh:
                tresc = fh.read()
            naglowek = t("manager.lustro_komentarz_naglowek",
                         jezyk_zrodlowy=kod) + "\n"
            os.makedirs(os.path.dirname(lustro_abs), exist_ok=True)
            with open(tmp_abs, "w", encoding="utf-8") as fh:
                fh.write(naglowek + tresc)
            os.replace(tmp_abs, lustro_abs)
        except Exception as exc:                                # noqa: BLE001
            try:
                os.remove(tmp_abs)
            except OSError:
                pass
            wx.MessageBox(
                t("manager.lustro_blad", tresc_bledu=str(exc)),
                t("common.blad_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )

    # ------------------------------------------------------------------
    # Usuwanie pliku
    # ------------------------------------------------------------------
    def _on_usun(self, _event: wx.Event) -> None:
        meta = self._aktualny_wybor()
        if not meta or meta["typ"] != "plik":
            return

        sciezka = meta["sciezka"]
        if not _bezpieczna_sciezka(sciezka):
            return  # defensive

        odp = wx.MessageBox(
            t(
                "manager.usun_pytanie_tresc",
                nazwa_pliku=os.path.basename(sciezka),
                katalog_wzgledny=os.path.relpath(os.path.dirname(sciezka), _ROOT_DIR),
            ),
            t("manager.usun_pytanie_tytul"),
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            self,
        )
        if odp != wx.YES:
            return

        # v18.10: plik z lustrzanym odpowiednikiem w drugiej bazie (pl↔en) —
        # usunięcie tylko jednej strony rozjeżdża crosscheck i odfiltrowuje
        # OBA języki bazowe. Pytamy PRZED usunięciem, żeby anulowanie (Esc na
        # dialogu głównym już za nami) nie zostawiało stanu połowicznego.
        lustro_do_usuniecia: str | None = None
        info_lustra = self._sciezka_lustra_crosschecku(sciezka)
        if info_lustra and os.path.exists(info_lustra[2]):
            kod, kod_lustra, lustro_abs = info_lustra
            odp_lustro = wx.MessageBox(
                t(
                    "manager.lustro_usun_pytanie_tresc",
                    nazwa_pliku=os.path.basename(sciezka),
                    jezyk_zrodlowy=kod,
                    jezyk_lustra=kod_lustra,
                ),
                t("manager.lustro_pytanie_tytul"),
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            if odp_lustro == wx.YES:
                lustro_do_usuniecia = lustro_abs

        try:
            os.remove(sciezka)
            if lustro_do_usuniecia:
                os.remove(lustro_do_usuniecia)
        except Exception as exc:                                # noqa: BLE001
            wx.MessageBox(
                t("manager.usun_blad", tresc_bledu=str(exc)),
                t("common.blad_tytul"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return

        wx.MessageBox(
            t("manager.usun_ok_tresc"),
            t("manager.usun_ok_tytul"),
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
        self._zaladuj_drzewo()

    # ------------------------------------------------------------------
    # Kreator „Nowy plik reguł…"
    # ------------------------------------------------------------------
    def _on_nowy(self, _event: wx.Event) -> None:
        meta = self._aktualny_wybor()

        # Kontekst podpowiada domyślny typ + język bazowy dla kreatora.
        domyslny_jezyk = (meta or {}).get("jezyk", "pl") or "pl"
        domyslny_typ   = _zgadnij_typ_z_zaznaczenia(meta)

        dlg = KreatorNowejRegulyDialog(
            self,
            dostepne_jezyki=self._lista_jezykow_bazowych(),
            domyslny_typ=domyslny_typ,
            domyslny_jezyk=domyslny_jezyk,
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            wybor = dlg.wynik
        finally:
            dlg.Destroy()

        self._obsluz_wynik_kreatora(wybor)

    def _lista_jezykow_bazowych(self) -> list[str]:
        """Zwraca posortowaną listę istniejących kodów języka w dictionaries/."""
        if not os.path.isdir(DICTIONARIES_DIR):
            return ["pl"]
        return sorted(
            nazwa for nazwa in os.listdir(DICTIONARIES_DIR)
            if os.path.isdir(os.path.join(DICTIONARIES_DIR, nazwa))
        ) or ["pl"]

    def _obsluz_wynik_kreatora(self, wybor: dict) -> None:
        """Przyjmuje wybor z KreatorNowejRegulyDialog i uruchamia akcję."""
        typ          = wybor["typ"]
        id_pliku     = wybor["id"]
        etykieta     = wybor["etykieta"]
        iso          = wybor.get("iso", "")
        jezyk_bazowy = wybor.get("jezyk_bazowy", "pl")
        opis_efektu  = wybor.get("opis_efektu", "")

        pakiet = mrs.zbuduj_wynik(
            typ,
            id_pliku=id_pliku,
            etykieta=etykieta,
            iso=iso,
            jezyk_bazowy=jezyk_bazowy,
            opis_efektu=opis_efektu,
        )

        docelowy_rel = pakiet["docelowy"]                        # np. pl/akcenty/x.yaml
        docelowy_abs = os.path.join(DICTIONARIES_DIR, docelowy_rel)

        # KOLEJNOŚĆ MA ZNACZENIE:
        # Najpierw zapisujemy plik podstawy.yaml (gdy tworzymy nowy język),
        # DOPIERO POTEM tworzymy podfoldery akcenty/, szyfry/ i gui/. Odwrotna
        # kolejność tworzyła „półpusty" folder języka (tylko puste
        # podfoldery, bez podstawy.yaml) zawsze, gdy użytkownik anulował
        # pytanie o nadpisanie – a silnik Poligloty wywraca się na takim
        # katalogu podczas skanowania.
        if pakiet["yaml"]:
            if not _bezpieczna_sciezka(docelowy_abs):
                wx.MessageBox(
                    t("manager.blad_bezpieczenstwa_tresc"),
                    t("manager.blad_bezpieczenstwa_tytul"),
                    wx.OK | wx.ICON_ERROR,
                    self,
                )
                return
            # v19.4: szablon przechodzi przez TEN SAM kontrakt nazw, co
            # duplikat. Kreator pilnuje pól z osobna (ISO regexem, ID
            # kanonem), ale dopiero tutaj widać KOMPLET: nazwę pliku razem
            # z `kategoria` i `iso`, które w nim wylądują. Tak wypadł test
            # bojowy 2 — naprawiacz tagów zapisany pod nazwą `bulgarski`,
            # czyli działające narzędzie pod nazwą zarezerwowaną dla akcentu.
            if not self._wolno_zapisac(
                    docelowy_rel,
                    _cfg_z_szablonu(pakiet["yaml"], docelowy_rel)):
                return
            if os.path.exists(docelowy_abs):
                odp = wx.MessageBox(
                    t(
                        "manager.plik_istnieje_tresc",
                        nazwa_pliku=os.path.basename(docelowy_abs),
                    ),
                    t("manager.plik_istnieje_tytul"),
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                    self,
                )
                if odp != wx.YES:
                    return

            # Zapis ATOMOWY (v18.9): przy nadpisywaniu istniejącego pliku
            # `open(..., "w")` truncuje go natychmiast, więc przerwany zapis
            # (pełny dysk, blokada antywirusa) zostawiał pusty/ucięty YAML —
            # a ucięte `pl`/`en` wywala crosscheck kompletności CAŁEJ paczki
            # (`core_poliglota._jezyk_kompletny`). Piszemy obok i podmieniamy
            # przez `os.replace` (atomowe na NTFS) — ten sam wzorzec, co przy
            # cache ISO w `core_opowiesci`.
            tmp_abs = docelowy_abs + ".tmp"
            try:
                os.makedirs(os.path.dirname(docelowy_abs), exist_ok=True)
                with open(tmp_abs, "w", encoding="utf-8") as fh:
                    fh.write(pakiet["yaml"])
                os.replace(tmp_abs, docelowy_abs)
            except Exception as exc:                            # noqa: BLE001
                try:
                    os.remove(tmp_abs)   # sprzątamy sierotę po nieudanym zapisie
                except OSError:
                    pass
                wx.MessageBox(
                    t("manager.blad_tworzenia", tresc_bledu=str(exc)),
                    t("common.blad_tytul"),
                    wx.OK | wx.ICON_ERROR,
                    self,
                )
                return

            # v18.10: nowy plik z kreatora w pl/ lub en/ bez lustrzanego
            # odpowiednika odfiltrowałby OBA języki bazowe po restarcie.
            self._zaproponuj_lustro_po_zapisie(docelowy_abs)

        # Dopiero po udanym zapisie podstawy.yaml dokładamy strukturę
        # podfolderów dla nowego języka (silnik ich oczekuje).
        # Wersja 13.1: tworzymy też podfolder gui/ – żeby tłumacz UI nowego
        # języka miał gotowe miejsce na ui.yaml bez grzebania w konsoli.
        # Wersja 13.9: dorzucamy także rezyser/ — od kiedy _jezyk_kompletny
        # wymaga przynajmniej jednego trybu, brak tego folderu od startu
        # zostawiał paczkę „prawie gotową" i wymuszał ręczne mkdir w konsoli.
        if typ == mrs.TYP_JEZYK_BAZOWY:
            folder_jezyka = os.path.join(DICTIONARIES_DIR, id_pliku)
            try:
                # v15.2.4: dorzucamy też podfolder `opowiesci/`, żeby nowa
                # paczka miała od razu miejsce na pliki trybu Opowieści
                # (baza.yaml, tryb_*.yaml, zaczatki.yaml, streszczenie.yaml).
                for pod in (FOLDER_AKCENTY, FOLDER_SZYFRY,
                            FOLDER_REZYSER, FOLDER_GUI, FOLDER_OPOWIESCI):
                    os.makedirs(os.path.join(folder_jezyka, pod),
                                exist_ok=True)
            except Exception as exc:                            # noqa: BLE001
                wx.MessageBox(
                    t("manager.niepelna_struktura_tresc", tresc_bledu=str(exc)),
                    t("manager.niepelna_struktura_tytul"),
                    wx.OK | wx.ICON_WARNING,
                    self,
                )

        # Pokaż dialog wyniku (uwagi + ewentualny prompt do skopiowania).
        dlg = WynikKreatoraDialog(
            self,
            pakiet=pakiet,
            docelowy_abs=docelowy_abs,
            szablon_zapisany=bool(pakiet["yaml"]),
        )
        try:
            dlg.ShowModal()
        finally:
            dlg.Destroy()

        # Odśwież drzewo; jeśli plik powstał, zaznacz go automatycznie.
        self._zaladuj_drzewo(
            zaznacz_sciezke=docelowy_abs if pakiet["yaml"] else None,
        )


# =============================================================================
# Pomocnicze: etykiety, walidacje, zgadywanie kontekstu
# =============================================================================

def _opis_jezyka(kod: str) -> str:
    """Zwraca przyjazną nazwę języka dla kodu ISO (fallback: kod).

    Do v18.9 nazwy siedziały w hardkodowanej, POLSKIEJ mapie w tym module —
    ruski UI pokazywał w drzewie „fi (fiński)" zamiast „fi (финский)"
    (userowy PL-leak, potwierdzony testem bojowym 2026-08-13). Od v18.10
    nazwy żyją w ``ui.yaml::manager.nazwy_jezykow.<kod>`` per język UI;
    kod spoza tabeli (np. przyszły język) degraduje do samego kodu ISO.
    """
    klucz = f"manager.nazwy_jezykow.{kod.lower()}"
    nazwa = t(klucz)
    if nazwa == f"[{klucz}]":
        return kod
    return nazwa


def _cfg_z_szablonu(tekst_yaml: str, docelowy_rel: str) -> dict:
    """Parsuje tekst szablonu z :mod:`manager_regul_szablony` jako dict.

    Szablony zawierają markery ``<FILL NATIVELY …>``, ale wyłącznie
    w komentarzach i skalarach blokowych/cytowanych — wszystkie dziewięć typów
    parsuje się poprawnie (`test_manager_kontrakt`). Awaria znaczy więc regresję
    NASZEGO szablonu, nie błąd użytkownika, i dlatego nie może być cicha:
    kontrakt nazw ocenia wtedy samą nazwę, a powód ląduje w rejestrze pominięć
    (dialog „Pominięte reguły" po „Odśwież drzewo") pod ścieżką, która miała
    powstać. Standard „zero ciszy" — patrz `audyt_ciszy.py --bramka`.
    """
    try:
        dane = yaml.safe_load(tekst_yaml)
    except yaml.YAMLError as exc:
        zglos_pominiecie(docelowy_rel, POWOD_PARSE, opis_bledu_yaml(exc))
        return {}
    if not isinstance(dane, dict):
        zglos_pominiecie(docelowy_rel, POWOD_KSZTALT, type(dane).__name__)
        return {}
    return dane


def _wczytaj_cfg(sciezka: str) -> dict:
    """Wczytuje YAML jako dict; ``{}`` przy braku pliku ALBO awarii parsera.

    Kontrakt nazw ma odpowiadać także nad plikiem, którego parser nie rozumie
    (użytkownik zepsuł go w edytorze i teraz duplikuje) — wtedy oceniamy samą
    NAZWĘ, bo tyle wiemy. Powód idzie do rejestru pominięć, który jest
    IDEMPOTENTNY po trójce (ścieżka, powód, szczegół), więc plik zgłoszony już
    przez skan paczki nie dostaje drugiego wpisu — a plik spoza zakresu skanu
    (inna paczka, `gui/dokumentacja/`) w ogóle nie miałby innego kanału.

    BRAK pliku jest tu stanem NORMALNYM i celowo NIE trafia do rejestru —
    dokładnie jak w `manager_regul_szablony._wczytaj_yaml`: wpis „niepoprawna
    składnia" o nieistniejącym pliku byłby komunikatem wprost fałszywym.
    """
    if not os.path.isfile(sciezka):
        return {}
    try:
        with open(sciezka, "r", encoding="utf-8") as fh:
            dane = yaml.safe_load(fh)
    except (OSError, UnicodeDecodeError) as exc:
        zglos_pominiecie(sciezka, POWOD_PARSE, str(exc).replace("\n", " "))
        return {}
    except yaml.YAMLError as exc:
        zglos_pominiecie(sciezka, POWOD_PARSE, opis_bledu_yaml(exc))
        return {}
    if not isinstance(dane, dict):
        zglos_pominiecie(sciezka, POWOD_KSZTALT, type(dane).__name__)
        return {}
    return dane


def _zaproponuj_nowa_nazwe(stara_nazwa: str) -> str:
    """Proponuje nazwę duplikatu typu ``cezar_kopia`` (sufiks per język UI).

    Sufiks z ``ui.yaml::manager.sufiks_kopii``, sanityzowany jak inne
    lokalizowane człony nazw plików (wzorzec v18.8); fallback „kopia".
    Dodatkowy strażnik (audyt v18.10): propozycja trafia do pola ID
    walidowanego ASCII-only regexem ``_RE_ID_PLIKU`` — sufiks spoza
    ``[a-z][a-z0-9_]*`` (np. ru „копия"; ``bezpieczny_czlon_nazwy`` celowo
    zachowuje litery Unicode) dawałby DOMYŚLNĄ nazwę, którą Manager sam
    zaraz odrzuci. Wtedy wracamy do uniwersalnego „kopia".
    """
    baza = os.path.splitext(stara_nazwa)[0]
    sufiks = core_poliglota.bezpieczny_czlon_nazwy(
        t("manager.sufiks_kopii"), "kopia")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", sufiks):
        sufiks = "kopia"
    return f"{baza}_{sufiks}"


def _ta_sama_sciezka(a: str, b: str) -> bool:
    """Porównanie ścieżek, tolerancyjne dla Windows (case-insensitive)."""
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(a)) == \
               os.path.normcase(os.path.abspath(b))


# Łata na starszy Python-y bez samefile_or_eq – os.path go nie ma, używamy
# naszej funkcji _ta_sama_sciezka w głównym kodzie. Tu zostawiamy pustą
# referencję dla zachowania wstecznej kompatybilności, ale finalnie
# w _zaladuj_drzewo() używamy _ta_sama_sciezka().
if not hasattr(os.path, "samefile_or_eq"):
    os.path.samefile_or_eq = _ta_sama_sciezka  # type: ignore[attr-defined]


def _zgadnij_typ_z_zaznaczenia(meta: dict | None) -> str:
    """Zgaduje typ reguły na podstawie zaznaczonego węzła w drzewie.

    Wersja 13.9: TYP_AKCENT rozdzielony na trzy podtypy odpowiadające
    trzem `kategoria:` w plikach paczek (akcent / oczyszczenie /
    naprawiacz). Heurystyka po prefiksie nazwy pliku — gdy zaznaczony
    jest plik o znanym id (oczyszczenie* / naprawiacz_*), wybieramy
    odpowiedni podtyp; w pozostałych przypadkach default = fonetyczny.
    """
    if not meta:
        return mrs.TYP_AKCENT
    kat = meta.get("kategoria", "")
    if kat == FOLDER_AKCENTY:
        sciezka = meta.get("sciezka", "")
        nazwa = os.path.basename(sciezka).lower()
        if nazwa.startswith("oczyszczenie"):
            return mrs.TYP_AKCENT_OCZYSZCZENIE
        if nazwa.startswith("naprawiacz"):
            return mrs.TYP_AKCENT_NAPRAWIACZ
        return mrs.TYP_AKCENT
    if kat == FOLDER_SZYFRY:
        return mrs.TYP_SZYFR_ZAMIANY
    if kat == FOLDER_REZYSER:
        return mrs.TYP_TRYB_REZYSERA
    if kat == FOLDER_OPOWIESCI:
        # Tryby Opowieści są znacznie głębiej sprzężone z silnikiem niż tryby
        # Reżysera (stała int + dwie mapy + RadioBox + model per tryb), więc
        # kreator startuje z dedykowanego typu PROMPT-only, który generuje
        # przewodnik dla programisty zamiast szablonu udającego, że działa.
        # Pliki danych (`baza.yaml` / `zaczatki.yaml` / `streszczenie.yaml`)
        # autor i tak edytuje/duplikuje istniejące — kreator dotyczy trybów.
        return mrs.TYP_TRYB_OPOWIESCI
    # FOLDER_GUI nie ma dedykowanego typu w kreatorze — trafia do domyślnego
    # (akcent). Tłumaczenia UI/dokumentacji obsługują standalone dev-toole
    # (buduj_wielojezyczne_ui.py / buduj_wielojezyczne_docs.py), nie kreator
    # w aplikacji — świadoma decyzja (paczka end-usera nie zawiera autotłumaczy).
    return mrs.TYP_AKCENT


# =============================================================================
# Dialog: Kreator „Nowy plik reguł…"
# =============================================================================
class KreatorNowejRegulyDialog(wx.Dialog):
    """
    Dialog wyboru typu + parametrów dla nowej reguły.

    Po zatwierdzeniu wynik jest dostępny jako ``self.wynik`` (słownik
    przekazywany do ``ManagerRegulPanel._obsluz_wynik_kreatora``).
    """

    def __init__(
        self,
        parent: wx.Window,
        *,
        dostepne_jezyki: list[str],
        domyslny_typ: str,
        domyslny_jezyk: str,
    ) -> None:
        super().__init__(
            parent,
            title=t("manager.kreator_tytul"),
            size=(640, 520),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._dostepne_jezyki = dostepne_jezyki
        self._domyslny_jezyk  = domyslny_jezyk
        self.wynik: dict | None = None

        self._build_ui(domyslny_typ)
        self._bind_events()
        self._aktualizuj_widoczne_pola()

    # ------------------------------------------------------------------
    # Budowa UI kreatora
    # ------------------------------------------------------------------
    def _build_ui(self, domyslny_typ: str) -> None:
        sizer = wx.BoxSizer(wx.VERTICAL)

        # --- Wybór typu reguły ---
        sizer.Add(
            wx.StaticText(self, label=t("manager.kreator_co_utworzyc")),
            flag=wx.LEFT | wx.RIGHT | wx.TOP, border=12,
        )

        # Reprezentacja w ComboBox: etykieta widoczna ↔ id typu
        self._etykiety_typow: list[str] = []
        self._id_typow: list[str] = []
        for tid in mrs.LISTA_TYPOW:
            self._etykiety_typow.append(t(f"manager.typ.{tid}.etykieta"))
            self._id_typow.append(tid)

        self._cb_typ = wx.ComboBox(
            self,
            choices=self._etykiety_typow,
            style=wx.CB_READONLY,
            name=t("manager.kreator_cb_name"),
        )
        domyslny_idx = self._id_typow.index(domyslny_typ) \
                       if domyslny_typ in self._id_typow else 0
        self._cb_typ.SetSelection(domyslny_idx)
        sizer.Add(self._cb_typ, flag=wx.EXPAND | wx.ALL, border=12)

        # --- Opis wybranego typu (auto-aktualizacja) ---
        self._lbl_opis_typu = wx.TextCtrl(
            self,
            value="",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.NO_BORDER,
            size=(-1, 60),
            name=t("manager.kreator_opis_name"),
        )
        self._lbl_opis_typu.SetBackgroundColour(self.GetBackgroundColour())
        sizer.Add(self._lbl_opis_typu, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=12)

        # --- Pola formularza ---
        form = wx.FlexGridSizer(rows=0, cols=2, vgap=8, hgap=8)
        form.AddGrowableCol(1)

        # A11y (KRYTYCZNE): kolejność tworzenia widgetów = kolejność dzieci
        # rodzica (parent's child list). NVDA na Windows dla wx.TextCtrl bez
        # silnego AccessibleName-API szuka poprzedzającego wx.StaticText
        # w tej liście — jeśli pole edycyjne powstaje PRZED swoją etykietą,
        # czytnik traci label (problem dotyczył `_txt_id`, który jako pierwsze
        # pole formularza miał za sobą tylko TextCtrl-y, nie StaticText).
        # Wzorzec: NAJPIERW konstruujemy `_lbl_*`, potem `_txt_*` / `_cb_*`,
        # i dopiero wtedy wkładamy je w form.Add() w kolejności [label, field].
        # v19.4: „Kod ISO" stoi PRZED „ID pliku", bo dla akcentu fonetycznego
        # nazwa pliku jest z tego kodu WYLICZANA (`jezyki_lingua.plik_akcentu`),
        # a nie wpisywana — czytanie formularza w dół odpowiada wtedy kolejności
        # przyczyna → skutek. Dla pozostałych typów wiersz ISO jest ukryty, więc
        # kolejność, którą słyszy czytnik ekranu, nie zmienia się wcale.
        self._lbl_iso = wx.StaticText(self, label=t("manager.kreator_lbl_iso"))
        self._txt_iso = wx.TextCtrl(self, name=t("manager.kreator_iso_name"))
        self._txt_iso.SetHint(t("manager.kreator_iso_hint"))
        form.Add(self._lbl_iso, flag=wx.ALIGN_CENTER_VERTICAL)
        form.Add(self._txt_iso, flag=wx.EXPAND)

        self._lbl_id = wx.StaticText(self, label=t("manager.kreator_lbl_id"))
        self._txt_id = wx.TextCtrl(self, name=t("manager.kreator_id_name"))
        self._txt_id.SetHint(t("manager.kreator_id_hint"))
        # Drugi widget w tym samym wierszu: dla narzędzi Poligloty nazwa nie
        # jest tekstem, a WYBOREM z zamkniętej czwórki (`oczyszczenie`,
        # `oczyszczenie_bez_liczb`, `oczyszczenie_bez_zmian`, `naprawiacz_tagow`)
        # — silnik szuka ich po nazwie, więc piąta z klawiatury byłaby nazwą,
        # której nikt nie czyta.
        # `name=` jest tu obowiązkowe: gdy ComboBox jest widoczny, poprzedni
        # element listy dzieci (ukryty `_txt_id`) nie dostarczy czytnikowi
        # etykiety, więc nazwa dostępnościowa musi być własna.
        self._cb_id_narzedzie = wx.ComboBox(
            self, choices=[], style=wx.CB_READONLY,
            name=t("manager.kreator_id_narzedzie_name"),
        )
        box_id = wx.BoxSizer(wx.HORIZONTAL)
        box_id.Add(self._txt_id, proportion=1, flag=wx.EXPAND)
        box_id.Add(self._cb_id_narzedzie, proportion=1, flag=wx.EXPAND)
        form.Add(self._lbl_id, flag=wx.ALIGN_CENTER_VERTICAL)
        form.Add(box_id, flag=wx.EXPAND)

        self._lbl_etykieta = wx.StaticText(self, label=t("manager.kreator_lbl_etykieta"))
        self._txt_etykieta = wx.TextCtrl(self, name=t("manager.kreator_etykieta_name"))
        self._txt_etykieta.SetHint(t("manager.kreator_etykieta_hint"))
        form.Add(self._lbl_etykieta, flag=wx.ALIGN_CENTER_VERTICAL)
        form.Add(self._txt_etykieta, flag=wx.EXPAND)

        self._lbl_jezyk = wx.StaticText(self, label=t("manager.kreator_lbl_jezyk"))
        self._cb_jezyk = wx.ComboBox(
            self,
            choices=self._dostepne_jezyki,
            style=wx.CB_READONLY,
            name=t("manager.kreator_jezyk_name"),
        )
        if self._domyslny_jezyk in self._dostepne_jezyki:
            self._cb_jezyk.SetStringSelection(self._domyslny_jezyk)
        else:
            self._cb_jezyk.SetSelection(0)
        form.Add(self._lbl_jezyk, flag=wx.ALIGN_CENTER_VERTICAL)
        form.Add(self._cb_jezyk, flag=wx.EXPAND)

        self._lbl_opis_efektu = wx.StaticText(self, label=t("manager.kreator_lbl_opis"))
        self._txt_opis_efektu = wx.TextCtrl(
            self, style=wx.TE_MULTILINE,
            name=t("manager.kreator_opis_efektu_name"),
        )
        self._txt_opis_efektu.SetHint(t("manager.kreator_opis_efektu_hint"))
        form.Add(self._lbl_opis_efektu, flag=wx.ALIGN_CENTER_VERTICAL | wx.TOP, border=4)
        form.Add(self._txt_opis_efektu, flag=wx.EXPAND)

        sizer.Add(form, proportion=1, flag=wx.EXPAND | wx.ALL, border=12)

        # --- Przyciski OK / Anuluj ---
        btn_sizer = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        self.FindWindowById(wx.ID_OK, self).SetLabel(t("manager.kreator_btn_utworz"))
        self.FindWindowById(wx.ID_CANCEL, self).SetLabel(t("common.btn_anuluj"))
        sizer.Add(btn_sizer, flag=wx.ALL | wx.ALIGN_RIGHT, border=12)

        self.SetSizer(sizer)

        # Porządek fokusu – NVDA
        self._cb_typ.SetFocus()

    # ------------------------------------------------------------------
    # Zdarzenia
    # ------------------------------------------------------------------
    def _bind_events(self) -> None:
        self.Bind(wx.EVT_COMBOBOX, self._on_typ_change,   self._cb_typ)
        self.Bind(wx.EVT_COMBOBOX, self._on_jezyk_change, self._cb_jezyk)
        self.Bind(wx.EVT_TEXT,     self._on_iso_change,   self._txt_iso)
        self.Bind(wx.EVT_BUTTON,   self._on_ok,           id=wx.ID_OK)

    def _on_typ_change(self, _event: wx.CommandEvent) -> None:
        self._aktualizuj_widoczne_pola()

    def _on_jezyk_change(self, _event: wx.CommandEvent) -> None:
        # Lista brakujących narzędzi zależy od paczki, więc zmiana języka
        # bazowego musi ją przeliczyć — inaczej użytkownik wybrałby nazwę,
        # która w NOWEJ paczce już istnieje.
        self._odswiez_nazwy_narzedzi()

    def _on_iso_change(self, _event: wx.CommandEvent) -> None:
        self._odswiez_nazwe_akcentu()

    # ------------------------------------------------------------------
    # Nazwy wyliczane z kanonu (v19.4)
    # ------------------------------------------------------------------
    def _aktualny_typ(self) -> str:
        idx = self._cb_typ.GetSelection()
        return self._id_typow[idx] if idx != wx.NOT_FOUND else ""

    def _odswiez_nazwe_akcentu(self) -> None:
        """Wylicza nazwę pliku akcentu z pola „Kod ISO" (kanon Lingui).

        Kod Z kanonu → pole ID jest tylko do odczytu i pokazuje jedyną
        poprawną nazwę. Kod POZA kanonem (faroeski, maltański, luksemburski…)
        → kanon nie zna polskiej nazwy tego języka, więc nie ma czym
        rozstrzygnąć i pole wraca do użytkownika. To ta sama granica, co przy
        polu `lingua:` w `podstawy.yaml`, i tak samo NIE jest usterką.
        """
        if self._aktualny_typ() != mrs.TYP_AKCENT:
            return
        nazwa = jezyki_lingua.plik_akcentu(self._txt_iso.GetValue())
        if nazwa:
            self._txt_id.SetEditable(False)
            if self._txt_id.GetValue() != nazwa:
                self._txt_id.SetValue(nazwa)
            return
        self._txt_id.SetEditable(True)
        # Zostawiona nazwa POPRZEDNIEGO języka byłaby najgorszym wariantem:
        # wyglądałaby na zatwierdzoną, a mówiłaby o innym języku.
        if jezyki_lingua.iso_dla_pliku_akcentu(self._txt_id.GetValue()):
            self._txt_id.SetValue("")

    def _odswiez_nazwy_narzedzi(self) -> None:
        """Wypełnia ComboBox nazwami narzędzi, których wybrana paczka NIE ma."""
        typ = self._aktualny_typ()
        prefiks = _PREFIKS_NARZEDZIA.get(typ)
        if prefiks is None:
            return
        kod = self._cb_jezyk.GetStringSelection() or self._domyslny_jezyk
        brakujace = mrk.narzedzia_brakujace(kod, prefiks)
        self._cb_id_narzedzie.Set(brakujace)
        if brakujace:
            self._cb_id_narzedzie.SetSelection(0)

    def _aktualizuj_widoczne_pola(self) -> None:
        """Pokazuje/chowa pola zależne od wybranego typu."""
        idx = self._cb_typ.GetSelection()
        if idx == wx.NOT_FOUND:
            return
        typ = self._id_typow[idx]

        # Opis typu pod ComboBoxem
        opis = t(f"manager.typ.{typ}.opis")
        self._lbl_opis_typu.SetValue(opis)
        self._lbl_opis_typu.SetName(opis)   # NVDA odczyta po sfocusowaniu

        # Reguły pokazywania pól:
        #   - ISO: tylko dla akcentu (nie dla nowego języka — tam jest zbędne).
        #   - Opis efektu: tylko dla szyfru algorytmicznego.
        #   - Język bazowy (ComboBox): dla WSZYSTKICH poza nowym językiem.
        #   - ID: pole tekstowe ALBO (dla narzędzi Poligloty) ComboBox
        #     z zamkniętej trójki nazw — v19.4.
        pokaz_iso        = typ == mrs.TYP_AKCENT
        pokaz_opis_efekt = typ == mrs.TYP_SZYFR_ALGORYTM
        pokaz_jezyk      = typ != mrs.TYP_JEZYK_BAZOWY
        nazwa_z_listy    = typ in _PREFIKS_NARZEDZIA

        self._lbl_iso.Show(pokaz_iso)
        self._txt_iso.Show(pokaz_iso)
        self._lbl_opis_efektu.Show(pokaz_opis_efekt)
        self._txt_opis_efektu.Show(pokaz_opis_efekt)
        self._lbl_jezyk.Show(pokaz_jezyk)
        self._cb_jezyk.Show(pokaz_jezyk)
        self._txt_id.Show(not nazwa_z_listy)
        self._cb_id_narzedzie.Show(nazwa_z_listy)

        # Zmiana etykiet + podpowiedzi pod dany typ
        if typ == mrs.TYP_JEZYK_BAZOWY:
            self._lbl_id.SetLabel(t("manager.kreator_jezyk_bazowy_id_label"))
            self._txt_id.SetHint(t("manager.kreator_jezyk_bazowy_id_hint"))
            self._lbl_etykieta.SetLabel(t("manager.kreator_jezyk_bazowy_etykieta_label"))
            self._txt_etykieta.SetHint(t("manager.kreator_jezyk_bazowy_etykieta_hint"))
        else:
            self._lbl_id.SetLabel(t("manager.kreator_lbl_id"))
            self._txt_id.SetHint(t("manager.kreator_id_hint"))
            self._lbl_etykieta.SetLabel(t("manager.kreator_lbl_etykieta"))
            self._txt_etykieta.SetHint(t("manager.kreator_etykieta_hint"))
            self._lbl_iso.SetLabel(t("manager.kreator_lbl_iso"))
            self._txt_iso.SetHint(t("manager.kreator_iso_hint"))

        # v19.4: etykieta pola ID mówi, SKĄD pochodzi nazwa — z kanonu
        # (akcent), z zamkniętej listy (narzędzia) albo z klawiatury (reszta).
        # Bez tego użytkownik nie usłyszy, czemu pole nie przyjmuje wpisu.
        if typ == mrs.TYP_AKCENT:
            self._lbl_id.SetLabel(t("manager.kreator_lbl_id_kanon"))
            self._txt_id.SetEditable(False)
            self._odswiez_nazwe_akcentu()
        elif nazwa_z_listy:
            self._lbl_id.SetLabel(t("manager.kreator_lbl_id_narzedzie"))
            self._odswiez_nazwy_narzedzi()
        else:
            self._txt_id.SetEditable(True)

        self.Layout()

    # ------------------------------------------------------------------
    # OK – walidacja i zwrot wyniku
    # ------------------------------------------------------------------
    def _on_ok(self, event: wx.CommandEvent) -> None:
        idx = self._cb_typ.GetSelection()
        if idx == wx.NOT_FOUND:
            return
        typ = self._id_typow[idx]

        if typ in _PREFIKS_NARZEDZIA:
            # Nazwa narzędzia pochodzi z listy, nie z klawiatury. Pusta lista
            # znaczy „paczka ma komplet trójki" — i wtedy nie ma czego tworzyć,
            # a nie „wpisz czwartą nazwę". Czwarty wariant czyszczący powstaje
            # przez duplikat istniejącego pliku (nazwa wolna, silnik czyta
            # `kategoria`), nie przez kreator kanonicznej paczki.
            id_pliku = self._cb_id_narzedzie.GetStringSelection().strip()
            if not id_pliku:
                self._alert(t("manager.kreator_blad_narzedzia_komplet",
                              kanon=", ".join(
                                  mrk.narzedzia_dla_typu(_PREFIKS_NARZEDZIA[typ]))))
                return
        else:
            id_pliku = self._txt_id.GetValue().strip().lower()
        etykieta     = self._txt_etykieta.GetValue().strip()
        iso_lub_nazwa = self._txt_iso.GetValue().strip()
        jezyk_bazowy = self._cb_jezyk.GetStringSelection() if self._cb_jezyk.IsShown() else "pl"
        opis_efektu  = self._txt_opis_efektu.GetValue().strip()

        # --- Walidacja pól obowiązkowych zależna od typu ---
        if typ == mrs.TYP_JEZYK_BAZOWY:
            # Tu „id” = kod języka (en, de, fr)
            if not _RE_KOD_JEZYKA.match(id_pliku):
                self._alert(t("manager.kreator_blad_kod_jezyka"))
                return
            if not etykieta:
                self._alert(t("manager.kreator_blad_nazwa_jezyka"))
                return
            iso = iso_lub_nazwa or etykieta   # w prompcie użyjemy nazwy
        else:
            # KOLEJNOŚĆ: najpierw ISO, bo dla akcentu nazwa pliku jest z niego
            # WYLICZANA (v19.4) — przy pustym ISO pole ID też jest puste,
            # a komunikat „zła nazwa pliku" kierowałby użytkownika w pole,
            # którego nie da się wypełnić z klawiatury.
            iso = iso_lub_nazwa.lower()
            if typ == mrs.TYP_AKCENT:
                if not _RE_KOD_ISO.match(iso):
                    self._alert(t("manager.kreator_blad_iso"))
                    return
                # Nazwa jest FUNKCJĄ kodu ISO, więc liczymy ją tu ponownie
                # z kanonu, zamiast ufać stanowi widgetu. Dla języka POZA
                # kanonem funkcja zwraca `None` i zostaje to, co wpisał
                # użytkownik — tam kanon nie ma czym rozstrzygnąć.
                id_pliku = jezyki_lingua.plik_akcentu(iso) or id_pliku
            else:
                iso = iso or "pl"    # domyślny dla szyfrów i trybów
            if not _RE_ID_PLIKU.match(id_pliku):
                self._alert(t("manager.kreator_blad_id"))
                return
            if not etykieta:
                self._alert(t("manager.kreator_blad_etykieta"))
                return

        if typ == mrs.TYP_SZYFR_ALGORYTM and not opis_efektu:
            self._alert(t("manager.kreator_blad_opis_efektu"))
            return

        self.wynik = {
            "typ": typ,
            "id": id_pliku,
            "etykieta": etykieta,
            "iso": iso,
            "jezyk_bazowy": jezyk_bazowy,
            "opis_efektu": opis_efektu,
        }
        event.Skip()   # domyślnie zamyka dialog z wx.ID_OK

    def _alert(self, wiadomosc: str) -> None:
        wx.MessageBox(
            wiadomosc,
            t("manager.kreator_alert_tytul"),
            wx.OK | wx.ICON_WARNING,
            self,
        )


# =============================================================================
# Dialog: wynik kreatora (uwagi + prompt do skopiowania)
# =============================================================================
class WynikKreatoraDialog(wx.Dialog):
    """
    Pokazuje wynik akcji „Nowy plik reguł…":

      * status (plik utworzony / pominięto),
      * uwagi dla użytkownika,
      * tekst promptu dla AI (jeśli dostępny) w polu TextCtrl READONLY –
        z przyciskiem „Skopiuj do schowka".

    Wzorzec A11y: pojedynczy dialog z polami TextCtrl (TE_READONLY), bez
    aktualizacji etykiet w locie. NVDA odczyta zawartość po wejściu
    strzałkami, Ctrl+A/Ctrl+C kopiuje ręcznie.
    """

    def __init__(
        self,
        parent: wx.Window,
        *,
        pakiet: dict,
        docelowy_abs: str,
        szablon_zapisany: bool,
    ) -> None:
        super().__init__(
            parent, title=t("manager.wynik_tytul"), size=(700, 560),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._pakiet = pakiet
        self._docelowy_abs = docelowy_abs

        self._build_ui(szablon_zapisany)

    def _build_ui(self, szablon_zapisany: bool) -> None:
        sizer = wx.BoxSizer(wx.VERTICAL)

        # --- Nagłówek statusu ---
        if szablon_zapisany:
            naglowek_txt = t(
                "manager.wynik_sukces_naglowek",
                sciezka_pliku=os.path.relpath(self._docelowy_abs, _ROOT_DIR),
            )
        else:
            naglowek_txt = t("manager.wynik_brak_pliku_naglowek")
        # A11y: bez `name=` ten TextCtrl czytany jest przez NVDA jako gołe
        # „edit" — użytkownik nie wie, czym jest pole. Nazwa wstrzykuje
        # akcesorny label, dzięki któremu czytnik najpierw mówi „Status
        # utworzenia pliku reguł", potem treść.
        naglowek = wx.TextCtrl(
            self, value=naglowek_txt,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.NO_BORDER,
            size=(-1, 60),
            name=t("manager.wynik_naglowek_name"),
        )
        naglowek.SetBackgroundColour(self.GetBackgroundColour())
        sizer.Add(naglowek, flag=wx.ALL | wx.EXPAND, border=12)

        # --- Uwagi z pakietu ---
        uwagi_lbl = wx.StaticText(self, label=t("manager.wynik_lbl_uwagi"))
        font = uwagi_lbl.GetFont()
        font.MakeBold()
        uwagi_lbl.SetFont(font)
        sizer.Add(uwagi_lbl, flag=wx.LEFT | wx.RIGHT, border=12)

        uwagi_txt = wx.TextCtrl(
            self, value=self._pakiet["uwagi"],
            style=wx.TE_MULTILINE | wx.TE_READONLY,
            size=(-1, 110),
            name=t("manager.wynik_uwagi_name"),
        )
        sizer.Add(uwagi_txt, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=12)

        # --- Prompt dla AI (jeśli jest) ---
        if self._pakiet["prompt"]:
            prompt_lbl = wx.StaticText(self, label=t("manager.wynik_lbl_prompt"))
            f2 = prompt_lbl.GetFont()
            f2.MakeBold()
            prompt_lbl.SetFont(f2)
            sizer.Add(prompt_lbl, flag=wx.TOP | wx.LEFT | wx.RIGHT, border=12)

            self._txt_prompt = wx.TextCtrl(
                self, value=self._pakiet["prompt"],
                style=wx.TE_MULTILINE | wx.TE_READONLY,
                name=t("manager.wynik_prompt_name"),
            )
            sizer.Add(self._txt_prompt, proportion=1,
                      flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=12)

            btn_kopiuj = wx.Button(
                self, label=t("manager.wynik_btn_kopiuj"),
                name=t("manager.wynik_btn_kopiuj_name"),
            )
            self.Bind(wx.EVT_BUTTON, self._on_kopiuj, btn_kopiuj)
            sizer.Add(btn_kopiuj, flag=wx.LEFT | wx.TOP | wx.BOTTOM, border=12)
        else:
            self._txt_prompt = None

        # --- Przycisk Zamknij ---
        btn_close = wx.Button(self, wx.ID_CLOSE, label=t("common.btn_zamknij"))
        self.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE), btn_close)
        self.SetEscapeId(wx.ID_CLOSE)
        sizer.Add(btn_close, flag=wx.ALL | wx.ALIGN_RIGHT, border=12)

        self.SetSizer(sizer)

        # Focus: najważniejsze pole – prompt (jeśli jest) lub uwagi.
        if self._txt_prompt is not None:
            self._txt_prompt.SetFocus()
        else:
            uwagi_txt.SetFocus()

    # ------------------------------------------------------------------
    # Handler: kopiowanie promptu do schowka
    # ------------------------------------------------------------------
    def _on_kopiuj(self, _event: wx.Event) -> None:
        if self._txt_prompt is None:
            return
        dane = wx.TextDataObject(self._txt_prompt.GetValue())
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(dane)
                wx.TheClipboard.Flush()
                wx.MessageBox(
                    t("manager.wynik_skopiowano_tresc"),
                    t("manager.wynik_skopiowano_tytul"),
                    wx.OK | wx.ICON_INFORMATION,
                    self,
                )
            finally:
                wx.TheClipboard.Close()
        else:
            wx.MessageBox(
                t("manager.wynik_schowek_nieudany_tresc"),
                t("manager.wynik_schowek_nieudany_tytul"),
                wx.OK | wx.ICON_WARNING,
                self,
            )
