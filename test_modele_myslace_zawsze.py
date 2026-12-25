"""test_modele_myslace_zawsze.py - modele, ktorych myslenia nie da sie wylaczyc (5.6).

Scenariusz: rezyser wpisuje w YAML `model: claude-sonnet-5-6` (albo model
jeszcze nowszy, spoza list). Myslenie wspoldzieli `max_tokens` z odpowiedzia,
wiec bez zapasu male limity runtime'u oddaja PUSTY tekst - oplacony i cichy
(zmierzone 2026-12-24, `skrypty/pomiar_modele_5_6.py`). Kontrakty przez
WYKONANIE na atrapie SDK, zero sieci:

  1. model z listy: jedna proba, czytelne myslenie, effort `medium`, zapas tokenow;
  2. model spoza list: drabina, zapas, a drugie wywolanie bez jalowych 400;
  3. zdjecie schematu nie gubi effortu; odrzucony effort nie gubi zapasu;
  4. OpenRouter/compat: zapas dla znanych, jedno ponowienie dla nieznanych;
  5. `schema_enforcement_failed`: jedno ponowienie, potem pusty tekst;
  6. pusty albo urwany wynik jest GLOSNY tam, gdzie cisza niszczy dane.
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

import core_llm as cl

ZAPAS = cl.ZAPAS_TOKENOW_MYSLENIA
SCHEMAT = {"type": "object", "properties": {"a": {"type": "string"}},
           "required": ["a"], "additionalProperties": False}
# Tresci ZMIERZONE zywo 2026-12-24 na claude-sonnet-5-6.
ZYWE = ('"thinking.type.{}" is not supported for this model. Use "thinking.type.adaptive" '
        'and to minimize thinking, set "output_config.effort" to "low".')


@pytest.fixture(autouse=True)
def _czysta_sesja(monkeypatch):
    monkeypatch.setattr(cl, "_DIALEKT_SESJI", {})
    for nazwa in ("_BEZ_EFFORTU", "_MYSLI_W_LIMICIE", "_OSTRZEZENIA_MYSLENIA",
                  "_BEZ_REASONING", "_BEZ_JSON_SCHEMA"):
        monkeypatch.setattr(cl, nazwa, set())


class Blad400(Exception):
    status_code = 400


class Anthropic:
    """Kolejne odpowiedzi: wyjatek | (tekst, stop_reason)."""

    def __init__(self, *odpowiedzi):
        self.odpowiedzi, self.wyslane, self.czasy = list(odpowiedzi), [], []
        self.messages = self

    def with_options(self, timeout=None, **_kw):
        self.czasy.append(timeout)
        return self

    def create(self, **kwargs):
        self.wyslane.append(json.loads(json.dumps(kwargs)))
        o = self.odpowiedzi.pop(0)
        if isinstance(o, Exception):
            raise o
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=o[0])],
                               stop_reason=o[1], usage=None, _request_id="req")


class OpenAI:
    """Kolejne odpowiedzi: wyjatek | (tekst, finish_reason[, native_finish_reason])."""

    def __init__(self, *odpowiedzi):
        self.odpowiedzi, self.wyslane = list(odpowiedzi), []
        self.chat = self.completions = self

    def with_options(self, **_kw):
        return self

    def create(self, **kwargs):
        self.wyslane.append(json.loads(json.dumps(kwargs)))
        o = self.odpowiedzi.pop(0)
        if isinstance(o, Exception):
            raise o
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=o[0]), finish_reason=o[1],
            native_finish_reason=o[2] if len(o) > 2 else None)])


def _wolaj(sdk, model, provider=cl.PROVIDER_ANTHROPIC, limit=16, override="", **extra):
    klient = cl.KlientLLM(provider, sdk, model_override=override)
    return cl.wywolaj_llm(klient, model=model, system="S.",
                          messages=[{"role": "user", "content": "Hi"}],
                          max_tokens=limit, temperature=1.0, timeout=30.0, **extra)


# --- 1. model z listy ---------------------------------------------------------

@pytest.mark.parametrize("model", ["claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-5"])
def test_znany_model_medium_i_zapas_bez_jalowych_prob(model):
    sdk = Anthropic(("fi", "end_turn"))
    assert _wolaj(sdk, model, schema_json=SCHEMAT) == ("fi", "end_turn")
    w, = sdk.wyslane
    assert w["thinking"] == cl.MYSLENIE_CZYTELNE
    assert w["output_config"]["effort"] == "medium"
    assert w["output_config"]["format"]["schema"] == SCHEMAT
    assert w["max_tokens"] == 16 + ZAPAS
    assert sdk.czasy == [30.0 + cl.ZAPAS_CZASU_MYSLENIA]


def test_natywny_claude_nie_ostrzega(capsys):
    _wolaj(Anthropic(("a", "end_turn")), "claude-sonnet-5-6")
    assert "⚠️" not in capsys.readouterr().out


# --- 2. model spoza list --------------------------------------------------------

def test_nieznany_model_uczy_sie_raz():
    sdk = Anthropic(Blad400("adaptive thinking is not supported"),
                    Blad400(ZYWE.format("disabled")), Blad400(ZYWE.format("between_tools")),
                    ("fi", "end_turn"), ("is", "end_turn"))
    _wolaj(sdk, "claude-sonnet-9")
    assert [w["max_tokens"] for w in sdk.wyslane] == [16 + ZAPAS, 16, 16, 16 + ZAPAS]
    assert sdk.wyslane[-1]["output_config"] == {"effort": "medium"}
    assert _wolaj(sdk, "claude-sonnet-9")[0] == "is"
    assert len(sdk.wyslane) == 5, "the second call paid for the rejected dialects again"
    assert cl.mysli_zawsze("claude-sonnet-9")


# --- 3. drabina nie gubi effortu ani zapasu --------------------------------------

def test_zdjety_schemat_zostawia_effort():
    sdk = Anthropic(Blad400("output_config.format.schema: bad"), ("{}", "end_turn"))
    _wolaj(sdk, "claude-sonnet-5-6", schema_json=SCHEMAT)
    assert sdk.wyslane[1]["output_config"] == {"effort": "medium"}


def test_odrzucony_effort_znika_raz_a_zapas_zostaje():
    sdk = Anthropic(Blad400("output_config.effort is not supported"), ("a", "end_turn"),
                    ("b", "end_turn"))
    _wolaj(sdk, "claude-sonnet-5-6", schema_json=SCHEMAT)
    _wolaj(sdk, "claude-sonnet-5-6", schema_json=SCHEMAT)
    assert len(sdk.wyslane) == 3
    for w in sdk.wyslane[1:]:
        assert w["thinking"] == cl.MYSLENIE_CZYTELNE and set(w["output_config"]) == {"format"}
        assert w["max_tokens"] == 16 + ZAPAS


def test_rdzen_autotlumaczy():
    import tlumacz_rdzen as tr
    odp = json.dumps({"translations": [{"id": 1, "target": "Talo"}]})
    sdk = Anthropic(("", cl.STOP_SCHEMAT), (odp, "end_turn"))
    mapa = tr.wywolaj_llm(cl.KlientLLM(cl.PROVIDER_ANTHROPIC, sdk), model="claude-sonnet-5-6",
                          system="T.", nazwa_celu="Suomi", kod="fi",
                          pozycje=[(1, "pole", "Dom")], max_tokens=1000)
    assert mapa == {1: "Talo"} and len(sdk.wyslane) == 2
    assert sdk.wyslane[0]["output_config"]["effort"] == "medium"
    assert sdk.wyslane[0]["max_tokens"] == 1000 + ZAPAS


def test_rdzen_dwie_porazki_schematu_to_blad():
    import tlumacz_rdzen as tr
    sdk = Anthropic(("{", cl.STOP_SCHEMAT), ("{", cl.STOP_SCHEMAT))
    with pytest.raises(RuntimeError, match="schema enforcement"):
        tr.wywolaj_llm(cl.KlientLLM(cl.PROVIDER_ANTHROPIC, sdk), model="claude-sonnet-5-6",
                       system="T.", nazwa_celu="Suomi", kod="fi",
                       pozycje=[(1, "pole", "Dom")], max_tokens=1000)


def test_najwiekszy_limit_z_zapasem_pod_progiem_streamingu():
    # `tlumacz_rdzen` wola SDK bez wlasnego `timeout`, wiec prog SDK go dotyczy.
    assert 3600 * (16000 + ZAPAS) / 128_000 <= 600


def test_obce_400_nie_przestawia_znanego_modelu_na_sesje():
    sdk = Anthropic(Blad400("thinking: temporary problem"), ("a", "end_turn"), ("b", "end_turn"))
    _wolaj(sdk, "claude-sonnet-5-5")
    _wolaj(sdk, "claude-sonnet-5-5")
    assert not cl._DIALEKT_SESJI
    assert sdk.wyslane[2] == sdk.wyslane[0]
    assert sdk.wyslane[2]["thinking"] == cl.MYSLENIE_CZYTELNE


# --- 4. chat.completions ----------------------------------------------------------

def test_openrouter_claude_medium_i_zapas():
    for model in ("claude-sonnet-5-6", "claude-sonnet-5-5"):
        sdk = OpenAI(("fi", "stop"))
        _wolaj(sdk, model, cl.PROVIDER_OPENROUTER)
        w, = sdk.wyslane
        assert w["max_tokens"] == 16 + ZAPAS
        assert w["extra_body"] == {"reasoning": {"effort": "medium"}}


@pytest.mark.parametrize("provider", [cl.PROVIDER_OPENROUTER, cl.PROVIDER_OPENAI_COMPAT])
def test_pusta_odpowiedz_z_limitem_ponawiana_raz_i_zapamietana(provider):
    sdk = OpenAI(("", "length"), ("fi", "stop"), ("is", "stop"))
    assert _wolaj(sdk, "x", provider, override="obcy/model")[0] == "fi"
    assert _wolaj(sdk, "x", provider, override="obcy/model")[0] == "is"
    assert [w["max_tokens"] for w in sdk.wyslane] == [16, 16 + ZAPAS, 16 + ZAPAS]


def test_ucieta_ale_niepusta_nie_jest_ponawiana():
    sdk = OpenAI(("Urwane zda", "length"))
    assert _wolaj(sdk, "x", cl.PROVIDER_OPENAI_COMPAT, override="m") == ("Urwane zda", "max_tokens")


PONAD_MAKSIMUM = ("max_tokens too large", "maximum context length is 16384 tokens")


@pytest.mark.parametrize("tresc", PONAD_MAKSIMUM)
def test_zapas_z_pamieci_nie_psuje_duzego_wywolania(tresc):
    sdk = OpenAI(("", "length"), ("fi", "stop"), Blad400(tresc), ("proza", "stop"))
    _wolaj(sdk, "x", cl.PROVIDER_OPENAI_COMPAT, override="m")
    assert _wolaj(sdk, "x", cl.PROVIDER_OPENAI_COMPAT, limit=16000, override="m") == ("proza", "stop")
    assert [w["max_tokens"] for w in sdk.wyslane[2:]] == [16000 + ZAPAS, 16000]
    assert not cl._BEZ_JSON_SCHEMA


@pytest.mark.parametrize("tresc", PONAD_MAKSIMUM)
def test_zapas_ponad_maksimum_modelu_zostawia_pierwsza_odpowiedz(tresc):
    sdk = OpenAI(("", "length"), Blad400(tresc))
    assert _wolaj(sdk, "x", cl.PROVIDER_OPENAI_COMPAT, override="m") == ("", "max_tokens")
    assert not cl._MYSLI_W_LIMICIE


# --- 5. schema_enforcement_failed ----------------------------------------------------

def test_porazka_schematu_ponowiona_raz():
    sdk = Anthropic(('{"a":', cl.STOP_SCHEMAT), ('{"a":"b"}', "end_turn"))
    assert _wolaj(sdk, "claude-sonnet-5-6", schema_json=SCHEMAT) == ('{"a":"b"}', "end_turn")
    sdk = Anthropic(('{"a":', cl.STOP_SCHEMAT), ('{"a":', cl.STOP_SCHEMAT))
    assert _wolaj(sdk, "claude-sonnet-5-6", schema_json=SCHEMAT) == ("", cl.STOP_SCHEMAT)


@pytest.mark.parametrize("odp", [("{", cl.STOP_SCHEMAT), ("{", "stop", cl.STOP_SCHEMAT)])
def test_porazka_schematu_przez_openroutera(odp):
    assert _wolaj(OpenAI(odp), "claude-sonnet-5-6", cl.PROVIDER_OPENROUTER) == ("", cl.STOP_SCHEMAT)


# --- 6. pusty wynik jest glosny --------------------------------------------------------

def _snapshot():
    import opowiesci_ai as oai
    from unittest.mock import MagicMock
    return oai, MagicMock(ostatnie_tury=[], postacie_aktywne=[], stan_poprzedni={}, numer_tury=7)


@pytest.mark.parametrize("stop", ["max_tokens", "end_turn"])
def test_puste_streszczenie_nie_zwija_historii(monkeypatch, stop):
    oai, snap = _snapshot()
    monkeypatch.setattr(oai, "_wywolaj_claude", lambda *a, **k: ("  ", stop))
    with pytest.raises(oai.BladOdrzuceniaAI):
        oai.streszczaj_kontekst(None, snap)


def test_urwane_streszczenie_nie_zastepuje_historii(monkeypatch):
    oai, snap = _snapshot()
    monkeypatch.setattr(oai, "_wywolaj_claude", lambda *a, **k: ("Bohater wszedł do", "max_tokens"))
    with pytest.raises(oai.BladDlugosciOdpowiedzi):
        oai.streszczaj_kontekst(None, snap)
    monkeypatch.setattr(oai, "_wywolaj_claude", lambda *a, **k: ("Bohater wszedł do lasu.", "end_turn"))
    assert oai.streszczaj_kontekst(None, snap)


def test_pusty_tytul_dostaje_etykiete(monkeypatch):
    import przepisy_rezysera as pr
    import rezyser_ai as ra
    monkeypatch.setattr(cl, "wywolaj_llm", lambda *a, **k: ("", "max_tokens"))
    przepis = pr.zaladuj_przepis("tytuly", "pl")
    wynik = ra.nadaj_tytuly_rozdzialom(None, przepis, "Rozdział 1\n" + "Treść. " * 40)
    assert len(wynik.tytuly) == 1 and "(" in wynik.tytuly[0]


def test_pusty_blok_tlumaczenia_to_blad(monkeypatch):
    import tlumacz_ai as ta
    monkeypatch.setattr(cl, "wywolaj_llm", lambda *a, **k: (" ", "end_turn"))
    with pytest.raises(RuntimeError, match="empty translation"):
        ta._tlumacz_blok(None, "m", "S.", "Treść bloku.", "")


def _kolejka_callafter(monkeypatch, modul):
    """CallAfter jak w wx: wykonanie dopiero PO powrocie workera."""
    kolejka = []
    monkeypatch.setattr(modul.wx, "CallAfter", lambda f, *a, **k: kolejka.append((f, a, k)))
    return kolejka


def test_blad_visualize_dociera_do_gracza(monkeypatch):
    import gui_opowiesci as go
    from unittest.mock import MagicMock
    kolejka, blad, panel = _kolejka_callafter(monkeypatch, go), ValueError("x"), MagicMock()

    def _padnij(**_kw):
        raise blad

    monkeypatch.setattr(go.oai, "wygeneruj_wizualizacje", _padnij)
    go.OpowiesciPanel._visualize_worker(panel, None, "smok")
    for f, a, k in kolejka:
        f(*a, **k)
    panel._obsluz_blad.assert_called_once_with(blad, tura=False)


@pytest.mark.parametrize("tekst", ["", "  "])
def test_pusta_proza_rezysera_to_blad_a_nie_sukces(monkeypatch, tekst):
    import gui_rezyser as gr
    import rezyser_ai as ra
    from unittest.mock import MagicMock
    kolejka, panel = _kolejka_callafter(monkeypatch, gr), MagicMock()
    monkeypatch.setattr(gr.rai, "generuj_fragment", lambda **_kw: ra.WynikGeneracji(
        tekst_odpowiedzi=tekst, odrzucone=False, uzyty_sufiks=""))
    gr.RezyserPanel._wyslij_worker(
        panel, MagicMock(format_wyjscia="tekst"), None, "Pisz.", "p", True)
    (f, a, _k), = kolejka
    assert f is panel._on_wyslij_error and a == (gr.t("rezyser.postprod_pusta_tresc"),)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
