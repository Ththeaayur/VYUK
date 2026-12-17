import math
import re

_GROUPED_DOT = re.compile(r"^[+-]?\d{1,3}(\.\d{3})+$")
_GROUPED_COMMA = re.compile(
    r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})$")
_GROUPED_SPACE = re.compile(
    r"^[+-]?\d{1,3}(?: \d{3})+(?:[.,]\d+)?$")
_PLAIN = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def parse_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if "_" in text:
        if not re.fullmatch(r"[+-]?\d(?:_?\d)*(?:\.\d+)?", text):
            return None
        text = text.replace("_", "")
    if not text:
        return None
    if _GROUPED_SPACE.fullmatch(text):
        text = text.replace(" ", "").replace(",", ".")
    elif "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            head, _, tail = text.rpartition(",")
            if not _GROUPED_DOT.fullmatch(head) or not tail.isdigit():
                return None
            text = head.replace(".", "") + "." + tail
        else:
            head, _, tail = text.rpartition(".")
            if not _GROUPED_COMMA.fullmatch(head) or not tail.isdigit():
                return None
            text = head.replace(",", "") + "." + tail
    elif "," in text:
        if not _GROUPED_COMMA.fullmatch(text):
            return None
        text = text.replace(",", "")
    elif text.count(".") > 1:
        if not _GROUPED_DOT.fullmatch(text):
            return None
        text = text.replace(".", "")
    if not _PLAIN.fullmatch(text):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse_whole_number(value):
    number = parse_number(value)
    if number is None or number != int(number):
        return None
    return int(number)
