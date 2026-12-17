import types

import pytest

from core import languages as lang
from core.always_allow import is_always_allow_utterance
from core.brain.task_correction import classify_utterance
from core.brain.turn_machine_input import accepts_confirmation
from core.config import config
from core.desktop.screen_watch import match_watch_command
from core.failsafe import is_cancel_all_utterance
from core.voice.local_client_verbal import _speech_text
from core.voice.local_client_voices import sapi_voice_for_language


@pytest.fixture(autouse=True)
def _home_language():
    old = config.preferred_language
    config.preferred_language = "en-gb"
    yield
    config.preferred_language = old


class TestConfirmNegation:
    @pytest.mark.parametrize("utterance", [
        "ううん", "不好的", "不可以", "不对", "yes but don't",
        "yes, do not delete it", "claro que no", "bien sûr que non",
        "haan, mat karo", "no, yes", "not okay", "oui, pas ça",
        "sí, nunca", "sim, não", "sì, mai", "हाँ, नहीं",
        "はい、だめ", "好的，不要",
    ])
    def test_negated_never_confirms(self, utterance):
        assert accepts_confirmation(utterance, "open") is False
        assert accepts_confirmation(utterance, "delete") is False

    @pytest.mark.parametrize("utterance", [
        "yes", "yes, delete it", "no problem, yes", "si", "sí",
        "theek hai", "कोई बात नहीं, हाँ", "はい、削除して",
        "好的，删除吧", "oui, vas-y", "claro, hazlo",
    ])
    def test_affirmative_still_confirms(self, utterance):
        assert accepts_confirmation(utterance, "open") is True

    def test_bare_affirmation_still_refuses_irreversible(self):
        assert accepts_confirmation("si", "delete") is False
        assert accepts_confirmation("はい", "delete") is False


class TestStopForms:
    @pytest.mark.parametrize("utterance", [
        "ruko", "ruk jao", "band karo", "sab band karo", "bas",
        "vyuk ruko", "hey vyuk stop", "hey vyuk band karo",
        "¡para!", "¡alto!", "arrete", "arrete tout", "ca suffit",
        "रुको।", "arrête !", "para!", "detente", "pare tudo",
    ])
    def test_stop_forms_cancel(self, utterance):
        assert is_cancel_all_utterance(utterance) is True
        assert classify_utterance(utterance) == "stop"

    @pytest.mark.parametrize("utterance", [
        "stop the music", "bas karo kuch", "para el coche",
        "band karo gaana",
    ])
    def test_stop_with_object_is_a_command(self, utterance):
        assert is_cancel_all_utterance(utterance) is False


class TestWatchAndAlwaysAllowNegation:
    def test_dont_stop_watching_does_not_disarm(self):
        assert match_watch_command(
            "don't stop watching my screen") is None
        assert match_watch_command(
            "stop watching my screen") is False
        assert match_watch_command(
            "मेरी स्क्रीन देखना बंद करो") is False

    def test_negated_always_allow_is_not_a_request(self):
        assert is_always_allow_utterance(
            "don't always allow") is False
        assert is_always_allow_utterance(
            "never always allow the camera") is False
        assert is_always_allow_utterance(
            "always allow the camera") is True
        assert is_always_allow_utterance("never ask again") is True


class TestSpeechVerbalisationLanguage:
    def test_hindi_reply_keeps_digits(self):
        out = _speech_text("आपके 5 संदेश हैं और बैटरी 50% है।")
        assert "five" not in out
        assert "percent" not in out
        assert "5" in out and "50%" in out

    def test_french_reply_keeps_digits_and_date(self):
        out = _speech_text(
            "Il y a 5 messages, rendez-vous le 25/12/2026 "
            "à 14h30, batterie à 50 %.")
        assert "five" not in out
        assert "25/12/2026" in out
        assert "14h30" in out

    def test_spanish_reply_keeps_digits(self):
        out = _speech_text("Tienes 3 mensajes nuevos y son las 5.")
        assert "three" not in out and "3" in out

    def test_english_reply_still_verbalised(self):
        out = _speech_text(
            "You have 5 messages and the battery is at 50%.")
        assert "five messages" in out
        assert "fifty percent" in out

    def test_short_reply_under_non_english_home(self):
        config.preferred_language = "hi"
        assert _speech_text("**Done** — 3 files moved.") == \
            "Done — 3 files moved."
        config.preferred_language = "fr-fr"
        assert "5" in _speech_text("5 messages")

    def test_clear_english_under_non_english_home(self):
        config.preferred_language = "hi"
        out = _speech_text(
            "You have 5 messages and the battery is at 50%.")
        assert "five messages" in out

    def test_path_dropped_not_english_in_hindi(self):
        config.preferred_language = "hi"
        out = _speech_text("फ़ाइल /home/user/report.txt में है।")
        assert "the file" not in out
        assert "report.txt" not in out


class TestShortReplyDetection:
    @pytest.mark.parametrize("text,code", [
        ("Vale, gracias", "es"),
        ("Ok merci", "fr-fr"),
        ("Ciao, grazie mille", "it"),
        ("Muito obrigado", "pt-br"),
        ("धन्यवाद दोस्त", "hi"),
    ])
    def test_short_distinctive_replies(self, text, code):
        assert lang.detect_reply_language(text) == code

    def test_english_short_reply_stays_home(self):
        assert lang.detect_reply_language("Thanks a lot") is None
        assert lang.kokoro_voice_for_text(
            "Vale, gracias", "bm_george") == "em_alex"


class TestLanguageByName:
    @pytest.mark.parametrize("value,code", [
        ("Chinese", "cmn"), ("Mandarin Chinese", "cmn"),
        ("zh", "cmn"), ("fr", "fr-fr"), ("pt", "pt-br"),
        ("hi", "hi"), ("ja", "ja"), ("es", "es"), ("it", "it"),
        ("en_gb", "en-gb"), ("en-us", "en-us"),
        ("American English", "en-us"),
        ("British English", "en-gb"),
        ("Brazilian Portuguese", "pt-br"),
        ("Hindi", "hi"), ("हिन्दी", "hi"), ("中文", "cmn"),
        ("español", "es"), ("espanol", "es"), ("français", "fr-fr"),
        ("span", "es"), ("japan", "ja"),
    ])
    def test_names_resolve(self, value, code):
        entry = lang.language_by_name(value)
        assert entry is not None and entry.code == code

    @pytest.mark.parametrize("value", ["en", "i", "", "Klingon",
                                       "German"])
    def test_ambiguous_or_unknown_refuses(self, value):
        assert lang.language_by_name(value) is None


class TestPersistFailureHonesty:
    def test_failed_save_is_flagged(self, monkeypatch):
        from core import config as config_module

        def boom(key, value):
            raise OSError("read-only")

        monkeypatch.setattr(
            config_module, "save_env_setting", boom)
        entry = lang.set_preferred_language("hi")
        assert entry is not None
        assert lang.language_persist_failed() is True
        assert config.preferred_language == "hi"

    def test_successful_save_clears_flag(self, monkeypatch):
        from core import config as config_module

        monkeypatch.setattr(
            config_module, "save_env_setting",
            lambda key, value: None)
        lang.set_preferred_language("es")
        assert lang.language_persist_failed() is False

    def test_app_settings_discloses_unsaved(self, monkeypatch):
        from core import app_settings
        from core import config as config_module

        def boom(key, value):
            raise OSError("read-only")

        monkeypatch.setattr(
            config_module, "save_env_setting", boom)
        out = app_settings._set_language("Chinese", "Reply "
                                         "language", "note")
        assert "session only" in out
        assert "reverts" in out


def _voice(voice_id, languages):
    return types.SimpleNamespace(id=voice_id, languages=languages)


class TestSapiVoiceSelection:
    VOICES = [
        _voice("en", ["409"]),
        _voice("hi", [1081]),
        _voice("ja", ["411"]),
        _voice("zh", ["804"]),
        _voice("es", ["c0a"]),
        _voice("fr", [1036]),
        _voice("it", ["410"]),
        _voice("pt", ["416"]),
    ]

    @pytest.mark.parametrize("code,voice_id", [
        ("en-us", "en"), ("en-gb", "en"), ("hi", "hi"),
        ("ja", "ja"), ("cmn", "zh"), ("es", "es"),
        ("fr-fr", "fr"), ("it", "it"), ("pt-br", "pt"),
    ])
    def test_lcid_voices_resolve(self, code, voice_id):
        assert sapi_voice_for_language(
            code, self.VOICES) == voice_id

    def test_locale_strings_resolve(self):
        voices = [_voice("a", ["hi-IN"]), _voice("b", ["en_US"])]
        assert sapi_voice_for_language("hi", voices) == "a"
        assert sapi_voice_for_language("en-gb", voices) == "b"

    def test_absent_voice_declines(self):
        voices = [_voice("en", ["409"])]
        assert sapi_voice_for_language("hi", voices) is None
        assert sapi_voice_for_language("xx", voices) is None
        assert sapi_voice_for_language("hi", []) is None
