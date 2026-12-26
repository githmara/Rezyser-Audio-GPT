"""
test_myslenie_dev.py - płatne myślenie modelu jest do przeczytania (19.20, runtime od 19.24).

Pilnuje rzeczy, których nie widzi żadna bramka treści:
  1. rdzeń autotłumaczy prosi o streszczenie myślenia i oddaje je wołającemu;
     brat od AKCENTÓW zapisuje je do `skrypty/myslenie_akcent_*.md`, także po
     próbie zakończonej wyjątkiem, a plik poprzedniego przebiegu nie przeżywa;
  2. odrzucone `reasoning` OpenRoutera rozpoznaje wskazane pole (`param`),
     a nie samo słowo w treści błędu (bliźniak ATA 2.0.1, Z1);
  3. pamięć odrzuceń `reasoning` ma effort w kluczu (bliźniak ATA 2.0.1, Z3);
  4. effort podbijamy tylko tam, gdzie myślenie da się przeczytać;
  6. `dziennik_myslenia`: zapis aplikacji i braci, limit rozmiaru, zero wyjątków;
  7. audyt 19.24: uszkodzony znak, próba odrzucona przez schemat, dialekt w rdzeniu.

Mock SDK, zero wywołań API.

Uruchom:  .venv/Scripts/python -m pytest test_myslenie_dev.py -q
Albo jako skrypt (deleguje do pytesta): .venv/Scripts/python test_myslenie_dev.py
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import buduj_wielojezyczne_akcenty as ak
import core_llm as cl
import dziennik_myslenia as dm
import tlumacz_rdzen as tr
from test_openrouter import _Sdk


class BadRequestError(Exception):
    """Nazwa klasy jak w SDK; `param` jak w `openai.APIError`."""

    def __init__(self, tresc: str, status: int = 400, param: str | None = None) -> None:
        super().__init__(tresc)
        self.status_code = status
        self.param = param


class RateLimitError(BadRequestError):
    """429 - nazwa klasy jak w SDK (`_czy_zla_struktura` patrzy na nazwę)."""


ODP = '{"translations": [{"id": 1, "target": "Talo"}]}'


class _Anthropic:
    """`messages.create`: kolejne odpowiedzi = tekst myślenia albo wyjątek."""

    def __init__(self, odpowiedzi: list) -> None:
        self.odpowiedzi = list(odpowiedzi)
        self.wyslane: list[dict] = []
        self.messages = self

    def create(self, **kwargs):
        self.wyslane.append(dict(kwargs))
        nastepna = self.odpowiedzi.pop(0)
        if isinstance(nastepna, Exception):
            raise nastepna
        bloki = [SimpleNamespace(type="thinking", thinking=nastepna)] if nastepna else []
        bloki.append(SimpleNamespace(type="text", text=ODP))
        return SimpleNamespace(content=bloki, stop_reason="end_turn")

    def with_options(self, **_kw):
        return self


def _rdzen(odpowiedzi: list, zbieraj: bool = True):
    sdk = _Anthropic(odpowiedzi)
    klient = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, sdk)
    if zbieraj:
        klient.myslenie_zapis = []
    wynik = tr.wywolaj_llm(klient, model="claude-sonnet-5-5", system="T.",
                           nazwa_celu="Suomi", kod="fi",
                           pozycje=[(1, "pole", "Dom")], max_tokens=1000)
    return wynik, klient, sdk.wyslane


@pytest.fixture(autouse=True)
def _czysta_pamiec_sesji():
    cl._BEZ_REASONING.clear()
    cl._BEZ_JSON_SCHEMA.clear()
    cl._DIALEKT_SESJI.clear()
    cl._OSTRZEZENIA_MYSLENIA.clear()
    yield
    cl._BEZ_REASONING.clear()
    cl._OSTRZEZENIA_MYSLENIA.clear()


# --- 1. rdzeń: myślenie akcentów czytelne i zbierane -------------------------
def test_rdzen_prosi_o_streszczenie_i_je_zbiera():
    wynik, klient, wyslane = _rdzen(["Rozważam pismo celu."])
    assert wynik == {1: "Talo"}
    assert wyslane[0]["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert klient.myslenie_zapis == ["Rozważam pismo celu."]


def test_rdzen_bez_zbierajacego_nie_pada():
    wynik, klient, _ = _rdzen(["Myślę."], zbieraj=False)
    assert wynik == {1: "Talo"} and klient.myslenie_zapis is None


# --- 1b. brat od akcentów: zapis obok draftu --------------------------------
def test_para_zapisuje_myslenie_takze_po_bledzie_i_sprzata_stare(tmp_path, monkeypatch):
    monkeypatch.setattr(ak, "ROOT", tmp_path)
    akcent = "testowy_nieistniejacy"
    stary = ak.sciezka_myslenia_pary("pl", akcent)
    stary.parent.mkdir(parents=True)
    stary.write_text("myślenie z poprzedniego przebiegu", encoding="utf-8")

    def _llm_bez_myslenia(klient, **_kw):
        raise RuntimeError("chunk failed")

    monkeypatch.setattr(ak.tlumacz_rdzen, "wywolaj_llm", _llm_bez_myslenia)
    klient = SimpleNamespace(myslenie_zapis=None)
    pary = ak.pary_akcentowe()
    assert ak.generuj_pare(klient, "pl", akcent, "fi", model="m", dry_run=False,
                           pary=pary, cp=None) is False
    assert not stary.exists()   # stare myślenie nie leży przy nowym przebiegu

    def _llm_mysli_i_pada(klient, **_kw):
        klient.myslenie_zapis.append("Reguła dla ä.")
        raise RuntimeError("chunk failed")

    monkeypatch.setattr(ak.tlumacz_rdzen, "wywolaj_llm", _llm_mysli_i_pada)
    assert ak.generuj_pare(klient, "pl", akcent, "fi", model="m", dry_run=False,
                           pary=pary, cp=None) is False
    tekst = ak.sciezka_myslenia_pary("pl", akcent).read_text(encoding="utf-8")
    assert "## Próba 1" in tekst and "Reguła dla ä." in tekst
    assert klient.myslenie_zapis is None


# --- 2. Z1: o odrzuceniu `reasoning` rozstrzyga wskazane pole ---------------
@pytest.mark.parametrize("blad, wynik", [
    (BadRequestError("json_schema unsupported with reasoning models",
                     param="response_format"), False),
    (BadRequestError("Invalid value", param="reasoning.effort"), True),
    (BadRequestError("Unrecognized request argument: reasoning"), True),
    (RateLimitError("Rate limited: reasoning", status=429), False),
])
def test_odrzucone_reasoning_rozpoznaje_pole(blad, wynik):
    assert cl._czy_odrzucono_reasoning(blad) is wynik


def test_cudze_pole_nie_zdejmuje_reasoning():
    sdk = _Sdk([
        BadRequestError("json_schema unsupported with reasoning", param="response_format"),
        ('{"opcje": []}', "stop"),
    ])
    klient = cl.KlientLLM(cl.PROVIDER_OPENROUTER, sdk)
    schemat = {"type": "object", "properties": {"opcje": {"type": "array"}}}
    cl.wywolaj_llm(klient, model="claude-sonnet-5-5", system="s",
                   messages=[{"role": "user", "content": "x"}], max_tokens=100,
                   temperature=1.0, timeout=5.0, schema_json=schemat, wymusz_json=True)
    wyslane = sdk.chat.completions.wyslane
    assert wyslane[1]["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert not cl._BEZ_REASONING


# --- 3. Z3: pamięć odrzuceń per effort --------------------------------------
def test_odrzucony_effort_nie_zdejmuje_innego_poziomu(monkeypatch):
    sdk = _Sdk([
        BadRequestError("Invalid value for reasoning.effort", param="reasoning.effort"),
        ("przeklad", "stop"),
        ("tekst", "stop"),
        ("przeklad 2", "stop"),
    ])
    klient = cl.KlientLLM(cl.PROVIDER_OPENROUTER, sdk)
    for poziom in ("medium", "low", "medium"):
        monkeypatch.setattr(cl, "EFFORT_MYSLENIA", poziom)
        _tekst(klient)
    wyslane = sdk.chat.completions.wyslane
    assert wyslane[1].get("extra_body") is None                       # medium zdjęte
    assert wyslane[2]["extra_body"] == {"reasoning": {"effort": "low"}}  # low żyje
    assert wyslane[3].get("extra_body") is None                       # medium zapamiętane


# --- 4. czytelność decyduje o podbiciu; ostrzeżenia w obie strony -----------
def _openrouter(model_override: str = "", odpowiedzi=None):
    sdk = _Sdk(odpowiedzi or [("ok", "stop")] * 3)
    klient = cl.KlientLLM(cl.PROVIDER_OPENROUTER, sdk, model_override=model_override)
    return klient, sdk.chat.completions.wyslane


def _tekst(klient):
    return cl.wywolaj_llm(klient, model="claude-sonnet-5-5", system="s",
                          messages=[{"role": "user", "content": "x"}], max_tokens=100,
                          temperature=1.0, timeout=5.0)


def test_gpt_przez_openroutera_nie_dostaje_podbitego_effortu(capsys):
    klient, wyslane = _openrouter("openai/gpt-6.1-sol")
    _tekst(klient)
    _tekst(klient)
    assert wyslane[0]["extra_body"] == {"reasoning": {"effort": "low"}}
    assert wyslane[0]["max_tokens"] == 100            # bez dopłaty na myślenie
    out = capsys.readouterr().out
    assert out.count("cannot return readable thinking") == 1   # raz na model


def test_claude_przez_openroutera_mysli_czytelnie_bez_ostrzezenia(capsys):
    klient, wyslane = _openrouter()
    _tekst(klient)
    assert wyslane[0]["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert "⚠️" not in capsys.readouterr().out


def test_compat_ostrzega_ze_nie_ma_pola(capsys):
    sdk = _Sdk([("ok", "stop")])
    klient = cl.KlientLLM(cl.PROVIDER_OPENAI_COMPAT, sdk, model_override="gpt-6.1-sol")
    _tekst(klient)
    assert "extra_body" not in sdk.chat.completions.wyslane[0]
    assert "DEFAULT effort" in capsys.readouterr().out


def test_rdzen_na_zapasie_openroutera_mysli_tak_samo():
    klient, wyslane = _openrouter(odpowiedzi=[(ODP, "stop")])
    wynik = tr.wywolaj_llm(klient, model="claude-sonnet-5-5", system="T.",
                           nazwa_celu="Suomi", kod="fi", pozycje=[(1, "pole", "Dom")],
                           max_tokens=1000)
    assert wynik == {1: "Talo"}
    assert wyslane[0]["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert wyslane[0]["max_tokens"] == 1000 + cl.ZAPAS_TOKENOW_MYSLENIA


# --- 5. audyt delty 19.20: F1, F3, H1 ----------------------------------------
def test_blad_formatu_wspominajacy_rozumowanie_nie_zdejmuje_reasoning():
    # OpenRouter nie podaje `param` (zmierzone) — decyduje treść (H1).
    blad = BadRequestError("response_format json_schema is not supported for reasoning models")
    assert cl._czy_odrzucono_reasoning(blad) is False
    assert cl._czy_odrzucono_reasoning(BadRequestError("Reasoning is mandatory")) is True


def test_odrzucony_effort_zostawia_zapas_i_ostrzega(capsys):
    klient, wyslane = _openrouter(odpowiedzi=[
        BadRequestError("Invalid reasoning effort"), ("a", "stop"), ("b", "stop")])
    _tekst(klient)                                    # odrzucone, ponowienie bez pola
    _tekst(klient)
    assert wyslane[2].get("extra_body") is None
    # Bez pola model myśli na swoim domyślnym poziomie, więc zapas zostaje.
    assert wyslane[2]["max_tokens"] == 100 + cl.ZAPAS_TOKENOW_MYSLENIA
    assert "rejected the thinking effort 'medium'" in capsys.readouterr().out


def test_nieczytelny_po_odrzuconym_low_nie_obiecuje_low(capsys):
    cl._BEZ_REASONING.add((cl.PROVIDER_OPENROUTER, "openai/gpt-6.1-sol", "low"))
    klient, wyslane = _openrouter("openai/gpt-6.1-sol")
    _tekst(klient)
    assert wyslane[0].get("extra_body") is None
    out = capsys.readouterr().out
    assert "default applies" in out and "'low' is sent" not in out


def test_zablokowany_stary_plik_myslenia_nie_wywraca_pary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ak, "ROOT", tmp_path)

    def _zablokowany(self, missing_ok=False):
        raise PermissionError("[WinError 32] file in use")

    def _llm(klient, **_kw):
        raise RuntimeError("chunk failed")

    monkeypatch.setattr(ak.Path, "unlink", _zablokowany)
    monkeypatch.setattr(ak.tlumacz_rdzen, "wywolaj_llm", _llm)
    assert ak.generuj_pare(SimpleNamespace(myslenie_zapis=None), "pl", "testowy_nieistniejacy",
                           "fi", model="m", dry_run=False, pary=ak.pary_akcentowe(),
                           cp=None) is False
    assert "STALE" in capsys.readouterr().out


# --- 6. dziennik myślenia ------------------------------------------------------
def test_aplikacja_dopisuje_myslenie_do_pliku_obok_programu(tmp_path, monkeypatch):
    monkeypatch.setattr(dm.sciezki, "KATALOG_BAZOWY_STR", str(tmp_path))
    for panel, mysl in (("rezyser", "Ważę zakończenie sceny."), ("poliglota", "Termin ä.")):
        klient = dm.podlacz(cl.KlientLLM(cl.PROVIDER_ANTHROPIC, _Anthropic([mysl])), panel)
        _tekst(klient)
    tekst = (tmp_path / dm.PLIK_APLIKACJI).read_text(encoding="utf-8")
    assert "— rezyser\n\nWażę zakończenie sceny." in tekst and "— poliglota\n\nTermin ä." in tekst
    assert dm.podlacz(None, "rezyser") is None        # brak klucza = brak klienta


def test_panele_podlaczaja_dziennik():
    """Bez podłączenia myślenie jest płatne i przepada - żaden inny test tego nie widzi."""
    from pathlib import Path
    for plik in ("gui_poliglota.py", "gui_rezyser.py", "opowiesci_ai.py"):
        tekst = Path(cl.__file__).with_name(plik).read_text(encoding="utf-8")
        assert tekst.count("cl.zbuduj_klienta(") == tekst.count("dziennik_myslenia.podlacz(") == 1, plik


def test_dziennik_przycina_do_mlodszej_polowy(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "LIMIT_BAJTOW", 2000)
    dziennik = dm.DziennikMyslenia(tmp_path / "m.txt")
    for i in range(60):
        dziennik.append(f"wpis {i} zażółć")
        assert (tmp_path / "m.txt").stat().st_size <= 2000
    tekst = (tmp_path / "m.txt").read_text(encoding="utf-8")
    assert tekst.startswith("## ") and "wpis 59 " in tekst and "wpis 0 " not in tekst


def test_dziennik_brata_zaczyna_od_nowa_i_nigdy_nie_rzuca(tmp_path):
    for przebieg in ("pierwszy", "drugi"):
        dziennik = dm.dziennik_brata(tmp_path, "buduj_wielojezyczne_ui")
        dziennik.append(przebieg)
        dziennik.append("dalej")
    tekst = (tmp_path / "skrypty" / "myslenie_ui.md").read_text(encoding="utf-8")
    assert "pierwszy" not in tekst and "drugi" in tekst and "dalej" in tekst
    dm.DziennikMyslenia(tmp_path).append("cel jest katalogiem")   # OSError połknięty


def test_akcenty_i_docs_oddaja_dziennik_po_probie(tmp_path, monkeypatch):
    monkeypatch.setattr(ak, "ROOT", tmp_path)

    def _llm(klient, **_kw):
        raise RuntimeError("chunk failed")

    monkeypatch.setattr(ak.tlumacz_rdzen, "wywolaj_llm", _llm)
    dziennik = dm.dziennik_brata(tmp_path, "x")
    klient = SimpleNamespace(myslenie_zapis=dziennik)
    ak.generuj_pare(klient, "pl", "testowy_nieistniejacy", "fi", model="m", dry_run=False,
                    pary=ak.pary_akcentowe(), cp=None)
    assert klient.myslenie_zapis is dziennik


# --- 7. audyt 19.24 -------------------------------------------------------------
def test_uszkodzony_znak_w_mysleniu_nie_kasuje_odpowiedzi(tmp_path):
    klient = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, _Anthropic([f"Emoji {chr(0xD83D)} koniec."]))
    klient.myslenie_zapis = dm.DziennikMyslenia(tmp_path / "m.txt")
    assert _tekst(klient)
    assert "koniec." in (tmp_path / "m.txt").read_text(encoding="utf-8")


def _porazka_i_sukces():
    def _odp(mysl, tekst, stop):
        return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=mysl),
                                        SimpleNamespace(type="text", text=tekst)],
                               stop_reason=stop)
    return [_odp("Pierwsza.", "{", cl.STOP_SCHEMAT), _odp("Druga.", ODP, "end_turn")]


def test_proba_odrzucona_przez_schemat_zostawia_myslenie_i_slad(monkeypatch):
    for wolaj in ("core", "rdzen"):
        odpowiedzi, slad = _porazka_i_sukces(), []
        sdk = _Anthropic([])
        monkeypatch.setattr(sdk, "create", lambda **_kw: odpowiedzi.pop(0))
        klient = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, sdk)
        klient.myslenie_zapis = []
        if wolaj == "core":
            cl.wywolaj_llm(klient, model="claude-sonnet-5-6", system="s",
                           messages=[{"role": "user", "content": "u"}], max_tokens=100,
                           temperature=1.0, timeout=5.0, slad=slad)
            assert [w["stop_reason"] for w in slad] == [cl.STOP_SCHEMAT, "end_turn"]
        else:
            tr.wywolaj_llm(klient, model="claude-sonnet-5-6", system="T.", nazwa_celu="Suomi",
                           kod="fi", pozycje=[(1, "pole", "Dom")], max_tokens=1000)
        assert klient.myslenie_zapis == ["Pierwsza.", "Druga."], wolaj


def test_rdzen_placi_za_odrzucone_adaptive_raz_na_sesje():
    sdk = _Anthropic([BadRequestError("adaptive thinking is not supported on this model"), "", ""])
    klient = cl.KlientLLM(cl.PROVIDER_ANTHROPIC, sdk)
    for _ in range(2):
        tr.wywolaj_llm(klient, model="claude-haiku-4-5", system="T.", nazwa_celu="Suomi",
                       kod="fi", pozycje=[(1, "pole", "Dom")], max_tokens=1000)
    assert [w["thinking"]["type"] for w in sdk.wyslane] == ["adaptive", "disabled", "disabled"]


def test_rdzen_podlacza_dziennik_brata(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "zbuduj_klienta_tlumacza",
                        lambda _k: cl.KlientLLM(cl.PROVIDER_ANTHROPIC, _Anthropic([])))
    monkeypatch.setattr(sys, "argv", ["buduj_wielojezyczne_ui.py"])
    klient = tr.zainicjuj_klienta_anthropic(tmp_path)
    assert klient.myslenie_zapis.sciezka == tmp_path / "skrypty" / "myslenie_ui.md"


def test_dziennik_aplikacji_jest_poza_repo():
    """Plik cytuje prozę użytkownika: `git add -A` nie może go zabrać."""
    from pathlib import Path
    wpisy = Path(cl.__file__).with_name(".gitignore").read_text(encoding="utf-8").splitlines()
    assert dm.PLIK_APLIKACJI in [w.strip() for w in wpisy]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
