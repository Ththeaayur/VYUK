"""
VYUK's own settings, changeable from chat (v5.52, item 8).

The user (2026-10-23): "allow it to control settings too — if
I want to change the color, or change the voice, etc., I
should be able to do that in chat itself." Until this module,
NONE of the registry's tools mutated the app's own settings;
theme, orb, voices and language were GUI-only.

One tool, `app_settings` (action get/set), over an explicit
ALLOWLIST of cosmetic/behavioural settings. Every write goes
through the SAME store the GUI writes — read-modify-write at
write time, so chat and GUI can never diverge or clobber each
other:
  theme / orb / earcons / suggestions — QSettings("NovaAI",
    "Nova"), the window's own settings object keys ("theme",
    "orb_style" + "orb_style_chosen", "sounds_enabled",
    "suggestions/enabled");
  live_voice / local_voice / language / tts_loudness /
    voice_auto_switch — the config object + save_env_setting
    (.env), the persistence gui/window_brain.py's
    _persist_config_setting uses; language goes through
    core/languages.set_preferred_language, the ONE write path
    onboarding and Settings share (it moves the curated home
    voice with the language).

Apply semantics — verified against the consuming code, and
worded that way in every result:
  live_voice: core/voice/live_client.py builds the session config from
    config.voice_name AT CONNECT -> next Live connect.
  local_voice / tts_loudness / voice_auto_switch: the speech
    path reads the config fields PER UTTERANCE
    (core/voice/local_client.py) -> next utterance.
  language: reply_language_directive() is appended per turn
    by the local brains and at prompt build by cloud/Live ->
    next reply (local) / next connect (cloud, Live).
  theme / appearance/*: the window applies these LIVE. Writing one
    emits ``SettingsChanged`` on the state bus (see ``_qs_set``)
    and the main window subscribes to it, calling
    ``_apply_appearance()`` — a chat-set theme applies at once,
    not on the next build (GAPS-28 change bus, G-V3).
  orb / earcons / suggestions: the same change bus — the window
    applies orb_style to the visualizer + mini orb, sounds_enabled
    to the earcons engine, and suggestions/enabled through
    _apply_suggestion_settings, all live (round 9 AK: these used
    to claim restart while the GUI toggles applied live).

HARD EXCLUSIONS (the prompt-injection firewall for
self-modification): nothing security-shaped is settable here —
confirmation policy, the failsafe/panic posture, taint /
injection settings, protected paths, the session provenance
lock, the real-Chrome attach opt-in, screen scope, update
keys, API keys / tokens / passwords. Asking for one returns a
refusal naming that it is Settings-page-only by design. The
allowlist is the whole defence: a key that is not listed
cannot be written, whatever it is called.

The QSettings seam is `_qsettings()` — production returns the
spec's single store (``core/config_spec.qsettings_store()``);
tests inject a temp IniFormat store through it. GAPS-11 landed
the settings_schema closing step here: ``_qs_get`` / ``_qs_set``
delegate to the spec helpers (``qsettings_get`` /
``qsettings_set``), so the chat tool and the Settings page read
the same spec table and cannot drift. Nothing in this module
raises into the tool funnel.
"""

from __future__ import annotations

import re

from .config_spec import qsettings_get, qsettings_set, qsettings_store
from .state_bus import SettingsChanged, get_state_bus
from .tokens import migrate_theme_name

#: Appearance keys whose write is announced on the state bus
#: (GAPS-28 change bus, G-V3) — exactly the keys the window's
#: ``_apply_appearance()`` reads, so a subscriber that re-runs
#: it after the event sees the new values.
_APPEARANCE_KEYS = frozenset({
    "theme",
    "appearance/font_scale",
    "appearance/density",
    "appearance/custom_hex",
    "appearance/follow_windows",
})

_LIVE_KEYS = _APPEARANCE_KEYS | frozenset({
    "orb_style",
    "sounds_enabled",
    "suggestions/enabled",
})

#: Orb styles — the roster gui/window_settings.py builds its
#: style buttons from (and _apply_saved_settings validates
#: against). "Aura" is the only style (owner decision 2026-11-01).
#: saved style (guide D3); a saved style, even Aura, is kept.
# Aura-only since 2026-11-01 by owner decision ("keep only the
# aura"): the other styles were deleted. ORB_STYLES stays a tuple
# so every consumer (setter, thumbnail validation, voice choices)
# keeps working off one source of truth.
ORB_STYLES: tuple[str, ...] = ("Aura",)


def migrate_orb_style(value: object) -> str:
    """Resolve any stored orb style to the single live style.

    Saved Apex/Reactor/unknown values (including blank) resolve to
    Aura on load, so a deleted style can never come back at runtime.
    """
    text = str(value or "").strip()
    return text if text in ORB_STYLES else "Aura"

#: Friendly key -> canonical key.
_ALIASES = {
    "color": "theme", "colour": "theme", "colors": "theme",
    "accent": "theme", "appearance": "theme",
    "orb_style": "orb", "orb style": "orb",
    "live voice": "live_voice", "cloud voice": "live_voice",
    "google voice": "live_voice", "voice_name": "live_voice",
    "local voice": "local_voice", "kokoro voice": "local_voice",
    "on-device voice": "local_voice", "kokoro_voice": "local_voice",
    "reply language": "language", "locale": "language",
    "preferred_language": "language", "preferred language": "language",
    "sounds": "earcons", "earcon": "earcons",
    "suggestion": "suggestions", "interface sounds": "earcons",
    "sound effects": "earcons",
    "suggestion chips": "suggestions",
    "tts loudness standard": "tts_loudness",
    "loudness standard": "tts_loudness",
    "loudness": "tts_loudness",
    "voice switching": "voice_auto_switch",
    "auto voice switching": "voice_auto_switch",
    "calendar quiet": "calendar_quiet",
    "meeting quiet": "calendar_quiet",
    "quiet in meetings": "calendar_quiet",
    "quiet during meetings": "calendar_quiet",
    # Wave 4b (W-54): the morning briefing — "turn on the morning
    # briefing" parses setting "morning briefing", value "on";
    # "move my briefing to 8 am" parses setting "morning briefing
    # time", value "8 am". The keys are the presence keys
    # (core/config_spec.py: presence/briefing_enabled,
    # presence/briefing_time) — the same store the live fire path
    # reads, so voice and the fire can never drift.
    "morning briefing": "briefing_enabled",
    "briefing": "briefing_enabled",
    "morning briefing time": "briefing_time",
    "briefing time": "briefing_time",
    # Wave 4e (W-89, D-UI-2): the boot screen, by the names a
    # voice says — "don't show the boot screen again" parses
    # setting "boot screen", value "off".
    "boot screen": "show_boot",
    "startup screen": "show_boot",
    "boot overlay": "show_boot",
    "startup splash": "show_boot",
    "splash screen": "show_boot",
    # Wave 2 Track A (Phase 11, 11-6): the cloud brain, by the
    # names a voice says — "switch my brain to Claude" parses
    # setting "brain", value "Claude".
    "cloud brain": "cloud_provider", "brain": "cloud_provider",
    "brain provider": "cloud_provider",
    "cloud provider": "cloud_provider",
    # Wave 3c (W-15): the per-provider monthly spending caps —
    # "set my OpenAI cap to ten dollars" parses setting
    # "openai cap", value "ten dollars". One key per BYOK
    # provider; the canonical key is "<provider>_cap".
    "openai cap": "openai_cap", "openai monthly cap": "openai_cap",
    "openai spending cap": "openai_cap",
    "cap for openai": "openai_cap",
    "openai_monthly_cap_usd": "openai_cap",
    "groq cap": "groq_cap", "groq monthly cap": "groq_cap",
    "groq spending cap": "groq_cap", "cap for groq": "groq_cap",
    "groq_monthly_cap_usd": "groq_cap",
    "claude cap": "claude_cap", "claude monthly cap": "claude_cap",
    "claude spending cap": "claude_cap",
    "cap for claude": "claude_cap",
    "claude_monthly_cap_usd": "claude_cap",
    "xai cap": "xai_cap", "xai monthly cap": "xai_cap",
    "grok cap": "xai_cap", "grok monthly cap": "xai_cap",
    "cap for grok": "xai_cap", "cap for xai": "xai_cap",
    "xai_monthly_cap_usd": "xai_cap",
    "mistral cap": "mistral_cap",
    "mistral monthly cap": "mistral_cap",
    "mistral spending cap": "mistral_cap",
    "cap for mistral": "mistral_cap",
    "mistral_monthly_cap_usd": "mistral_cap",
    "deepseek cap": "deepseek_cap",
    "deepseek monthly cap": "deepseek_cap",
    "deepseek spending cap": "deepseek_cap",
    "cap for deepseek": "deepseek_cap",
    "deepseek_monthly_cap_usd": "deepseek_cap",
}

#: Wave 3c (W-15): the cap keys, in provider-table order:
#: canonical key -> (provider id, display, config field, env key).
#: The field/env pairs are the same ones the Advanced GUI writes
#: (gui/window_brain_cloud.py derives them from the provider
#: table as <field>_monthly_cap_usd / <ENV>_MONTHLY_CAP_USD),
#: so voice and GUI can never drift.
_CAP_PROVIDERS: dict[str, tuple[str, str, str, str]] = {
    "groq_cap": ("groq", "Groq", "groq_monthly_cap_usd",
                 "GROQ_MONTHLY_CAP_USD"),
    "openai_cap": ("openai", "OpenAI", "openai_monthly_cap_usd",
                   "OPENAI_MONTHLY_CAP_USD"),
    "claude_cap": ("claude", "Anthropic Claude",
                   "claude_monthly_cap_usd", "CLAUDE_MONTHLY_CAP_USD"),
    "xai_cap": ("xai", "xAI Grok", "xai_monthly_cap_usd",
                "XAI_MONTHLY_CAP_USD"),
    "mistral_cap": ("mistral", "Mistral", "mistral_monthly_cap_usd",
                    "MISTRAL_MONTHLY_CAP_USD"),
    "deepseek_cap": ("deepseek", "DeepSeek",
                     "deepseek_monthly_cap_usd",
                     "DEEPSEEK_MONTHLY_CAP_USD"),
}

#: The canonical cap keys (the settings_voice validator reads
#: this — a cap value is a dollar amount, never on/off).
CAP_KEYS: frozenset[str] = frozenset(_CAP_PROVIDERS)
CAP_MIN_USD = 0.01
CAP_MAX_USD = 1000000.0

#: The settable allowlist, in display order:
#: key -> (label, one-line apply note used in results).
SETTINGS: dict[str, tuple[str, str]] = {
    "theme": ("Theme (her colours)",
              "the window applies it at once — no restart needed"),
    "orb": ("Orb style",
            "the window applies it at once — no restart needed"),
    "live_voice": ("Live voice (cloud brain)",
                   "it applies on your next Live connect"),
    "local_voice": ("On-device voice (Kokoro)",
                    "it applies from the next thing she says"),
    "language": ("Reply language",
                 "she replies in it from the next reply on the "
                 "local brain, and from the next connect on the "
                 "cloud brains; her home voice follows to the "
                 "language's curated voice"),
    "earcons": ("Interface sounds (earcons)",
                "it applies at once — no restart needed"),
    "suggestions": ("Suggestion chips",
                    "it applies at once — no restart needed"),
    "tts_loudness": ("TTS loudness standard",
                     "it applies from the next thing she says"),
    "voice_auto_switch": ("Automatic voice switching",
                          "it applies from the next thing she says"),
    "calendar_quiet": ("Calendar quiet (meetings)",
                       "she goes quiet while a timed meeting runs "
                       "— it applies from the next gate check"),
    # Wave 4b (W-54): the morning briefing, by voice. The keys
    # are the presence keys (core/config_spec.py) — the write is
    # the QSettings key itself, which IS the live read for the
    # fire path (fire_morning_briefing / _check_briefing), so
    # there is no second store to drift from. briefing_enabled
    # is a Class B toggle like calendar_quiet; briefing_time is
    # a "HH:MM" string ("8 am" parses to "08:00").
    "briefing_enabled": ("Morning briefing",
                         "she reads it at the next briefing check "
                         "— no restart needed"),
    "briefing_time": ("Morning briefing time",
                      "she reads it at the next briefing check — "
                      "no restart needed"),
    # Wave 4e (W-89, D-UI-2): the boot screen was a QSettings key
    # only — now a voice-settable toggle, so "don't show the boot
    # screen again" works by voice. The key is the one the boot
    # overlay itself reads (gui/boot_screen.py).
    "show_boot": ("Boot screen",
                  "it applies from the next launch — the boot "
                  "screen stays hidden until you turn it back on"),
    # Wave 4f (W-57): private mode, by voice. The write is the
    # config field + .env (the same two stores the Settings
    # toggle writes — gui/window_settings_groups.py:309-311),
    # and the live read is that field (core/private_mode.py) —
    # so voice and the Home pill can never drift. While it is
    # on, a turn writes nothing anywhere.
    "private_mode": ("Private mode",
                     "she stops writing anything down — no "
                     "transcript, no receipt, no learning — until "
                     "you turn it off"),
    # Wave 2 Track A (Phase 11, 11-6): the cloud brain itself.
    # Class B (propose -> confirm -> announce + undo -> receipt)
    # like the other preferences — but the write is two fields:
    # cloud_provider names the brain, brain_engine is only the
    # local/cloud gate (see set_setting). A keyless provider is
    # refused, never switched (see _cloud_provider_key_refusal).
    "cloud_provider": ("Cloud brain (provider)",
                       "it applies on your next connect — the "
                       "on-PC brain is still there if it fails"),
    # Wave 3c (W-15): the per-provider monthly spending caps.
    # Class B like the other preferences (propose -> confirm ->
    # announce + undo -> receipt). The write is the config field
    # + .env, the same two stores the Advanced GUI writes.
    "groq_cap": ("Groq monthly cap",
                 "it applies from the next cloud turn — the cap "
                 "preflight refuses over-cap calls"),
    "openai_cap": ("OpenAI monthly cap",
                   "it applies from the next cloud turn — the cap "
                   "preflight refuses over-cap calls"),
    "claude_cap": ("Anthropic Claude monthly cap",
                   "it applies from the next cloud turn — the cap "
                   "preflight refuses over-cap calls"),
    "xai_cap": ("xAI Grok monthly cap",
                "it applies from the next cloud turn — the cap "
                "preflight refuses over-cap calls"),
    "mistral_cap": ("Mistral monthly cap",
                    "it applies from the next cloud turn — the cap "
                    "preflight refuses over-cap calls"),
    "deepseek_cap": ("DeepSeek monthly cap",
                     "it applies from the next cloud turn — the cap "
                     "preflight refuses over-cap calls"),
}

_TOGGLES = ("earcons", "suggestions", "tts_loudness",
            "voice_auto_switch", "calendar_quiet", "briefing_enabled",
            "show_boot", "private_mode")

#: Security-shaped names are refused as Settings-page-only,
#: never silently treated as unknown.
_EXCLUSION_WORDS = (
    "confirm", "gate", "failsafe", "panic", "stop button",
    "taint", "injection", "protected", "provenance", "lock",
    "chrome attach", "real chrome", "screen scope", "scope",
    "update", "api key", "apikey", "api_key", "token",
    "password", "secret", "credential", "permission",
    "security", "firewall",
)

#: Colour words -> theme, for "change the color to X"
#: requests. Only UNAMBIGUOUS words live here; anything else
#: lists the choices instead of guessing.
_THEME_COLOUR_WORDS = {
    "blue": "Cyan", "indigo": "Cyan",
    "teal": "Cyan", "cyan": "Cyan", "crimson": "Crimson",
    "sunset": "Sunset",
    "purple": "Violet", "violet": "Violet",
    "grey": "Graphite", "gray": "Graphite",
    "graphite": "Graphite", "aurora": "Aurora",
    "green": "Aurora", "amber": "Ember", "copper": "Ember",
    "orange": "Ember", "ember": "Ember", "pink": "Rose",
    "rose": "Rose", "mono": "Mono", "grayscale": "Mono",
    "greyscale": "Mono", "black and white": "Mono",
    "contrast": "Contrast", "yellow": "Contrast",
}


def _shown(value) -> str:
    text = re.sub(
        "[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]",
        "", str(value))
    text = "".join(
        ch for ch in text
        if ord(ch) >= 32 and not 127 <= ord(ch) <= 159)
    return " ".join(text.split())[:80]


def _qsettings():
    """The window's own settings store — the spec's single
    construction site. Lazy (Qt lives in the app process);
    tests inject a temp store by replacing this function."""
    return qsettings_store()


def _canonical_key(raw: str) -> str:
    key = (raw or "").strip().lower().replace("-", "_")
    key = re.sub(r"\s+", " ", key.replace("_", " ")).strip()
    key = key.strip(" .!?")
    for _ in range(2):
        if key.startswith("please "):
            key = key[len("please "):].strip()
        if key.endswith(" please"):
            key = key[:-len(" please")].strip()
    for prefix in ("the ", "my "):
        if key.startswith(prefix):
            key = key[len(prefix):].strip()
            break
    if key in SETTINGS:
        return key
    flat = key.replace(" ", "_")
    if flat in SETTINGS:
        return flat
    found = _ALIASES.get(key, _ALIASES.get(flat, ""))
    if found:
        return found
    if key.endswith("s") and len(key) > 3:
        singular = key[:-1]
        if singular in SETTINGS:
            return singular
        return _ALIASES.get(
            singular, _ALIASES.get(singular.replace(" ", "_"), ""))
    return ""


def _is_excluded(raw: str) -> bool:
    text = (raw or "").strip().lower() \
        if isinstance(raw, str) else ""
    text = re.sub(r"[-_/]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(word)
                  + r"(?:s|es)?(?![a-z0-9])", text)
        for word in _EXCLUSION_WORDS)


def _themes() -> list[str]:
    """The real theme names — the DTCG source (core/tokens.py's
    theme_names), the same 12 names in the same order as
    gui/style.py's THEMES (INV-11 proves them identical).
    GAPS-15: core reads the core-owned source now, not the GUI."""
    try:
        from .tokens import theme_names

        return list(theme_names())
    except Exception:  # noqa: BLE001 — fall back to the known roster
        return ["Cyan", "Sunset", "Violet", "Graphite",
                "Aurora", "Ember", "Mono", "Rose", "Contrast",
                "Amber", "Crimson", "Light"]


def _kokoro_roster() -> list[tuple[str, str]]:
    """(voice_id, label) pairs Settings offers — the curated roster
    in core/languages.py; the languages table's curated voices are
    always acceptable too.
    GAPS-15: core reads the core-owned roster now, not the GUI."""
    roster: list[tuple[str, str]] = []
    try:
        from .languages import _KOKORO_VOICE_ROSTER

        roster = [(str(v), str(lbl)) for v, lbl in _KOKORO_VOICE_ROSTER]
    except Exception:  # noqa: BLE001 — roster is a nicety
        pass
    try:
        from .languages import LANGUAGES

        known = {v for v, _ in roster}
        for entry in LANGUAGES:
            if entry.voice not in known:
                roster.append((entry.voice,
                               f"{entry.display} (curated home voice)"))
    except Exception:  # noqa: BLE001
        pass
    return roster


def _qs_get(key: str):
    """Read one chat-settable QSettings key through the spec
    (GAPS-11: the closing step — the default lives in the spec
    table, not at the call site)."""
    return qsettings_get(key, settings=_qsettings())


def _qs_set(key: str, value) -> None:
    """Write one chat-settable QSettings key through the spec.

    Appearance keys additionally emit ``SettingsChanged`` on the
    state bus (GAPS-28 change bus, G-V3) so the window applies
    them live. The bus is cosmetic: a bus failure can never make
    a setter fail, so the emit is guarded and swallowed.
    """
    qsettings_set(key, value, settings=_qsettings())
    if key in _LIVE_KEYS:
        try:
            get_state_bus().emit(SettingsChanged(key=key, value=value))
        except Exception:  # noqa: BLE001 — cosmetic channel only
            pass


def _cloud_provider_options() -> list[tuple[str, str]]:
    """(provider id, display name) for every brain voice can
    switch to, in the order the choices are spoken: Gemini
    first (the default), then the BYOK table in table order,
    then Local. Gemini is NOT a row in TEXT_PROVIDER_TABLE
    (it keeps its own live-audio path), so it is named here;
    the display names are the table's, so the voice choices
    can never drift from the provider table."""
    from .provider_identity import TEXT_PROVIDER_TABLE

    options = [("gemini", "Gemini")]
    options.extend((pid, row["display"])
                   for pid, row in TEXT_PROVIDER_TABLE.items())
    options.append(("local", "Local"))
    return options


def _match_cloud_provider(value: str) -> tuple[str, str] | None:
    """Resolve a spoken/written brain name to (id, display).
    Accepts ids and display names, case-insensitive, with the
    same unique-prefix/substring rule _match_name uses
    ("Claude" matches "Anthropic Claude"; "Grok" matches
    "xAI Grok"). Ambiguity and no-match both -> None (the
    caller lists the choices; nothing is guessed)."""
    text = (value or "").strip().lower()
    if not text:
        return None
    options = _cloud_provider_options()
    by_name = {}
    for pid, display in options:
        by_name[pid] = (pid, display)
        by_name[display.lower()] = (pid, display)
    if text in by_name:
        return by_name[text]
    wanted = _match_name(value, [name for name in by_name])
    if wanted is None:
        return None
    return by_name[wanted.lower()]


def _cloud_provider_key_refusal(provider_id: str) -> str | None:
    """None when the provider can serve; else the honest
    refusal — it names Settings → Advanced and NEVER asks for
    a key by voice. The sentence contains \"isn't\" so
    confirm_proposal's failure detection treats it as a
    failed apply, never a success. Gemini names the Google
    sign-in (the credential for it is the OAuth sign-in, not
    a key); the others name the key."""
    from .config import provider_can_serve

    if provider_can_serve(provider_id):
        return None
    if provider_id == "gemini":
        return ("Gemini isn't available — sign in with Google in "
                "Settings, or add a Gemini key in Settings → "
                "Advanced. The cloud brain isn't switched — "
                "nothing has changed.")
    display = dict(_cloud_provider_options()).get(
        provider_id, provider_id)
    return (f"You don't have a {display} key saved — add one in "
            "Settings → Advanced first. The cloud brain isn't "
            "switched — nothing has changed.")


def _cheapest_provider_refusal() -> str:
    """The price-picking refusal (Phase 11 §6b): VYUK does not
    pick a brain by price — price depends on the task, and
    choosing by price is Phase 18 smart routing. It names the
    brains that CAN serve (keys saved / signed in) and asks
    which one, so the user still gets an answer, not a wall."""
    from .config import provider_can_serve

    servable = [display for pid, display in _cloud_provider_options()
                if provider_can_serve(pid)]
    cloud = [name for name in servable if name != "Local"]
    if not cloud:
        return ("I don't pick a brain by price — price depends "
                "on the task, and choosing by price is Phase 18 "
                "smart routing. None of the cloud brains have a "
                "key saved right now; add one in Settings → "
                "Advanced first, then tell me which brain.")
    return ("I don't pick a brain by price — price depends on "
            "the task, and choosing by price is Phase 18 smart "
            "routing. The brains with keys saved are: "
            + ", ".join(cloud) + ". Which one?")


def _current(key: str) -> str:
    """The current value of one setting, spoken-friendly."""
    from .config import config

    if key == "cloud_provider":
        # The effective brain, as a display name — the same
        # string set_setting writes back through _confirm_set,
        # so the read-back verifies. selected_provider() is
        # the dispatch truth (brain_engine local -> Local).
        provider = config.selected_provider()
        if provider == "local":
            return "Local"
        options = dict(_cloud_provider_options())
        return options.get(provider, "Gemini")

    if key == "theme":
        stored = migrate_theme_name(str(_qs_get("theme") or ""))
        themes = _themes()
        for theme in themes:
            if theme.lower() == stored.strip().lower():
                return theme
        return themes[0] if themes else "Cyan"
    if key == "orb":
        return migrate_orb_style(_qs_get("orb_style"))
    if key == "live_voice":
        return _shown(getattr(config, "voice_name", "Charon")) \
            or "Charon"
    if key == "local_voice":
        return _shown(getattr(config, "kokoro_voice", "bm_george")) \
            or "bm_george"
    if key == "language":
        from .languages import language_by_code

        entry = language_by_code(
            str(getattr(config, "preferred_language", "en-gb")))
        return entry.label if entry else _shown(
            getattr(config, "preferred_language", "en-gb"))
    if key == "earcons":
        return "on" if bool(_qs_get("sounds_enabled")) else "off"
    if key == "suggestions":
        return "on" if bool(_qs_get("suggestions/enabled")) else "off"
    if key == "tts_loudness":
        return "on" if getattr(
            config, "tts_loudness_enabled", True) is True else "off"
    if key == "voice_auto_switch":
        return "on" if getattr(
            config, "voice_auto_switch", True) is True else "off"
    if key == "calendar_quiet":
        return "on" if getattr(
            config, "calendar_quiet_enabled", True) is True else "off"
    if key == "briefing_enabled":
        # Wave 4b (W-54): the presence key — the same QSettings
        # key the fire path reads live.
        return "on" if bool(
            _qs_get("presence/briefing_enabled")) else "off"
    if key == "briefing_time":
        stored = str(_qs_get("presence/briefing_time") or "")
        parsed = _parse_briefing_time(stored)
        return parsed if parsed is not None else "07:30"
    if key == "show_boot":
        return "on" if bool(_qs_get("boot/show_boot")) else "off"
    if key == "private_mode":
        # Wave 4f (W-57): the config field — the live read for
        # the per-turn store gate (core/private_mode.py).
        return "on" if getattr(
            config, "private_mode", False) is True else "off"
    if key in CAP_KEYS:
        # Wave 3c (W-15): the cap reads from the config field
        # (the GUI's read) — the env var is only the fallback
        # the field's own reader already consults.
        _pid, _display, field, _env = _CAP_PROVIDERS[key]
        raw = getattr(config, field, None)
        if isinstance(raw, bool) or raw in (None, ""):
            return "no cap set"
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return "no cap set"
        return _cap_text(value if value > 0 else None)
    return ""


def get_settings(setting: str = "") -> str:
    """action=get: one setting, or the whole panel."""
    if setting is not None and not isinstance(setting, str):
        return _unknown_setting(type(setting).__name__)
    raw = (setting or "").strip()
    if raw:
        if _is_excluded(raw):
            return _exclusion_refusal(raw)
        key = _canonical_key(raw)
        if not key:
            return _unknown_setting(raw)
        label = SETTINGS[key][0]
        try:
            return f"{label}: {_current(key)}."
        except Exception:
            return f"{label}: unavailable (could not read it)."
    lines = ["Her settings right now:"]
    for key, (label, _note) in SETTINGS.items():
        try:
            shown = _current(key)
        except Exception:
            shown = "unavailable (could not read it)"
        lines.append(f"- {key} ({label}): {shown}")
    return "\n".join(lines)


def _exclusion_refusal(raw: str) -> str:
    raw = _shown(raw)[:120]
    return (
        f"'{raw}' is not changeable from chat — security-shaped "
        "settings (confirmation policy, the failsafe, injection "
        "and protected-path rules, attach opt-ins, keys) are "
        "Settings-page-only by design, so an injected page or a "
        "persuaded model can never re-posture her from inside a "
        "conversation. Open Settings to change it.")


def _unknown_setting(raw: str) -> str:
    raw = _shown(raw)[:120]
    names = ", ".join(SETTINGS.keys())
    return (f"I don't have a chat-settable setting called "
            f"'{raw}'. The ones I can get or set are: {names}. "
            "Security-shaped settings are Settings-page-only "
            "by design.")


def _parse_bool(value: str) -> bool | None:
    text = re.sub(r"\s+", " ", (value or "").strip().lower())
    text = text.strip(" .!")
    for _ in range(2):
        if text.startswith("please "):
            text = text[len("please "):].strip()
        if text.endswith(" please"):
            text = text[:-len(" please")].strip()
    if text in ("on", "true", "yes", "enable", "enabled", "1",
                "turn on", "switch on", "enable it", "on please",
                "yes please", "turn it on", "switch it on"):
        return True
    if text in ("off", "false", "no", "disable", "disabled", "0",
                "turn off", "switch off", "disable it",
                "off please", "no please", "turn it off",
                "switch it off"):
        return False
    return None


def _parse_briefing_time(value: str) -> str | None:
    """A spoken/written briefing time -> canonical "HH:MM", or None.

    Accepts "07:30", "7:30", "8 am", "8:30 pm", "8" (read as
    08:00 — a morning briefing at a bare hour is a morning hour)
    and hour number-words ("eight am"). Anything else — "morning",
    "tomorrow", "8:75", "25:00" — is None, and the caller refuses
    it instead of guessing a time the briefing would then fire at.
    """
    text = re.sub(r"\s+", " ", (value or "").strip().lower())
    text = text.replace("a.m.", "am").replace("p.m.", "pm")
    text = text.replace("a.m", "am").replace("p.m", "pm")
    text = text.strip(" .!")
    text = re.sub(r"\s*o'clock\b", "", text).strip()
    if text in ("noon", "midday"):
        return "12:00"
    if text == "midnight":
        return "00:00"
    spoken = re.fullmatch(
        r"([a-z]+) ([a-z]+)(?: (am|pm))?", text)
    if spoken is not None \
            and spoken.group(1) in _NUMBER_WORDS \
            and spoken.group(2) in _NUMBER_WORDS \
            and _NUMBER_WORDS[spoken.group(2)] < 60:
        hour = _NUMBER_WORDS[spoken.group(1)]
        minute = _NUMBER_WORDS[spoken.group(2)]
        meridiem = spoken.group(3)
        if meridiem:
            if hour < 1 or hour > 12:
                return None
            if meridiem == "pm" and hour != 12:
                hour += 12
            if meridiem == "am" and hour == 12:
                hour = 0
        if hour > 23:
            return None
        return "%02d:%02d" % (hour, minute)
    for suffix, meridiem_word in (
            (" in the morning", "am"), (" in the evening", "pm"),
            (" in the afternoon", "pm"), (" at night", "pm"),
            (" in the night", "pm"), (" tonight", "pm")):
        if text.endswith(suffix):
            text = text[:-len(suffix)].strip() + " " + meridiem_word
            break
    match = re.fullmatch(
        r"([0-9]{1,2})(?:[:.]([0-9]{2}))?\s*(am|pm)?", text)
    hour = minute = None
    meridiem = None
    if match is not None:
        hour = int(match.group(1))
        minute = int(match.group(2)) if match.group(2) else 0
        meridiem = match.group(3)
    else:
        # One number word, optionally with am/pm ("eight am").
        parts = text.split(" ")
        if len(parts) in (1, 2) and parts[0] in _NUMBER_WORDS:
            hour = int(_NUMBER_WORDS[parts[0]])
            minute = 0
            meridiem = parts[1] if len(parts) == 2 else None
            if meridiem not in (None, "am", "pm"):
                return None
    if hour is None or minute is None:
        return None
    if meridiem:
        if hour < 1 or hour > 12:
            return None
        if meridiem == "pm" and hour != 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return "%02d:%02d" % (hour, minute)


#: Wave 3c (W-15): English number words the dollar parser
#: accepts — the voice value arrives as words ("ten dollars")
#: as often as digits ("$10"). Zero to ninety-nine, plus
#: "hundred" for round hundreds ("one hundred dollars").
_NUMBER_WORDS: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}


def _words_to_number(text: str) -> float | None:
    """A small English number ("ten", "twenty-five", "one
    hundred") -> float, or None when the words are not a number
    this parser knows. Digits are not handled here — the caller
    tries those first."""
    words = [w for w in re.split(r"[\s\-]+", (text or "").strip()
                                 .lower()) if w]
    if not words or any(
            w not in _NUMBER_WORDS
            and w not in ("hundred", "thousand")
            for w in words):
        return None
    if "thousand" in words:
        at = words.index("thousand")
        head, tail = words[:at], words[at + 1:]
        head_value = _words_to_number(" ".join(head)) if head else 1.0
        rest = _words_to_number(" ".join(tail)) if tail else 0.0
        if head_value is None or rest is None \
                or not 1 <= head_value < 1000 or rest >= 1000:
            return None
        return head_value * 1000.0 + rest
    if "hundred" in words:
        at = words.index("hundred")
        head, tail = words[:at], words[at + 1:]
        if len(head) != 1 or not 1 <= _NUMBER_WORDS[head[0]] <= 9:
            return None
        rest = _words_to_number(" ".join(tail)) if tail else 0.0
        if rest is None or rest >= 100:
            return None
        return _NUMBER_WORDS[head[0]] * 100.0 + rest
    if len(words) == 1:
        return float(_NUMBER_WORDS[words[0]])
    if len(words) == 2:
        tens, unit = (_NUMBER_WORDS[words[0]],
                      _NUMBER_WORDS[words[1]])
        if tens >= 20 and tens % 10 == 0 and 1 <= unit <= 9:
            return float(tens + unit)
    return None


def parse_dollars(value: str) -> float | None:
    """A spoken/written dollar amount -> float USD, or None.

    Accepts "$10", "10", "10.50", "10 dollars", "ten dollars",
    "twenty-five dollars". Rejects anything without a number
    (so "no cap" / "remove it" never parses as $0 — the caller
    handles removal separately)."""
    text = (value or "").strip().lower().strip(" .!")
    for _ in range(2):
        if text.startswith("please "):
            text = text[len("please "):].strip()
        if text.endswith(" please"):
            text = text[:-len(" please")].strip()
    compound = re.fullmatch(
        r"(.+?) dollars? (?:and )?(.+?) cents?", text)
    if compound is not None:
        whole = parse_dollars(compound.group(1) + " dollars")
        part = parse_dollars(compound.group(2) + " cents")
        if whole is None or part is None or part >= 1:
            return None
        return whole + part
    if text in ("a dollar", "one dollar"):
        return 1.0
    if text.startswith("a hundred"):
        text = "one hundred" + text[len("a hundred"):]
    if text.startswith("hundred"):
        text = "one " + text
    text = text.replace("$", " ")
    cents = bool(re.search(r"\bcents?\b", text))
    text = re.sub(r"\b(dollars?|usd|bucks?|cents?)\b", " ",
                  text).strip()
    if not text:
        return None
    from .number_parse import parse_number

    amount = parse_number(text)
    if amount is None:
        amount = _words_to_number(text)
    if amount is None:
        return None
    return amount / 100.0 if cents else amount


def _cap_text(value: float | None) -> str:
    """A cap value, spoken-friendly: "$10", "$10.50", or "no cap
    set". One spelling, used by _current and by every message
    that names a cap, so a read-back can never disagree with
    the write."""
    if value is None:
        return "no cap set"
    if isinstance(value, bool):
        return "no cap set"
    amount = float(value)
    if amount != amount or amount in (float("inf"), float("-inf")):
        return "no cap set"
    if abs(amount) >= 1000000000000:
        return "$%.3g" % amount
    text = "%.2f" % amount
    text = text.rstrip("0").rstrip(".")
    return "$" + text


def _save_env(key: str, value: str) -> None:
    from . import config as _config_module

    _config_module.save_env_setting(key, value)


def _confirm_set(key: str, expected: str, message: str):
    """R1b: read a just-written setting back through _current —
    the write succeeding does not prove the value took. Returns
    a verified Outcome, an unverified Outcome, or a plain honest
    failure when the read-back disagrees."""
    from . import tool_outcome as _outcome  # R1b: seam wiring

    try:
        now = _current(key)
    except Exception as exc:  # noqa: BLE001 — unreadable setting
        return _outcome.unverified(
            message, "could not re-read the setting: %s" % exc)
    if now != expected:
        return ("%s was asked to change to %s, but it still reads "
                "%s — nothing was changed." % (key, expected, now))
    return _outcome.verified(
        message, "setting reads back as %s" % expected)


def _set_setting_apply(setting: str, value: str) -> str:
    """action=set: validate against the allowlist, write
    through the GUI's own store, and answer with the verified
    apply semantics. Ambiguity lists the choices — no guess."""
    if setting is not None and not isinstance(setting, str):
        return _unknown_setting(type(setting).__name__)
    if value is not None and not isinstance(value, str):
        return ("That value is not text, so nothing was changed. "
                "Tell me the new value in words.")
    raw = (setting or "").strip()
    if not raw:
        return ("Set which setting? The chat-settable ones are: "
                + ", ".join(SETTINGS.keys()) + ".")
    if _is_excluded(raw):
        return _exclusion_refusal(raw)
    key = _canonical_key(raw)
    if not key:
        return _unknown_setting(raw)
    label, note = SETTINGS[key]
    value = (value or "").strip()
    if not value:
        choices = _choices_for(key)
        return (f"{label} is {_current(key)} right now. "
                f"Tell me the new value — choices: {choices}.")

    from .config import config

    if key == "theme":
        return _set_theme(value, label, note)
    if key == "orb":
        wanted = _match_name(value, ORB_STYLES)
        if wanted is None:
            return (f"'{_shown(value)}' isn't an orb style I know. "
                    f"Choices: {', '.join(ORB_STYLES)}. "
                    f"The orb is {_current('orb')} — unchanged.")
        _qs_set("orb_style", wanted)
        _qs_set("orb_style_chosen", True)
        return _confirm_set("orb", migrate_orb_style(wanted),
                            f"Orb style set to {wanted} — {note}.")
    if key == "live_voice":
        offered = [str(v) for v in getattr(
            config, "available_voices", [])]
        wanted = _match_name(value, offered)
        if wanted is None:
            return (f"'{_shown(value)}' isn't one of the Live voices "
                    f"Google offers her ({', '.join(offered)}). "
                    f"The Live voice is {_current('live_voice')} "
                    "— unchanged.")
        config.voice_name = wanted
        _save_env("VOICE_NAME", wanted)
        return _confirm_set(
            "live_voice", wanted,
            f"Live voice set to {wanted} — {note}. "
            "(This is the cloud brain's Google voice; her "
            "on-device voice is local_voice.)")
    if key == "local_voice":
        roster = _kokoro_roster()
        wanted = None
        for voice_id, voice_label in roster:
            if value.lower() in (voice_id.lower(),
                                 voice_label.lower()) \
                    or value.lower() == voice_label.split(" — ")[0].lower():
                wanted = voice_id
                break
        if wanted is None and re.fullmatch(r"[a-z]{2}_[a-z]+",
                                           value.lower()):
            # Settings itself accepts a typed Kokoro id; so do we.
            wanted = value.lower()
        if wanted is None:
            names = ", ".join(v for v, _ in roster)
            return (f"'{_shown(value)}' isn't a Kokoro voice I know. "
                    f"Choices: {names}. Her on-device voice is "
                    f"{_current('local_voice')} — unchanged.")
        config.kokoro_voice = wanted
        _save_env("KOKORO_VOICE", wanted)
        return _confirm_set("local_voice", wanted,
                            f"On-device voice set to {wanted} — {note}.")
    if key == "language":
        return _set_language(value, label, note)
    if key == "cloud_provider":
        # Wave 2 Track A (Phase 11, 11-6): the write is two
        # fields, because brain_engine is only the local/cloud
        # gate — cloud_provider names the brain. A cloud pick
        # flips a local engine to "gemini" (the cloud-path
        # marker); a Local pick flips the engine to local and
        # leaves cloud_provider untouched, so the last cloud
        # pick survives for the return trip. The key check is
        # here as well as in the voice validator, so a direct
        # chat set refuses a keyless provider too.
        matched = _match_cloud_provider(value)
        if matched is None:
            return (f"'{_shown(value)}' isn't a brain I know. Choices: "
                    f"{_choices_for('cloud_provider')}. The cloud "
                    f"brain is {_current('cloud_provider')} — "
                    "unchanged.")
        pid, display = matched
        refusal = _cloud_provider_key_refusal(pid)
        if refusal is not None:
            return refusal
        if pid == "local":
            old_engine = config.brain_engine
            try:
                config.brain_engine = "local"
                _save_env("BRAIN_ENGINE", "local")
            except Exception:
                config.brain_engine = old_engine
                raise
        else:
            old_engine = config.brain_engine
            old_provider = config.cloud_provider
            try:
                config.cloud_provider = pid
                _save_env("CLOUD_PROVIDER", pid)
                if str(getattr(config, "brain_engine", "local")
                       ).strip().lower() == "local":
                    config.brain_engine = "gemini"
                    _save_env("BRAIN_ENGINE", "gemini")
            except Exception:
                config.cloud_provider = old_provider
                config.brain_engine = old_engine
                try:
                    _save_env("CLOUD_PROVIDER",
                              str(old_provider or ""))
                    _save_env("BRAIN_ENGINE",
                              str(old_engine or ""))
                except Exception:
                    pass
                raise
        return _confirm_set(
            "cloud_provider", display,
            f"Cloud brain set to {display} — {note}.")
    if key == "briefing_time":
        # Wave 4b (W-54): "Move my briefing to 8 am" — the value
        # parses to canonical "HH:MM" and writes the presence key
        # itself, the QSettings key the fire path reads live, so
        # there is no second store to drift from.
        wanted = _parse_briefing_time(value)
        if wanted is None:
            return (f"'{_shown(value)}' isn't a time I can set the briefing "
                    f"to — tell me a time like 8 am or 07:30. The "
                    f"briefing time is {_current(key)} — unchanged.")
        _qs_set("presence/briefing_time", wanted)
        return _confirm_set(
            key, wanted,
            f"Morning briefing time set to {wanted} — {note}.")
    if key in CAP_KEYS:
        # Wave 3c (W-15): a monthly spending cap, by voice. The
        # write is the config field + .env, the same two stores
        # the Advanced GUI writes (gui/window_brain_cloud.py) —
        # a cap set by voice and a cap set on screen are the
        # same cap. "no cap" / "remove it" clears it; a billing
        # provider with no cap refuses its first call (the
        # R-18-4 rule), and the message says so instead of
        # pretending the provider still works.
        pid, display, field, env_key = _CAP_PROVIDERS[key]
        low = value.strip().lower()
        if low in ("no cap", "no cap set", "none", "remove",
                   "remove it", "remove the cap", "clear", "clear it",
                   "unset"):
            from .provider_identity import TEXT_PROVIDER_TABLE

            needs_cap = bool(
                TEXT_PROVIDER_TABLE.get(pid, {}).get("needs_cap"))
            setattr(config, field, None)
            _save_env(env_key, "")
            if needs_cap:
                return _confirm_set(
                    key, "no cap set",
                    f"Cap removed for {display} — with no cap, "
                    f"{display} refuses its next call until you "
                    "set a cap again (any amount, even a high "
                    "one).")
            return _confirm_set(
                key, "no cap set",
                f"Cap removed for {display}.")
        amount = parse_dollars(value)
        if amount is None or amount != amount \
                or not CAP_MIN_USD <= amount <= CAP_MAX_USD:
            return (f"'{_shown(value)}' isn't a dollar amount I can "
                    f"store — tell me a cap between $0.01 and "
                    f"$1000000, like $10. The {display} cap is "
                    f"{_current(key)} — unchanged.")
        amount = round(float(amount), 2)
        setattr(config, field, amount)
        _save_env(env_key, "%.2f" % amount)
        return _confirm_set(
            key, _cap_text(amount),
            f"Cap set to {_cap_text(amount)} for {display} — "
            f"{note}.")
    if key in _TOGGLES:
        wanted = _parse_bool(value)
        if wanted is None:
            return (f"{label} is {_current(key)} — tell me 'on' "
                    "or 'off' to change it.")
        if key == "earcons":
            _qs_set("sounds_enabled", bool(wanted))
        elif key == "suggestions":
            _qs_set("suggestions/enabled", bool(wanted))
        elif key == "tts_loudness":
            config.tts_loudness_enabled = bool(wanted)
            _save_env("TTS_LOUDNESS_ENABLED",
                      "true" if wanted else "false")
        elif key == "voice_auto_switch":
            config.voice_auto_switch = bool(wanted)
            _save_env("VOICE_AUTO_SWITCH",
                      "true" if wanted else "false")
        elif key == "calendar_quiet":
            # Stage 0 features batch 6, item 14: writes BOTH
            # stores — the QSettings key (the Settings UI's
            # read, and _current above) and the ConfigSpec
            # field + .env (the gate's live read) — so the two
            # can never drift through any supported path.
            old_qs = _qs_get("quiet/calendar_quiet_enabled")
            old_field = config.calendar_quiet_enabled
            try:
                _qs_set("quiet/calendar_quiet_enabled",
                        bool(wanted))
                config.calendar_quiet_enabled = bool(wanted)
                _save_env("VYUK_CALENDAR_QUIET_ENABLED",
                          "true" if wanted else "false")
            except Exception:
                config.calendar_quiet_enabled = old_field
                try:
                    _qs_set("quiet/calendar_quiet_enabled",
                            bool(old_qs))
                except Exception:
                    pass
                raise
        elif key == "briefing_enabled":
            # Wave 4b (W-54): one store only — the QSettings key
            # IS the live read for the fire path (the config_spec
            # field of the same name is that key), so writing it
            # is writing the setting; there is no second store.
            _qs_set("presence/briefing_enabled", bool(wanted))
        elif key == "show_boot":
            # Wave 4e (W-89, D-UI-2): the boot overlay's own key
            # (gui/boot_screen.py boot_enabled) — the Settings
            # Appearance toggle and the overlay read the same key,
            # so the voice write and the GUI toggle can never drift.
            _qs_set("boot/show_boot", bool(wanted))
        elif key == "private_mode":
            # Wave 4f (W-57): the config field + .env — the same
            # two stores the Settings toggle writes
            # (gui/window_settings_groups.py:309-311), and the
            # field is the live read for the store gate.
            config.private_mode = bool(wanted)
            _save_env("PRIVATE_MODE", "true" if wanted else "false")
        return _confirm_set(
            key, "on" if wanted else "off",
            f"{label} turned {'on' if wanted else 'off'} — {note}.")
    return _unknown_setting(raw)


def _choices_for(key: str) -> str:
    if key == "theme":
        return ", ".join(_themes())
    if key == "orb":
        return ", ".join(ORB_STYLES)
    if key == "live_voice":
        from .config import config

        return ", ".join(str(v) for v in config.available_voices)
    if key == "local_voice":
        return ", ".join(v for v, _ in _kokoro_roster())
    if key == "language":
        from .languages import LANGUAGES

        return ", ".join(e.label for e in LANGUAGES)
    if key == "cloud_provider":
        return ", ".join(display for _pid, display
                         in _cloud_provider_options())
    if key in CAP_KEYS:
        return "a dollar amount, like $10 — or 'no cap' to remove it"
    if key == "briefing_time":
        return "a time like 8 am or 07:30"
    return "on or off"


def _match_name(value: str, options) -> str | None:
    """Exact (case-insensitive) match, else a UNIQUE
    prefix/substring match; ambiguity and no-match both -> None
    (the caller lists the choices; nothing is guessed)."""
    text = (value or "").strip().lower()
    if not text:
        return None
    for option in options:
        if option.lower() == text:
            return option
    hits = [o for o in options
            if o.lower().startswith(text) or text in o.lower()]
    return hits[0] if len(hits) == 1 else None


def _set_theme(value: str, label: str, note: str) -> str:
    themes = _themes()
    # D3: a stored/spoken legacy name heals before matching, so
    # "Indigo Teal" still lands on Cyan instead of erroring.
    value = migrate_theme_name(value)
    wanted = _match_name(value, themes)
    if wanted is None:
        colour = _THEME_COLOUR_WORDS.get(value.strip().lower())
        if colour and colour in themes:
            wanted = colour
    if wanted is None:
        return (f"'{_shown(value)}' doesn't name one theme unambiguously. "
                f"Choices: {', '.join(themes)}. The theme is "
                f"{_current('theme')} — unchanged; I won't guess "
                "a colour.")
    _qs_set("theme", wanted)
    return _confirm_set("theme", migrate_theme_name(wanted),
                        f"Theme set to {wanted} — {note}.")


def _set_language(value: str, label: str, note: str) -> str:
    from .languages import (LANGUAGES, language_by_name,
                            language_persist_failed,
                            set_preferred_language)

    entry = language_by_name(value)
    if entry is None:
        names = ", ".join(e.label for e in LANGUAGES)
        return (f"'{_shown(value)}' doesn't name one language "
                f"unambiguously. Choices: {names}. Her reply "
                f"language is {_current('language')} — unchanged.")
    applied = set_preferred_language(entry.code)
    if applied is None:
        return (f"Couldn't set the language to {entry.label} — "
                "nothing was changed.")
    if language_persist_failed():
        return _confirm_set(
            "language", entry.label,
            f"Reply language set to {entry.label} for this "
            "session only — saving it failed, so it reverts "
            "to the previous language on restart.")
    return _confirm_set(
        "language", entry.label,
        f"Reply language set to {entry.label} — {note}. "
        f"(Her home voice is now {entry.voice}, the curated "
        f"{entry.display} voice.)")


def set_setting(setting: str, value: str) -> str:
    if not isinstance(setting, str) or not isinstance(value, str) \
            or not setting.strip() or not value.strip() \
            or _is_excluded(setting):
        return _set_setting_apply(setting, value)
    key = _canonical_key(setting)
    if not key:
        return _set_setting_apply(setting, value)
    label = SETTINGS[key][0]
    try:
        old = _current(key)
    except Exception:
        old = None
    try:
        return _set_setting_apply(setting, value)
    except Exception:
        try:
            now = _current(key)
        except Exception:
            now = None
        if now is not None and old is not None and now != old:
            return (f"{label} is now {now} for this session "
                    "only - saving it failed, so it may revert "
                    "on restart.")
        stays = old if old is not None else "as it was"
        return (f"Couldn't save {label} - nothing was "
                f"changed; it stays {stays}.")


def app_settings(action: str, setting: str = "",
                 value: str = "") -> str:
    """The tool handler: get/set over the allowlist above."""
    if action is not None and not isinstance(action, str):
        return ("Unknown app_settings action: "
                f"'{type(action).__name__}'. Use "
                "'get' (one setting, or all when setting is empty) "
                "or 'set' with a setting and a value.")
    act = (action or "").strip().lower()
    if act == "get":
        return get_settings(setting)
    if act == "set":
        return set_setting(setting, value)
    return (f"Unknown app_settings action: '{_shown(action)}'. Use "
            "'get' (one setting, or all when setting is empty) "
            "or 'set' with a setting and a value.")
