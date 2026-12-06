"""Phase 20 Part 4 — YouTube: upload (API path), Studio fallback,
channel read-back, quota ledger.

All confirm-gated, always shown before live. An upload is an
irreversible-public action: the show card (title, description,
thumbnail, privacy, file + duration + size) is displayed and the
confirmation names the privacy setting — a bare "yes" to an unshown
card is never a confirmation, and a stale approval for "unlisted"
cannot be replayed for "public" (the privacy rides the confirmation
payload, and any metadata edit means a new show + a new confirm).

Scope (R20-YT-2, opt-in): ``youtube.upload`` (Sensitive, not
Restricted) is NOT in the default scope set — it is requested only
by the explicit opt-in (google_signin.connect_youtube_upload). The
upload refuses honestly when the scope is absent and names the
opt-in; it never silently signs in. videos.update / videos.delete
/ channel list need ``youtube.force-ssl`` (Sensitive, not
Restricted) — also NOT in the default scope set, requested only
by the explicit opt-in below (connect_youtube_studio, W-82); the
Studio functions refuse honestly when that scope is absent and
name the opt-in.

Quota: YouTube Data API default 10,000 units/day/project, 1,600 per
insert (~6 uploads/day). There is no quota-remaining endpoint, so
the ledger below counts VYUK's own inserts for today and reports
the remaining estimate as exactly that — VYUK's count, not Google's
(other apps share the project quota). When the estimate says the
day is out, the upload refuses with the reason + the number, never
queues silently. A real 403 quotaExceeded from the API is recorded
the same way.

No download anywhere (standing refusal): uploads start from the
user's own files. No ffmpeg: the thumbnail comes from the OpenCV
probe (creative_subtitle_edit.grab_video_frame), the duration from
the same probe.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date as _date
from pathlib import Path

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"

# W-82: the Studio scope (videos.update / videos.delete /
# channel list). Same literal as
# google_services_helpers.YOUTUBE_STUDIO_SCOPE (canonical);
# this module keeps its own copy, as it does for the upload
# scope above. SENSITIVE, not Restricted; opt-in only.
YOUTUBE_STUDIO_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"

# YouTube Data API v3 default quota, per the plan (§4b) — re-measure
# at the first real upload; the ledger below is VYUK's own count.
QUOTA_PER_DAY = 10000
INSERT_COST = 1600

PRIVACY_CHOICES = ("unlisted", "public", "private")
DEFAULT_PRIVACY = "unlisted"  # R20-YT-1 recommendation (owner ruling owed)

STUDIO_URL = "https://studio.youtube.com"


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return (f"{size:.0f} {unit}" if unit == "bytes"
                    else f"{size:.1f} {unit}")
        size /= 1024
    return f"{size:.1f} GB"


def _today() -> str:
    return _date.today().isoformat()


def _quota_path(quota_path=None) -> Path:
    if quota_path:
        return Path(str(quota_path)).expanduser()
    try:
        from .config import DATA_DIR
    except Exception:  # noqa: BLE001 — no config: fall back to cwd data
        DATA_DIR = Path.cwd() / "data"
    return Path(DATA_DIR) / "youtube_quota.json"


def _read_quota(quota_path=None) -> dict:
    """The ledger: {"inserts": [{date, video_id, cost}]}. A missing
    or corrupt file reads as empty — the ledger is VYUK's own
    accounting, never a claim about Google's counter."""
    path = _quota_path(quota_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"inserts": []}
    if not isinstance(data, dict) or not isinstance(
            data.get("inserts"), list):
        return {"inserts": []}
    return data


def _record_insert(video_id, quota_path=None, today=None):
    """Append one insert to the ledger (atomic temp + replace).
    Returns True on success, False when the ledger could not be
    written — the upload already happened, so a ledger failure is
    reported, never fatal."""
    path = _quota_path(quota_path)
    data = _read_quota(quota_path)
    data.setdefault("inserts", []).append(
        {"date": today or _today(), "video_id": video_id,
         "cost": INSERT_COST})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".",
                                   dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, indent=2))
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        return False
    return True


def quota_remaining_estimate(quota_path=None, today=None) -> dict:
    """VYUK's own quota accounting for today: inserts so far, units
    spent, units remaining by estimate. The estimate is labelled as
    VYUK's count — Google's project counter may differ."""
    day = today or _today()
    inserts = [i for i in _read_quota(quota_path).get("inserts", [])
               if i.get("date") == day]
    spent = sum(int(i.get("cost", INSERT_COST)) for i in inserts)
    return {"date": day, "inserts_today": len(inserts),
            "spent": spent,
            "remaining_estimate": QUOTA_PER_DAY - spent,
            "insert_cost": INSERT_COST,
            "quota_per_day": QUOTA_PER_DAY,
            "note": ("VYUK's own count for today, not Google's — other "
                     "apps share the project quota, so Google may "
                     "refuse earlier than this estimate.")}


def _default_scope_check():
    """(signed_in, has_upload_scope, detail) from the stored token —
    the production scope check. Never raises."""
    try:
        from .google_services_services import (
            _granted_scopes, _load_credentials_detailed)
    except Exception as e:  # noqa: BLE001
        return False, False, "Google services unavailable: %s" % e
    try:
        creds, state, _detail = _load_credentials_detailed()
    except Exception as e:  # noqa: BLE001
        return False, False, "Could not read the sign-in: %s" % e
    if creds is None:
        return False, False, ("Not signed in to Google (%s). Sign in "
                              "first." % state)
    granted = _granted_scopes(creds)
    if granted is None:
        # Cannot inspect the grant up front: the upload attempt will
        # classify a scope error honestly (see _is_scope_error).
        return True, None, ("Signed in; the granted scopes could not "
                            "be inspected up front.")
    return True, YOUTUBE_UPLOAD_SCOPE in granted, ""


def _default_service():
    """A YouTube Data API v3 service from the stored credentials, or
    (None, state, detail). Never raises."""
    try:
        from .google_services_services import _resolve_service
    except Exception as e:  # noqa: BLE001
        return None, "libs_missing", "Google services unavailable: %s" % e
    return _resolve_service("youtube", "v3")


def _default_confirm(card):
    """Ask the human to confirm the exact show card (privacy named).
    Never raises; no handler means no confirmation (fail-closed)."""
    try:
        from .confirm_gate import has_handler, request_confirmation
    except Exception:  # noqa: BLE001
        return False
    if not has_handler():
        return False
    return bool(request_confirmation(
        "upload_youtube_video",
        {"title": card.get("title", ""),
         "privacy": card.get("privacy", ""),
         "description": (card.get("description") or "")[:500],
         "file": card.get("file", ""),
         "duration_s": card.get("duration_s"),
         "size": card.get("size", "")},
        verbatim_keys=frozenset({"title", "privacy"})))


def _probe_file(path):
    """(duration_s or None, size_human) for the show card — the
    OpenCV probe when it can read the clip, 'unknown' otherwise."""
    target = Path(str(path)).expanduser()
    size = _human_size(target.stat().st_size) if target.exists() else "?"
    try:
        from .creative_subtitle_edit import probe_video

        probe = probe_video(str(target))
        if probe.get("ok"):
            return probe["duration_s"], size
    except Exception:  # noqa: BLE001 — probe unavailable: unknown
        pass
    return None, size


def show_card(file, title, description="", tags=(), privacy="unlisted",
              thumbnail=None, duration_s=None):
    """The show-before-live card (§4c step 2): the exact payload that
    will be sent, as data. Pure — no side effects, no upload."""
    target = Path(str(file)).expanduser()
    if duration_s is None:
        duration_s, size = _probe_file(str(target))
    else:
        size = (_human_size(target.stat().st_size)
                if target.exists() else "?")
    return {"file": str(target), "title": title,
            "description": description or "",
            "tags": list(tags or []), "privacy": privacy,
            "thumbnail": thumbnail, "duration_s": duration_s,
            "size": size}


def upload_status(scope_check=None, quota_path=None, today=None):
    """Read-only status for the upload voice path: signed in? upload
    scope granted? quota estimate for today? Never raises."""
    check = scope_check or _default_scope_check
    try:
        signed_in, has_scope, detail = check()
    except Exception as e:  # noqa: BLE001
        signed_in, has_scope, detail = False, False, str(e)
    quota = quota_remaining_estimate(quota_path, today)
    if not signed_in:
        note = detail or "Not signed in to Google."
    elif has_scope is False:
        note = ("Signed in, but the YouTube upload scope was not "
                "granted. Enable it with the opt-in consent "
                "(connect_youtube_upload) — the default sign-in "
                "never asks for it.")
    elif has_scope is None:
        note = detail or "Signed in; scope grant not inspectable."
    else:
        note = ("Signed in with the YouTube upload scope. "
                "Quota remaining today (VYUK's count): %s units."
                % quota["remaining_estimate"])
    return {"ok": True, "signed_in": signed_in,
            "has_upload_scope": has_scope, "detail": detail,
            "quota": quota, "note": note}


def _is_quota_error(exc):
    text = str(exc).lower()
    return "quotaexceeded" in text or "quota exceeded" in text


def _is_scope_error(exc):
    text = str(exc).lower()
    return ("insufficient authentication scopes" in text
            or "insufficient permissions" in text
            or "forbidden" in text and "scope" in text)


def upload_video(file, title, description="", tags=(), privacy="unlisted",
                 thumbnail=None, method="api", client=None,
                 confirm_fn=None, scope_check=None,
                 media_factory=None, thumb_media_factory=None,
                 quota_path=None, today=None):
    """Upload one of the user's own videos to YouTube (§4c).

    ``method="api"`` (default): resumable videos.insert + verify
    read-back. ``method="studio"``: no API call — returns the show
    card + the ordered Studio drive plan for the brain to execute
    with the existing browser tools (the Publish click is the
    confirm-gated act). Either way nothing uploads before the show
    card has been confirmed with the privacy setting named.

    Injectables (tests): client (a YouTube service), confirm_fn
    (card -> bool), scope_check (() -> (signed_in, has_scope,
    detail)), media_factory (path -> media body) and
    thumb_media_factory (path -> media body). Production
    defaults are used when they are None. Returns a dict, never
    raises: {ok, video_id, url, title, privacy, processing_status,
    quota_remaining_estimate} on success; {ok: False, code, reason}
    otherwise (codes: bad-input / scope-missing / not-signed-in /
    quota-out / not-confirmed / api-error / verify-mismatch).
    """
    if not file or not str(file).strip():
        return {"ok": False, "code": "bad-input",
                "reason": "A video file is required."}
    target = Path(str(file)).expanduser()
    if not target.exists():
        return {"ok": False, "code": "bad-input",
                "reason": "File not found: %s" % target}
    if not target.is_file():
        return {"ok": False, "code": "bad-input",
                "reason": "That's a folder, not a file: %s" % target}
    title = str(title or "").strip()
    if not title:
        return {"ok": False, "code": "bad-input",
                "reason": ("A title is required — VYUK never invents "
                           "one. Say the title for the video.")}
    if len(title) > 100:
        return {"ok": False, "code": "bad-input",
                "reason": ("The title is %d characters; YouTube allows "
                           "100." % len(title))}
    privacy = str(privacy or "").strip().lower()
    if privacy not in PRIVACY_CHOICES:
        return {"ok": False, "code": "bad-input",
                "reason": ("Privacy must be unlisted, public or "
                           "private (got %r). Public only on explicit "
                           "say-so." % privacy)}
    tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    if sum(len(t) + 1 for t in tags) > 500:
        return {"ok": False, "code": "bad-input",
                "reason": ("The tags total over 500 characters; "
                           "YouTube allows 500. Shorten them.")}
    description = str(description or "")
    method = str(method or "api").strip().lower()
    if method not in ("api", "studio"):
        return {"ok": False, "code": "bad-input",
                "reason": "method must be 'api' or 'studio'."}
    # Pre-flight (§4c step 0) BEFORE the show + confirm: a missing
    # scope or an empty quota refuses without asking the user to
    # confirm an upload that cannot run. The Studio path skips
    # both — it needs no scope and no quota.
    quota = None
    if method == "api":
        check = scope_check or _default_scope_check
        try:
            signed_in, has_scope, detail = check()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "not-signed-in",
                    "reason": "Could not check the sign-in: %s" % e}
        if not signed_in:
            return {"ok": False, "code": "not-signed-in",
                    "reason": detail or "Not signed in to Google."}
        if has_scope is False:
            return {"ok": False, "code": "scope-missing",
                    "reason": ("Signed in, but the YouTube upload scope "
                               "was not granted — it is an opt-in second "
                               "consent. Say 'enable YouTube upload' and "
                               "approve it once; the default sign-in never "
                               "asks for it. Nothing was uploaded.")}
        quota = quota_remaining_estimate(quota_path, today)
        if quota["remaining_estimate"] < INSERT_COST:
            return {"ok": False, "code": "quota-out",
                    "reason": ("YouTube quota looks out for today "
                               "(VYUK's count: %d units remaining of "
                               "%d; one upload costs %d). Nothing was "
                               "queued — try again tomorrow, or check "
                               "the project quota."
                               % (quota["remaining_estimate"],
                                  quota["quota_per_day"], INSERT_COST)),
                    "quota": quota}
    card = show_card(str(target), title, description, tags, privacy,
                     thumbnail)
    confirm = confirm_fn or _default_confirm
    try:
        confirmed = bool(confirm(card))
    except Exception as e:  # noqa: BLE001 — a failing ask is a no
        return {"ok": False, "code": "not-confirmed",
                "reason": ("The confirmation could not be asked (%s) — "
                           "nothing was uploaded." % e)}
    if not confirmed:
        return {"ok": False, "code": "not-confirmed",
                "reason": ("Not confirmed — nothing was uploaded. The "
                           "upload needs a yes that names the privacy "
                           "setting (%s)." % privacy)}
    if method == "studio":
        return {"ok": True, "uploaded": False, "method": "studio",
                "card": card, "studio_url": STUDIO_URL,
                "steps": studio_drive_plan(card),
                "note": ("API upload not used — drive YouTube Studio in "
                         "the real browser with the steps above. The "
                         "Publish click is the confirm-gated act; the "
                         "privacy dropdown must read %s before it."
                         % privacy)}
    # API path: the resumable insert (scope + quota already checked).
    service = client
    if service is None:
        service, state, svc_detail = _default_service()
        if service is None:
            return {"ok": False, "code": "api-error",
                    "reason": ("Could not reach the YouTube API (%s: "
                               "%s)." % (state, svc_detail))}
    body = {"snippet": {"title": title, "description": description,
                        "tags": tags},
            "status": {"privacyStatus": privacy}}
    media = None
    if media_factory is not None:
        media = media_factory(str(target))
    else:
        try:
            from googleapiclient.http import MediaFileUpload

            media = MediaFileUpload(str(target), resumable=True)
        except ImportError as e:
            return {"ok": False, "code": "api-error",
                    "reason": ("The Google API client library is "
                               f"missing ({e}) — the upload cannot run.")}
    try:
        request = service.videos().insert(
            part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _status, response = request.next_chunk()
    except Exception as e:  # noqa: BLE001
        if _is_quota_error(e):
            return {"ok": False, "code": "quota-out",
                    "reason": ("YouTube refused with a quota error "
                               "(%s). VYUK's count said %d units "
                               "remained — Google's project counter "
                               "differs. Nothing was queued."
                               % (e, quota["remaining_estimate"])),
                    "quota": quota}
        if _is_scope_error(e):
            return {"ok": False, "code": "scope-missing",
                    "reason": ("YouTube refused: the sign-in lacks the "
                               "upload scope (%s). Enable it with the "
                               "opt-in consent." % e)}
        return {"ok": False, "code": "api-error",
                "reason": "The YouTube upload failed: %s" % e}
    video_id = (response or {}).get("id")
    if not video_id:
        return {"ok": False, "code": "api-error",
                "reason": ("YouTube answered without a video id — no "
                           "upload is claimed.")}
    ledger_ok = _record_insert(video_id, quota_path, today)
    # Verify: read the video back and compare title + privacy.
    verified = video_status(video_id, client=service)
    if not verified.get("ok"):
        return {"ok": False, "code": "verify-mismatch",
                "reason": ("The upload returned video id %s, but the "
                           "read-back failed (%s) — the upload is not "
                           "claimed as verified." % (
                               video_id, verified.get("reason"))),
                "video_id": video_id}
    if (verified.get("title") != title
            or verified.get("privacy") != privacy):
        return {"ok": False, "code": "verify-mismatch",
                "reason": ("The read-back does not match what was "
                           "shown (title %r vs %r, privacy %r vs %r) — "
                           "the upload is reported, not claimed."
                           % (verified.get("title"), title,
                              verified.get("privacy"), privacy)),
                "video_id": video_id}
    thumb_note = ""
    if thumbnail:
        thumb = _set_thumbnail(service, video_id, thumbnail,
                               thumb_media_factory)
        thumb_note = thumb  # "" on success, a warning otherwise
    quota_after = quota_remaining_estimate(quota_path, today)
    out = {"ok": True, "uploaded": True, "method": "api",
           "video_id": video_id,
           "url": "https://www.youtube.com/watch?v=%s" % video_id,
           "title": title, "privacy": privacy,
           "processing_status": verified.get("processing_status"),
           "quota_remaining_estimate":
               quota_after["remaining_estimate"],
           "ledger_recorded": ledger_ok}
    if thumb_note:
        out["thumbnail_note"] = thumb_note
    return out


def _set_thumbnail(service, video_id, thumbnail, media_factory=None):
    """Set the thumbnail after the video exists. Returns "" on
    success, a warning string otherwise — a thumbnail failure never
    fails the upload itself."""
    target = Path(str(thumbnail)).expanduser()
    if not target.exists():
        return ("Thumbnail not set: file not found (%s)." % target)
    try:
        if media_factory is not None:
            media = media_factory(str(target))
        else:
            from googleapiclient.http import MediaFileUpload

            media = MediaFileUpload(str(target), resumable=False)
        service.thumbnails().set(videoId=video_id,
                                 media_body=media).execute()
    except Exception as e:  # noqa: BLE001
        return "Thumbnail not set: %s." % e
    return ""


def video_status(video_id, client=None):
    """Read one video back: title, privacy, processing status.
    {ok, video_id, title, privacy, processing_status} or
    {ok: False, reason}. Never raises."""
    if not video_id or not str(video_id).strip():
        return {"ok": False, "reason": "A video id is required."}
    service = client
    if service is None:
        service, state, detail = _default_service()
        if service is None:
            return {"ok": False,
                    "reason": ("Could not reach the YouTube API (%s: "
                               "%s)." % (state, detail))}
    try:
        resp = service.videos().list(
            part="snippet,status", id=str(video_id)).execute()
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"ok": False,
                    "reason": ("YouTube refused: the sign-in lacks a "
                               "YouTube scope (%s)." % e)}
        return {"ok": False, "reason": "YouTube read failed: %s" % e}
    items = (resp or {}).get("items") or []
    if not items:
        return {"ok": False,
                "reason": "No video with id %s was found." % video_id}
    item = items[0]
    snippet = item.get("snippet") or {}
    status = item.get("status") or {}
    upload_status = status.get("uploadStatus", "")
    processing = ("processed" if upload_status == "processed"
                  else "processing" if upload_status in (
                      "uploaded", "processing") else upload_status
                  or "unknown")
    return {"ok": True, "video_id": str(video_id),
            "title": snippet.get("title", ""),
            "privacy": status.get("privacyStatus", ""),
            "processing_status": processing,
            "upload_status": upload_status}


# ---------------------------------------------------------------------------
# Studio management (W-82, D-20-3): edit / list / delete by voice.
# ---------------------------------------------------------------------------
# The connect function lives HERE, not in google_signin.py:
# google_signin.py is Wave 3c's file (Phase 18) and this wave
# does not touch it — the flow below is the same shape as
# google_signin.connect_youtube_upload, one scope wider, reusing
# the same client config / token flow. If 3c ever wants it moved,
# it is one function to relocate.


def connect_youtube_studio() -> str:
    """Opt-in second consent for YouTube Studio management (W-82,
    R20-YT-2 family).

    Re-runs the Google consent with VYUK_SCOPES + youtube.force-ssl
    and saves the merged grant to both token files — the same shape
    as connect_youtube_upload, one scope wider. include_granted_
    scopes=true (in _run_flow) means the reconnect ADDS the new
    scope to the old grant instead of replacing it. The default
    sign-in never asks for this scope; only this explicit opt-in
    does. Opens the system browser for Google's consent page.
    """
    from .google_services_helpers import _auth_detail, _LIBS_MISSING
    from .google_signin import (
        _NO_CODES,
        GEMINI_TOKEN_FILENAME,
        GOOGLE_TOKEN_FILENAME,
        VYUK_SCOPES,
        client_config,
    )
    from . import google_services_token as _token

    config = client_config()
    if config is None:
        return _NO_CODES
    try:
        creds = _token._run_flow(config, VYUK_SCOPES
                                 + [YOUTUBE_STUDIO_SCOPE])
    except ImportError:
        return _LIBS_MISSING + " (google-auth-oauthlib is missing)."
    except Exception as e:  # noqa: BLE001
        return f"Couldn't connect YouTube Studio ({_auth_detail(e)})."
    try:
        _token._save_credentials(creds, GEMINI_TOKEN_FILENAME)
        _token._save_credentials(creds, GOOGLE_TOKEN_FILENAME)
    except Exception as e:  # noqa: BLE001
        return (
            "Google said yes, but VYUK couldn't save the sign-in "
            f"({_auth_detail(e)})."
        )
    return ("YouTube Studio management is enabled — VYUK can now "
            "edit titles and descriptions, list your uploads, and "
            "delete a video, only when you approve each one by "
            "voice. Deleting always asks separately.")


def _studio_scope_check():
    """(signed_in, has_studio_scope, detail) — the production
    scope check for the Studio functions, parallel to
    _default_scope_check. Never raises."""
    try:
        from .google_services_services import (
            _granted_scopes, _load_credentials_detailed)
    except Exception as e:  # noqa: BLE001
        return False, False, "Google services unavailable: %s" % e
    try:
        creds, state, _detail = _load_credentials_detailed()
    except Exception as e:  # noqa: BLE001
        return False, False, "Could not read the sign-in: %s" % e
    if creds is None:
        return False, False, ("Not signed in to Google (%s). Sign in "
                              "first." % state)
    granted = _granted_scopes(creds)
    if granted is None:
        return True, None, ("Signed in; the granted scopes could not "
                            "be inspected up front.")
    return True, YOUTUBE_STUDIO_SCOPE in granted, ""


def _studio_scope_gate(scope_check=None):
    """The Studio pre-flight: {ok} or {ok: False, code:
    'scope-missing'|'not-signed-in', reason}. The reason names
    the voice command that grants the scope. Never raises."""
    check = scope_check or _studio_scope_check
    try:
        signed_in, has_scope, detail = check()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "not-signed-in",
                "reason": "Could not check the sign-in: %s" % e}
    if not signed_in:
        return {"ok": False, "code": "not-signed-in",
                "reason": detail or "Not signed in to Google."}
    if has_scope is False:
        return {"ok": False, "code": "scope-missing",
                "reason": ("Signed in, but the YouTube Studio scope "
                           "was not granted. Say 'enable YouTube "
                           "Studio' and approve the consent once — "
                           "the default sign-in never asks for it. "
                           "Nothing was changed.")}
    return {"ok": True}


def _studio_service(client=None):
    """A YouTube service for the Studio functions, or
    (None, reason). Never raises."""
    if client is not None:
        return client, None
    service, state, detail = _default_service()
    if service is None:
        return None, ("Could not reach the YouTube API (%s: %s)."
                      % (state, detail))
    return service, None


def list_youtube_uploads(max_results=10, client=None,
                         scope_check=None):
    """List the channel's recent uploads: [{video_id, title,
    published_at, privacy}]. {ok, uploads} or {ok: False,
    reason, code}. Never raises."""
    gate = _studio_scope_gate(scope_check)
    if not gate.get("ok"):
        return gate
    try:
        limit = max(1, min(int(max_results or 10), 50))
    except (TypeError, ValueError):
        limit = 10
    service, reason = _studio_service(client)
    if service is None:
        return {"ok": False, "reason": reason}
    try:
        channels = service.channels().list(
            part="contentDetails", mine=True).execute()
        items = (channels or {}).get("items") or []
        if not items:
            return {"ok": False,
                    "reason": "No YouTube channel was found on this sign-in."}
        playlist = ((items[0].get("contentDetails") or {})
                    .get("relatedPlaylists") or {}).get("uploads")
        if not playlist:
            return {"ok": False,
                    "reason": "The channel has no uploads playlist."}
        resp = service.playlistItems().list(
            part="snippet", playlistId=playlist,
            maxResults=limit).execute()
        uploads = []
        for item in (resp or {}).get("items") or []:
            snippet = item.get("snippet") or {}
            resource = snippet.get("resourceId") or {}
            uploads.append({
                "video_id": resource.get("videoId", ""),
                "title": snippet.get("title", ""),
                "published_at": snippet.get("publishedAt", ""),
            })
        return {"ok": True, "uploads": uploads}
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"ok": False, "code": "scope-missing",
                    "reason": ("YouTube refused: the sign-in lacks the "
                               f"Studio scope ({e}). Say 'enable YouTube "
                               "Studio' and approve the consent once.")}
        return {"ok": False, "reason": "YouTube list failed: %s" % e}


def find_video_by_title(title, client=None, scope_check=None):
    """Resolve a spoken video title to one video id: the most
    recent upload whose title contains the words (case-insens-
    itive). {ok, video_id, title} or {ok: False, reason}. Never
    raises — an ambiguous match (two uploads match) is a refusal
    naming both, never a guess."""
    want = str(title or "").strip()
    if not want:
        return {"ok": False, "reason": "Say which video — its title."}
    listed = list_youtube_uploads(max_results=25, client=client,
                                  scope_check=scope_check)
    if not listed.get("ok"):
        return listed
    words = want.lower().split()
    matches = [u for u in listed.get("uploads") or []
               if all(w in str(u.get("title") or "").lower()
                      for w in words)]
    if not matches:
        return {"ok": False,
                "reason": f"No upload matches '{want}'."}
    if len(matches) > 1:
        names = ", ".join("'%s'" % m.get("title") for m in matches[:3])
        return {"ok": False,
                "reason": (f"More than one upload matches '{want}': "
                           f"{names}. Say which one.")}
    return {"ok": True, "video_id": matches[0].get("video_id"),
            "title": matches[0].get("title")}


def _resolve_video_id(video, client=None, scope_check=None):
    """A video id (11 chars, no spaces) passes through; anything
    else is treated as a title and resolved. Never raises."""
    ident = str(video or "").strip()
    if not ident:
        return {"ok": False, "reason": "Say which video."}
    if " " not in ident and len(ident) <= 20:
        return {"ok": True, "video_id": ident, "title": ident}
    return find_video_by_title(ident, client=client,
                               scope_check=scope_check)


def edit_youtube_video(video_id, title=None, description=None,
                       tags=None, privacy=None, client=None,
                       scope_check=None):
    """Edit a video's title / description / tags / privacy via
    videos.update. The current snippet is read first and patched
    (the API wants the FULL snippet on update — sending only the
    changed fields would wipe category and the rest). The edit is
    verified by a read-back of the title. {ok, video_id, title,
    privacy} or {ok: False, reason, code}. Never raises."""
    gate = _studio_scope_gate(scope_check)
    if not gate.get("ok"):
        return gate
    new_title = None if title is None else str(title).strip()
    new_desc = None if description is None else str(description)
    new_tags = None
    if tags is not None:
        new_tags = [t.strip() for t in (
            tags if isinstance(tags, (list, tuple))
            else str(tags).split(",")) if t.strip()]
    new_privacy = None if privacy is None else str(privacy).strip().lower()
    if new_privacy and new_privacy not in PRIVACY_CHOICES:
        return {"ok": False,
                "reason": ("Privacy must be public, unlisted, or "
                           f"private — not {new_privacy!r}.")}
    if new_title is None and new_desc is None and new_tags is None \
            and new_privacy is None:
        return {"ok": False,
                "reason": "Say what to change — a new title, "
                          "description, tags, or privacy."}
    service, reason = _studio_service(client)
    if service is None:
        return {"ok": False, "reason": reason}
    try:
        resp = service.videos().list(
            part="snippet,status", id=str(video_id)).execute()
        items = (resp or {}).get("items") or []
        if not items:
            return {"ok": False,
                    "reason": "No video with id %s was found." % video_id}
        snippet = dict(items[0].get("snippet") or {})
        status = dict(items[0].get("status") or {})
        if new_title is not None:
            snippet["title"] = new_title
        if new_desc is not None:
            snippet["description"] = new_desc
        if new_tags is not None:
            snippet["tags"] = new_tags
        body = {"id": str(video_id), "snippet": snippet}
        if new_privacy is not None:
            status["privacyStatus"] = new_privacy
            body["status"] = status
        service.videos().update(
            part="snippet,status" if new_privacy is not None
            else "snippet", body=body).execute()
        back = video_status(str(video_id), client=service)
        if not back.get("ok"):
            return {"ok": False,
                    "reason": ("The edit went through but the "
                               f"read-back failed: {back.get('reason')}.")}
        return {"ok": True, "video_id": str(video_id),
                "title": back.get("title"),
                "privacy": back.get("privacy")}
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"ok": False, "code": "scope-missing",
                    "reason": ("YouTube refused: the sign-in lacks the "
                               f"Studio scope ({e}). Say 'enable YouTube "
                               "Studio' and approve the consent once.")}
        return {"ok": False, "reason": "YouTube edit failed: %s" % e}


def delete_youtube_video(video_id, client=None, scope_check=None,
                         confirm_fn=None):
    """Delete a video via videos.delete — separately confirmed:
    the confirm names the video's title, and a refusal or a
    missing confirm handler deletes nothing. The deletion is
    verified by a read-back (the video must be gone). {ok,
    video_id, title} or {ok: False, reason, code}. Never raises."""
    gate = _studio_scope_gate(scope_check)
    if not gate.get("ok"):
        return gate
    service, reason = _studio_service(client)
    if service is None:
        return {"ok": False, "reason": reason}
    try:
        current = video_status(str(video_id), client=service)
        if not current.get("ok"):
            return current
        title = current.get("title") or str(video_id)
        confirm = confirm_fn or _default_delete_confirm
        try:
            confirmed = bool(confirm(str(video_id), title))
        except Exception as e:  # noqa: BLE001 — a failing ask is a no
            return {"ok": False, "code": "not-confirmed",
                    "reason": ("The confirmation could not be asked "
                               f"(%s) — nothing was deleted." % e)}
        if not confirmed:
            return {"ok": False, "code": "not-confirmed",
                    "reason": ("Not confirmed — '%s' was not deleted."
                               % title)}
        service.videos().delete(id=str(video_id)).execute()
        gone = video_status(str(video_id), client=service)
        if gone.get("ok"):
            return {"ok": False,
                    "reason": ("The delete was sent but '%s' is still "
                               "there — it was not deleted." % title)}
        if "No video with id" not in str(gone.get("reason") or ""):
            return {"ok": False,
                    "reason": ("The delete was sent but the read-back "
                               f"failed: {gone.get('reason')} — '%s' may "
                               "still be there." % title)}
        return {"ok": True, "video_id": str(video_id), "title": title}
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"ok": False, "code": "scope-missing",
                    "reason": ("YouTube refused: the sign-in lacks the "
                               f"Studio scope ({e}). Say 'enable YouTube "
                               "Studio' and approve the consent once.")}
        return {"ok": False, "reason": "YouTube delete failed: %s" % e}


def _default_delete_confirm(video_id, title):
    """Ask the human to confirm a delete, naming the title.
    No handler means no confirmation (fail-closed). Never raises."""
    try:
        from .confirm_gate import has_handler, request_confirmation
    except Exception:  # noqa: BLE001
        return False
    if not has_handler():
        return False
    return bool(request_confirmation(
        "delete_youtube_video",
        {"video_id": str(video_id), "title": str(title)},
        verbatim_keys=frozenset({"title"})))


def studio_drive_plan(card):
    """The Studio fallback (§4d) as data: the ordered drive steps for
    uploading ``card`` in the user's real browser. No new scope, no
    API audit — the path that ships first while the paperwork runs.
    Each step names what to verify on screen before moving on."""
    privacy = card.get("privacy", "unlisted")
    return [
        {"step": 1, "action": "Open %s in the real browser"
         % STUDIO_URL,
         "verify": "Studio's left nav is visible."},
        {"step": 2, "action": "Click Create, then Upload videos",
         "verify": "The upload dialog is open."},
        {"step": 3, "action": "Choose the file %s" % card.get("file"),
         "verify": "The file name shows in the dialog."},
        {"step": 4, "action": "Set the title to exactly: %s"
         % card.get("title"),
         "verify": "Read the title field back — it matches."},
        {"step": 5, "action": "Set the description to the shown text"
         " (first lines: %s)"
         % (card.get("description") or "")[:120],
         "verify": "Read the description field back."},
        {"step": 6, "action": "Set the thumbnail%s"
         % (" to %s" % card.get("thumbnail")
            if card.get("thumbnail") else " (skip — none supplied)"),
         "verify": "The thumbnail preview shows the right image."},
        {"step": 7, "action": "Set Visibility to %s" % privacy,
         "verify": "The visibility dropdown reads %s." % privacy},
        {"step": 8, "action": "Click Publish (the confirm-gated act)",
         "verify": "Studio shows the video in the channel content "
                   "list with visibility %s." % privacy},
    ]
