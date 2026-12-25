"""test_thinking_dialekty.py - czytelne myslenie i dialekty zapasowe (v19.24).

Od 19.24 kazde wywolanie Anthropic mysli: `adaptive` ze streszczeniem, jawny
effort i zapas tokenow. Model, ktory adaptive odrzuci, schodzi na dialekt "bez
myslenia" (`disabled` / `between_tools` / pominiety). Kontrakty, wszystkie przez
WYKONANIE na atrapie SDK (zero sieci):

  1. payload startowy jest jeden dla obu klientow (`core_llm`, `tlumacz_rdzen`);
  2. 400 na jednym wariancie -> nastepny, NIGDY dwa razy ten sam (bez petli),
     a po wyczerpaniu - oryginalny wyjatek; sesja pamieta wynik;
  3. komunikat 400 o `disabled` wspomina `output_config` - NIE moze zdjac
     structured outputs (regresja kolejnosci w `_co_odrzucono`);
  4. 400 o samym efforcie nie wylacza myslenia, a 400 o `temperature` - ktorej
     nie wysylamy - leci wyzej zamiast identycznego ponowienia.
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
BLAD_ADAPTIVE = "adaptive thinking is not supported on this model"
BLAD_BETWEEN ='"thinking.type.between_tools" is not supported for this model.'
SCHEMAT = {"type": "object", "properties": {"a": {"type": "string"}},
           "required": ["a"], "additionalProperties": False}


START = {"type": "adaptive", "display": "summarized"}


@pytest.fixture(autouse=True)
def _czysta_sesja(monkeypatch):
    monkeypatch.setattr(cl, "_DIALEKT_SESJI", {})
    monkeypatch.setattr(cl, "_BEZ_EFFORTU", set())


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


# --- 1. payload startowy ----------------------------------------------------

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


@pytest.mark.parametrize("wywolaj", [_anthropic, _rdzen])
@pytest.mark.parametrize("model", [
    "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-sonnet-5"])
def test_kazdy_model_startuje_od_czytelnego_myslenia(wywolaj, model):
    wynik, wyslane = wywolaj(model, ["ok"])
    assert wynik in ("ok", {1: "Talo"}), "the thinking block leaked into the text"
    w, = wyslane
    assert w["thinking"] == START
    assert w["output_config"]["effort"] == cl.EFFORT_MYSLENIA == "medium"
    assert w["max_tokens"] == 1000 + cl.ZAPAS_TOKENOW_MYSLENIA
    assert "extra_body" not in w, "temperature sent to a model that rejects it"


# --- 2. drabina bez petli -----------------------------------------------------

def test_rozpoznanie_thinking_przed_output_config():
    assert cl._co_odrzucono(_Blad400(BLAD_DISABLED)) == "thinking"
    assert cl._co_odrzucono(_Blad400(BLAD_BETWEEN)) == "thinking"
    assert cl.czy_odrzucono_thinking(_Blad400(BLAD_DISABLED))
    assert cl._co_odrzucono(_Blad400(BLAD_DISABLED_ZYWY)) == "thinking"


def test_zywy_komunikat_przechodzi_na_between_tools():
    _t, wyslane = _anthropic(
        "egzotyk-6", [_Blad400(BLAD_ADAPTIVE), _Blad400(BLAD_DISABLED_ZYWY), "ok"],
        schema_json=SCHEMAT)
    assert wyslane[2]["thinking"] == {"type": "between_tools"}
    assert set(wyslane[2]["output_config"]) == {"format"}
    assert wyslane[2]["max_tokens"] == 1000


def test_core_llm_nieznany_model_przechodzi_dialekty_po_kolei():
    _t, wyslane = _anthropic(
        "egzotyk-1", [_Blad400(BLAD_ADAPTIVE), _Blad400(BLAD_DISABLED),
                      _Blad400(BLAD_BETWEEN), "ok"])
    assert [w.get("thinking") for w in wyslane] == [
        START, {"type": "disabled"}, {"type": "between_tools"}, None]
    # Ostatni wariant = model mysli zawsze, wiec effort i zapas wracaja.
    assert wyslane[-1]["output_config"] == {"effort": "medium"}
    assert wyslane[-1]["max_tokens"] == 1000 + cl.ZAPAS_TOKENOW_MYSLENIA


def test_starszy_model_placi_za_odrzucone_adaptive_raz():
    for proba in ([_Blad400(BLAD_ADAPTIVE), "ok"], ["ok"]):
        _t, wyslane = _anthropic("claude-haiku-4-5", proba)
    w, = wyslane
    assert w["thinking"] == {"type": "disabled"} and w["max_tokens"] == 1000
    assert "output_config" not in w


def test_core_llm_wyczerpane_dialekty_rzucaja_zamiast_petli():
    # adaptive + 3 dialekty + pominiety `thinking` bez `effort` = 5 prob.
    with pytest.raises(_Blad400):
        _anthropic("egzotyk-2", [_Blad400(BLAD_DISABLED)] * 5 + ["ok"])


def test_blad_disabled_nie_zdejmuje_structured_outputs():
    _t, wyslane = _anthropic(
        "egzotyk-3", [_Blad400(BLAD_DISABLED), "ok"], schema_json=SCHEMAT)
    assert len(wyslane) == 2
    assert "format" in wyslane[1]["output_config"], "the thinking 400 cost structured outputs"


def test_rdzen_nieznany_model_przechodzi_dialekty():
    _m, wyslane = _rdzen("egzotyk-4", [_Blad400(BLAD_DISABLED), "ok"])
    assert [w.get("thinking") for w in wyslane] == [
        START, {"type": "disabled"}]


def test_rdzen_wyczerpane_dialekty_rzucaja():
    with pytest.raises(_Blad400):
        _rdzen("egzotyk-5", [_Blad400(BLAD_DISABLED)] * 5 + ["ok"])


# --- 3. jeden poziom myslenia, bez przelacznikow -------------------------------

def test_poziom_myslenia_nie_ma_przelacznika():
    """Tryb quality (18.11) i `myslenie_dev` (19.20) nie wracaja bocznymi drzwiami."""
    import inspect
    import tlumacz_ai as ta
    import tlumacz_rdzen as tr
    for fn in (cl.wywolaj_llm, cl._wywolaj_anthropic, tr.wywolaj_llm):
        parametry = inspect.signature(fn).parameters
        assert not {"thinking_budget", "myslenie", "effort"} & set(parametry), fn
    assert "tryb_quality" not in inspect.signature(ta.tlumacz_dlugi_tekst).parameters
    assert not hasattr(cl.KlientLLM(cl.PROVIDER_ANTHROPIC, None), "myslenie_dev")


@pytest.mark.parametrize("wywolaj", [_anthropic, _rdzen])
def test_odrzucony_effort_nie_wylacza_myslenia(wywolaj):
    _t, wyslane = wywolaj("claude-sonnet-5-5",
                          [_Blad400("effort is not supported on this model"), "ok"])
    assert wyslane[1]["thinking"] == START
    assert "effort" not in wyslane[1].get("output_config", {})
    assert wyslane[1]["max_tokens"] == 1000 + cl.ZAPAS_TOKENOW_MYSLENIA


def test_myslenie_czytelne_trafia_do_zapisu_tylko_gdy_wolajacy_zbiera():
    def _wolaj(klient):
        cl.wywolaj_llm(klient, model="claude-sonnet-5-5", system="S.",
                       messages=[{"role": "user", "content": "Hi"}],
                       max_tokens=100, temperature=0.3, timeout=30.0)

    klient = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                          sdk=_MockSDK([("ok", "  Wazę termin X.  "), ("ok", "")], []))
    klient.myslenie_zapis = []
    for _ in range(2):              # druga odpowiedz: pusty blok (display omitted)
        _wolaj(klient)
    assert klient.myslenie_zapis == ["Wazę termin X."]
    bez_zapisu = cl.KlientLLM(provider=cl.PROVIDER_ANTHROPIC,
                              sdk=_MockSDK([("ok", "myslenie")], []))
    _wolaj(bez_zapisu)
    assert bez_zapisu.myslenie_zapis is None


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
