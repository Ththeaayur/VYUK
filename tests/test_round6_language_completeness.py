import ast
import string
from pathlib import Path

from core import languages as lang
from core import wizard_strings as ws
from core.always_allow import is_always_allow_utterance
from core.brain.task_correction import classify_utterance
from core.brain.turn_machine_input import accepts_confirmation
from core.desktop.screen_watch import match_watch_command
from core.failsafe import is_cancel_all_utterance
from core.meeting import _resolve_language
from core.senses_text import sniff_text
from core.voice import local_assets_tesseract as ocr
from core.voice.local_client_voices import (
    NSSPEECH_LOCALES_BY_KOKORO_CODE,
)

CODES = [entry.code for entry in lang.LANGUAGES]
ROOT = Path(__file__).resolve().parent.parent

SAMPLES = {
    "hi": "नमस्ते, मैं आपकी मदद कर सकती हूँ। आज का दिन अच्छा है।",
    "ja": "こんにちは、今日は良い天気ですね。ファイルを開きました。",
    "cmn": "你好，今天天气很好，我已经打开了你的文件。",
    "es": "Hola, gracias por tu ayuda. El archivo está en la "
          "carpeta y todo está bien.",
    "fr-fr": "Bonjour, merci pour votre aide. Le fichier est "
             "dans le dossier et tout va bien.",
    "it": "Ciao, grazie per il tuo aiuto. Il file è nella "
          "cartella e tutto va bene.",
    "pt-br": "Olá, obrigado pela sua ajuda. O arquivo está na "
             "pasta e tudo está bem.",
    "en-gb": "Hello, thank you for your help. The file is in "
             "the folder and all is well.",
}

AFFIRM = {
    "en-us": "yes", "en-gb": "yes", "hi": "हाँ", "ja": "はい",
    "cmn": "好的", "es": "sí", "fr-fr": "oui", "it": "sì",
    "pt-br": "sim",
}

AFFIRM_RESTATE = {
    "en-us": "yes, delete it", "en-gb": "yes, delete it",
    "hi": "हाँ, इसे हटाओ", "ja": "はい、削除して",
    "cmn": "好的，删除它", "es": "sí, bórralo",
    "fr-fr": "oui, supprime-le", "it": "sì, eliminalo",
    "pt-br": "sim, apague",
}

STOP = {
    "en-us": "stop", "en-gb": "stop", "hi": "रुको",
    "ja": "止めて", "cmn": "停下", "es": "para",
    "fr-fr": "arrête", "it": "fermati", "pt-br": "pare",
}


def _placeholders(text):
    return {field for _, field, _, _ in
            string.Formatter().parse(text) if field}


def test_nine_languages_everywhere():
    assert len(CODES) == 9
    assert set(CODES) == set(ws.NAV)
    assert set(CODES) == set(lang.WHISPER_LANGUAGE_BY_LOCALE)
    assert set(CODES) == set(NSSPEECH_LOCALES_BY_KOKORO_CODE)
    for table in (lang.AFFIRMATIONS_BY_LANGUAGE,
                  lang.STOP_ALL_PHRASES_BY_LANGUAGE,
                  lang.WATCH_STOP_PHRASES_BY_LANGUAGE,
                  lang.ALWAYS_ALLOW_PHRASES_BY_LANGUAGE,
                  lang.DICTATION_ANNOUNCEMENTS_BY_LANGUAGE,
                  lang.CONFIRMATION_PROMPT_BY_LANGUAGE):
        assert set(CODES) == set(table)
        for code in CODES:
            assert table[code], (code, table)
    english_prompt = lang.CONFIRMATION_PROMPT_BY_LANGUAGE["en-gb"]
    for code in CODES:
        assert _placeholders(
            lang.CONFIRMATION_PROMPT_BY_LANGUAGE[code]) == (
                _placeholders(english_prompt)), code
        rendered = lang.confirmation_prompt(
            "delete", "the file", "it cannot be recovered", code)
        assert "delete" in rendered and "the file" in rendered
        assert "{" not in rendered
        for kind in ("enter", "exit"):
            text = lang.dictation_announcement(kind, code)
            assert text.strip(), (code, kind)
    assert lang.dictation_announcement("enter", "xx") == (
        lang.dictation_announcement("enter", "en-gb"))


def test_wizard_chrome_complete_no_raw_keys():
    english = ws.NAV["en-gb"]
    for code in CODES:
        table = ws.NAV[code]
        assert set(table) == set(english), code
        for key, value in table.items():
            assert isinstance(value, str) and value.strip(), (code, key)
            assert value != key, (code, key)
            assert _placeholders(value) == _placeholders(
                english[key]), (code, key)
        if code not in lang.ENGLISH_CODES:
            assert table["hello"] != english["hello"], code
            assert table["sample"] != english["sample"], code
    assert ws.chrome("xx-unknown", "continue") == "Continue"
    assert ws.chrome("hi", "no_such_key") == ""
    assert ws.hello("ja") == ws.NAV["ja"]["hello"]
    assert ws.sample_sentence("cmn") == ws.NAV["cmn"]["sample"]


def test_wizard_caller_keys_and_fallback_table():
    used = set()
    for rel in ("gui/onboarding.py", "gui/onboarding_flow.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_wizard_chrome"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)):
                used.add(node.args[0].value)
    assert used
    assert used <= set(ws.NAV["en-gb"])
    tree = ast.parse(
        (ROOT / "gui/onboarding.py").read_text(encoding="utf-8"))
    fallback_keys = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys
                    if isinstance(k, ast.Constant)}
            if "stage_first_mission" in keys:
                fallback_keys = keys
    assert fallback_keys == set(ws.NAV["en-gb"])


def test_directive_and_detection_per_language():
    for entry in lang.LANGUAGES:
        directive = lang.reply_language_directive(entry.code)
        assert directive.strip(), entry.code
        assert entry.display in directive, entry.code
        assert entry.voice
        assert lang.whisper_language_for_locale(entry.code)
    for code, sample in SAMPLES.items():
        detected = lang.detect_reply_language(sample)
        if code in lang.ENGLISH_CODES:
            assert detected is None
        else:
            assert detected == code, (code, detected)


def test_confirmation_affirmations_per_language():
    for code in CODES:
        assert accepts_confirmation(AFFIRM[code], "plain"), code
        assert not accepts_confirmation(AFFIRM[code], "delete"), code
        assert accepts_confirmation(
            AFFIRM_RESTATE[code], "delete"), code
    assert not accepts_confirmation("what is this", "plain")
    assert not accepts_confirmation("这是什么", "plain")
    assert not accepts_confirmation("no", "plain")
    assert not accepts_confirmation("", "plain")


def test_stop_watch_and_always_allow_per_language():
    for code in CODES:
        assert is_cancel_all_utterance(STOP[code]), code
        assert classify_utterance(STOP[code]) == "stop", code
        for phrase in lang.WATCH_STOP_PHRASES_BY_LANGUAGE[code]:
            assert match_watch_command(phrase) is False, (code, phrase)
        for phrase in lang.ALWAYS_ALLOW_PHRASES_BY_LANGUAGE[code]:
            assert is_always_allow_utterance(phrase), (code, phrase)
    assert not is_cancel_all_utterance("stop the music")
    assert not is_cancel_all_utterance("संगीत बंद करो")
    assert match_watch_command("watch my screen") is None
    assert not is_always_allow_utterance("allow the camera")


def test_ocr_language_resolution_per_language(monkeypatch, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(
        ocr, "_tessdata_candidate_dirs", lambda: [empty])
    expected = {
        "hi": "hin", "ja": "jpn", "cmn": "chi_sim", "es": "spa",
        "fr-fr": "fra", "it": "ita", "pt-br": "por",
    }
    for code, tess in expected.items():
        resolved, _, note = ocr.resolve_ocr_language(code)
        assert resolved == "eng", code
        assert note and f"{tess}.traineddata" in note, (code, note)
        assert "English only" in note, code
    for code in ("en-us", "en-gb"):
        resolved, _, note = ocr.resolve_ocr_language(code)
        assert resolved == "eng"
        assert note is None
    full = tmp_path / "full"
    full.mkdir()
    for tess in list(expected.values()) + ["eng"]:
        (full / f"{tess}.traineddata").write_bytes(b"x")
    monkeypatch.setattr(
        ocr, "_tessdata_candidate_dirs", lambda: [full])
    for code, tess in expected.items():
        resolved, where, note = ocr.resolve_ocr_language(code)
        assert resolved == f"{tess}+eng", code
        assert where == full
        assert note is None


def test_sniff_and_meeting_names_per_language():
    sniff_expected = {
        "hi": "hi", "ja": "ja", "cmn": "cmn", "es": "es",
        "fr-fr": "fr", "it": "it", "pt-br": "pt", "en-gb": "en",
    }
    for code, sample in SAMPLES.items():
        assert sniff_text(sample)["language"] == (
            sniff_expected[code]), code
    native = {
        "हिन्दी": "hi", "日本語": "ja", "中文": "cmn",
        "español": "es", "français": "fr-fr", "italiano": "it",
        "português": "pt-br", "english": "en-gb",
    }
    for name, code in native.items():
        entry = _resolve_language(name)
        assert entry is not None and entry.code == code, name
