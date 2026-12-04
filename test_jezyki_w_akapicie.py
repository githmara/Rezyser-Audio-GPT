"""
test_jezyki_w_akapicie.py - kilka jezykow WEWNATRZ akapitu (v19.21).

Wycinki slajdow z prezentacji prawniczej ("organy pojednawcze -
примирительного характера; mediacja") dawaly caly akapit pod jednym
jezykiem, wiec polowa tekstu szla regulami drugiego jezyka. Od 19.21
granica PISMA dzieli akapit zawsze, a w obrebie jednego pisma lingua
przelacza jezyk dopiero od PROG_SLOW_ZMIANY_JEZYKA slow (wzor: dodatek NVDA
Enhanced Language Detection). Testy mierza:
  * PODZIAL - granice pism, prog slow, neutralnosc lacinkowego szumu,
  * SKUTEK - oczyszczenie zachowuje spacje na granicach i daje <span lang>,
    akcent ma jeden jezyk glosu, zapis .docx robi z wtretu bieg z w:lang,
  * KONTRAKT - "wymus jezyk" niczego nie dzieli (odwracalny szyfr).

Uruchom:  .venv/Scripts/python -m pytest test_jezyki_w_akapicie.py -q
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import core_poliglota as cp

KORZEN = Path(__file__).parent

pytestmark = pytest.mark.skipif(cp._zbuduj_detektor_lingua() is None,
                                reason="lingua niedostepna")


def _kody(akapit, lacinka="pl"):
    stan = {"lacinka": lacinka}
    kawalki = cp._kawalki_jezykow(akapit, stan)
    assert "".join(t for _, t in kawalki) == akapit      # pokrycie bez reszty
    return [k for k, _ in kawalki], kawalki


def test_granica_pisma_dzieli_zawsze():
    kody, kawalki = _kody("2. organy pojednawcze — примирительного характера; mediacja")
    assert kody == ["pl", "ru", "pl"]
    assert kawalki[2][1].strip() == "mediacja"


def test_krotka_lacinka_wsrod_cyrylicy_dostaje_jezyk_dokumentu():
    assert _kody("Оправданный - uniewinniony")[0] == ["ru", "pl"]
    assert _kody("Оправданный - uniewinniony", lacinka="fi")[0] == ["ru", "fi"]


def test_lacinkowy_szum_jest_neutralny():
    for akapit in ("Закон РФ от 26.06.1992 N 3132-1 о статусе судей",
                   "ГЛАВА III. ОБЩИЕ ПОЛОЖЕНИЯ",
                   "КОМИССИЯ (ICC RUSSIA) http://www.iccwbo.ru"):
        assert _kody(akapit)[0] == ["ru"], akapit


def test_odcinek_ponizej_progu_nie_przelacza():
    tekst = ("Międzynarodowa Izba Handlowa (International Chamber of Commerce - ICC) "
             "jest organizacją reprezentującą interesy światowego biznesu")
    assert _kody(tekst)[0] == ["pl"]
    assert _kody("opuść (alt+q) przycisk")[0] == ["pl"]


def test_zdanie_innego_jezyka_tego_samego_pisma_przelacza():
    tekst = ("Ala ma kota, a kot ma Alę i razem wychodzą. "
             "The quick brown fox jumps over the lazy dog. "
             "A potem znowu wracamy do polskiego tekstu.")
    kody, kawalki = _kody(tekst)
    assert kody == ["pl", "en", "pl"]
    assert "quick brown fox" in kawalki[1][1]


def test_lacinka_dokumentu_aktualizuje_sie_na_pewnym_odcinku():
    stan = {"lacinka": "pl"}
    cp._kawalki_jezykow("Hyvää huomenta kaikille, tänään puhumme laista.", stan)
    assert stan["lacinka"] == "fi"


def test_oczyszczenie_zachowuje_spacje_i_daje_span():
    opcje = {}
    wynik = cp.przetworz("определение ochrona prawna существенно шире российского понимания",
                         "Rezyser", "pl", "oczyszczenie", opcje)
    assert 'определение <span lang="pl">ochrona prawna</span> существенно' in wynik
    tekstowe = [s for s in opcje["_segmenty_wynikowe"] if s[2]]
    assert [s[0] for s in tekstowe] == ["ru"]            # jeden akapit, glos glowny


def test_akcent_ma_jeden_jezyk_glosu():
    opcje = {}
    wynik = cp.przetworz("organy pojednawcze — примирительного характера; mediacja",
                         "Rezyser", "pl", "angielski", opcje)
    assert "<span" not in wynik
    assert {s[0] for s in opcje["_segmenty_wynikowe"] if s[2]} == {"en"}
    assert not any(0x400 <= ord(z) <= 0x4FF for z in wynik)     # zero cyrylicy


def test_wymus_jezyk_nie_dzieli():
    opcje = {"wymus_jezyk": "pl"}
    cp.przetworz("organy pojednawcze — примирительного характера; mediacja",
                 "Rezyser", "pl", "oczyszczenie", opcje)
    tekstowe = [s for s in opcje["_segmenty_wynikowe"] if s[2]]
    assert len(tekstowe) == 1 and tekstowe[0][0] == "pl"
    assert "<span" not in tekstowe[0][1]


def test_zapis_docx_robi_z_wtretu_bieg(tmp_path):
    import docx
    from docx.oxml.ns import qn
    zrodlo = "определение ochrona prawna существенно шире российского понимания"
    opcje = {}
    wynik = cp.przetworz(zrodlo, "Rezyser", "pl", "oczyszczenie", opcje)
    sciezka = cp.zapisz_wynik(wynik, str(tmp_path), "w", ".docx", "pl", "Rezyser",
                              cp.wariant_po_id("Rezyser", "pl", "oczyszczenie"), zrodlo,
                              segmenty_wynikowe=opcje["_segmenty_wynikowe"])
    akapit = docx.Document(sciezka).paragraphs[0]
    assert "<span" not in akapit.text
    biegi = [(r.text, r._r.find(qn("w:rPr") + "/" + qn("w:lang")).get(qn("w:val")))
             for r in akapit.runs]
    assert ("ochrona prawna", "pl") in biegi
    assert {kod for _, kod in biegi} == {"ru", "pl"}


def test_tytul_html_bez_spanow():
    # 19.22.1: tytul pliku "Свид. о закл. брака_zmienione" dostawal
    # <span lang="pl">, ktory przegladarka pokazywala doslownie w tytule okna.
    html = ('<!DOCTYPE html>\n<html lang="ru"><head><meta charset="utf-8"/>'
            "<title>Свид. о закл. брака_zmienione</title></head>"
            "<body><p>определение ochrona prawna существенно шире российского "
            "понимания</p></body></html>")
    wynik = cp.przetworz(html, "Rezyser", "pl", "oczyszczenie", {})
    tytul = wynik[wynik.index("<title>"):wynik.index("</title>")]
    assert "<span" not in tytul and "zmienione" in tytul
    assert '<span lang="pl">ochrona prawna</span>' in wynik    # tresc dalej dzielona


def test_niedomkniety_title_w_tekscie_nie_wylacza_podzialu():
    # Audyt 19.22.1 F1: doslowne "<title>" w .txt/.md bez </title>.
    tekst = ("Uzyj znacznika <title> w naglowku.\n\n"
             "определение ochrona prawna существенно шире российского понимания")
    wynik = cp.przetworz(tekst, "Rezyser", "pl", "oczyszczenie", {})
    assert '<span lang="pl">ochrona prawna</span>' in wynik


def test_oczyszczenie_bez_zmian_nie_rusza_tekstu():
    # 19.23: odczyt skanu po "oczyszczeniu" tracil podpisy rubryk w nawiasach
    # (czyszczenie TTS usuwa didaskalia) i zamienial liczby na slowa.
    zrodlo = ("(фамилия): Шубина *\n\n"
              "(дата рождения): 30 января 1967 г. — Urząd Stanu Cywilnego w Krakowie, akt nr 1234/2019\n\n"
              "określenie prawne... #tag")
    opcje = {}
    wynik = cp.przetworz(zrodlo, "Rezyser", "pl", "oczyszczenie_bez_zmian", opcje)
    bez_spanow = cp.re.sub(r"</?span[^>]*>", "", wynik)
    assert bez_spanow == zrodlo                             # ani znaku zmiany
    # akapit mieszany: dluzszy odcinek wyznacza glos akapitu, krotszy dostaje span
    assert '<span lang="ru">(дата рождения): 30 января 1967 г. —</span>' in wynik
    tekstowe = [s for s in opcje["_segmenty_wynikowe"] if s[2]]
    assert [s[0] for s in tekstowe] == ["ru", "pl", "pl"]


def test_oczyszczenie_bez_zmian_html_zostaje_nietkniety():
    html = ('<!DOCTYPE html>\n<html lang="ru"><head><meta charset="utf-8"/>'
            "<title>Свид. о закл. брака_zmienione</title></head>"
            "<body><p>(фамилия): Шубина</p>"
            "<p>określenie (podpis): 12 stron</p></body></html>")
    wynik = cp.przetworz(html, "Rezyser", "pl", "oczyszczenie_bez_zmian", {})
    assert "<p>(фамилия): Шубина</p>" in wynik
    assert "określenie (podpis): 12 stron" in wynik
    tytul = wynik[wynik.index("<title>"):wynik.index("</title>")]
    assert "<span" not in tytul


@pytest.mark.parametrize("wariant, prefiks", [
    ("oczyszczenie_bez_zmian", "oznaczony_"),
    ("oczyszczenie", "oczyszczony_"),
    ("oczyszczenie_bez_liczb", "oczyszczony_"),
])
def test_nazwa_pliku_wariantu_oczyszczenia(wariant, prefiks):
    assert cp.sufiks_nazwy_pliku("Rezyser", "pl", wariant, "skan") == prefiks + "skan"


@pytest.mark.parametrize("encja", ["&nbsp;", "&amp;", "&#160;", "&#x2014;"])
def test_granica_jezykow_nie_tnie_encji(encja):
    # Audyt 19.23 A1: "Шубина&</span>nbsp;" - czytnik dostawal doslowne "nbsp;".
    html = ('<html lang="ru"><body><p>фамилия Шубина' + encja +
            "określenie prawne słowa i więcej tekstu</p></body></html>")
    for wariant in ("oczyszczenie_bez_zmian", "oczyszczenie"):
        wynik = cp.przetworz(html, "Rezyser", "pl", wariant, {})
        assert encja in wynik, wariant                      # w calosci, bez spanu w srodku
        assert '<span lang="ru">фамилия Шубина' in wynik, wariant


@pytest.mark.parametrize("wariant", ["rosyjski", "angielski", "oczyszczenie"])
def test_przeksztalcenia_nie_ruszaja_encji(wariant):
    # Audyt 19.23: cyrylizacja dawala "&нбсп;", normalizacja "&#sto szescdziesiat;".
    html = ('<html lang="pl"><body><p>To jest zdanie&nbsp;polskie &amp; drugie'
            "&#160;słowo i&#x2014;trzecie</p></body></html>")
    wynik = cp.przetworz(html, "Rezyser", "pl", wariant, {})
    for encja in ("&nbsp;", "&amp;", "&#160;", "&#x2014;"):
        assert encja in wynik, (wariant, encja)
    assert not any(0xF0000 <= ord(z) for z in wynik)       # zastepniki wrocily


def test_samozamykajacy_title_svg_nie_wylacza_podzialu():
    # Audyt 19.23 A6: <title /> w inline SVG otwieral tryb tytulu.
    html = ('<html lang="ru"><head><title>Dok</title></head><body>'
            '<svg><title /></svg>'
            "<p>определение ochrona prawna существенно шире российского понимания</p>"
            "<svg><title>opis</title></svg></body></html>")
    wynik = cp.przetworz(html, "Rezyser", "pl", "oczyszczenie_bez_zmian", {})
    assert '<span lang="pl">ochrona prawna</span>' in wynik


def test_tytul_z_txt_bez_spanow(tmp_path):
    # Audyt 19.23 A2: zapis .txt -> .html bral pierwsza linie wyniku ze spanami.
    zrodlo = ("Свидетельство о браке – Akt małżeństwa nr 12 wydany w Krakowie\n\n"
              "фамилия Шубина")
    opcje = {}
    wynik = cp.przetworz(zrodlo, "Rezyser", "pl", "oczyszczenie_bez_zmian", opcje)
    assert "<span" in wynik.split("\n")[0]
    sciezka = cp.zapisz_wynik(wynik, str(tmp_path), "w", ".txt", "pl", "Rezyser",
                              cp.wariant_po_id("Rezyser", "pl", "oczyszczenie_bez_zmian"),
                              zrodlo, segmenty_wynikowe=opcje["_segmenty_wynikowe"])
    tresc = open(sciezka, encoding="utf-8").read()
    tytul = tresc[tresc.index("<title>") + 7:tresc.index("</title>")]
    assert "<" not in tytul and "Akt małżeństwa nr 12" in tytul


def test_bez_zmian_stoi_nad_akcentami_w_kazdej_paczce():
    # Audyt 19.23 A5: kolejnosc 30 kolidowala z akcentem fonetycznym.
    import yaml
    for paczka in (KORZEN / "dictionaries").iterdir():
        akcenty = paczka / "akcenty"
        if not (akcenty / "oczyszczenie_bez_zmian.yaml").exists():
            continue
        cfg = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in akcenty.glob("*.yaml")]
        nasz = next(c["kolejnosc"] for c in cfg if c["id"] == "oczyszczenie_bez_zmian")
        fonetyczne = [c["kolejnosc"] for c in cfg if c.get("kategoria") == "akcent"]
        assert fonetyczne and nasz < min(fonetyczne), paczka.name


def test_seria_z_liczba_rzymska_ma_jezyk_cyrylicy():
    # 19.23 (test uzytkownika): "II-МЮ № 889700" po polskim opisie podpisu
    # dostawal lang="pl" - remis 2:2 liter rozstrzygalo "II".
    html = ('<html lang="ru"><body><p>Руководитель органа <em>[podpis: nieczytelny '
            "podpis odręczny]</em> Н.Е.Асташкина</p>\n<p>II-МЮ № 889700</p></body></html>")
    opcje = {}
    cp.przetworz(html, "Rezyser", "pl", "oczyszczenie_bez_zmian", opcje)
    seria = [s for s in opcje["_segmenty_wynikowe"] if "889700" in s[1]]
    assert seria and seria[0][0] == "ru"
    assert cp._jezyk_cyrylicy_wdrozony("Rozdział IV") is None      # lacinka zostaje lacinka
    # Audyt 19.23: tylko POPRAWNE liczby rzymskie - skroty z liter IVXLCDM
    # (DVD, LCD, MIDI, XML, CIVIL) to lacinka i nie oddaja akapitu cyrylicy.
    assert cp._jezyk_cyrylicy_wdrozony("DVD LCD MIDI XML монитор") is None
    assert cp._jezyk_cyrylicy_wdrozony("XIV-СН № 12") == "ru"


def test_kawalki_spanow_linia_w_calosci_w_spanie():
    assert cp._kawalki_spanow('  <span lang="pl">sąd</span> ') == [("pl", "  sąd ")]
    assert cp._kawalki_spanow("bez znacznikow") is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
