"""macOS master volume via CoreAudio (Mac Phase 6, Group A; D-MAC-9).

The darwin leg of ``core/desktop/volume_control.py``'s backend
protocol. On Windows the backend is pycaw (Core Audio sessions +
the master endpoint); on macOS there is no public API matching
pycaw sessions, so per decision D-MAC-9 VYUK ships master-only:
this module gets/sets/mutes the system master volume, and the
wrapper (``volume_control``) routes per-app requests to it with
the once-per-session master-only note — the per-app sessions
themselves do not exist here (``sessions()`` returns ``[]``).

CoreAudio calls, per the pyobjc binding's own generated metadata
(pyobjc-framework-CoreAudio ``Lib/CoreAudio/_metadata.py``,
read 2026-12-04 — the call shapes below are grounded in that
file, not guessed):

* ``AudioObjectGetPropertyData`` — signature
  ``iI^{AudioObjectPropertyAddress=III}I^v^I^v``; argument 4
  (``ioDataSize``) is in/out (``"N"``), argument 5 (``outData``)
  is out (``"o"``, length from argument 4). PyObjC returns the
  out/in-out arguments after the OSStatus, so the call returns
  ``(status, size, data)`` — ``_call_get`` also accepts the
  two-tuple ``(status, data)`` shape, in case a pyobjc version
  differs, and anything else is an honest failure, never a
  mis-read.
* ``AudioObjectSetPropertyData`` — signature
  ``iI^{AudioObjectPropertyAddress=III}I^vI^v``; no out
  arguments, so the call returns just the OSStatus.
* ``AudioObjectIsPropertySettable`` — signature
  ``iI^{AudioObjectPropertyAddress=III}^Z``; returns
  ``(status, settable)``.
* ``AudioObjectPropertyAddress`` is the ``{III}`` struct
  ``(mSelector, mScope, mElement)``; ``kAudioObjectProperty-
  ElementMaster`` is an alias of ``kAudioObjectPropertyElement-
  Main`` (value 0).

What is NOT here, deliberately: ``kAudioHardwareServiceDevice-
Property_VirtualMasterVolume`` (the one-call virtual master) is
an AudioToolbox constant — it is NOT in pyobjc's CoreAudio
binding (verified: no ``VirtualMaster`` in that metadata file),
and pyobjc ships no AudioToolbox wrapper, so it cannot be
reached through pyobjc. The volume scalar is therefore read and
written per channel, the way VLC's NSSound category does it:
the master element (0) first, channels 1 and 2 when a device
does not expose a settable master scalar (several devices
refuse a set on element 0 — the set returns an error, which
is why the write path probes settability first instead of
assuming). A read averages the channels that answer; a write
sets each answering channel. A device that answers on no
channel fails honestly instead of reporting a stale number.

Import safety: ``CoreAudio`` (pyobjc, darwin-only, already a
dependency — D-MAC-7) is imported lazily inside
:func:`load_core_audio` via :mod:`importlib`. Importing THIS
module headless on Linux/Windows — or on a Mac without pyobjc
— never touches it; a missing framework is reported as
unavailable, never raised at import time. Tests inject a fake
framework through the ``core_audio`` constructor argument (a
namespace/object with the same call shape); the real load
builds the same shape from the real ``CoreAudio`` module.

UNVERIFIED on a real Mac (D-MAC-6: no Mac exists): the call
shapes above are verified against pyobjc's metadata, but no
live ``AudioObjectGetPropertyData`` has ever run from this
code — the field check must prove the default-device lookup,
the master-element read/set, the channel fallback, and mute
against a real output device before any of it counts as done.
"""

from __future__ import annotations

import importlib
import struct
import sys

# Symbols the backend needs from the CoreAudio module. Checked
# in load_core_audio so a partial framework fails with the
# missing name instead of an AttributeError mid-call.
_REQUIRED_SYMBOLS = (
    "AudioObjectGetPropertyData",
    "AudioObjectSetPropertyData",
    "AudioObjectIsPropertySettable",
    "AudioObjectPropertyAddress",
    "kAudioObjectSystemObject",
    "kAudioHardwarePropertyDefaultOutputDevice",
    "kAudioObjectPropertyScopeGlobal",
    "kAudioObjectPropertyScopeOutput",
    "kAudioObjectPropertyElementMaster",
    "kAudioDevicePropertyVolumeScalar",
    "kAudioDevicePropertyMute",
)


class CoreAudioUnavailable(Exception):
    """CoreAudio (pyobjc) is not available for real volume work."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def _is_darwin() -> bool:
    return sys.platform == "darwin"


def load_core_audio():
    """The CoreAudio module (pyobjc), or raise
    :class:`CoreAudioUnavailable` naming what is missing.
    ``CoreAudio`` is imported lazily, here — importing THIS
    module never touches it."""
    if not _is_darwin():
        raise CoreAudioUnavailable(
            "CoreAudio master volume is only available on macOS — "
            "this system is not macOS")
    try:
        ca = importlib.import_module("CoreAudio")
    except ImportError as e:
        raise CoreAudioUnavailable(
            "CoreAudio (pyobjc) is not available in this build of "
            "VYUK — the macOS audio part didn't make it into the "
            f"package ({e})"
        ) from e
    missing = [name for name in _REQUIRED_SYMBOLS
               if not hasattr(ca, name)]
    if missing:
        raise CoreAudioUnavailable(
            "CoreAudio (pyobjc) is missing the symbols this build "
            f"needs: {', '.join(missing)}")
    return ca


# ----------------------------------------------------------------
# Thin wrappers over the three CoreAudio calls, each turning a
# non-zero OSStatus into an honest CoreAudioUnavailable (or, for
# the settability probe, a plain False — a probe that cannot run
# means "not settable here", not a failed volume call).
# ----------------------------------------------------------------

def _call_get(ca, obj_id, address, size: int):
    """(status, data bytes) for one AudioObjectGetPropertyData.

    The pyobjc metadata says the call returns
    ``(status, size, data)``; the two-tuple ``(status, data)``
    shape is accepted too, so a pyobjc version that drops the
    echoed size still reads correctly. Anything else is a
    binding failure, raised as unavailable."""
    result = ca.AudioObjectGetPropertyData(
        obj_id, address, 0, None, size, None)
    if isinstance(result, tuple) and len(result) == 3:
        status, _size, data = result
    elif isinstance(result, tuple) and len(result) == 2:
        status, data = result
    else:
        raise CoreAudioUnavailable(
            "CoreAudio returned an unexpected shape from "
            f"AudioObjectGetPropertyData: {result!r}")
    return status, bytes(data)


def _get_bytes(ca, obj_id, selector, scope, element, size: int) -> bytes:
    """The raw bytes of one property, or raise
    CoreAudioUnavailable naming the property and the OSStatus
    (hex — the value a field check pastes into a search)."""
    address = ca.AudioObjectPropertyAddress(selector, scope, element)
    status, data = _call_get(ca, obj_id, address, size)
    if status != 0:
        raise CoreAudioUnavailable(
            "CoreAudio refused the property read "
            f"(selector {selector}, element {element}): "
            f"OSStatus {status:#x}")
    if len(data) < size:
        raise CoreAudioUnavailable(
            "CoreAudio returned a short property read "
            f"(selector {selector}, element {element}): "
            f"{len(data)} bytes for {size}")
    return data


def _get_float(ca, obj_id, selector, scope, element) -> float:
    return struct.unpack(
        "f", _get_bytes(ca, obj_id, selector, scope, element, 4)[:4])[0]


def _get_u32(ca, obj_id, selector, scope, element) -> int:
    return struct.unpack(
        "I", _get_bytes(ca, obj_id, selector, scope, element, 4)[:4])[0]


def _set_bytes(ca, obj_id, selector, scope, element, payload: bytes) -> None:
    """One AudioObjectSetPropertyData, or raise
    CoreAudioUnavailable naming the property and the OSStatus."""
    address = ca.AudioObjectPropertyAddress(selector, scope, element)
    status = ca.AudioObjectSetPropertyData(
        obj_id, address, 0, None, len(payload), payload)
    if status != 0:
        raise CoreAudioUnavailable(
            "CoreAudio refused the property write "
            f"(selector {selector}, element {element}): "
            f"OSStatus {status:#x}")


def _set_float(ca, obj_id, selector, scope, element, value: float) -> None:
    _set_bytes(ca, obj_id, selector, scope, element,
               struct.pack("f", float(value)))


def _is_settable(ca, obj_id, selector, scope, element) -> bool:
    """True when the property can be written here. Any failure
    of the probe itself means "not settable" — the caller falls
    back to the next element instead of failing the volume
    call on a probe error."""
    try:
        address = ca.AudioObjectPropertyAddress(
            selector, scope, element)
        result = ca.AudioObjectIsPropertySettable(obj_id, address)
    except Exception:  # noqa: BLE001 — a broken probe is not settable
        return False
    if isinstance(result, tuple) and len(result) == 2:
        status, flag = result
        return status == 0 and bool(flag)
    if isinstance(result, bool):
        return result
    return False


# ----------------------------------------------------------------
# Default output device + the master volume / mute properties
# ----------------------------------------------------------------

def default_output_device(ca) -> int:
    """The AudioDeviceID of the default output device, or raise
    CoreAudioUnavailable. Resolved on every call — the default
    changes when headphones are plugged in, and a cached id
    would go stale."""
    data = _get_bytes(
        ca, ca.kAudioObjectSystemObject,
        ca.kAudioHardwarePropertyDefaultOutputDevice,
        ca.kAudioObjectPropertyScopeGlobal,
        ca.kAudioObjectPropertyElementMaster, 4)
    return struct.unpack("I", data[:4])[0]


def _volume_scalar(ca, device: int) -> float:
    """The default output's volume scalar (0.0-1.0).

    The master element first; several devices expose volume
    only per channel, so a master read that fails falls back
    to the mean of the channels that answer (1 and 2 — stereo
    is the overwhelmingly common layout; a surround device
    answers on 1 and 2 as well). A device that answers on no
    channel fails honestly instead of reporting a stale
    number."""
    try:
        return _get_float(
            ca, device, ca.kAudioDevicePropertyVolumeScalar,
            ca.kAudioObjectPropertyScopeOutput,
            ca.kAudioObjectPropertyElementMaster)
    except CoreAudioUnavailable:
        pass
    values = []
    for channel in (1, 2):
        try:
            values.append(_get_float(
                ca, device, ca.kAudioDevicePropertyVolumeScalar,
                ca.kAudioObjectPropertyScopeOutput, channel))
        except CoreAudioUnavailable:
            continue
    if not values:
        raise CoreAudioUnavailable(
            "the default output device exposes no readable "
            "volume (neither the master channel nor channels 1–2)")
    return sum(values) / len(values)


def _set_volume_scalar(ca, device: int, value: float) -> None:
    """Set the default output's volume scalar (0.0-1.0).

    The master element when it is settable (the probe decides
    — several devices refuse a set on element 0); otherwise
    channels 1 and 2, each of which must land. A half-applied
    set (one channel changed, the other refused) fails
    honestly instead of leaving the balance silently moved —
    the wrapper's read-back comparison is the second net."""
    if _is_settable(ca, device, ca.kAudioDevicePropertyVolumeScalar,
                    ca.kAudioObjectPropertyScopeOutput,
                    ca.kAudioObjectPropertyElementMaster):
        _set_float(ca, device, ca.kAudioDevicePropertyVolumeScalar,
                   ca.kAudioObjectPropertyScopeOutput,
                   ca.kAudioObjectPropertyElementMaster, value)
        return
    errors = []
    for channel in (1, 2):
        try:
            _set_float(ca, device, ca.kAudioDevicePropertyVolumeScalar,
                       ca.kAudioObjectPropertyScopeOutput, channel, value)
        except CoreAudioUnavailable as e:
            errors.append(f"channel {channel}: {e.detail}")
    if errors:
        raise CoreAudioUnavailable(
            "the master volume could not be set on any channel "
            f"({'; '.join(errors)})")


def _mute(ca, device: int) -> bool:
    """True when the default output is muted (master element,
    channel 1 when the master mute does not answer)."""
    try:
        return bool(_get_u32(
            ca, device, ca.kAudioDevicePropertyMute,
            ca.kAudioObjectPropertyScopeOutput,
            ca.kAudioObjectPropertyElementMaster))
    except CoreAudioUnavailable:
        pass
    return bool(_get_u32(
        ca, device, ca.kAudioDevicePropertyMute,
        ca.kAudioObjectPropertyScopeOutput, 1))


def _set_mute(ca, device: int, muted: bool) -> None:
    """Mute / unmute the default output (master element, then
    channels 1 and 2 when the master mute refuses)."""
    payload = struct.pack("I", 1 if muted else 0)
    try:
        _set_bytes(ca, device, ca.kAudioDevicePropertyMute,
                   ca.kAudioObjectPropertyScopeOutput,
                   ca.kAudioObjectPropertyElementMaster, payload)
        return
    except CoreAudioUnavailable:
        pass
    errors = []
    for channel in (1, 2):
        try:
            _set_bytes(ca, device, ca.kAudioDevicePropertyMute,
                       ca.kAudioObjectPropertyScopeOutput, channel,
                       payload)
        except CoreAudioUnavailable as e:
            errors.append(f"channel {channel}: {e.detail}")
    if errors:
        raise CoreAudioUnavailable(
            "the master mute could not be set on any channel "
            f"({'; '.join(errors)})")


# ----------------------------------------------------------------
# The backend — the same protocol as volume_control's
# _PycawBackend (master + sessions), minus the sessions macOS
# does not have.
# ----------------------------------------------------------------

class CoreAudioBackend:
    """The default output device's master volume, via CoreAudio.

    ``sessions()`` returns ``[]`` — macOS has no public API
    matching pycaw's per-app sessions (D-MAC-9) — and the
    session methods raise CoreAudioUnavailable saying so.
    They are unreachable through the wrapper (its darwin
    branch routes per-app requests to the master first), but
    a direct caller gets the honest refusal instead of an
    AttributeError. ``master()`` / ``set_master_volume()`` /
    ``set_master_mute()`` are the live surface; the wrapper
    reads back after every set and compares, so a set the
    device half-applies is a failure there, not a success.
    """

    name = "coreaudio"

    def __init__(self, core_audio=None):
        """``core_audio`` is the loaded CoreAudio module, or None
        to load the real one (lazy pyobjc import — see
        :func:`load_core_audio`). Tests inject a fake with the
        same call shape."""
        self._ca = core_audio if core_audio is not None \
            else load_core_audio()

    def _device(self) -> int:
        return default_output_device(self._ca)

    # -- sessions: none exist on macOS (D-MAC-9) -----------------
    def sessions(self) -> list:
        return []

    @staticmethod
    def _no_sessions() -> CoreAudioUnavailable:
        return CoreAudioUnavailable(
            "macOS has no per-app audio sessions — the master "
            "volume is the only volume on this system (D-MAC-9)")

    def session_volume(self, key) -> float:
        raise self._no_sessions()

    def session_muted(self, key) -> bool:
        raise self._no_sessions()

    def set_session_volume(self, key, fraction: float) -> None:
        raise self._no_sessions()

    def set_session_mute(self, key, muted: bool) -> None:
        raise self._no_sessions()

    # -- master volume -------------------------------------------
    def master(self) -> dict:
        device = self._device()
        return {
            "volume": _volume_scalar(self._ca, device),
            "muted": _mute(self._ca, device),
        }

    def set_master_volume(self, fraction: float) -> None:
        value = min(1.0, max(0.0, float(fraction)))
        _set_volume_scalar(self._ca, self._device(), value)

    def set_master_mute(self, muted: bool) -> None:
        _set_mute(self._ca, self._device(), bool(muted))
