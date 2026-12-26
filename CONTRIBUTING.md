# Contributing

Thanks for your interest in **Reżyser Audio GPT** — an accessibility-first
(NVDA/screen-reader) desktop app built with wxPython. The project is rooted in
Polish: the application UI ships in 9 languages, but the **developer tooling and
most code comments are written in Polish**, because that is the maintainer's
working language.

To keep the repo approachable for non-Polish-speaking contributors, the dev
tools follow one rule: **anything that tells you what a tool does, how to run it,
or why it failed is in English.** Routine progress chatter may still appear in
Polish — use the emoji and the English error/summary lines to navigate it.

Concretely, these are English: `--help` texts (including `metavar`), every `❌`
and `⚠️` line, the `====` banner of a result block and the verdict lines under it,
and the message of an exception that aborts a tool — including the reasons a tool
collects into a list that its abort message then joins.
These may stay Polish: per-item progress (`🌍 fi/manual.yaml …`, `✅ fi/manual.yaml:
OK`, `⏭️ skipping`, `ℹ️ 14 units`) and code comments. `audyt_leakow.py
--bramka-kontrakt` checks the first group and fails on a regression (the release
build refuses to run, too), and it deliberately ignores the second group, because a verdict
`✅` and a progress `✅` cannot be told apart mechanically. Polish **code
identifiers** quoted inside an English sentence (flag names such as
`--tylko-walidacja`, file names such as `finski.yaml`, constants such as
`KLASY_POL`) are correct and are masked by the gate rather than reported. An abort
message is usually one short phrase, so after that masking the gate needs fewer
letters before it asks `lingua` for a verdict there than it does elsewhere.

**Outside the contract: the maintainer's tools.** `odpowiedz_lokalnie.py` and everything
under `.github/scripts/` (the issue bots, release-notes extraction, the dev-patch sync, the
release-cycle check) run only with the maintainer's `gh` session or inside GitHub Actions,
so their console output is Polish by decision (19.20) and the gate does not scan them.
When a contributor tool needs one of them, it reads machine output (`cykl_wersji.py
--json`) and writes its own English sentence — `audyt_zaleznosci.py` does exactly that.

## Emoji status legend (canonical)

Every dev tool uses the same status emoji. Read them first:

| Emoji | Meaning |
|-------|---------|
| ✅ | success |
| ⚠️ | warning (often actionable — read it) |
| ❌ | error / fatal (the run stopped or a step failed) |
| ℹ️ | informational note |
| ⏭️ | skipped (nothing to do for this item) |

Other emoji (🌍 per-language, 🔎 filter, 📄 loaded, 📋 checklist, 💾 saved, 🎬/📚/🎙️ …)
are decorative step markers — they label a phase, not a status.

## Setup

```sh
# Windows
setup_dev.bat
# Linux / macOS (the SOURCE runs cross-platform; only the frozen release is Windows-only)
./setup_dev.sh
```

Then activate the environment once per terminal and use plain `python`:

```sh
source .venv/Scripts/activate     # Git Bash on Windows
.venv\Scripts\Activate.ps1        # PowerShell
source .venv/bin/activate         # Linux / macOS
python <script>.py
```

The activation lasts until you close that terminal. In VS Code you usually get it
for free: if you created the environment with **Python: Create Environment** (or
selected the interpreter) and left terminal auto-activation on, every new
integrated terminal starts activated — check for the `(.venv)` prefix in the
prompt.

Without activation, `python` resolves to whatever interpreter is first on your
`PATH`, and the failure is misleading rather than obvious: a system Python will
get through the imports it happens to have and then stop at the first one it does
not (`ModuleNotFoundError: No module named 'tiktoken'`), which reads like a
missing dependency instead of the wrong interpreter. So if you skip activation —
or work from a tool that starts a **fresh shell for every command**, which is
what automated agents do — call the interpreter by path instead:

```sh
.venv/Scripts/python <script>.py        # Windows venv layout
.venv/bin/python <script>.py            # Linux / macOS layout
```

AI-backed tooling reads keys from **`golden_key.env`** in the repo root
(git-ignored). Set `ANTHROPIC_API_KEY` (`sk-ant-…`), `OPENROUTER_API_KEY`
(`sk-or-…`), or both — see the contract below. The **application at runtime** can
also be pointed at OpenRouter with `LLM_PROVIDER=openrouter` (since v19.11;
`LLM_MODEL` optional — without it the Claude model of each recipe is mapped to its
OpenRouter id, `claude-sonnet-5-6` → `anthropic/claude-sonnet-5.6`), or at any
OpenAI-compatible endpoint with `LLM_PROVIDER=openai_compat` + `LLM_BASE_URL` +
`OPENAI_API_KEY` + `LLM_MODEL` (since v18.4). Claude stays the recommended quality
baseline — prompts are tuned for it.

**Provider contract for the dev tooling.** The translators send structured
requests (`{id, source}` → `{id, target}`) whose shape must be enforced by the API:
natively on Anthropic, as a strict `json_schema` on OpenRouter. An arbitrary
OpenAI-compatible endpoint gives no such promise. So:

* **Anthropic and OpenRouter are two accounts, one first and the other a
  fallback.** By default Anthropic goes first. With `LLM_PROVIDER=openrouter`
  the order flips: OpenRouter first (honoring `LLM_MODEL`), Anthropic as the
  fallback (the native counterpart of an `anthropic/…` `LLM_MODEL`, otherwise the
  tool's default model).
* **At startup the switch is automatic:** a missing first key falls back
  silently, a malformed one (or HTTP 401 on the first call) falls back with a
  warning. **During a run it is opt-in**, because the other account is billed
  separately: on a rate limit or exhausted credits the tool asks once
  (`y/n`), and a non-interactive session stops unless you pass
  `--provider-fallback` (every `buduj_wielojezyczne_*.py` accepts it).
* `LLM_PROVIDER=openai_compat` is honored by exactly one tool,
  `buduj_wielojezyczne_docs.py`, which translates long *prose* through the same
  engine the shipped app uses (text in, text out). The other translators
  **ignore** it and go Anthropic-first (they say so on startup rather than
  failing silently).
* on the docs tool, a compat endpoint works but is **not** shape-checked by the API,
  and the prompts are tuned for Claude — read that draft with extra care. Because
  that warning would otherwise scroll away under minutes of progress output, the
  docs tool asks you to confirm the endpoint before it spends anything; pass
  `-y`/`--yes` to accept the contract up front (CI, automation, or simply a run you
  have confirmed before);
* none of this affects the audit and validation modes (`--audyt`,
  `--tylko-walidacja`, `audyt_leakow.py`), which need **no key at all**. If you are
  reviewing packs rather than generating them, you can work without any API access.

## Developer tools you may need

Run any of these from the repo root, with the environment active (see Setup).
Pass `--help` for full usage (help text is in English).

| Tool | What it does |
|------|--------------|
| `generuj_dokumentacje.py [-v | --waliduj]` | Regenerates `docs/*.txt` from `dictionaries/*/gui/dokumentacja/*.yaml`. `-v` = generate **and** hard-check. Run before committing doc changes. While `VERSION` carries a suffix (`19.20.0-WIP` — a cycle is open) the lines that show the version number keep the number the files already have, so regenerated docs can be committed together with the template change; only the release commit, without the suffix, moves that number. |
| `buduj_wielojezyczne_ui.py` | Batch-translates UI strings (`gui/ui.yaml`) from the Polish source into the other languages. Surgical mode: `-k <dotted.key>`. Review workflow: a full run always lands as a draft → review → `-f`/`--finalizuj`. |
| `buduj_wielojezyczne_docs.py` | Batch-translates the manuals (`gui/dokumentacja/*.yaml`) pl → others. Same draft → review → `-f` workflow. The model's readable thinking summary for each section lands in `skrypty/myslenie_<code>_<file>_<key>.md` — read it next to the draft: it shows the terminology calls the model made (what it left in English, how it rendered a mode name). A section rejected twice by the length/preamble gate is saved as `skrypty/odrzut_*.md` (both attempts); if the rejection was wrong, fix the better attempt and accept it with `-l <code> -t <file> -k <key> --przyjmij-probe <1|2>` (zero API). |
| `buduj_wielojezyczne_tryby.py` | Batch-translates the Director's **recipes** (`<code>/rezyser/*.yaml` — prompt templates, GUI labels, developer comments) pl → others. Same draft → review → `-f` workflow, plus `--tylko-walidacja` (no API) to audit existing packs against each other. Re-running it on an EXISTING recipe rewrites the whole file, reviewed text included — for a small change splice only the changed rules into the pack from git HEAD (see the recipe checklist in `przeglad_tlumaczen.py`). |
| `buduj_wielojezyczne_opowiesci.py` | Batch-translates the **Tales** recipes (`<code>/opowiesci/*.yaml` — the narrative engine's system prompts, the vial mechanic, Quick Start presets) pl → others. Same draft → review → `-f` workflow and `--tylko-walidacja` (no API). Light `--fiolka` mode translates only the vial effect seeds a pack is MISSING and appends them, touching nothing else. `zaczatki.yaml` is excluded from `--wszystkie`: the presets are literature written per language, so name them explicitly if you really want a machine starting point. |
| `buduj_wielojezyczne_poliglota.py` | Batch-translates the **Polyglot** rules (`<code>/szyfry/*.yaml` plus the three cleanup tools in `<code>/akcenty/`) pl → others. Same draft → review → `-f` workflow and `--tylko-walidacja` (no API). Two things are special: worked examples in `opis` are COMPUTED by the real engine and injected into the prompt (the model never does the arithmetic), and LANGUAGE DATA (vowel sets, abbreviation tables, hissing pattern, Caesar shift range, ISO code) is never rewritten in an existing pack — for a new one the tool derives what is computable and asks the model once for the rest. |
| `buduj_wielojezyczne_akcenty.py` | Audits and derives the **accent pairs** (`<code>/akcenty/<accent>.yaml`). Not a translator: an accent file is a phonetic rule for one ordered pair (language of the text → language of the synthesizer), so `de/akcenty/finski.yaml` shares nothing with `pl/akcenty/finski.yaml` but its target. `--audyt` (default, no API) is the only check that compares all 72 pairs against each other and against the real engine: file contract, dead rules — including rules the diacritic pre-pass silently eats — sequential shadowing, case parity, script coverage, and every worked example in `opis` recomputed by the engine. `--nowy-jezyk <code>` derives the pairs a new language is missing, in both directions, and never overwrites a pair that already exists; `--replay <pack>/<accent>` re-derives an existing pair against its hand-written original and restores it afterwards. |
| `tlumacz_rdzen.py`, `tlumacz_bramki.py`, `dev_konsola.py` | Shared engine room of every tool above — API client and structured-output call, the target-language registry, literal freezing, YAML comment surgery, round-trip dumping, draft banners (`_rdzen`), the anti-"meta instruction skip" prompt block, the structural fingerprint gate and the provider contract (`_bramki`), UTF-8 console setup for all dev tools (`_konsola`). Dev-only, no GUI imports; edit here rather than copying code into one more tool. |
| `audyt_leakow.py` | Leak detector and release **gate**: `--bramka` (docs + `ui.yaml`), `--bramka-py` (Polish hard-coded strings in `*.py`), `--bramka-kontrakt` (the language contract below, in the dev tools themselves — blocking like the other two since v19.16, in the release build too). All three compare against a committed baseline; regenerate with `--zapisz-baseline[-py|-kontrakt]` only after reviewing the diff. Needs the optional `lingua` dependency — without it the gate is skipped with a warning, never blocked. |
| `audyt_ciszy.py` | Release **gate** against silently skipping a YAML file. A file that cannot be parsed — or that parses into something other than the expected shape (a bare scalar, a list, `null` after its content was deleted) — must never disappear without a word: in a dev tool that is a fatal error, in the runtime an entry in the "Skipped rules" registry the user can read. The gate reads the AST and reports three classes: a `try` around a YAML load whose handler only does `return`/`continue`/`pass`, an unreported root-shape check, and `... or {}` on the load result. Needs no `lingua` and no network, so it runs for every contributor; its baseline is **empty**, so any hit is a regression. `--zapisz-baseline` only for a genuinely legitimate empty result. |
| `audyt_pism.py` | Release **gate** against a **mixed-script word** in the language packs: one word holding letters of two scripts (Latin / Cyrillic / Greek), e.g. `donастроить` — an auto-translator wrote part of the word in the wrong alphabet, and the result is valid Unicode that looks right on screen and to a speech synthesizer. It does NOT flag foreign script as such: legitimate Cyrillic lives in every pack (the Russian accent, "Русский" in the README language switcher, the encoding-repair example in the manual) and Greek letters are IPA (`/θ/`). Scans parsed YAML values of `dictionaries/**` (not comments, not keys); the `alfabet` field and regex escapes (`\b`, `\s`) are exempt by construction. The same detector (`tlumacz_bramki.slowa_mieszanego_pisma`) makes the shared translation core re-request such an item once, like mojibake. No `lingua`, no network; baseline **empty**. |
| `dev_yaml.py` | The loader implementing that standard for the dev tools: `wczytaj_lub_padnij` (a missing file is fatal too) and `wczytaj_jesli_jest` (a missing file returns `None`, anything else is fatal). Only the CALLER knows what a missing file of its own means, but nobody may treat a file that IS there, only broken, as absent. The YAML parser is injected (`parser=`), because two live here — `pyyaml` in the engine and the audit tools, `ruamel` in safe mode across the translator family — and they differ in YAML 1.1 vs 1.2 details. |
| `audyt_zaleznosci.py` | Release **gate** over `requirements.txt`: for every declared package it compares the version installed here with the latest on PyPI, and tells the two cases apart — a newer release our manifest **excludes** by a bound (a decision already made) versus one it still **allows** (nobody decided; you would get it from pip). The second case is a gate hit. Needs network; without it — or without `packaging` — it degrades loudly instead of reporting "clean". `--strict` exits 1 and is the check to run before choosing the shortened release procedure, because a dependency upgrade is not dev-tools-only. **Since v19.4.0 `build_release.py` applies that same strict verdict by default and refuses to build on a hit** — deliberately without the `FATAL` wording the other gates use, because an upstream release says nothing about our code being wrong; it only says nobody has decided. `build_release.py --no-strict` skips the audit entirely and exists for a critical hotfix you want out without touching dependencies. Every package has a **risk group** (`GRUPY_RYZYKA`): A — window, display and content (`wxpython`, `lingua-language-detector`, `markdown`, the PDF stack, `pyinstaller`, …) is upgraded only in the environment commit that opens each minor cycle, with the proof that fits the package; B — providers (`anthropic`, `openai`, `elevenlabs`, …) any time, after `inspect.signature` on the surface we call plus one live call; C — dev-only (`pytest`, `packaging`) any time, `pytest` being the proof. A package without a group is a gate hit. A bound that excludes an existing release must be **dated** in its own line, `pkg<X.Y  # hold: <version>`: an undated one is a hit, and a hold from an earlier minor than `VERSION` blocks the cycle-opening `X.Y.0` build (a patch build only warns), so a hold cannot outlive one cycle unnoticed. **Since v19.18 a hold also expires 60 days after the commit that last changed its line** (`git blame`; the version clock stops when nothing is released), and without git history for the manifest (a source archive, no git) the audit degrades loudly rather than calling an unaged hold green. A full audit writes the alarm-clock marker `skrypty/audyt_zaleznosci_ostatni.json` (date + items to decide); a degraded run never does. `--zamroz <version>` writes `pip freeze` to `skrypty/` unless it matches the previous freeze. See the comments at the top of `requirements.txt`. |
| `audyt_kreatora.py` | Release **gate** over the Rule Manager's own texts. The creator's templates and prompts DESCRIBE the engine, but nothing executes them: a change in the code does not break them in any visible way, the description simply starts lying and keeps lying until the next human reads it — and an AI agent handed such a prompt carries the false sentence out literally, so the falsehood becomes a finished file rather than a question. The gate renders every creator type and checks each thing the result names by name against the engine: module, symbol, pack file, path, written field, enumerated value, plus the render itself. **No baseline** — a lying description has no acceptable form. Needs neither `lingua` nor network; `build_release.py` runs it before the dependency gate. |
| `diagnoza_importow.py [--moduly] [--warn [FILE]] [--log FILE] [--kto MODULE]` | PyInstaller warnings that concern this project's own modules (see "Expected build warning" above), and an import probe of every module in its own process. Standard library only. |
| `co_uruchomic.py [--baza REV \| --pliki PATH ...]` | Turns the table "What you touched → what has an object" below into commands: reads it from this file (no copy of its own), takes the files changed since the last tag (uncommitted and untracked included; `--baza HEAD` for uncommitted only), prints the matching rows, one combined `pytest` command (changed test files included) and the changed `.py` files no row covers. A row whose wording says "new" matches added files only; "any other" takes what no earlier row took. |
| `przelicznik_testow.py [--sprawdz \| --zapisz]` | Recounts the `test_*.py` files and the tests pytest collects (`--collect-only`, nothing is executed, no network) and compares them with the sentence "There are N regression test files (M tests" in this file; also fails when this file names a `test_*.py` that does not exist. `--zapisz` writes the current numbers. Runs as a check inside `test_kanon_testow.py`. |
| `refresh_languages.py` | Syncs the target-language registry (`jezyki_docelowe.yaml`) with the `dictionaries/<code>/` folders. Run after adding/removing a language. `--strict` for a CI guard. An entry may also be a mapping `{nazwa, prog_rozdmuchania}` — an explicit, accepted length-ratio threshold for the manuals of that language; refresh preserves it. |
| `build_release.py` | Builds the PyInstaller release and the Inno Setup installer. |

> Machine translations are **always** reviewed for hallucinations before being
> finalized. A full (re)translation always lands as a draft and writes a review
> checklist to `skrypty/` (`przeglad_ui.md` / `przeglad_docs.md` /
> `przeglad_tryby.md` / `przeglad_opowiesci.md` / `przeglad_poliglota.md` /
> `przeglad_akcenty.md`); finalize with `-f` once reviewed.

### Expected build warning: `Hidden import "tzdata" not found!`

`build_release.py` prints this once and keeps going. **It is correct, and installing
`tzdata` to silence it is the wrong move** — it would add 1.7 MiB in 605 files to the
end user's package for a code path this project does not have.

Where it comes from: `pydantic` (a dependency of `anthropic`, `openai` and `elevenlabs`)
imports `zoneinfo` at module level, so `zoneinfo` enters the import graph; the
`pyinstaller-hooks-contrib` hook for `zoneinfo` then declares `tzdata` as a hidden import
on Windows, because Windows ships no system timezone database. We never declared `tzdata`,
so it is absent.

Why it is harmless — measured, not assumed. `tzdata` is consulted only for a field typed
`ZoneInfo` (pydantic's `_generate_schema` branches on `obj is ZoneInfo`, and the validator
calls `ZoneInfo(value)`). There is no such field in `anthropic`, `openai`, `elevenlabs`,
`jsonschema`, `num2words`, `lingua`, `tiktoken`, `python-docx` or `beautifulsoup4`, and
this project's own code contains no `ZoneInfo`, `tzdata`, `astimezone` or `pytz` at all.
Without the package, `import zoneinfo` and `import pydantic` both succeed, ISO timestamps
**with an offset** (the only kind these SDKs produce) parse normally, and only an explicit
`ZoneInfo("Europe/Warsaw")` would raise `ZoneInfoNotFoundError`.

Note for the record: builds before 19.0 did **not** print this, because the previous
development environment happened to carry `tzdata` as a transitive leftover from an
unrelated project, so PyInstaller quietly packaged it. A clean environment made the true
state visible. The general rule this illustrates: **`Hidden import X not found!` is a
statement about a HOOK, not about your code.** Before installing X, establish (a) which
package pulled in the module the hook fired for, and (b) whether that module can even
reach X on the paths this project uses.

Since 19.20 this has a tool. `build_release.py` saves PyInstaller's output to
`build/pyinstaller_log.txt` and then prints only what concerns **this project's own
modules**: a `missing module` entry in `build/<spec>/warn-<spec>.txt` whose importer is one
of ours, and any `Hidden import … not found` line — minus the known list
(`diagnoza_importow.ZNANE`, every entry with its reason; `tzdata` is the first). It warns,
it never blocks. Question (b) above is `python diagnoza_importow.py --kto X`: it imports
every project module in its own process and names the ones that actually load X
(for `tzdata`: none). `--moduly` is the same probe as a health check of the whole source
tree — import errors and warnings raised on import, no build needed.

## Tests and gates: run the ones your change can actually break

There are 77 regression test files (1622 tests, **about a minute for all of them**) and
nine gates. The two counts are checked against the repository by `przelicznik_testow.py`
(`--zapisz` rewrites them); the duration is a rounded figure the tool does not measure.
Running every one of them after every small edit is not thoroughness — a green
result on a gate whose input you never touched carries no information, and a wall of such
results trains you to skim the one line that mattered. So the rule is not "run more" or
"run less", it is **run what has an object**.

Two facts decide what that means, and both are easy to get backwards:

1. **`build_release.py` re-runs the content gates itself, unconditionally**, as steps
   6a–6d: the docs leak gate, `--bramka-py`, the dev-tool language contract (warning only),
   the YAML silence gate, the foundations gate, the dependency gate (warning only), the
   dev-patch counter, the debug-flag check, and a documentation regeneration that escalates
   unresolved placeholders to a FATAL. **Before a full release, running these by hand is
   fail-fast, not a safety net** — you do it to avoid waiting minutes for the build to tell
   you the same thing, so run the one whose input you touched and let the build cover the
   rest.
2. **Two things the build never runs**, so here a manual run is the only coverage:
   * `generuj_dokumentacje.py --waliduj` — the build calls `generuj()`, not `waliduj()`.
     Six of the eight documentation gates live **only** in `--waliduj` (finalization
     header, RAW-HTML, ACCENT-TAG, GUI-LABEL, SLASH-COMMAND, EXAMPLE-PAIR); only the leak
     gate and the placeholder check are repeated by the build.
   * `python -m pytest test_*.py` — never invoked by the build, at any point.

### What you touched → what has an object

| you changed | run |
|---|---|
| `core_rezyser.py` | `pytest test_puste_linie_rezysera.py test_json_structured.py test_sprzatanie_bundla.py` |
| `core_poliglota.py` | `pytest test_akcent_wersaliki.py test_lang_wyniku.py test_markdown_poliglota.py test_oczyszczanie_tts.py test_cisza_yaml.py test_przeniesienia_docx.py` |
| `core_pdf.py`, `core_skany.py` | `pytest test_core_pdf.py test_core_skany.py test_poliglota_skany.py` |
| `czyszczenie_tekstu.py` (shared byte-for-byte with accessible_text_analyst — edit only in pairs) | `python czyszczenie_tekstu_wektory.py` (stdlib runner over `czyszczenie_tekstu_wektory.json`, identical in both repos) + `pytest test_przeniesienia_docx.py test_core_pdf.py` |
| `gui_wczytanie_pdf.py`, or PDF loading in `gui_poliglota.py` / `gui_konwerter.py` (worker thread, progress, guards) | `pytest test_wczytanie_pdf_watek.py test_poliglota_skany.py` |
| `core_llm.py` | `pytest test_json_structured.py test_cache_powtorki.py test_sprzatanie_bundla.py test_openrouter.py test_myslenie_dev.py test_modele_myslace_zawsze.py test_thinking_dialekty.py` |
| `dziennik_myslenia.py`, `tlumacz_rdzen.py` (thinking log, request ladder) | `pytest test_myslenie_dev.py` |
| `core_rezyser.py`, `core_tokeny.py` or `gui_rezyser.py` (Director memory: summary anchor, tail kept after a summary, World Book limits) | `pytest test_pamiec_rezysera.py test_pamiec_dlugotrwala.py test_naglowki_paczek.py` |
| `gui_opowiesci.py`, or the turn queue / summary in `opowiesci_ai.py` | `pytest test_pamiec_opowiesci.py test_modele_myslace_zawsze.py` |
| `core_updater.py` | `pytest test_core_updater.py test_patch_dev.py` |
| `core_markdown.py` | `pytest test_markdown_poliglota.py` |
| `build_release.py`, `patch_dev.json`, `installer.iss`, `diagnoza_importow.py` | `pytest test_patch_dev.py test_sprzatanie_bundla.py test_diagnoza_importow.py` |
| `.github/scripts/issue_intake_sami.py`, `sonda_sami.py`, `sonda-sami.yml` | `pytest test_intake_zalaczniki.py test_sonda_sami.py` |
| `.github/scripts/cykl_wersji.py`, `audyt_zaleznosci.py` | `pytest test_cykl_wersji.py test_bramka_zaleznosci.py` |
| any `.github/workflows/*.yml` with `python-version:`, or `audyt_zaleznosci.PYTHON_PRZETESTOWANY` | `pytest test_python_ci.py` — every workflow pins EXACTLY the tested patch (a bare `'3.14'` installs the newest one); bump the constant and the workflows in one commit |
| a `buduj_wielojezyczne_*.py` / `tlumacz_*.py` / `przeglad_tlumaczen.py` | `pytest test_cache_powtorki.py test_zrodlo_pl_raz.py test_openrouter.py test_audyt_pism.py test_docs_powtorka_bramek.py test_dryf_draftow.py test_skan_leakow_draftow.py test_tryby_narzedzia.py test_myslenie_dev.py` |
| `rezyser_ai.py`, `opowiesci_ai.py`, `core_zastepcze.py`, or a recipe / tale prompt in `dictionaries/**/rezyser/` or `dictionaries/**/opowiesci/` | `pytest test_pola_schematu_w_prompcie.py test_burza_schemat.py` — every field of a structured-output schema must be named in the prompt that ships with it |
| `manager_regul_kontrakt.py` | `pytest test_manager_kontrakt.py` |
| any `dictionaries/**/gui/dokumentacja/*.yaml` or `gui/ui.yaml` | `generuj_dokumentacje.py --waliduj` **and** `audyt_leakow.py --bramka` + `audyt_pism.py --bramka` |
| `generuj_dokumentacje.py` | `pytest test_stempel_wersji.py test_sciezki_dokumentacji.py test_bliskie_cytaty.py test_markdown_poliglota.py` + `generuj_dokumentacje.py --waliduj` |
| any other `dictionaries/**` (engine data: accents, ciphers, modes, tales) | `audyt_podstaw.py --bramka` + `audyt_ciszy.py --bramka` + `audyt_pism.py --bramka` |
| a new or renamed `.py` in the repo root | `audyt_leakow.py --bramka-py` (the build is otherwise the first place this fires) |
| `audyt_leakow.py` | `audyt_leakow.py --bramka` + `--bramka-py` + `--bramka-kontrakt`, and `pytest test_skan_leakow_draftow.py test_bliskie_cytaty.py test_tytul_screen_readera.py` |
| `manager_regul_szablony.py` (creator templates and prompts), `audyt_kreatora.py`, or a loader check the creator describes | `audyt_kreatora.py --bramka` + `pytest test_audyt_kreatora.py` — the texts must not describe an engine that does not exist, and every rejection branch of a described check needs a probe (`KONTROLE_Z_SONDAMI`) |
| a new `test_*.py` | `pytest test_kanon_testow.py` (checks how every test file runs, not what it tests — and that the counts above still match, via `przelicznik_testow.py`) |
| any code that writes a file, or `conftest.py` / `higiena_testow.py` | `pytest test_higiena_testow.py` (no write without an ensured directory, no silent cleanup in tests) |
| `requirements.txt`, or before any freeze | `audyt_zaleznosci.py` (the build runs it too, and stops on a hit unless you pass `--no-strict`) |

The mapping comes from the test files' own imports (`grep -oE '^(import\|from) [a-z_]+'`),
so it is checkable rather than remembered — and it is worth re-deriving when you add a
test, because a test nobody knows to run is the same thing as no test.

**The tests are the cheap half; do not over-optimise them.** About a minute for the whole
suite means "just run `pytest test_*.py`" is a perfectly good default, and the table above
matters most when you are iterating in a tight loop. What genuinely deserves scoping is
everything that costs money or minutes: the build, and above all the auto-translators —
every call to one of those **overwrites a whole unit** of already-reviewed prose and cannot
be undone by re-running it.

### A test that cannot fail is worse than no test

Under pytest a test function's **return value is ignored**. A function that ends in
`return ok` or `return False` therefore passes unconditionally, even when the thing it
checks is broken — and the summary line counts it among the passes. `test_core_updater.py`
carried four such functions until 19.2.1 (a leftover from when it was a standalone script
with its own bool-summing harness). Pytest 9 reports this as
`PytestReturnNotNoneWarning`; since 19.20 `test_kanon_testow.py` turns it into a real
failure (an AST check: a `test*` function or method that returns a value; a bare `return`
for an early exit is fine). Use `assert`, and for a
check that needs the network use `pytest.skip()` on a connection error rather than letting
it report green — a skip is visible in the summary, a false pass is not.

**Every `test_*.py` ends with the same three lines, and that is a rule with a gate.**

```python
if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
```

Running a test file directly (`.venv/Scripts/python test_something.py`) is a habit worth
keeping while you iterate, and the block above is what makes it honest. Two failure modes
made it a rule in 19.7. A file with **no** `__main__` block at all defines its functions,
exits 0 and prints nothing — measured on two files, and an empty exit 0 reads exactly like
a pass. A file with its **own** harness (a loop over `globals()` wrapped in
`except AssertionError`, which 24 files carried) is the second way of reporting the same
run, and the quiet one: it catches assertions only, so `pytest.skip()` — which raises
`Skipped`, a `BaseException`, not an `AssertionError` — blows up the whole run instead of
showing up as a skip, and `@pytest.mark.parametrize` and fixtures (`tmp_path`,
`monkeypatch`, `capsys`) are invisible to it, so it calls the function with no arguments
and gets a `TypeError`. One mechanism, one way of reporting. `test_kanon_testow.py`
enforces the delegation (not byte-identity: `test_core_updater.py`, where the rule was
first written, also prints whether `GITHUB_TOKEN` is set before it hands over).

### A test leaves the world as it found it

Since 19.20 `conftest.py` takes a snapshot before **every** test and compares after it.
The snapshot covers:
- the working directory and the environment variables (values are never printed);
- the scalar globals of the project's modules;
- the git-ignored data folders (`runtime/`, `skrypty/`) and every directory made by
  `tempfile.mkdtemp`;
- after each file, `git status`.

Anything the test changed and did not restore is an ERROR of **that** test. Before the
gate, the suite passed in alphabetical order and failed 53 + 14 times in reverse order:
leaks surfaced in some other file, depending on which file happened to run next. The
logic and its proofs live in `higiena_testow.py` / `test_higiena_testow.py`. To stay
clean:
- use `monkeypatch` (`setattr`, `setenv`, `chdir` all restore themselves) and
  `tmp_path` rather than `mkdtemp`;
- if a temporary directory is unavoidable, remove it with
  `higiena_testow.usun_katalog`, never `rmtree(..., ignore_errors=True)`. That call
  silently left git repositories with read-only `.git/objects` in `%TEMP%`, and the gate
  rejects it in tests.
- The same file holds the other half of the rule: a function that writes a file must
  make sure its directory exists (`mkdir(parents=True, exist_ok=True)`), or appear in
  `ZAPISY_BEZ_ENSURE` with a reason.

## Adding a UI language

1. Create `dictionaries/<code>/` with at least `podstawy.yaml` (incl. the native
   `etykieta`) and the four language sub-folders (`akcenty/`, `szyfry/`,
   `rezyser/`, `opowiesci/`). The `polskie_znaki` list in that file (historical
   name; it holds FOREIGN diacritics) is a phonetic map, not an ASCII
   flattener: its target may be any letter standing in your `alfabet`, and
   should be, wherever a foreign character maps stably onto a sound your
   language writes (`pl: š → sz, ž → ż`; `ru: š → ш, ž → ж`). The list runs
   before every accent of the pack, so a native spelling hands each accent
   something it already has a rule for, while a bare `s` throws the
   distinction away. The question the list answers is always the same one:
   **"this is the best my pack's voice can read that character"** — not what
   the character *is*, and not how a linguist would transcribe it. These packs
   are phonetic groundwork for a screen reader, and neither the synthesizer
   nor this engine reads the sentence around a word, so perfection is not on
   the table; the best your voice can do is the target. Check both sides of
   "stable": the SOURCE (does the character mean one sound across the
   languages it comes from? `ä` is German /ɛ/ but Finnish /æ/, so it keeps the
   ASCII default) and the TARGET (will your own voice read what you wrote the
   same way every time?). The second side is the one people miss. Measured in
   the `fi` pack: `C` is in the Finnish alphabet for loanwords, so nothing
   rejects `ç ć ĉ ċ č → c` — yet a Finnish voice reads a lone `c` as [k] in
   one word and [s] in another, while [ts], the sound those letters carry, is
   one Finnish writes unambiguously as `ts`. A digraph that forces the sound
   beats a letter that only suggests it, and the difference is audible.
   `python audyt_podstaw.py --bramka` checks the boundary — ASCII or your own
   letters, never a third language's — but it cannot judge which of two legal
   targets sounds better. Expect to weigh compromises rather than look
   answers up. Two that recur: a digraph must not ADD A SYLLABLE (`en: ñ → ny`
   is safe because Spanish never ends a word in `ñ`, while Polish `ń` would
   turn „Poznań" into the four-syllable „Poznany" — so `ń` keeps a bare `n` in
   `en` and becomes `nj` in `de`, where a final `nj` adds no vowel); and a new
   digraph is a DEBT THE PACK'S ACCENTS PAY, because an accent transliterating
   into another script maps single letters and will split an unknown digraph
   („zh" reached the Russian accent as „з"+„х"). Give that accent one unit
   rule, placed before any shorter pattern inside the digraph — though that
   debt belongs to an IMPORTED spelling, and a digraph your own language
   writes is usually already in every accent, because they had to learn it to
   read your own text. Which is the shortest way to say the rest: LOOK THE
   SPELLING UP BEFORE YOU INVENT IT. A language that meets foreign names has
   already decided how to write the sounds it lacks — Finnish officially
   (Kotus: `sh`, `zh`, `tsh`, `dzh`), Icelandic in live loanwords (sjampó,
   djass, Tsjetsjenía), French in a century of press (Chostakovitch, Tchekhov,
   Jivago, Djokovic) — and that spelling is both the one your reader
   recognises and the one your accents can read. Two limits on any target you
   choose: it may not REWRITE THE LETTER NEXT TO IT (`fr: œ → eu` would make
   „cœur" into „ceur" and the [k] into an [s], so that pack keeps `œ → oe`),
   and it should stand in your `alfabet` if the Caesar cipher is to shift it —
   an ASCII target outside that string passes `audyt_podstaw` and still leaves
   the letter in clear text inside the cryptogram (`it: ĵ → j`, in an alphabet
   of 21 letters).
2. `python refresh_languages.py` — registers the new code.
3. `python buduj_wielojezyczne_ui.py -l <code>` then
   `python buduj_wielojezyczne_docs.py -l <code>` — translate UI + manuals.
4. `python buduj_wielojezyczne_poliglota.py -l <code>` — the cipher and cleanup
   rules. The tool derives the language data it can compute and asks the model
   once for the rest (vowels, abbreviations, hissing letters); expect to write
   `samogloskowiec.yaml` by hand if your language has no Polish-style softening
   (see the Finnish pack) — the gate will tell you.
5. `python buduj_wielojezyczne_akcenty.py --nowy-jezyk <code>` — the accent
   pairs, in both directions (your language read by the other synthesizers, and
   the other languages read by yours). Every pair lands as a draft: read the
   rule table, and **listen to a paragraph through the target synthesizer** —
   the gates are mechanical and none of them can hear.
6. Review the drafts, finalize with `-f`, then regenerate docs with
   `python generuj_dokumentacje.py -v`.

### Automatic detection only covers the languages `lingua` knows

Polyglot detects the language **per paragraph** and applies that language's pack
to each fragment separately. The detector is `lingua-language-detector`, bundled
inside the release, and it knows 75 languages (2.1.1) — no more. Each pack
declares its own name for it in `podstawy.yaml`:

```yaml
lingua: ICELANDIC     # an enum name from lingua.Language, not a free-text label
```

If your language is not one of the 75 — Faroese, Maltese, Luxembourgish, Khmer,
Lao, Nepali, Kurdish and Amharic are among the absent ones — **leave the field
commented out and say so in the pull request.** Nothing else about the pack
changes: accents, ciphers, Director modes, Tales and the interface all work. The
one thing that stops working is recognition from the text itself, so in Polyglot
the user picks your language from the list and ticks "force one language for the
whole document"; a document mixing your language with another one is then
processed as if it were monolingual.

Do not guess the name instead. Four traps where the obvious guess is not an enum
name at all: `NORWEGIAN` (the enum has `BOKMAL` and `NYNORSK`, with no umbrella
name), `SLOVENIAN` (it is `SLOVENE`), `FLEMISH` (it is `DUTCH`), `FILIPINO` (it
is `TAGALOG`). A name the detector does not know has exactly the same effect as
no field — the pack drops out of detection — but it also makes the pack look
correctly configured. Since 18.26.1 the application no longer keeps that to
itself: the "Skipped rules" report names the file, quotes the value and suggests
the closest valid names.

There is one consequence for the dev tools too. The docs leak gate builds its
detector from the same field, so a pack outside `lingua` is scanned with the
character and curated-term layers only — class A (a whole line drifting back to
Polish) is not checked there. The gate prints which packs are in that state and
how many are at full coverage, and it does not block the build.

### Writing systems the engine handles today — and the ones to ask about first

Polyglot works on the written form of a language, so what it can do depends on
the script, not on the language's popularity. Before starting a pack, find your
script below.

**Ready today, data only (no Python).** Alphabetic scripts written with spaces
between words, whose letters map one-to-one to sounds: Latin, Cyrillic, Greek,
Armenian, Georgian. The Russian pack is the proof that a non-Latin alphabet
needs no engine change at all — it ships a 135-rule transliteration table and
nothing else.

**Please open an issue (or write to the maintainer / post on the forum) BEFORE
you start.** These need engine work, and part of Polyglot would have to be
masked for your language rather than shipped broken:

- **No spaces between words** — Chinese, Japanese, Thai, Khmer, Lao. Word-based
  rules (the stutter's minimum word length, Typoglycemia's "keep the first and
  last letter", single-letter merging) have nothing to cut on, so the engine
  would need a word segmenter — a heavy new dependency inside the frozen build.
- **No written vowels** — Arabic, Hebrew, Persian, Urdu. The vowel cipher has
  nothing to replace, and the reverse-the-sentence cipher plus the screen-reader
  HTML both need right-to-left handling (`dir`), which the output layer does not
  emit yet.
- **Syllable blocks or combining vowel marks** — Korean, Hindi, Bengali, Tamil.
  Here the letters exist but are composed into one character, so a rule for a
  single letter never matches until the text is decomposed first. This is the
  smallest of the three gaps — often one normalization step plus a review of the
  character classes — and Korean is the likeliest first candidate.
- **Logographic** — Chinese. Beyond the spacing problem, the Caesar cipher needs
  an alphabet and the vowel cipher needs vowels; neither exists. A Chinese pack
  is possible with those two rules hidden, and that decision is the
  maintainer's, not a detail to discover in review.

One trap worth stating even for accents: when the target synthesizer's language
is written in another script, the accent must OUTPUT that script. A romanized
approximation (`sukuriputo` in Latin letters for a Japanese voice) is read by
the synthesizer with English phonemes and sounds like a caricature — the
Japanese equivalent has to come out as kana.

## Pull requests

Open an issue or PR describing the change. Keep accessibility (keyboard
navigation, screen-reader labels) in mind for any GUI work.

### Changes that will not be merged on their own

**The Caesar rings of `it` and `is` stay extended.** Their
`szyfry/cezar.yaml` adds the Latin letters their native alphabets lack
(`it`: J K W X Y, `is`: C Q W Z), at their places in Latin order, because
otherwise those letters come out of the cipher in plain text ("weekend",
"pizza"). The Russian ring carries the whole Latin alphabet for the same
reason. `test_cezar_szczelnosc.py` enforces this for every pack.

A pull request whose only effect is to restore a purely native ring (or a
Russian ring without Latin) and so turn that test red will be declined. A
pull request that brings something worth having (a feature, a language) and
also reverts the rings will be merged with the rings put back as they are.
If you want a native-only ring for yourself, edit `szyfry/cezar.yaml` in
your INSTALLED copy: the file's comment says how, and no test runs there.
