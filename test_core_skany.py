"""
test_core_skany.py — odczyt stron-skanów PDF modelem z obrazem (v19.14).

Kontrakty `core_skany`, których nie sprawdza żadna bramka danych:
  A. cięcie: jednostronicowy PDF z właściwej strony, bez Pillow;
  B. strona: odmowa / pusta odpowiedź / urwanie / błąd strony mają STATUS
     i powód (zero ciszy), płot ``` zdjęty, znaczniki policzone; błąd
     krytyczny (limit, klucz, nieznany model) leci wyżej;
  C. seria: strony PO KOLEI z kontekstem poprzedniej (warstwa tekstu albo
     odczytany skan, nigdy strona nieodczytana); błąd krytyczny i anulowanie
     dają wynik KAŻDEJ strony z powodem;
  D. scalanie: kolejność stron, akapit pochodzenia, tekst ze skanu
     escapowany PRZED renderem (wejście niezaufane — `<script>` z obrazu nie
     może trafić do pliku), znaczniki podmienione PO renderze (nie stają się
     linkami), nieznany token zostaje dosłownie;
  E. każdy token z `ZNACZNIKI` ma klucz w `ui.yaml` paczki `pl`;
  F. strona „obraz cyfrowy” (slajd, zrzut; 19.19) rozpoznana po sygnaturze
     obrazu i czytana `SYSTEM_CYFROWA`, skan — `SYSTEM_SKANY`;
  G. wysoka strona bez warstwy tekstu (19.19) idzie w pasach o proporcjach A4
     z zakładką; każdy pas dostaje koniec poprzedniego, pas nieodczytany nie
     kasuje odczytanych, a koszt w dialogu liczy każdy pas.
  H. adnotacje tłumacza (19.22): prompt dostaje język UI, `[[NOTE: …]]` i znacznik
     z opisem → kursywa w nawiasie z `lang` UI, opis przez niezaufany render,
     liczony z zagnieżdżonymi, wycięty z tekstu do detekcji języka.

Mock modelu, zero wywołań API.

Uruchom:  .venv/Scripts/python -m pytest test_core_skany.py -q
Albo jako skrypt (deleguje do pytesta): .venv/Scripts/python test_core_skany.py
"""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))

import core_llm as cl
import core_skany as cs
from test_core_pdf import _zbuduj_pdf


@pytest.fixture(autouse=True)
def _t_jawne(monkeypatch):
    """`t` zwraca klucz i parametry — test widzi, CO wstawiono, bez paczki językowej."""
    def t(klucz, **kw):
        return klucz + "".join(f"|{k}={v}" for k, v in sorted(kw.items()))
    monkeypatch.setattr(cs, "t", t)


def _model(monkeypatch, odpowiedzi):
    """Podmienia wywołanie modelu; zwraca listę kwargów kolejnych wywołań."""
    wyslane = []

    def wywolaj(klient, **kw):
        wyslane.append(kw)
        nastepna = odpowiedzi.pop(0)
        if isinstance(nastepna, Exception):
            raise nastepna
        return nastepna

    monkeypatch.setattr(cl, "wywolaj_llm_z_pdf", wywolaj)
    monkeypatch.setattr(cs, "wytnij_strone", lambda _s, n: f"PDF{n}".encode())
    return wyslane


KLIENT = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None)


# --------------------------------------------------------------------- A ---

def test_wytnij_strone_daje_jedna_wlasciwa_strone(tmp_path):
    import pypdfium2 as pdfium
    p = tmp_path / "trzy.pdf"
    _zbuduj_pdf(p, [[(f"Strona {i}.", 72, 700)] for i in (1, 2, 3)])
    dane = cs.wytnij_strone(str(p), 2)
    pdf = pdfium.PdfDocument(dane)
    try:
        assert len(pdf) == 1
        assert pdf[0].get_textpage().get_text_range().strip() == "Strona 2."
    finally:
        pdf.close()


# --------------------------------------------------------------------- B ---

def test_strona_ok_bez_plotu_ze_znacznikami(monkeypatch):
    wyslane = _model(monkeypatch, [(
        "```markdown\n**Imię:** [[ILLEGIBLE]]\n**Kod:** [[EMPTY]]\n[[ILLEGIBLE]]\n```",
        "end_turn")])
    w = cs.odczytaj_strone(KLIENT, b"PDF", 2, kontekst="koniec strony 1")
    assert w.status == cs.STATUS_OK
    assert w.markdown.startswith("**Imię:**") and "```" not in w.markdown
    assert w.znaczniki == {"ILLEGIBLE": 2, "EMPTY": 1}
    kw = wyslane[0]
    assert kw["system"] == cs._system_z_jezykiem(cs.SYSTEM_SKANY)
    assert kw["tekst_po"] == cs.INSTRUKCJA
    assert kw["tekst_przed"] == "<previous_page>\nkoniec strony 1\n</previous_page>"
    assert kw["model"] == cs.MODEL_SKANY and kw["pdf"] == b"PDF"


def test_instrukcja_nie_podaje_numeru_strony():
    # „Transcribe page 2." przy PDF-ie po cięciu (1 strona) dawało wstęp
    # „nie ma strony 2" w wyniku czytanym na głos (zmierzone 2026-10-16).
    assert not any(z.isdigit() for z in cs.INSTRUKCJA)


def test_kontekst_przyciety_do_konca_poprzedniej(monkeypatch):
    wyslane = _model(monkeypatch, [("x", "end_turn")])
    cs.odczytaj_strone(KLIENT, b"PDF", 2, kontekst="a" * 5000 + "KONIEC")
    przed = wyslane[0]["tekst_przed"]
    assert przed.endswith("KONIEC\n</previous_page>")
    assert len(przed) < cs.KONTEKST_ZNAKI + 50


def test_bez_kontekstu_bez_bloku(monkeypatch):
    wyslane = _model(monkeypatch, [("x", "end_turn")])
    cs.odczytaj_strone(KLIENT, b"PDF", 1, kontekst="  \n")
    assert wyslane[0]["tekst_przed"] == ""


@pytest.mark.parametrize("odpowiedz, status, powod", [
    (("", cl.STOP_ODRZUCENIE), cs.STATUS_ODMOWA, "poliglota.skan_powod_odmowa"),
    ((" \n ", "end_turn"), cs.STATUS_BLAD, "poliglota.skan_powod_pusta"),
    (cl.BladTimeoutLLM("timeout"), cs.STATUS_BLAD, "poliglota.skan_powod_blad"),
])
def test_strona_nieodczytana_ma_status_i_powod(monkeypatch, odpowiedz, status, powod):
    _model(monkeypatch, [odpowiedz])
    w = cs.odczytaj_strone(KLIENT, b"PDF", 4)
    assert (w.status, w.powod, w.markdown) == (status, powod, "")


def test_surowy_wyjatek_tylko_w_szczegole_nie_w_powodzie(monkeypatch):
    # Angielski JSON błędu SDK z `request_id` trafiał do treści dokumentu,
    # którą syntezator czyta na głos (audyt 19.14).
    _model(monkeypatch, [cl.BladTimeoutLLM('{"error": {"request_id": "req_X"}}')])
    w = cs.odczytaj_strone(KLIENT, b"PDF", 4)
    assert "req_X" not in w.powod and "req_X" in w.szczegol
    assert w.szczegol.startswith("BladTimeoutLLM: ")


def test_urwana_strona_zachowuje_odczytana_czesc(monkeypatch):
    _model(monkeypatch, [("# Tytuł\n\nPoczątek", "max_tokens")])
    w = cs.odczytaj_strone(KLIENT, b"PDF", 4)
    assert w.status == cs.STATUS_UCIETA and w.markdown == "# Tytuł\n\nPoczątek"


@pytest.mark.parametrize("blad", [
    cl.BladLimituLLM("429"),
    cl.BladModeluLLM("claude-x", cl.PROVIDER_OPENROUTER),
    cl.BladFunkcjiNiedostepnej("pdf", cl.PROVIDER_OPENAI_COMPAT),
])
def test_blad_krytyczny_leci_wyzej(monkeypatch, blad):
    _model(monkeypatch, [blad])
    with pytest.raises(type(blad)):
        cs.odczytaj_strone(KLIENT, b"PDF", 4)


# --------------------------------------------------------------------- C ---

AKAPITY = [["Strona pierwsza."], [], [], ["Strona czwarta."], []]


def test_seria_kontekst_z_tekstu_albo_poprzedniego_skanu(monkeypatch):
    wyslane = _model(monkeypatch, [("SKAN 2", "end_turn"), ("SKAN 3", "end_turn"),
                                   ("SKAN 5", "end_turn")])
    postep = []
    wyniki, blad = cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3, 5],
                                      postep=lambda *a: postep.append(a))
    assert blad is None and [w.numer for w in wyniki] == [2, 3, 5]
    konteksty = [kw["tekst_przed"] for kw in wyslane]
    assert "Strona pierwsza." in konteksty[0]
    assert "SKAN 2" in konteksty[1]
    assert "Strona czwarta." in konteksty[2]
    assert [kw["pdf"] for kw in wyslane] == [b"PDF2", b"PDF3", b"PDF5"]
    assert postep == [(0, 3, 2), (1, 3, 3), (2, 3, 5)]


def test_strona_nieodczytana_nie_jest_kontekstem(monkeypatch):
    wyslane = _model(monkeypatch, [("", cl.STOP_ODRZUCENIE), ("SKAN 3", "end_turn")])
    cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3])
    assert wyslane[1]["tekst_przed"] == ""


def test_blad_krytyczny_daje_powod_kazdej_pozostalej_stronie(monkeypatch):
    limit = cl.BladLimituLLM("brak kredytów")
    _model(monkeypatch, [("SKAN 2", "end_turn"), limit])
    wyniki, blad = cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3, 5])
    assert blad is limit
    assert [(w.numer, w.status) for w in wyniki] == [
        (2, cs.STATUS_OK), (3, cs.STATUS_BLAD), (5, cs.STATUS_BLAD)]
    assert wyniki[2].powod == "poliglota.skan_powod_blad"
    assert wyniki[2].szczegol == "BladLimituLLM: brak kredytów"


def test_anuluj_w_trakcie_strony_nie_wysyla_nastepnej(monkeypatch):
    # Audyt 19.14 [WYSOKA]: „Anuluj" w trakcie strony 2 przepuszczało stronę 3
    # do zewnętrznej usługi — płatnie i z danymi osobowymi po cofnięciu zgody.
    anulowane = []
    wyslane = []

    def wywolaj(klient, **kw):
        wyslane.append(kw["pdf"])
        anulowane.append(True)          # użytkownik klika „Anuluj" w trakcie
        return "SKAN", "end_turn"

    monkeypatch.setattr(cl, "wywolaj_llm_z_pdf", wywolaj)
    monkeypatch.setattr(cs, "wytnij_strone", lambda _s, n: f"PDF{n}".encode())
    wyniki, blad = cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3, 5],
                                      przerwij=lambda: bool(anulowane))
    assert blad is None
    assert [(w.numer, w.status, w.powod) for w in wyniki] == [
        (2, cs.STATUS_OK, ""),
        (3, cs.STATUS_BLAD, "poliglota.skan_powod_anulowano"),
        (5, cs.STATUS_BLAD, "poliglota.skan_powod_anulowano")]
    assert wyslane == [b"PDF2"]


def _pdf_z_obrazem(szer_pt, wys_pt, szer_px, wys_px, filtr="FlateDecode"):
    """Jednostronicowy PDF z JEDNYM obrazem na całą stronę (szary, `szer_px`×`wys_px`)."""
    import zlib
    piksele = bytes(szer_px * wys_px)
    dane = zlib.compress(piksele) if filtr == "FlateDecode" else piksele
    tresc = b"q %d 0 0 %d 0 0 cm /Im0 Do Q" % (szer_pt, wys_pt)
    obiekty = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
        b"/Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>" % (szer_pt, wys_pt),
        b"<< /Length %d >>\nstream\n" % len(tresc) + tresc + b"\nendstream",
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Filter /%s /Length %d >>\nstream\n"
        % (szer_px, wys_px, filtr.encode(), len(dane)) + dane + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsety = []
    for i, obj in enumerate(obiekty, 1):
        offsety.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(obiekty) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsety)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(obiekty) + 1, xref)
    return bytes(out)


def test_strona_cyfrowa_po_sygnaturze_obrazu(tmp_path):
    # 19.19 (sonda 2026-11-13): slajd = obraz 72 dpi (piksele = punkty strony),
    # bezstratny; skan ma wyższą rozdzielczość albo JPEG.
    assert cs.strona_cyfrowa(_pdf_z_obrazem(160, 90, 160, 90))           # slajd 16:9
    assert not cs.strona_cyfrowa(_pdf_z_obrazem(72, 100, 200, 278))      # skan ~200 dpi
    assert not cs.strona_cyfrowa(_pdf_z_obrazem(160, 90, 160, 90, filtr="DCTDecode"))
    p = tmp_path / "tekst.pdf"
    _zbuduj_pdf(p, [[("Strona z tekstem.", 72, 700)]])
    assert not cs.strona_cyfrowa(p.read_bytes())
    assert not cs.strona_cyfrowa(b"to nie jest PDF")


def test_strona_cyfrowa_dostaje_osobny_prompt(monkeypatch):
    wyslane = _model(monkeypatch, [("SLAJD", "end_turn"), ("SKAN", "end_turn")])
    monkeypatch.setattr(cs, "strona_cyfrowa", lambda pdf: pdf == b"PDF2")
    cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3])
    assert [kw["system"] for kw in wyslane] == [cs.SYSTEM_CYFROWA,
                                                cs._system_z_jezykiem(cs.SYSTEM_SKANY)]
    # Wspólne reguły: zakaz zgadywania i znaczniki z `ZNACZNIKI` (klucze ui.yaml).
    assert "NEVER guess" in cs.SYSTEM_CYFROWA
    uzyte = set(cs._RE_ZNACZNIK.findall(cs.SYSTEM_CYFROWA))
    assert uzyte <= set(cs.ZNACZNIKI)


def test_zla_strona_przy_cieciu_nie_kasuje_odczytanych(monkeypatch):
    # Audyt 19.14: wyjątek `wytnij_strone` w środku serii wywracał cały
    # (opłacony) odczyt — zostawał sam tekst warstwy.
    _model(monkeypatch, [("SKAN 2", "end_turn"), ("SKAN 5", "end_turn")])

    def tnij(_s, n):
        if n == 3:
            raise OSError("damaged page")
        return f"PDF{n}".encode()

    monkeypatch.setattr(cs, "wytnij_strone", tnij)
    wyniki, blad = cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3, 5])
    assert blad is None
    assert [(w.numer, w.status) for w in wyniki] == [
        (2, cs.STATUS_OK), (3, cs.STATUS_BLAD), (5, cs.STATUS_OK)]
    assert wyniki[1].szczegol == "OSError: damaged page"


def test_kontekst_przez_strone_doklejona_do_wczesniejszej(monkeypatch):
    # Strona 2 jest pusta, bo jej tekst doklejono do akapitu strony 1 —
    # skan na stronie 3 ma dostać koniec tego akapitu, nie pustkę.
    wyslane = _model(monkeypatch, [("SKAN 3", "end_turn")])
    cs.odczytaj_strony(KLIENT, "x.pdf", [["Zdanie przez dwie strony."], [], []], [3])
    assert "Zdanie przez dwie strony." in wyslane[0]["tekst_przed"]


def test_kontekst_nie_przechodzi_przez_nieodczytany_skan():
    assert cs._kontekst(3, [["Tekst."], [], []], {2, 3}, {}) == ""


def test_tekst_tresci_bez_pochodzenia_i_znacznikow():
    wyniki = [cs.WynikStrony(2, cs.STATUS_OK, "Name: [[ILLEGIBLE]] Smith"),
              cs.WynikStrony(3, cs.STATUS_ODMOWA, powod="r")]
    tekst = cs.tekst_tresci([["Intro."], [], [], ["End."]], wyniki)
    assert tekst == "Intro.\n\nName:   Smith\n\nEnd."


def test_zakresy_stron():
    assert cs.zakresy([2, 3, 4, 5, 9, 11, 12]) == "2–5, 9, 11–12"
    assert cs.zakresy([7]) == "7" and cs.zakresy([]) == ""


@pytest.mark.parametrize("plot", ["```", "~~~"])
def test_plot_obu_rodzajow_zdjety(plot):
    assert cs._zdejmij_plot(f"{plot}markdown\n# A\n{plot}") == "# A"


# --------------------------------------------------------------------- D ---

def _body(dokument):
    return dokument.split("<body>\n", 1)[1].split("\n</body>", 1)[0]


def test_scal_kolejnosc_stron_i_pochodzenie():
    wyniki = [cs.WynikStrony(2, cs.STATUS_OK, "## Akt\n\n**Imię:** Jan")]
    html = cs.scal([["Wstęp."], [], ["Koniec."]], wyniki, "pl", "doc")
    body = _body(html)
    assert body.index("Wstęp.") < body.index("skan_pochodzenie|numer_strony=2") \
        < body.index("<h2>Akt</h2>") < body.index("Koniec.")
    assert "<strong>Imię:</strong> Jan" in body
    assert "<title>doc</title>" in html and '<html lang="pl">' in html


def test_scal_escapuje_html_ze_skanu_i_z_warstwy_tekstu():
    wyniki = [cs.WynikStrony(1, cs.STATUS_OK,
                             "<script>alert(1)</script> & <b>x</b>\n\nP<RUS<<JAN<<<")]
    body = _body(cs.scal([[], ["a < b & c"]], wyniki, "pl", "doc"))
    assert "<script" not in body and "<b>" not in body
    assert "<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;x&lt;/b&gt;</p>" in body
    assert "P&lt;RUS&lt;&lt;JAN" in body
    assert "<p>a &lt; b &amp; c</p>" in body


def test_scal_zdejmuje_markdownowy_escape_modelu():
    # Model pisze `\<script>` — bez zdjęcia w wyniku zostawał czytany `\`.
    wyniki = [cs.WynikStrony(1, cs.STATUS_OK, "\\<script>x\\</script> \\& Co")]
    body = _body(cs.scal([[]], wyniki, "pl", "doc"))
    assert "<p>&lt;script&gt;x&lt;/script&gt; &amp; Co</p>" in body


def test_scal_bez_linkow_obrazow_i_podwojnego_escape():
    # Audyt 19.14: `[x](javascript:…)` dawał działający `<a href>`, `![](…)`
    # zdalny `<img>`, a kod dostawał `&amp;amp;` (czytane na głos „amp").
    wyniki = [cs.WynikStrony(1, cs.STATUS_OK,
                             "[x](javascript:alert(1)) ![o](http://evil/x.png) <http://e>\n\n"
                             "[r][1]\n\n[1]: javascript:y\n\n"
                             "Kod `a & <b>` i &amp; encja\n\n    wciety & <i>")]
    body = _body(cs.scal([[]], wyniki, "pl", "doc"))
    assert "<a " not in body and "<img" not in body and "href" not in body
    assert "[x](javascript:alert(1))" in body and "[1]: javascript:y" in body
    assert "&amp;amp;" not in body and "&amp;lt;" not in body
    assert "<code>a &amp; &lt;b&gt;</code>" in body
    assert "wciety &amp; &lt;i&gt;" in body


def test_sentinele_w_tekscie_modelu_nie_udaja_znacznika():
    tekst = chr(0xE000) + "FOO" + chr(0xE001) + " [[ILLEGIBLE]]"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, tekst)], "pl", "doc"))
    assert "skan_znacznik_foo" not in body
    assert 'FOO <em lang="pl">poliglota.skan_znacznik_illegible</em>' in body


def test_scal_znaczniki_po_renderze_nie_staja_sie_linkami():
    wyniki = [cs.WynikStrony(1, cs.STATUS_OK,
                             "**Nr:** [[ILLEGIBLE]](http://x)\n\n[[SIGNATURE]] [[NIEZNANY]]")]
    body = _body(cs.scal([[]], wyniki, "pl", "doc"))
    assert "<a " not in body
    # Znacznik w języku UI (19.22: `<em lang>`, głos czytnika UI w akapicie obcym).
    assert '<em lang="pl">poliglota.skan_znacznik_illegible</em>(http://x)' in body
    assert '<em lang="pl">poliglota.skan_znacznik_signature</em> [[NIEZNANY]]' in body
    assert chr(0xE000) not in body and chr(0xE001) not in body


def test_scal_strona_nieodczytana_i_urwana_sa_jawne():
    wyniki = [cs.WynikStrony(1, cs.STATUS_BLAD, powod="Timeout <x>"),
              cs.WynikStrony(2, cs.STATUS_UCIETA, "Początek")]
    body = _body(cs.scal([[], []], wyniki, "pl", "doc"))
    assert "skan_nieodczytana|numer_strony=1|powod=Timeout &lt;x&gt;" in body
    assert body.index("Początek") < body.index("skan_ucieta|numer_strony=2")


# --------------------------------------------------------------------- E ---

PACZKI = sorted(p.name for p in (Path(__file__).parent / "dictionaries").iterdir()
                if (p / "gui" / "ui.yaml").is_file())


@pytest.mark.parametrize("kod", PACZKI)
def test_komunikaty_19_15_cytuja_prawdziwe_etykiety_paczki(kod):
    # Przegląd 19.15 złapał to w 8 paczkach naraz: brat zostawił polską
    # nazwę modułu „Poliglota” (en ma „Polyglot”), a `is` znów napisał pole
    # „Vinnslutungumál”, choć etykieta to „Vinnslumál” (ta sama pomyłka co
    # w 19.1). Cytat kontrolki ma pochodzić z klucza tej kontrolki w TEJ paczce.
    import re
    ui = yaml.safe_load((Path(__file__).parent / "dictionaries" / kod / "gui" / "ui.yaml")
                        .read_text(encoding="utf-8"))
    p, k = ui["poliglota"], ui["konwerter"]
    przycisk = p["skan_zgoda_btn_nie"].replace("&", "")
    pole = re.split(r"[(:]", p["lbl_jezyk_pipeline"])[0].strip()
    modul = ui["main"]["menu"]["poliglota"].split("\t")[0].replace("&", "")
    assert przycisk in p["skan_zgoda_tresc_znieksztalcone"], przycisk
    assert pole in p["jezyk_niewykryty_znieksztalcone"], pole
    assert modul in k["pdf_znieksztalcone_tresc"], modul


@pytest.mark.parametrize("kod", PACZKI)
def test_kazdy_znacznik_ma_klucz_w_ui_kazdej_paczki(kod):
    # Brak klucza nie wywraca odczytu, tylko wstawia `[poliglota.skan_…]`
    # w wynik czytany na głos — tego nie złapie żadna inna bramka.
    ui = yaml.safe_load((Path(__file__).parent / "dictionaries" / kod / "gui" / "ui.yaml")
                        .read_text(encoding="utf-8"))["poliglota"]
    brak = [z for z in cs.ZNACZNIKI if f"skan_znacznik_{z.lower()}" not in ui]
    assert brak == []


@pytest.mark.parametrize("provider, dostepny", [
    (cl.PROVIDER_ANTHROPIC, True), (cl.PROVIDER_OPENROUTER, True),
    (cl.PROVIDER_OPENAI_COMPAT, False)])
def test_odczyt_dostepny_per_provider(provider, dostepny):
    assert cs.odczyt_dostepny(cl.KlientLLM(provider, None)) is dostepny
    assert cs.odczyt_dostepny(None) is False


def test_szacunek_kosztu_po_modelu_natywnym():
    anthropic = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None)
    assert cs.szacuj_koszt(anthropic, 10) == pytest.approx(0.12)
    # OpenRouter: id `anthropic/claude-sonnet-5.5` mapowane z powrotem na natywne.
    assert cs.szacuj_koszt(cl.KlientLLM(cl.PROVIDER_OPENROUTER, None), 10) \
        == pytest.approx(0.12)
    # `LLM_MODEL` spoza cennika → koszt nieznany, nie zero.
    obcy = cl.KlientLLM(cl.PROVIDER_OPENROUTER, None, model_override="google/gemini-x")
    assert cs.szacuj_koszt(obcy, 10) is None


def test_szacunek_stron_znieksztalconych_liczy_znaki():
    # 19.15, zmierzone `count_tokens` na słowniku: strona 2579 znaków to
    # ok. 6000 tokenów wejścia i 1200 wyjścia — 2× stawki skanu formularza.
    anthropic = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None)
    strona = cs.szacuj_koszt(anthropic, 0, [2579])
    assert 0.022 < strona < 0.027
    # Pusta strona tekstu nie jest tańsza od skanu, a skany liczą się osobno.
    assert cs.szacuj_koszt(anthropic, 0, [0]) == pytest.approx(0.012)
    assert cs.szacuj_koszt(anthropic, 2, [2579]) == pytest.approx(0.024 + strona)
    obcy = cl.KlientLLM(cl.PROVIDER_OPENROUTER, None, model_override="google/gemini-x")
    assert cs.szacuj_koszt(obcy, 0, [2579]) is None


def test_cennik_tokenow_pokrywa_cennik_stron():
    # Dwa lustra jednego cennika: model w jednym, a nie w drugim = KeyError
    # w dialogu zgody zamiast „koszt nieznany".
    assert set(cs.CENNIK_USD_MTOK) == set(cs.KOSZT_STRONY_USD)


def test_szacunek_czasu_w_minutach():
    assert cs.szacuj_minuty(1) == 1                       # nigdy „0 minut"
    assert cs.szacuj_minuty(12) == 1                      # 12 skanów × 5 s
    # 549 stron słownika: ok. 4,5 h, a nie 46 min ze stawki skanu.
    assert 250 <= cs.szacuj_minuty(1, [2579] * 549) <= 300


def test_tekst_tresci_pomija_akapity_strony_z_wynikiem():
    # Strona zniekształcona ma akapity-śmieci; po odczycie (także NIEUDANYM)
    # nie mogą trafić do lingua.
    akapity = [["Pierwsza strona."], ["ɍɬɜɟɪɠɞɟɧɨ"], ["ɤ ɩɟɱɚɬɢ"], ["Ostatnia."]]
    wyniki = [cs.WynikStrony(2, cs.STATUS_OK, "Утверждено"),
              cs.WynikStrony(3, cs.STATUS_BLAD, powod="x")]
    assert cs.tekst_tresci(akapity, wyniki) == \
        "Pierwsza strona.\n\nУтверждено\n\nOstatnia."


@pytest.mark.parametrize("koszt, wynik", [
    (None, "poliglota.skan_zgoda_koszt_nieznany"),
    (0.004, "poliglota.skan_zgoda_koszt_ponizej_centa"),
    (0.012, "poliglota.skan_zgoda_koszt_centy|liczba_centow=1"),
    (0.24, "poliglota.skan_zgoda_koszt_centy|liczba_centow=24"),
    (0.995, "poliglota.skan_zgoda_koszt|kwota=0.99"),     # nie „100 centów"
    (1.2, "poliglota.skan_zgoda_koszt|kwota=1.20"),
])
def test_opis_kosztu_w_centach_ponizej_dolara(koszt, wynik):
    # „około 0.01 USD" czytnik podawał jak „zero dolarów" (uwaga maintainera).
    assert cs.opis_kosztu(koszt) == wynik


def test_kazdy_klucz_skan_uzyty_w_kodzie_jest_w_kazdej_paczce():
    # Brak klucza nie wywraca niczego: `t()` oddaje `[klucz]`, który trafia
    # do dialogu albo do dokumentu czytanego na głos.
    import re
    korzen = Path(__file__).parent
    kod = "".join((korzen / f).read_text(encoding="utf-8")
                  for f in ("core_skany.py", "gui_poliglota.py"))
    uzyte = set(re.findall(r'"poliglota\.(skan_[a-z_]+)"', kod))
    uzyte |= {f"skan_znacznik_{z.lower()}" for z in cs.ZNACZNIKI}
    assert len(uzyte) > 20
    for kod_paczki in PACZKI:
        ui = yaml.safe_load((korzen / "dictionaries" / kod_paczki / "gui" / "ui.yaml")
                            .read_text(encoding="utf-8"))["poliglota"]
        assert sorted(uzyte - set(ui)) == [], kod_paczki


def test_podsumowanie_kazda_strona_w_jednej_grupie():
    p = cs.podsumuj([
        cs.WynikStrony(1, cs.STATUS_OK, "x", znaczniki={"ILLEGIBLE": 2, "EMPTY": 1}),
        cs.WynikStrony(2, cs.STATUS_UCIETA, "y", znaczniki={"ILLEGIBLE": 1}),
        cs.WynikStrony(3, cs.STATUS_ODMOWA, powod="r"),
        cs.WynikStrony(4, cs.STATUS_BLAD, powod="b"),
    ])
    assert p.odczytane == 2 and p.urwane == [2]
    assert [w.numer for w in p.nieodczytane] == [3, 4]
    assert p.znaczniki == {"ILLEGIBLE": 3, "EMPTY": 1}


def test_kazdy_znacznik_jest_w_prompcie():
    # Od 19.22 część znaczników ma w prompcie opis po dwukropku: `[[STAMP: ...]]`.
    assert all(f"[[{z}]]" in cs.SYSTEM_SKANY or f"[[{z}: ...]]" in cs.SYSTEM_SKANY
               for z in cs.ZNACZNIKI)
    assert f"[[{cs.ADNOTACJA}: ...]]" in cs.SYSTEM_SKANY


# --------------------------------------------------------------------- H ---
# Adnotacje tłumacza (19.22, Kodeks zawodowy tłumacza przysięgłego § 30–39).
def test_prompt_dostaje_jezyk_ui_jako_jezyk_adnotacji(monkeypatch):
    monkeypatch.setattr(cs, "aktualny_jezyk", lambda: "fi")
    wyslane = _model(monkeypatch, [("x", "end_turn")])
    cs.odczytaj_strone(KLIENT, b"PDF", 1)
    system = wyslane[0]["system"]
    assert cs.JEZYK_ADNOTACJI not in system and "ISO 639-1 code 'fi'" in system
    # Prompt cyfrowy nie ma adnotacji — podstawienie go nie zmienia.
    assert cs._system_z_jezykiem(cs.SYSTEM_CYFROWA) == cs.SYSTEM_CYFROWA


def test_prompt_nie_przerabia_dokumentu_na_liste_pol():
    """Regresja zarzutu prowadzącej (§ 39): stary prompt kazał „**Label:** value”."""
    assert "**Label:**" not in cs.SYSTEM_SKANY
    assert "do not transcribe text inside stamps" not in cs.SYSTEM_SKANY
    assert "NEVER guess" in cs.SYSTEM_SKANY


def test_scal_adnotacja_kursywa_w_nawiasie_z_jezykiem_ui(monkeypatch):
    monkeypatch.setattr(cs, "aktualny_jezyk", lambda: "pl")
    md = ("[[NOTE: blankiet z ramką]]\n"
          "[[STAMP: okrągła, niebieska; w otoku: «ЗАГС [[ILLEGIBLE]] области»]]\n"
          "[[SIGNATURE: nieczytelny]] Е.В. Голубева\n"
          "[[EMBLEM:]] [[PHOTO]]")
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert '<em lang="pl">[blankiet z ramką]</em>' in body
    # Etykieta z `ui.yaml` zostaje przy opisie (audyt F4): `t` w testach zwraca
    # sam klucz, w paczce będzie „[pieczęć: okrągła…]”.
    # Znacznik wewnątrz opisu: sama etykieta, bez zagnieżdżonego `<em>` (19.22.1).
    assert ('<em lang="pl">[poliglota.skan_znacznik_stamp: okrągła, niebieska; '
            'w otoku: «ЗАГС poliglota.skan_znacznik_illegible '
            'области»]</em>') in body
    assert ('<em lang="pl">[poliglota.skan_znacznik_signature: nieczytelny]</em> '
            'Е.В. Голубева') in body
    # Pusty opis = zwykły znacznik z `ui.yaml`.
    assert ('<em lang="pl">poliglota.skan_znacznik_emblem</em> '
            '<em lang="pl">poliglota.skan_znacznik_photo</em>') in body
    assert "[[" not in body and "]]" not in body
    for kod in (0xE000, 0xE001, 0xE002, 0xE003):
        assert chr(kod) not in body


def test_opis_zaczety_od_etykiety_nie_dubluje_jej(monkeypatch):
    """Produkcja 19.22.0: „[pieczęć: pieczęć okrągła…]”, „[godło: godło państwowe…]”."""
    etykiety = {"poliglota.skan_znacznik_stamp": "[pieczęć]",
                "poliglota.skan_znacznik_emblem": "[godło]",
                "poliglota.skan_znacznik_signature": "[podpis]"}
    monkeypatch.setattr(cs, "t", lambda klucz, **kw: etykiety.get(klucz, klucz))
    md = ("[[STAMP: Pieczęć okrągła; w otoku: «ЗАГС»]]\n"
          "[[EMBLEM: godło państwowe Federacji Rosyjskiej]]\n"
          "[[SIGNATURE: nieczytelny]]")
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert '<em lang="pl">[Pieczęć okrągła; w otoku: «ЗАГС»]</em>' in body
    assert '<em lang="pl">[godło państwowe Federacji Rosyjskiej]</em>' in body
    assert '<em lang="pl">[podpis: nieczytelny]</em>' in body
    # Audyt 19.22.1 F2: całe słowo, nie przedrostek.
    md = "[[EMBLEM: godłowy orzeł]]\n[[SIGNATURE: podpisany odręcznie]]"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert '<em lang="pl">[godło: godłowy orzeł]</em>' in body
    assert '<em lang="pl">[podpis: podpisany odręcznie]</em>' in body


def test_prompt_podpis_rubryki_przed_wpisem():
    """Produkcja 19.22.0: na blankiecie rosyjskim wartość stała NAD nazwą pola."""
    assert "in the order they appear on the page" not in cs.SYSTEM_SKANY
    assert "'(surname): Smith'" in cs.SYSTEM_SKANY
    assert "never put it after its entry" in cs.SYSTEM_SKANY


def test_opis_adnotacji_jest_niezaufany():
    md = "[[NOTE: <script>x</script> [link](javascript:alert(1))]]"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert "<script>" not in body and "<a " not in body
    # Sentinel opisu podrzucony w tekście modelu nie otwiera adnotacji.
    falszywy = chr(0xE002) + "udaje" + chr(0xE003)
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, falszywy)], "ru", "doc"))
    assert "<em" not in body and "udaje" in body


def _bez_pua(body):
    return not any(0xE000 <= ord(z) <= 0xE003 for z in body)


def test_audyt_f1_kreska_w_opisie_nie_dzieli_komorki_tabeli():
    md = "| A | B |\n|---|---|\n| x | [[STAMP: otok «X» | srodek «Y»]] |"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert "otok «X» | srodek «Y»]</em></td>" in body and _bez_pua(body)
    md = "| [[NOTE: a | b]] | y |\n|---|---|\n| 1 | 2 |"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert '[a | b]</em>' in body and "y" in body and _bez_pua(body)


def test_audyt_f2_emfaza_przez_granice_opisu_nie_psuje_zagniezdzenia():
    for md in ("*a [[NOTE: b* c]] d", "[[NOTE: a `b]] c` d",
               "[[NOTE: a *b]] x [[NOTE: c* d]]"):
        body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
        assert _bez_pua(body)
        # Każda adnotacja jest zamkniętym `<em lang>` z całym opisem w środku.
        for opis in ("b* c", "a `b", "a *b", "c* d"):
            if opis in md:
                assert f'<em lang="pl">[{opis}]</em>' in body, (md, body)


def test_audyt_f3_opis_wieloliniowy_i_urwany():
    md = "[[STAMP: okrągła\notok: «ЗАГС»\nśrodek: «ГЕРБ»]]\nДата"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert "okrągła; otok: «ЗАГС»; środek: «ГЕРБ»]</em>" in body and "[[" not in body
    tekst = cs.tekst_tresci([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)])
    assert "okrągła" not in tekst and "Дата" in tekst
    urwany = "Текст\n[[STAMP: pieczęć okrągła, ucięta"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_UCIETA, urwany)], "ru", "doc"))
    assert "pieczęć okrągła, ucięta]</em>" in body and "[[" not in body
    assert "pieczęć" not in cs.bez_znacznikow(urwany)


def test_audyt_f4_opis_tylko_przy_znacznikach_opisowych():
    md = "[[ILLEGIBLE: dwa słowa]] [[PHOTO: mężczyzna]] [[EMPTY: nic]]"
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)], "ru", "doc"))
    assert "mężczyzna" not in body and "dwa słowa" not in body and "nic" not in body
    for z in ("illegible", "photo", "empty"):
        assert f'<em lang="pl">poliglota.skan_znacznik_{z}</em>' in body


def test_audyt_f5_pas_no_text_z_opisem_jest_pusty():
    pasy = [cs.WynikStrony(1, cs.STATUS_OK, "Treść góry"),
            cs.WynikStrony(1, cs.STATUS_OK, "[[NO_TEXT: pusty dół]]", znaczniki={"NO_TEXT": 1})]
    w = cs._zloz_pasy(1, pasy)
    assert w.markdown == "Treść góry" and w.znaczniki == {}
    # Pas z samym opisanym ILLEGIBLE NIE jest pusty.
    pasy = [cs.WynikStrony(1, cs.STATUS_OK, "Góra"),
            cs.WynikStrony(1, cs.STATUS_OK, "[[ILLEGIBLE: x]]", znaczniki={"ILLEGIBLE": 1})]
    assert "ILLEGIBLE" in cs._zloz_pasy(1, pasy).markdown


def test_audyt_f6_opis_konczacy_sie_nawiasem():
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, "[[NOTE: wariant [a]]] dalej")],
                         "ru", "doc"))
    assert '<em lang="pl">[wariant [a]]</em> dalej' in body


def test_audyt_f7_formy_spoza_kontraktu():
    body = _body(cs.scal([[]], [cs.WynikStrony(1, cs.STATUS_OK, "a [[NOTE]] b")], "ru", "doc"))
    assert "[[NOTE]]" not in body and "a  b" in body
    assert "okragla" not in cs.bez_znacznikow("[[SEAL: okragla]] dalej")


def test_znaczniki_z_opisem_sa_liczone_razem_z_zagniezdzonymi():
    md = "[[STAMP: okrągła [[ILLEGIBLE]]]] [[SIGNATURE: nieczytelny]] [[NOTE: x]] [[EMPTY]]"
    assert cs.policz_znaczniki(md) == {"STAMP": 1, "ILLEGIBLE": 1, "SIGNATURE": 1,
                                       "EMPTY": 1}


def test_tekst_tresci_bez_opisow_w_jezyku_ui():
    """Polski opis pieczęci przy rosyjskim akcie nie może przestawić detekcji języka."""
    md = ("[[NOTE: blankiet z ramką]]\nЧагова\n"
          "[[STAMP: pieczęć okrągła; w otoku: «ЗАГС [[ILLEGIBLE]]»]]\nМ.П.")
    tekst = cs.tekst_tresci([[]], [cs.WynikStrony(1, cs.STATUS_OK, md)])
    assert "blankiet" not in tekst and "pieczęć" not in tekst
    assert "Чагова" in tekst and "М.П." in tekst and "[[" not in tekst


# --------------------------------------------------------------------- G ---
def _wysoka_strona_tekstu(tmp_path, wys_pt):
    import pypdfium2 as pdfium
    p = tmp_path / "t.pdf"
    _zbuduj_pdf(p, [[("Tekst.", 72, 700)]])
    dok = pdfium.PdfDocument(p.read_bytes())
    dok[0].set_mediabox(0, 0, 595, wys_pt)
    import io
    buf = io.BytesIO()
    dok.save(buf)
    dok.close()
    return buf.getvalue()


def test_liczba_pasow_z_proporcji_i_tylko_bez_tekstu(tmp_path):
    # Sonda 2026-11-15: notatka OneNote 5172 × 10441 (2,02) → 2 pasy dały
    # prawdziwą datę nagłówka; A4 i Legal idą w całości.
    assert cs.liczba_pasow(_pdf_z_obrazem(100, 141, 100, 141)) == 1      # A4
    assert cs.liczba_pasow(_pdf_z_obrazem(100, 165, 100, 165)) == 1      # Legal
    assert cs.liczba_pasow(_pdf_z_obrazem(100, 202, 100, 202)) == 2      # Rolki
    assert cs.liczba_pasow(_pdf_z_obrazem(50, 1000, 50, 1000)) == cs.MAX_PASOW
    # Warstwa tekstu jedzie do modelu cała przy każdym pasie — taka strona nie jest cięta.
    assert cs.liczba_pasow(_wysoka_strona_tekstu(tmp_path, 1700)) == 1
    assert cs.liczba_pasow(b"to nie jest PDF") == 1


def test_wytnij_pas_z_zakladka_u_gory():
    import pypdfium2 as pdfium
    pdf = _pdf_z_obrazem(100, 200, 100, 200)
    pasy = [pdfium.PdfDocument(cs.wytnij_pas(pdf, i, 2))[0].get_mediabox() for i in (1, 2)]
    assert pasy[0] == pytest.approx((0, 100, 100, 200))
    assert pasy[1] == pytest.approx((0, 0, 100, 100 + cs.ZAKLADKA_PASA * 200))


def test_pasy_po_kolei_z_kontekstem_poprzedniego_pasa(monkeypatch):
    wyslane = _model(monkeypatch, [("# Rolki\n\n28 września [[ILLEGIBLE]]", "end_turn"),
                                   ("dalej [[ILLEGIBLE]]", "end_turn")])
    monkeypatch.setattr(cs, "liczba_pasow", lambda pdf: 2)
    monkeypatch.setattr(cs, "wytnij_pas", lambda pdf, i, n: f"PAS{i}/{n}".encode())
    w = cs.odczytaj_strone_w_pasach(KLIENT, b"PDF", 4, "koniec strony 3", cs.SYSTEM_CYFROWA)
    assert [kw["pdf"] for kw in wyslane] == [b"PAS1/2", b"PAS2/2"]
    assert "strip 1 of 2" in wyslane[0]["tekst_po"] and "strip 2 of 2" in wyslane[1]["tekst_po"]
    assert "<previous_page>" in wyslane[0]["tekst_przed"]              # pierwszy: poprzednia strona
    assert "<previous_strip>" in wyslane[1]["tekst_przed"]             # drugi: poprzedni pas
    assert "28 września" in wyslane[1]["tekst_przed"]
    assert {kw["system"] for kw in wyslane} == {cs.SYSTEM_CYFROWA}
    assert (w.numer, w.status) == (4, cs.STATUS_OK)
    assert w.markdown == "# Rolki\n\n28 września [[ILLEGIBLE]]\n\ndalej [[ILLEGIBLE]]"
    assert w.znaczniki == {"ILLEGIBLE": 2}


def test_pas_nieodczytany_nie_kasuje_oplaconych(monkeypatch):
    _model(monkeypatch, [("Góra strony.", "end_turn"), ("", cl.STOP_ODRZUCENIE)])
    monkeypatch.setattr(cs, "liczba_pasow", lambda pdf: 2)
    monkeypatch.setattr(cs, "wytnij_pas", lambda pdf, i, n: b"P")
    w = cs.odczytaj_strone_w_pasach(KLIENT, b"PDF", 1)
    assert w.status == cs.STATUS_UCIETA
    assert w.markdown == "Góra strony.\n\npoliglota.skan_powod_odmowa"   # powód w miejscu pasa


def _przerob(pdf, *, obrot=0, media=None, crop=None):
    import io

    import pypdfium2 as pdfium
    dok = pdfium.PdfDocument(pdf)
    s = dok[0]
    if media:
        s.set_mediabox(*media)
    if crop:
        s.set_cropbox(*crop)
    if obrot:
        s.set_rotation(obrot)
    buf = io.BytesIO()
    dok.save(buf)
    dok.close()
    return buf.getvalue()


def test_pasy_wzdluz_wyswietlanej_strony_obrot_i_cropbox():
    # Audyt 19.19: strona pozioma z /Rotate 90 (wyświetlana pionowo) cięta po
    # zapisanej osi y dawała pionowe plastry; CropBox był ignorowany, więc pasy
    # niosły ukryty obszar strony.
    import pypdfium2 as pdfium
    obrocona = _przerob(_pdf_z_obrazem(300, 100, 300, 100), obrot=90)    # widać 100 × 300
    assert cs.liczba_pasow(obrocona) == 2
    pasy = [pdfium.PdfDocument(cs.wytnij_pas(obrocona, i, 2))[0] for i in (1, 2)]
    assert [p.get_size()[0] for p in pasy] == pytest.approx([100, 100])  # pełna szerokość
    assert pasy[0].get_mediabox()[0] == pytest.approx(0)                 # góra (90°) = małe x
    przyciete = _przerob(_pdf_z_obrazem(100, 400, 100, 400), crop=(0, 0, 100, 200))
    ramki = [pdfium.PdfDocument(cs.wytnij_pas(przyciete, i, 2))[0].get_mediabox() for i in (1, 2)]
    assert ramki[0] == pytest.approx((0, 100, 100, 200))                 # tylko widoczna część
    assert ramki[1][1] == pytest.approx(0)


def test_krytyczny_na_drugim_pasie_zostawia_pierwszy(monkeypatch):
    _model(monkeypatch, [("Pas pierwszy.", "end_turn"), cl.BladLimituLLM("429")])
    monkeypatch.setattr(cs, "liczba_pasow", lambda pdf: 2)
    monkeypatch.setattr(cs, "wytnij_pas", lambda pdf, i, n: b"P")
    wyniki, blad = cs.odczytaj_strony(KLIENT, "x.pdf", AKAPITY, [2, 3])
    assert isinstance(blad, cl.BladLimituLLM)
    assert (wyniki[0].numer, wyniki[0].status) == (2, cs.STATUS_UCIETA)
    assert wyniki[0].markdown.startswith("Pas pierwszy.")
    assert (wyniki[1].numer, wyniki[1].status) == (3, cs.STATUS_BLAD)


def test_anuluj_miedzy_pasami_nie_wysyla_nastepnego(monkeypatch):
    wyslane = _model(monkeypatch, [("Pas pierwszy.", "end_turn")])
    monkeypatch.setattr(cs, "liczba_pasow", lambda pdf: 3)
    monkeypatch.setattr(cs, "wytnij_pas", lambda pdf, i, n: b"P")
    stan = {"anuluj": False}

    def model_i_anuluj(klient, **kw):
        stan["anuluj"] = True                # „Anuluj” wciśnięte w trakcie pasa 1
        return "Pas pierwszy.", "end_turn"

    monkeypatch.setattr(cl, "wywolaj_llm_z_pdf", model_i_anuluj)
    w = cs.odczytaj_strone_w_pasach(KLIENT, b"PDF", 1, przerwij=lambda: stan["anuluj"])
    assert w.status == cs.STATUS_UCIETA and "skan_powod_anulowano" in w.markdown
    assert wyslane == []                     # drugi i trzeci pas nie poszły


def test_pusty_pas_nie_daje_znacznika_w_srodku_strony(monkeypatch):
    _model(monkeypatch, [("Tekst.", "end_turn"), ("[[NO_TEXT]]", "end_turn")])
    monkeypatch.setattr(cs, "liczba_pasow", lambda pdf: 2)
    monkeypatch.setattr(cs, "wytnij_pas", lambda pdf, i, n: b"P")
    w = cs.odczytaj_strone_w_pasach(KLIENT, b"PDF", 1)
    assert (w.markdown, w.znaczniki, w.status) == ("Tekst.", {}, cs.STATUS_OK)


def test_koszt_i_czas_licza_dodatkowe_pasy():
    anthropic = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None)
    assert cs.szacuj_koszt(anthropic, 3, dodatkowe_pasy=2) == pytest.approx(cs.szacuj_koszt(anthropic, 5))
    assert cs.szacuj_minuty(30, dodatkowe_pasy=30) == cs.szacuj_minuty(60)


# Uruchomienie jako skrypt — deleguje do pytesta (kanon v19.2.1).
if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
