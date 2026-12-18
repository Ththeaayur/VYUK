"""Home feeds: weather (MET Norway) + news (Google News RSS).

Keyless, free feeds only; no API keys anywhere.

* Weather — MET Norway's locationforecast (CC BY 4.0 data, free
  API, needs an identifying User-Agent). It needs coordinates:
  the caller passes lat/lon when known; otherwise the city is
  geocoded once through Nominatim (keyless, ODbL data — the
  User-Agent carries the attribution). LICENCE FLAG (owed for
  the parent's ruling): Nominatim is ODbL — if ruled out,
  weather falls back to the honest "unavailable" line and the
  geocode path is never called.
* News — Google News RSS (keyless). Headlines only: title +
  source name, never a fetched article body.

Every fetch is honest about failure: a failed fetch returns
``ok: False`` (weather) or an empty list (news) and the Home
surface renders the "unavailable" line — never a stale or
invented reading.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
import xml.etree.ElementTree as _ET

_USER_AGENT = "VYUK/6.3 (home weather + news; contact: vyuk-assistant)"
_MET_URL = ("https://api.met.no/weatherapi/locationforecast/2.0/"
            "compact?lat={lat}&lon={lon}")
_NOMINATIM_URL = ("https://nominatim.openstreetmap.org/search"
                  "?q={query}&format=json&limit=5")
_NEWS_URL = ("https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en")


# ------------------------------------------------------------------
# Condition words (MET symbol_code -> plain word)
# ------------------------------------------------------------------

def condition_word(symbol_code: str) -> str:
    """The MET symbol code in plain words ("Partly cloudy", ...)."""
    code = str(symbol_code or "").strip().lower()
    if not code:
        return "Unknown"
    if "partlycloudy" in code:
        return "Partly cloudy"
    if "clearsky" in code or code.startswith("fair"):
        return "Clear"
    if "thunder" in code:
        return "Thunderstorm"
    if "snow" in code or "sleet" in code:
        return "Snow"
    if "fog" in code:
        return "Fog"
    if "rain" in code:
        return "Rain"
    if "cloudy" in code:
        return "Cloudy"
    return "Unknown"


def _finite_number(value):
    import math

    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _entry_moment(entry):
    import datetime as _dt

    stamp = str((entry or {}).get("time") or "").strip()
    if not stamp:
        return None
    try:
        moment = _dt.datetime.fromisoformat(
            stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    return moment


def parse_forecast(payload: dict, now=None) -> dict:
    """One MET locationforecast payload -> the weather read.

    Returns {"ok", "temp_c", "condition", "wind_ms"}; ok is False
    (with "error") when the payload has no usable entry near now.
    The entry nearest the current time wins: a stale first entry
    (a cached or truncated series) never passes as the current
    reading, and a series with nothing within three hours of now
    reads unavailable rather than dressing old data as live."""
    import datetime as _dt

    try:
        series = (payload or {}).get("properties", {}).get("timeseries") or []
        if not isinstance(series, list) or not series:
            return {"ok": False, "error": "no forecast entries"}
        if now is None:
            now = _dt.datetime.now(_dt.timezone.utc)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=_dt.timezone.utc)
        best = None
        best_gap = None
        for entry in series:
            if not isinstance(entry, dict):
                continue
            moment = _entry_moment(entry)
            if moment is None:
                continue
            gap = abs((moment - now).total_seconds())
            if best_gap is None or gap < best_gap:
                best, best_gap = entry, gap
        if best is None:
            return {"ok": False, "error": "forecast carries no times"}
        if best_gap > 3 * 3600:
            return {"ok": False,
                    "error": "forecast is stale (nearest entry "
                             "is hours from now)"}
        data = best.get("data", {})
        details = data.get("instant", {}).get("details", {})
        temp = _finite_number(details.get("air_temperature"))
        wind = _finite_number(details.get("wind_speed"))
        if wind is not None and not 0 <= wind <= 150:
            wind = None
        nxt = data.get("next_1_hours") or data.get("next_6_hours") or {}
        symbol = ((nxt.get("summary") or {}).get("symbol_code") or "")
        if temp is None or not -90 <= temp <= 60:
            return {"ok": False, "error": "no temperature in forecast"}
        moment = _entry_moment(best)
        return {
            "ok": True,
            "temp_c": temp,
            "condition": condition_word(symbol),
            "wind_ms": wind,
            "source": "MET Norway",
            "reading_time": moment.isoformat() if moment else "",
            "age_minutes": round(best_gap / 60),
        }
    except (IndexError, KeyError, TypeError, ValueError, AttributeError) as exc:
        return {"ok": False, "error": f"unparseable forecast: {exc}"}


def _clean_feed_text(value, cap):
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    if len(text) > cap:
        text = text[:cap].rstrip() + "..."
    return text


def parse_news_rss(rss_text: str, limit: int = 5) -> list[dict]:
    """One RSS document -> [{title, source, date}], newest first.

    Titles and sources are provider text: they are flattened to
    one capped line so a crafted headline cannot forge extra
    lines in a spoken or listed read-back. A headline dated more
    than a day ahead sorts after honestly dated ones - a future
    date is a broken feed clock, not breaking news."""
    import datetime as _dt

    if isinstance(limit, bool) or not isinstance(limit, int):
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 5
    limit = max(0, min(limit, 50))
    try:
        root = _ET.fromstring(rss_text or "")
    except _ET.ParseError:
        return []
    heads = []
    seen_titles = set()
    now = _dt.datetime.now(_dt.timezone.utc)
    for item in root.iter("item"):
        title = _clean_feed_text(item.findtext("title"), 200)
        source = _clean_feed_text(item.findtext("source"), 80)
        raw_date = (item.findtext("pubDate") or "").strip()
        when = None
        if raw_date:
            try:
                from email.utils import parsedate_to_datetime
                when = parsedate_to_datetime(raw_date)
            except (TypeError, ValueError):
                when = None
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=_dt.timezone.utc)
        if not title or title.lower() in seen_titles:
            continue
        seen_titles.add(title.lower())
        future = bool(when and (when - now).total_seconds() > 86400)
        heads.append({"title": title, "source": source,
                      "date": raw_date, "_when": when,
                      "_future": future})
        if len(heads) >= 200:
            break
    heads.sort(
        key=lambda h: (not h["_future"],
                       h["_when"] is not None,
                       h["_when"].timestamp()
                       if h["_when"] is not None else 0),
        reverse=True)
    for head in heads:
        head.pop("_when", None)
        head.pop("_future", None)
    return heads[:limit]


# ------------------------------------------------------------------
# Live fetches (network; the parsers above are the testable seam)
# ------------------------------------------------------------------

def _http_get(url: str, timeout: int = 10) -> str:
    from .senses_wifi import (captive_portal_line,
                              looks_like_captive_portal,
                              read_capped_deadline)

    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        content_type = resp.headers.get("Content-Type", "") \
            if getattr(resp, "headers", None) else ""
        body = read_capped_deadline(
            resp, 1024 * 1024, max(10.0, float(timeout) * 2))
    if looks_like_captive_portal(body, content_type):
        raise ConnectionError(captive_portal_line("The feed"))
    return body.decode("utf-8", "replace")


def geocode_city(city: str, timeout: int = 10) -> dict:
    """One-shot Nominatim geocode: {"ok", "lat", "lon"} or no-ok.

    LICENCE FLAG (owed): Nominatim data is ODbL. The call is a
    keyless API lookup, not a redistribution — but the parent
    rules it before the feature is relied on; until then the
    caller treats a ruled-out geocode as a failed fetch.
    """
    if not isinstance(city, str) or not city.strip():
        return {"ok": False, "error": "no city given"}
    try:
        url = _NOMINATIM_URL.format(
            query=urllib.parse.quote(city.strip()))
        rows = json.loads(_http_get(url, timeout=timeout))
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "location-service", "location-check",
            purpose="to find that place for the weather")
        if not isinstance(rows, list) or not rows \
                or not isinstance(rows[0], dict):
            return {"ok": False, "error": "city not found"}
        lat = _finite_number(rows[0].get("lat"))
        lon = _finite_number(rows[0].get("lon"))
        if lat is None or lon is None or not -90 <= lat <= 90 \
                or not -180 <= lon <= 180:
            return {"ok": False,
                    "error": "place lookup gave unusable "
                             "coordinates"}
        place = _clean_feed_text(rows[0].get("display_name"), 120)
        alternatives = []
        for row in rows[1:]:
            if not isinstance(row, dict):
                continue
            other = _clean_feed_text(row.get("display_name"), 120)
            if other and other != place \
                    and other not in alternatives:
                alternatives.append(other)
        return {"ok": True, "lat": lat, "lon": lon,
                "place": place,
                "alternatives": alternatives[:3]}
    except Exception as exc:  # noqa: BLE001 — any fetch failure
        from .plain_errors import plain_error_text

        return {"ok": False, "error": plain_error_text(exc)}


def weather_for_city(city: str, lat=None, lon=None,
                     timeout: int = 10) -> dict:
    """Current weather for a city: {"ok", "temp_c", "condition",
    "wind_ms"} — or {"ok": False, "error": ...}.

    lat/lon, when given, skip the geocode entirely (the repro's
    live leg passes Mumbai's coordinates directly).
    """
    try:
        place = ""
        alternatives = []
        if (lat is None) != (lon is None):
            return {"ok": False,
                    "error": "only one coordinate given"}
        if lat is None:
            geo = geocode_city(city, timeout=timeout)
            if not geo.get("ok"):
                return {"ok": False,
                        "error": geo.get("error", "geocode failed")}
            lat, lon = geo["lat"], geo["lon"]
            place = geo.get("place", "")
            alternatives = geo.get("alternatives", [])
        lat = _finite_number(lat)
        lon = _finite_number(lon)
        if lat is None or lon is None or not -90 <= lat <= 90 \
                or not -180 <= lon <= 180:
            return {"ok": False,
                    "error": "coordinates out of range"}
        url = _MET_URL.format(lat=float(lat), lon=float(lon))
        payload = json.loads(_http_get(url, timeout=timeout))
        parsed = parse_forecast(payload)
        if not parsed.get("ok"):
            return parsed
        parsed["city"] = str(city or "")
        parsed["place"] = place
        parsed["alternatives"] = alternatives
        parsed["location_source"] = (
            "coordinates given" if not place
            else "place name matched by OpenStreetMap")
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "weather-service", "weather-request",
            purpose="for the home weather")
        return parsed
    except Exception as exc:  # noqa: BLE001 — any fetch failure
        from .plain_errors import plain_error_text

        return {"ok": False, "error": plain_error_text(exc)}


def fetch_news_headlines(limit: int = 5, timeout: int = 10) -> list[dict]:
    """Google News RSS headlines: [{title, source}] — [] on failure."""
    try:
        text = _http_get(_NEWS_URL, timeout=timeout)
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "news-feed", "feed-request",
            purpose="for the headlines")
        return parse_news_rss(text, limit=limit)
    except Exception:  # noqa: BLE001 — any fetch failure
        return []
