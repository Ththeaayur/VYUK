"""Engine health / ``can_serve`` (GAPS-22, B-V10).

Before this module there was no engine-health concept at all:
an unservable model was discovered by failing the connect —
a missing Gemini/Groq key produced a start attempt, a status
error, and only then the local fallback. ``can_serve`` answers
"can this engine serve right now?" WITHOUT connecting, from
facts knowable before any session exists:

- local / builtin: the brain GGUF is on disk (``brain_ready``).
  No model yet is not an error — the lite session serves while
  the pack downloads — so local is always servable, and the
  answer says whether the full model or the lite session will
  serve (``serves``: "model" | "lite").
- local / ollama: the Ollama host is configured. Server
  reachability is NOT probed here — a probe is a connect of
  its own, and this check must never connect; the answer says
  so plainly (``checked`` names what was actually verified).
- gemini: the provider's own key is present OR the user is
  signed in with Google (OAuth). A sign-in is a credential
  exactly like a key: either one serves. (Installer Phase 3
  decision, with evidence: the installer plan's §4 claimed
  this check looked at a legacy API key only and understated
  the signed-in cloud path. That was already fixed — Wave 2
  Track A, Phase 11, A-03 — and ``can_serve`` + the
  ``can_serve_configured`` wiring below both accept the OAuth
  sign-in; the docstring here was the stale part, so it is
  corrected, not the code. Pinned by
  tests/test_install_phase3_degradation.py.)
- groq / other text providers: the provider's own key is
  present (BYOK keys, resolved by the single resolver).

``can_serve`` is pure over injected inputs (like
``model_manager`` and ``query_routing`` take theirs as
arguments) so tests pin it without config or disk.
``can_serve_configured`` is the thin wrapper the proxy calls:
it reads the config + assets and passes them in. The proxy's
start() pre-flights the requested cloud engine and, when it
cannot serve, goes straight to local with the honest reason —
the same fallback outcome as a failed connect, without the
doomed attempt. A pre-flight "ok" is not a guarantee: the
connect can still fail, and the existing fallback still
catches that.
"""

from __future__ import annotations

from ..provider_identity import Engine, TEXT_PROVIDERS

__all__ = ["can_serve", "can_serve_configured"]


def can_serve(engine, *, local_backend: str | None = None,
              local_model_ready: bool | None = None,
              ollama_host: str | None = None,
              gemini_key_present: bool | None = None,
              gemini_oauth_signed_in: bool | None = None,
              groq_key_present: bool | None = None,
              provider_keys: dict | None = None) -> dict:
    """Can ``engine`` serve right now, without connecting?

    Returns {"ok", "reason", "engine", "serves", "checked"}.
    ``serves`` is "model" (full engine), "lite" (local with no
    model yet — the lite session serves), or None (cannot serve).
    ``checked`` names exactly what was verified, so a caller can
    see what this answer does and does not cover. Never raises
    on bad input — an unrecognized engine reads as unservable.
    """
    try:
        engine = Engine(engine)
    except Exception:  # noqa: BLE001 — unknown engine: unservable
        return {"ok": False,
                "reason": f"unknown engine {engine!r} — nothing can serve it",
                "engine": None, "serves": None,
                "checked": ["engine identity"]}
    if engine is Engine.LOCAL:
        backend = str(local_backend or "builtin").strip().lower()
        if backend == "ollama":
            host = str(ollama_host or "").strip()
            if host:
                return {"ok": True,
                        "reason": ("local engine (ollama backend): host "
                                   f"{host} is configured; server "
                                   "reachability is checked at connect, "
                                   "not here"),
                        "engine": engine, "serves": "model",
                        "checked": ["ollama host configured"]}
            return {"ok": False,
                    "reason": ("local engine (ollama backend): no "
                               "Ollama host is configured"),
                    "engine": engine, "serves": None,
                    "checked": ["ollama host configured"]}
        if local_model_ready:
            return {"ok": True,
                    "reason": "local engine: brain model is on disk",
                    "engine": engine, "serves": "model",
                    "checked": ["brain model present"]}
        return {"ok": True,
                "reason": ("local engine: brain model is not downloaded "
                           "yet — the lite session serves while the "
                           "pack downloads"),
                "engine": engine, "serves": "lite",
                "checked": ["brain model present"]}
    if engine is Engine.GEMINI:
        # Wave 2 Track A (Phase 11, A-03): the GEMINI branch used to
        # check ONLY config.api_key and never the OAuth sign-in — an
        # OAuth-only sign-in failed pre-flight and the session fell
        # back to local even though Gemini could serve. A sign-in is
        # a credential exactly like a key: either one serves.
        if gemini_key_present or gemini_oauth_signed_in:
            how = ("API key is present" if gemini_key_present
                   else "signed in with Google")
            return {"ok": True,
                    "reason": f"gemini engine: {how}",
                    "engine": engine, "serves": "model",
                    "checked": ["gemini key present"
                                if gemini_key_present
                                else "gemini OAuth sign-in"]}
        return {"ok": False,
                "reason": ("gemini engine: no API key is configured "
                           "and not signed in with Google"),
                "engine": engine, "serves": None,
                "checked": ["gemini key present",
                            "gemini OAuth sign-in"]}
    if engine in TEXT_PROVIDERS:
        # Wave 2 Track A (Phase 11): one branch for every text
        # provider — the old fallthrough checked every unknown
        # engine against the GROQ key, which would have called an
        # OpenAI start servable on a Groq key. Presence comes from
        # the provider_keys map (the single resolver's answer);
        # groq_key_present is kept as the legacy spelling for groq.
        present = None
        if provider_keys is not None:
            present = provider_keys.get(engine.value)
        if present is None and engine is Engine.GROQ:
            present = groq_key_present
        name = engine.value
        if present:
            return {"ok": True,
                    "reason": f"{name} engine: API key is present",
                    "engine": engine, "serves": "model",
                    "checked": [f"{name} key present"]}
        return {"ok": False,
                "reason": f"{name} engine: no API key is configured",
                "engine": engine, "serves": None,
                "checked": [f"{name} key present"]}
    return {"ok": False,
            "reason": f"unknown engine {engine!r} — nothing can serve it",
            "engine": None, "serves": None,
            "checked": ["engine identity"]}


def can_serve_configured(engine) -> dict:
    """``can_serve`` with the inputs read from config + assets.

    Best-effort: any unreadable input reads as absent (a key
    that cannot be read is treated as missing, never as present).
    """
    try:
        from ..config import config as _config
    except Exception:  # noqa: BLE001 — config unreadable: nothing serves
        return {"ok": False,
                "reason": "engine health: config is unreadable",
                "engine": None, "serves": None,
                "checked": ["config readable"]}
    try:
        from ..voice import local_assets as _assets
        ready = bool(_assets.brain_ready())
    except Exception:  # noqa: BLE001 — assets unreadable: no model
        ready = False
    # Wave 2 Track A (Phase 11, A-03 + §4c): key presence comes from
    # the SINGLE resolver (core/config.py resolve_provider_key) —
    # the same function the session uses, so pre-flight and session
    # can never disagree. The Gemini branch additionally accepts the
    # OAuth sign-in (is_signed_in is a local token-file check; it
    # never connects).
    try:
        from ..config import resolve_provider_key as _resolve_key

        provider_keys = {}
        for _provider in TEXT_PROVIDERS:
            try:
                _key, _source = _resolve_key(_provider.value)
                provider_keys[_provider.value] = bool(_key.strip())
            except Exception:  # noqa: BLE001 — unreadable: absent
                provider_keys[_provider.value] = False
    except Exception:  # noqa: BLE001 — resolver unreadable: absent
        provider_keys = {}
    try:
        from .. import gemini_oauth as _oauth

        oauth_signed_in = bool(_oauth.is_signed_in())
    except Exception:  # noqa: BLE001 — sign-in unreadable: not signed in
        oauth_signed_in = False
    return can_serve(
        engine,
        local_backend=getattr(_config, "local_backend", "builtin"),
        local_model_ready=ready,
        ollama_host=getattr(_config, "ollama_host", ""),
        gemini_key_present=bool(
            str(getattr(_config, "api_key", "") or "").strip()),
        gemini_oauth_signed_in=oauth_signed_in,
        groq_key_present=bool(
            str(getattr(_config, "groq_api_key", "") or "").strip()),
        provider_keys=provider_keys,
    )
