"""test_thinking_dialekty.py - "bez myslenia" w dialekcie modelu (migracja Sonnet 5.5, v19.9).

Sonnet 5.5 odrzuca `thinking={"type": "disabled"}` (400) i chce `between_tools`;
kazdy inny model odrzuca `between_tools`; Opus 5.5 / Fable nie pozwalaja
wylaczyc myslenia wcale. Kontrakty, wszystkie przez WYKONANIE na atrapie SDK
(zero sieci):

  1. payload startowy trafia w dialekt modelu (oba klienty: `core_llm`
     i `tlumacz_rdzen`), wiec domyslny model nie placi jalowym 400;
  2. 400 na jednym dialekcie -> nastepny, NIGDY dwa razy ten sam (bez petli),
     a po wyczerpaniu - oryginalny wyjatek;
  3. komunikat 400 o `disabled` wspomina `output_config` - NIE moze zdjac
     structured outputs (regresja kolejnosci w `_co_odrzucono`);
  4. runtime nie mysli wcale: tryb quality usuniety w 19.18 (sekcja 3 pilnuje,
     ze nie wraca), a 400 o `temperature` - ktorej nie wysylamy - leci wyzej
     zamiast identycznego ponowienia i zapisu do autocache'u.
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

import core_llm as cl

# Tresc wzieta z przewodnika migracji Anthropic (Sonnet 5.5, breaking change 1).
BLAD_DISABLED = (
    '"thinking.type.disabled" is not supported for this model. Use '
    '"thinking.type.between_tools" for the lowest thinking setting, or '
    '"thinking.type.adaptive" and "output_config.effort" to control thinking '
    'behavior.'
)
# Tresc ZMIERZONA zywo 2026-09-29 (req_011CfYSdFmuMWjwAHoaDiTiN) - rozna od
# przewodnika: bez `thinking.type` i bez `output_config`.
BLAD_DISABLED_ZYWY = (
    'To turn thinking off on this model, send "thinking": {"type": '
    '"between_tools"} instead of {"type": "disabled"}. The model does not think '
    'before responding. The short updates it writes between tool calls come back '
    'as thinking blocks.'
)
BLAD_BETWEEN ='"thinking.type.between_tools" is not supported for this model.'
SCHEMAT = {"type": "object", "properties": {"a": {"type": "string"}},
           "required": ["a"], "additionalProperties": False}


class _Blad400(Exception):
    status_code = 400

    def __init__(self, tresc):
        super().__init__(f"Error code: 400 - {tresc}")


class _MockSDK:
    def __init__(self, odpowiedzi, wyslane):
        self._odpowiedzi = list(odpowiedzi)
        self._wyslane = wyslane
        self.messages = self

    def with_options(self, **_kwargs):
        return self

    def create(self, **kwargs):
        # Kopia: drabina mutuje kwargs miedzy probami.
        self._wyslane.append(json.loads(json.dumps(kwargs)))
        pozycja = self._odpowiedzi.pop(0)
        if isinstance(pozycja, Exception):
            raise pozycja
        # (tekst, myslenie) = odpowiedz z czytelnym streszczeniem myslenia.
        tekst, myslenie = pozycja if isinstance(pozycja, tuple) else (pozycja, "")
        resp = SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking=myslenie),
                     SimpleNamespace(type="text", text=tekst)],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )
        resp._request_id = "req_TEST"
        return resp


def _anthropic(model, odpowiedzi, **extra):
    wyslane = []
    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                          sdk=_MockSDK(odpowiedzi, wyslane))
    tekst, _stop = cl._wywolaj_anthropic(
        klient, model, "System.", [{"role": "user", "content": "Hi"}],
        max_tokens=1000, temperature=0.85, timeout=30.0, **extra)
    return tekst, wyslane


def _rdzen(model, odpowiedzi):
    import tlumacz_rdzen as tr

    wyslane = []
    odp = json.dumps({"translations": [{"id": 1, "target": "Talo"}]})
    mapa = tr.wywolaj_llm(
        cl.KlientLLM(cl.PROVIDER_ANTHROPIC, _MockSDK(
            [o if isinstance(o, Exception) else odp for o in odpowiedzi], wyslane)),
        model=model, system="Translate.", nazwa_celu="Suomi", kod="fi",
        pozycje=[(1, "pole", "Dom")], max_tokens=1000,
    )
    return mapa, wyslane


# --- 1. dialekt startowy ----------------------------------------------------

def test_dialekt_per_model():
    assert cl.thinking_bez_myslenia("claude-sonnet-5-5") == {"type": "between_tools"}
    # Kolizja prefiksow: `claude-sonnet-5` NIE moze dostac dialektu 5.5.
    assert cl.thinking_bez_myslenia("claude-sonnet-5") == {"type": "disabled"}
    assert cl.thinking_bez_myslenia("claude-haiku-4-5") == {"type": "disabled"}
    assert cl.thinking_bez_myslenia("claude-opus-5-5") is None
    assert cl.thinking_bez_myslenia("claude-sonnet-5-6") is None
    assert cl.thinking_bez_myslenia("claude-opus-5-6") is None
    assert cl.thinking_bez_myslenia("claude-fable-5-1") is None
    # Opus 5 (bez `-5`) to wciaz `disabled` - kolizja prefiksow w druga strone.
    assert cl.thinking_bez_myslenia("claude-opus-5") == {"type": "disabled"}


def test_core_llm_sonnet55_jedna_proba_between_tools():
    tekst, wyslane = _anthropic("claude-sonnet-5-5", ["ok"])
    assert tekst == "ok", "the thinking block leaked into the text"
    assert len(wyslane) == 1
    assert wyslane[0]["thinking"] == {"type": "between_tools"}
    assert "extra_body" not in wyslane[0], "temperature sent to a model that rejects it"


def test_core_llm_opus55_bez_parametru_thinking():
    _t, wyslane = _anthropic("claude-opus-5-5", ["ok"])
    assert len(wyslane) == 1 and "thinking" not in wyslane[0]


def test_rdzen_sonnet55_jedna_proba_between_tools():
    mapa, wyslane = _rdzen("claude-sonnet-5-5", ["ok"])
    assert mapa == {1: "Talo"} and len(wyslane) == 1
    assert wyslane[0]["thinking"] == {"type": "between_tools"}


def test_rdzen_stary_model_dalej_disabled():
    _m, wyslane = _rdzen("claude-sonnet-5", ["ok"])
    assert wyslane[0]["thinking"] == {"type": "disabled"}


# --- 2. drabina bez petli -----------------------------------------------------

def test_rozpoznanie_thinking_przed_output_config():
    assert cl._co_odrzucono(_Blad400(BLAD_DISABLED)) == "thinking"
    assert cl._co_odrzucono(_Blad400(BLAD_BETWEEN)) == "thinking"
    assert cl.czy_odrzucono_thinking(_Blad400(BLAD_DISABLED))
    assert cl._co_odrzucono(_Blad400(BLAD_DISABLED_ZYWY)) == "thinking"


def test_zywy_komunikat_przechodzi_na_between_tools():
    _t, wyslane = _anthropic(
        "egzotyk-6", [_Blad400(BLAD_DISABLED_ZYWY), "ok"], schema_json=SCHEMAT)
    assert wyslane[1]["thinking"] == {"type": "between_tools"}
    assert "format" in wyslane[1]["output_config"]


def test_core_llm_nieznany_model_przechodzi_dialekty_po_kolei():
    _t, wyslane = _anthropic(
        "egzotyk-1", [_Blad400(BLAD_DISABLED), _Blad400(BLAD_BETWEEN), "ok"])
    assert [w.get("thinking") for w in wyslane] == [
        {"type": "disabled"}, {"type": "between_tools"}, None]


def test_core_llm_wyczerpane_dialekty_rzucaja_zamiast_petli():
    # 3 dialekty + pominiety `thinking` bez `effort` = 4 proby; piata byla by petla.
    with pytest.raises(_Blad400):
        _anthropic("egzotyk-2", [_Blad400(BLAD_DISABLED)] * 4 + ["ok"])


def test_blad_disabled_nie_zdejmuje_structured_outputs():
    _t, wyslane = _anthropic(
        "egzotyk-3", [_Blad400(BLAD_DISABLED), "ok"], schema_json=SCHEMAT)
    assert len(wyslane) == 2
    assert "format" in wyslane[1]["output_config"], "the thinking 400 cost structured outputs"


def test_rdzen_nieznany_model_przechodzi_dialekty():
    _m, wyslane = _rdzen("egzotyk-4", [_Blad400(BLAD_DISABLED), "ok"])
    assert [w.get("thinking") for w in wyslane] == [
        {"type": "disabled"}, {"type": "between_tools"}]


def test_rdzen_wyczerpane_dialekty_rzucaja():
    with pytest.raises(_Blad400):
        _rdzen("egzotyk-5", [_Blad400(BLAD_DISABLED)] * 4 + ["ok"])


# --- 3. runtime nie mysli (tryb quality usuniety w 19.18) ----------------------

def test_runtime_nie_przyjmuje_juz_myslenia():
    import inspect
    import tlumacz_ai as ta
    for fn in (cl.wywolaj_llm, cl._wywolaj_anthropic):
        parametry = inspect.signature(fn).parameters
        assert "thinking_budget" not in parametry and "myslenie" not in parametry
    assert "tryb_quality" not in inspect.signature(ta.tlumacz_dlugi_tekst).parameters
    for nazwa in ("EFFORT_QUALITY", "_zdejmij_effort"):
        assert not hasattr(cl, nazwa), nazwa
    for nazwa in ("THINKING_BUDGET_QUALITY", "_PROMPT_QUALITY", "zapisz_myslenie"):
        assert not hasattr(ta, nazwa), nazwa


def test_runtime_wysyla_tylko_dialekt_bez_myslenia():
    _t, wyslane = _anthropic("claude-sonnet-5-5", ["ok"], schema_json=SCHEMAT)
    w = wyslane[0]
    assert w["thinking"] == {"type": "between_tools"}
    assert "effort" not in w.get("output_config", {})
    assert w["max_tokens"] == 1000


def _anthropic_myslacy(odpowiedzi, **extra):
    wyslane = []
    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                          sdk=_MockSDK(odpowiedzi, wyslane), myslenie_dev="high")
    tekst, _stop = cl.wywolaj_llm(
        klient, model="claude-sonnet-5-5", system="System.",
        messages=[{"role": "user", "content": "Hi"}],
        max_tokens=1000, temperature=0.3, timeout=30.0, **extra)
    return tekst, wyslane


def test_myslenie_dev_adaptive_z_effortem_i_doplata():
    """v19.20: kanal dev-only (`_docs`) - adaptive + effort, schemat nietkniety."""
    tekst, wyslane = _anthropic_myslacy(["ok"], schema_json=SCHEMAT)
    w = wyslane[0]
    assert tekst == "ok"
    # `display: summarized` - domyslne `omitted` daje myslenie oplacone i puste.
    assert w["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert w["output_config"]["effort"] == "high"
    assert w["output_config"]["format"]["schema"] == SCHEMAT
    assert w["max_tokens"] == 1000 + cl.ZAPAS_TOKENOW_MYSLENIA_DEV


def test_myslenie_dev_odrzucone_wraca_do_dialektu_bez_myslenia():
    _t, wyslane = _anthropic_myslacy([_Blad400("effort is not supported on this model"), "ok"])
    assert len(wyslane) == 2
    assert wyslane[1]["thinking"] == {"type": "between_tools"}
    assert "output_config" not in wyslane[1]


def test_myslenie_czytelne_trafia_do_zapisu_tylko_gdy_wolajacy_zbiera():
    wyslane = []
    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC, myslenie_dev="high",
                          sdk=_MockSDK([("ok", "  Wazę termin X.  "), ("ok", "")], wyslane))
    klient.myslenie_zapis = []
    for _ in range(2):              # druga odpowiedz: pusty blok (display omitted)
        cl.wywolaj_llm(klient, model="claude-sonnet-5-5", system="S.",
                       messages=[{"role": "user", "content": "Hi"}],
                       max_tokens=100, temperature=0.3, timeout=30.0)
    assert klient.myslenie_zapis == ["Wazę termin X."]
    bez_zapisu = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                              sdk=_MockSDK([("ok", "myslenie")], []))
    cl.wywolaj_llm(bez_zapisu, model="claude-sonnet-5-5", system="S.",
                   messages=[{"role": "user", "content": "Hi"}],
                   max_tokens=100, temperature=0.3, timeout=30.0)
    assert bez_zapisu.myslenie_zapis is None


def test_runtime_nie_ustawia_myslenia_dev():
    """Myslenie zostaje w dev-tools: zaden modul runtime nie ustawia pola."""
    import re
    from pathlib import Path
    korzen = Path(__file__).parent
    # `tlumacz_rdzen` (od audytu 19.20): mapuje `myslenie=True` brata od akcentow
    # na effort OpenRoutera; importuja go wylacznie bracia `buduj_wielojezyczne_*`.
    wolno = {"core_llm.py", "buduj_wielojezyczne_docs.py", "tlumacz_rdzen.py"}
    ustawia = re.compile(r"myslenie_dev\s*=(?!=)")
    winni = [p.name for p in korzen.glob("*.py")
             if p.name not in wolno and not p.name.startswith("test_")
             and ustawia.search(p.read_text(encoding="utf-8"))]
    assert not winni, winni


def test_400_o_temperature_leci_wyzej_bez_ponowienia(tmp_path, monkeypatch):
    """Audyt 19.18: szczebel `temperature` ponawial identyczny payload i dopisywal
    model Anthropic do trwalego autocache'u, choc temperature nie wysylamy."""
    cache = tmp_path / "modele_bez_temperatury.json"
    monkeypatch.setattr(cl, "_sciezka_cache_samplingu", lambda: str(cache))
    wyslane = []
    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC, sdk=_MockSDK(
        [_Blad400("`temperature` is deprecated for this model."), "ok"], wyslane))
    try:
        cl._wywolaj_anthropic(klient, "egzotyk-9", "S.", [{"role": "user", "content": "x"}],
                              max_tokens=10, temperature=0.85, timeout=5.0)
    except _Blad400:
        pass
    else:
        raise AssertionError("a 400 about temperature must propagate to the caller")
    assert len(wyslane) == 1 and "temperature" not in json.dumps(wyslane[0])
    assert not cache.exists()


def test_klucze_trybu_quality_zniknely_ze_wszystkich_paczek():
    import yaml
    from pathlib import Path
    for plik in sorted(Path(__file__).parent.glob("dictionaries/*/gui/ui.yaml")):
        sekcja = yaml.safe_load(plik.read_text(encoding="utf-8"))["poliglota"]
        assert not [k for k in sekcja if k.startswith("chk_quality")], plik


# --- 4. galaz awaryjna (znaleziska audytu v19.9, odtworzone 1:1) ----------------

class _SDKPoPayloadzie:
    """Model, ktory przyjmuje tylko `between_tools` i nie zna `output_config`.

    Odrzucenie schematu przychodzi NIEROZPOZNANYM komunikatem, wiec drabina
    idzie galezia awaryjna - ta nie moze wskrzesic dialektu, ktory API juz
    odrzucilo.
    """

    def __init__(self, wyslane):
        self._wyslane = wyslane
        self.messages = self

    def with_options(self, **_kwargs):
        return self

    def create(self, **kwargs):
        self._wyslane.append(json.loads(json.dumps(kwargs)))
        if kwargs.get("thinking") != {"type": "between_tools"}:
            raise _Blad400(BLAD_DISABLED_ZYWY)
        if "output_config" in kwargs:
            raise _Blad400("Invalid request body")
        return _MockSDK(["ok"], []).create()


def _po_payloadzie(**extra):
    wyslane = []
    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                          sdk=_SDKPoPayloadzie(wyslane))
    tekst, _ = cl._wywolaj_anthropic(
        klient, "egzotyk-7", "S.", [{"role": "user", "content": "x"}],
        max_tokens=100, temperature=1.0, timeout=5.0, schema_json=SCHEMAT, **extra)
    return tekst, wyslane


def _slad(wyslane):
    return [(w.get("thinking", {}).get("type") if w.get("thinking") else None,
             "output_config" in w) for w in wyslane]


def test_awaryjnie_nie_wskrzesza_odrzuconego_dialektu():
    tekst, wyslane = _po_payloadzie()
    assert tekst == "ok", _slad(wyslane)
    assert wyslane[-1]["thinking"] == {"type": "between_tools"}


def test_effort_bez_pelnej_sciezki_to_thinking():
    assert cl._co_odrzucono(_Blad400("effort is not supported on this model")) == "thinking"

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
