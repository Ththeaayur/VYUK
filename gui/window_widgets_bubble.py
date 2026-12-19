# Refactor Phase 1 step 5: moved verbatim from gui/window_widgets.py (split by family).
# P3 (UI master plan §4.2): the bubble is rebuilt — distinct user /
# assistant treatments, a 32px orb avatar on assistant bubbles, 15px
# body at 150% leading, real markdown, real code blocks, a streaming
# caret, a hover action bar ABOVE the bubble, timestamps on
# hover/focus, and no dimming of old messages ever again.
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import (
    Property,
    QEvent,
    QPoint,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPixmap,
)
import datetime
import html as _html
import re as _re

from .design_system.palette import with_alpha
from .icons import make_icon
from .style_tokens import (
    ACCENT,
    AMBER,
    DISPLAY_FONT_STACK,
    MONO_FONT_STACK,
    TEXT,
    TEXT_MUTED,
)
from .window_widgets_chatbits import (
    MiniEq,
    _CodeBlock,
    _orb_avatar_widget,
    _painted_icon,
)
from .window_widgets_helpers import _rendered_plain
from .window_widgets_helpers import strip_markdown_plain


# v5.51 item 12: hover-action geometry. (Kept as module constants:
# gui/window_widgets.py re-exports them, and the actions bar still
# sizes its buttons from the generic button sheet. P3 moves the bar
# above the bubble as a layout item, so the placement constants
# below are retained for that re-export, not for positioning.)
_ACTION_PAD_X = 16

_ACTION_PAD_Y = 8

_ACTION_BORDER = 1

_ACTIONS_TOP_MARGIN = 12

_ACTIONS_WHO_GAP = 3

_ACTIONS_RIGHT_INSET = 10

_ACTIONS_BOTTOM_INSET = 4

_ACTIONS_MIN_TOP = 2

# P3: the 60% rule is deleted. Old messages are NEVER dimmed — the
# dimming read as broken, and day dividers are what separate old
# from new. set_dimmed() is a no-op kept for the call sites; the
# constant stays so the bubbles mixin import does not break.
_DIMMED_OPACITY = 0.6

# P3: the assistant avatar is a 32px orb mark; the user bubble
# carries no avatar — its accent tint is the identity.
_AVATAR_SIZE = 32
_AVATAR_GAP = 8
# P3: bubble cap 820px (was 720); the transcript's viewport cap in
# the bubbles mixin still applies on top.
_BUBBLE_MAX_W = 820


def _split_segments_full(text: str):
    """Like helpers._split_segments but keeps the fence language:
    (kind, lang, seg) triples — ("prose", "", text) or
    ("code", "python", code). The language tag is a single word on
    the fence line, exactly the rule the helper uses to strip it."""
    lines = str(text or "").split("\n")
    out = []
    prose = []
    code = None
    fence = ""
    lang = ""

    def _flush_prose():
        joined = "\n".join(prose).strip("\n")
        if joined.strip():
            out.append(("prose", "", joined))
        prose.clear()

    for ln in lines:
        stripped = ln.lstrip()
        ticks = len(stripped) - len(stripped.lstrip("`"))
        rest = stripped[ticks:].strip() if ticks >= 3 else ""
        if code is None:
            if ticks >= 3 and "`" not in rest \
                    and len(rest) <= 40:
                _flush_prose()
                code = []
                fence = "`" * ticks
                lang = rest.split()[0] if rest else ""
                if len(lang) > 12:
                    lang = ""
            else:
                prose.append(ln)
        elif ticks >= len(fence) and not rest:
            out.append(("code", lang, "\n".join(code).strip("\n")))
            code = None
            fence = ""
            lang = ""
        else:
            code.append(ln)
    if code is not None:
        out.append(("code", lang, "\n".join(code).strip("\n")))
    _flush_prose()
    return out or [("prose", "", str(text or ""))]


def _md_inline(text: str) -> str:
    """Inline markdown on one already-escaped line: `code` (guarded
    first, so markers inside code never format), [text](url) links,
    bare-URL autolinks, **bold**, *italic*, ~~strike~~."""
    codes = {}

    def _stash(m):
        key = f"\x00CODE{len(codes)}\x00"
        codes[key] = (
            '<span style="font-family:' + MONO_FONT_STACK + ';'
            f'background-color:{with_alpha(TEXT, 20)};'
            'padding:2px 4px">'
            + m.group(1) + '</span>')
        return key

    text = _re.sub(r"`([^`\n]{1,500})`", _stash, text)
    text = _re.sub(
        r"\[([^\]]{1,300})\]\((https?://[^)\s]{1,2000})\)",
        r'<a href="\2">\1</a>', text)

    def _link(m):
        url = m.group(0)
        trail = ""
        while url and url[-1] in ".,!?":
            trail = url[-1] + trail
            url = url[:-1]
        if url.endswith(")") and "(" not in url:
            trail = ")" + trail
            url = url[:-1]
        return f'<a href="{url}">{url}</a>{trail}'

    # The lookbehind keeps a URL that is already a link's href
    # from being linkified a second time.
    text = _re.sub(r'(?<!href=")https?://[^\s<]+', _link, text)
    # Emphasis content must hug its markers (start/end non-space),
    # so arithmetic like "2 * 3 * 4" never turns into italics.
    text = _re.sub(r"\*\*(\S(?:[^*\n]{0,500}?\S)?)\*\*",
                    r"<b>\1</b>", text)
    text = _re.sub(r"(?<!\*)\*(\S(?:[^*\n]{0,500}?\S)?)\*(?!\*)",
                    r"<i>\1</i>", text)
    text = _re.sub(r"~~(\S(?:[^~\n]{0,500}?\S)?)~~",
                    r"<s>\1</s>", text)
    for key, span in codes.items():
        text = text.replace(key, span)
    return text


def _is_table_sep(line: str) -> bool:
    """A markdown table separator row: | --- | --- | (colons for
    alignment are allowed)."""
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return bool(cells) and all(
        _re.fullmatch(r":?-{3,}:?", c) for c in cells)


def _md_table(rows) -> str:
    """One markdown table: first row is the header, the rest body.
    Cell text is inline-formatted."""
    def _cells(row):
        return [c.strip() for c in row.strip().strip("|").split("|")]

    head = _cells(rows[0])
    parts = ["<tr>" + "".join(
        f"<th>{_md_inline(c)}</th>" for c in head) + "</tr>"]
    for row in rows[1:]:
        parts.append("<tr>" + "".join(
            f"<td>{_md_inline(c)}</td>" for c in _cells(row)) + "</tr>")
    return ('<table border="1" cellpadding="4" cellspacing="0">'
            + "".join(parts) + "</table>")


def _md_full(text: str) -> str:
    """Real markdown for bubble bodies (P3 §4.2): headings with
    real sizes (H1 20px Orbitron, H2 16px, H3 13px), tables,
    blockquotes (accent bar + muted text), task lists (real
    checkbox characters), strikethrough, HR, [text](url) links and
    bare-URL autolinks, bold/italic/inline code. The text is
    HTML-escaped BEFORE any markup is applied, so nothing a model,
    a web page, or a pasted page produced can inject tags — the
    only tags in the output are inserted here. (The core
    markdown-it renderer needs markdown-it-py, which is not
    installed, and drives the off-screen v564 document, not the
    on-screen bubbles — so the bubble renderer lives here.)"""
    esc = _html.escape(text or "", quote=True)
    lines = esc.split("\n")
    out = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.lstrip()
        # Table: header row + separator row, then body rows.
        if (s.startswith("|") and i + 1 < len(lines)
                and _is_table_sep(lines[i + 1])):
            rows = [ln]
            i += 2
            while i < len(lines) \
                    and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(_md_table(rows))
            continue
        if s.startswith("#"):
            head = s.lstrip("#")
            if head.startswith(" ") and head.strip():
                level = len(s) - len(s.lstrip("#"))
                body = _md_inline(head[1:].strip())
                if level == 1:
                    out.append(
                        f'<div style="font-family:{DISPLAY_FONT_STACK};'
                        f'font-size:20px;font-weight:600">{body}</div>')
                elif level == 2:
                    out.append(
                        '<div style="font-size:16px;font-weight:600">'
                        f'{body}</div>')
                else:
                    out.append(
                        '<div style="font-size:13px;font-weight:600">'
                        f'{body}</div>')
                i += 1
                continue
        if _re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s.strip() or " "):
            out.append("<hr/>")
            i += 1
            continue
        # Blockquote: "> " lines — note the text was HTML-escaped
        # above, so the marker is "&gt; " (5 chars), not "> ".
        if s.startswith("&gt; "):
            parts = []
            while i < len(lines) \
                    and lines[i].lstrip().startswith("&gt; "):
                parts.append(lines[i].lstrip()[5:])
                i += 1
            body = "<br/>".join(_md_inline(p) for p in parts)
            out.append(
                '<table cellpadding="0" cellspacing="0"><tr>'
                f'<td width="4" style="background-color:{ACCENT}">'
                ' </td>'
                f'<td style="padding-left:8px;color:{TEXT_MUTED}">'
                f'{body}</td></tr></table>')
            continue
        m = _re.match(r"^[-•] \[( |x|X)\] (.*)$", s)
        if m:
            box = "☑" if m.group(1).strip().lower() == "x" else "☐"
            out.append(box + " " + _md_inline(m.group(2)))
            i += 1
            continue
        if s.startswith("- ") or s.startswith("• "):
            out.append("&nbsp;&nbsp;• " + _md_inline(s[2:]))
            i += 1
            continue
        if _re.match(r"\d+\.\s", s):
            out.append("&nbsp;&nbsp;" + _md_inline(s))
            i += 1
            continue
        out.append(_md_inline(ln) if ln.strip() else "")
        i += 1
    return "<br/>".join(out)


def system_line_widget(text: str, kind: str = "day"):
    """One system line, four distinct treatments (P3 §4.2):

    - "day": a day divider — centred mono caps, 1px rules either
      side (a row widget: rule, label, rule).
    - "new": "New since" — an accent pill.
    - "error": an inline error (danger wash + danger text).
    - "stopped": "Stopped." — a muted pill.
    The transcript builders (window_chat_bubbles.py) create plain
    centred labels today; they switch to this factory when they
    pass the kind — the QSS rules land with this change."""
    if kind == "day":
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(8)
        left = QFrame()
        left.setObjectName("chatDividerRule")
        left.setFixedHeight(1)
        lay.addWidget(left, 1)
        lbl = QLabel(text)
        lbl.setObjectName("chatDivider")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl)
        right = QFrame()
        right.setObjectName("chatDividerRule")
        right.setFixedHeight(1)
        lay.addWidget(right, 1)
        return row
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setWordWrap(True)
    if kind == "new":
        lbl.setObjectName("newSincePill")
    elif kind == "error":
        lbl.setObjectName("systemLineError")
    elif kind == "stopped":
        lbl.setObjectName("systemLineStopped")
    else:
        lbl.setObjectName("chatDivider")
    return lbl


def _repolish(widget):
    """Re-apply the stylesheet after a dynamic property or
    objectName change (QSS does not re-evaluate on its own)."""
    try:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    except Exception:  # noqa: BLE001 — cosmetics never break chat
        pass

class ChatBubble(QFrame):
    """One message in the transcript (P3 §4.2).

    The outer frame is a transparent wrapper — it is what the
    transcript sizes and fades — holding, in order, the hover action
    bar (a layout item ABOVE the bubble, so it never covers text)
    and a row of [32px orb avatar | bubble frame]. The inner frame
    (``bubbleUser`` / ``bubbleNova``) carries the sender label, the
    body, the image, the quote, the foot rows, and the timestamp.

    Speaker: user = accent-tint fill, no avatar; assistant = L1
    fill with a 32px orb mark on the group head. Sender label only
    on the first message of a run. Body 15px Sora at 150% leading.
    Max width 820px. Grouping: 4px gap inside a run, 16px on a
    speaker change (the transcript sets the gaps; this file keeps
    the widths consistent with the avatar). Old messages are NEVER
    dimmed — see set_dimmed()."""

    def __init__(self, who: str, text: str, is_user: bool,
                 time_str: str | None = None,
                 image=None, caption=None, source=None,
                 spoken: bool = False):
        super().__init__()
        self.setObjectName("chatBubble")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._is_user = is_user
        self._plain_text = text if isinstance(text, str) else ""
        self._source_text = source if isinstance(source, str) else ""
        self._quote_text = ""
        self._version_count = 1
        self._version_active = 0
        self._stream_lbl = None
        self._stream_html = ""
        self._caret_timer = None
        self._caret_on = True
        self._msg_label = None
        self._lbl0 = None
        self._body_widgets = []
        self._segments = []
        self._quote_btn = None
        self._status_row = None
        self._status_lbl = None
        self._status_retry = None
        self._version_row = None
        self._version_lbl = None
        self._version_note = None
        self._pinned = False
        self._status_kind = ""
        self._status_text = ""
        self._has_image = False
        # Chat UI (2026-11-16): the window sets these after
        # construction — the transcript-tree id this bubble
        # renders, and the callback every action reports to.
        self._chat_msg_id = None
        self._on_chat_action = None
        self._chat_dimmed = False
        self._spoken = bool(spoken)
        self._hovered = False
        self._time_visible = True
        self._group_head = True  # first message of a run (default)
        self._find_query = None
        self._eq_row = None
        self._eq = None
        self._content_w = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Hover action bar — a layout item above the bubble (P3
        # §4.2): Copy, Regenerate (assistant) / Edit (user), Read
        # aloud (assistant), More. Hidden until hover/focus.
        self._actions_bar = QWidget()
        self._actions_bar.setObjectName("bubbleActions")
        self._actions_bar.setFixedHeight(32)
        self._actions_bar.setVisible(False)
        bar = QHBoxLayout(self._actions_bar)
        bar.setContentsMargins(4, 2, 4, 2)
        bar.setSpacing(6)
        self._action_buttons = []
        self._btn_overflow = None
        # Buttons sit right for the user bubble, centred for VYUK.
        bar.addStretch()
        self._make_action_button(
            _painted_icon("copy", TEXT_MUTED, 16),
            "Copy message", "Copy this message to the clipboard",
            self._copy_text)
        if is_user:
            self._make_action_button(
                make_icon("pencil", TEXT_MUTED, 16),
                "Edit message", "Edit and resend this message",
                lambda: self._emit_action("edit"))
        else:
            self._make_action_button(
                _painted_icon("regenerate", TEXT_MUTED, 16),
                "Regenerate answer", "Ask VYUK to answer again",
                lambda: self._emit_action("regenerate"))
            self._make_action_button(
                make_icon("volume", TEXT_MUTED, 16),
                "Read aloud", "Hear this message spoken",
                self._read_aloud)
        self._btn_overflow = self._make_action_button(
            _painted_icon("dots", TEXT_MUTED, 16),
            "More actions", "More actions for this message",
            self._show_overflow_menu)
        if not is_user:
            bar.addStretch()
        outer.addWidget(self._actions_bar)

        # Row: [avatar | bubble frame]. The avatar exists only on
        # assistant group heads (set_group_head toggles it).
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_AVATAR_GAP)
        self._avatar = None
        if not is_user:
            self._avatar = _orb_avatar_widget(_AVATAR_SIZE)
            row.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignTop)
        self._bubble_frame = QFrame()
        self._bubble_frame.setObjectName(
            "bubbleUser" if is_user else "bubbleNova")
        row.addWidget(self._bubble_frame, 1, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(row)

        self._content_layout = QVBoxLayout(self._bubble_frame)
        self._content_layout.setContentsMargins(16, 12, 16, 12)
        self._content_layout.setSpacing(2)

        # UI rethink Build 1: the sender label is caps in the mono
        # face (see QLabel#bubbleWho) — the name, not a sentence.
        # The "· spoken" qualifier stays as-is; it is a note, not
        # the name. The accessible name below keeps the plain word.
        _who = " ".join(str(who or "").split())[:80] or "VYUK"
        self.who_lbl = QLabel(
            _who.upper() + (" · spoken" if spoken else ""))
        self.who_lbl.setObjectName("bubbleWho")
        self._content_layout.addWidget(self.who_lbl)

        self._build_body_widgets(_split_segments_full(self._plain_text))

        self.image_lbl = None
        self.caption_lbl = None
        self.source_lbl = None
        self._image_w = 0
        if image is not None:
            pixmap = None
            if isinstance(image, QPixmap):
                pixmap = image
            elif isinstance(image, QImage):
                pixmap = QPixmap.fromImage(image)
            if pixmap is not None and not pixmap.isNull():
                scaled = pixmap.scaled(
                    320, 480,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                self.image_lbl = QLabel()
                self.image_lbl.setObjectName("bubbleImage")
                self.image_lbl.setPixmap(scaled)
                self.image_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignCenter)
                self._content_layout.addWidget(self.image_lbl)
                self._image_w = scaled.width()
                self._has_image = True
            if caption:
                shown_caption = str(caption)
                if len(shown_caption) > 500:
                    shown_caption = shown_caption[:497] + "..."
                self.caption_lbl = QLabel(shown_caption)
                self.caption_lbl.setObjectName("bubbleCaption")
                self.caption_lbl.setWordWrap(True)
                self._content_layout.addWidget(self.caption_lbl)
                self._plain_text = (
                    self._plain_text + "\n" + str(caption))
            if source:
                shown_source = str(source)
                if len(shown_source) > 300:
                    shown_source = shown_source[:297] + "..."
                self.source_lbl = QLabel(f"Source: {shown_source}")
                self.source_lbl.setObjectName("bubbleSource")
                self.source_lbl.setWordWrap(True)
                self._content_layout.addWidget(self.source_lbl)

        # Speaking equaliser — created lazily by set_speaking(),
        # inserted before the timestamp.
        # Timestamp: mono 10.5px, bottom-right, shown only on the
        # group tail AND on hover/focus (P3 §4.2).
        self.time_lbl = QLabel(
            " ".join(time_str.split())[:40]
            if isinstance(time_str, str) and time_str.strip()
            else datetime.datetime.now().strftime("%H:%M")
        )
        self.time_lbl.setObjectName("chatMsgTime")
        self.time_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._content_layout.addWidget(self.time_lbl)

        self.setAccessibleName(f"Message from {_who}")
        self._sync_accessible_description()
        self.setMaximumWidth(_BUBBLE_MAX_W)
        self._refit_width()
        self._update_time_visibility()
        self.setProperty("content_w", self._content_w)

    # -- body -------------------------------------------------
    def _body_index(self):
        """Index in the content layout of the first body widget:
        after the sender label, and after the quote when present."""
        return 1 + (1 if self._quote_btn is not None else 0)

    def _build_body_widgets(self, segments):
        self._segments = list(segments)
        self._rebuild_body()

    def _rebuild_body(self, highlight=None):
        """Remove the current body widgets and rebuild them from
        self._segments — used by set_text() and by the find
        highlight (the highlight re-renders the prose labels with
        the match washed in amber; code blocks are never
        highlighted, their text is not a prose label)."""
        for w in self._body_widgets:
            self._content_layout.removeWidget(w)
            w.deleteLater()
        self._body_widgets = []
        self._msg_label = None
        self._lbl0 = None
        idx = self._body_index()
        for kind, lang, seg in self._segments:
            if kind == "code":
                w = _CodeBlock(seg, language=lang)
            else:
                w = self._prose_widget(seg, highlight)
                if self._msg_label is None:
                    self._msg_label = w
            self._content_layout.insertWidget(idx, w)
            self._body_widgets.append(w)
            idx += 1
            if self._lbl0 is None and kind == "prose":
                self._lbl0 = w
        if self._lbl0 is None and self._body_widgets:
            self._lbl0 = self._body_widgets[0]

    _PROSE_COLLAPSE_LINES = 60
    _PROSE_COLLAPSE_CHARS = 12000
    _PROSE_PREVIEW_LINES = 40

    def _prose_label(self, seg, highlight=None):
        body_html = _md_full(seg)
        if highlight:
            body_html = _apply_highlight(body_html, highlight)
        w = QLabel(
            '<div style="line-height:150%">' + body_html + '</div>')
        w.setWordWrap(True)
        w.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        w.setOpenExternalLinks(True)
        w.setObjectName("bubbleText")
        w.setTextFormat(Qt.TextFormat.RichText)
        return w

    def _prose_widget(self, seg, highlight=None):
        lines = seg.split("\n")
        if highlight or (len(lines) <= self._PROSE_COLLAPSE_LINES
                         and len(seg) <= self._PROSE_COLLAPSE_CHARS):
            return self._prose_label(seg, highlight)
        preview = "\n".join(lines[:self._PROSE_PREVIEW_LINES])
        if len(preview) > self._PROSE_COLLAPSE_CHARS:
            preview = preview[:self._PROSE_COLLAPSE_CHARS]
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        label = self._prose_label(preview)
        lay.addWidget(label)
        hidden = max(0, len(lines) - self._PROSE_PREVIEW_LINES)
        btn = QPushButton(
            f"Show more ({hidden} more lines)" if hidden
            else "Show more")
        btn.setObjectName("bubbleAction")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setAccessibleDescription("Show the whole message")
        state = {"open": False}

        def _toggle(_checked=False):
            state["open"] = not state["open"]
            label.setText(
                '<div style="line-height:150%">'
                + _md_full(seg if state["open"] else preview)
                + '</div>')
            btn.setText(
                "Show less" if state["open"]
                else (f"Show more ({hidden} more lines)"
                      if hidden else "Show more"))
            self._refit_width()

        btn.clicked.connect(_toggle)
        lay.addWidget(btn)
        holder._prose_label = label
        holder._prose_more_btn = btn
        return holder

    def _refit_width(self, measure_text=None):
        """Width for the widest body segment (plain text), the
        sender label, the image, or the timestamp row — whichever
        is widest — clamped to 820px. Assistant group heads add
        the avatar's 40px (32px mark + 8px gap) so the text area
        stays the same width as a user bubble with the same text.
        The sender/timestamp/avatar widths are computed from the
        grouping FLAGS, not isVisible() — at construction the
        window is not shown yet, so isVisible() is False for
        everything and would under-measure by up to 40px.
        Returns the computed width."""
        font = self._lbl0.font() if self._lbl0 is not None \
            else self.font()
        fm = QFontMetrics(font)
        text_w = 0
        if measure_text is not None:
            for ln in _rendered_plain(measure_text).split("\n")[:200]:
                text_w = max(text_w,
                             fm.horizontalAdvance(ln[:200]))
        else:
            for kind, _lang, seg in self._segments:
                plain = _rendered_plain(seg)
                for ln in plain.split("\n")[:200]:
                    text_w = max(text_w,
                                 fm.horizontalAdvance(ln[:200]))
        who_w = 0
        if self._group_head:
            who_w = QFontMetrics(self.who_lbl.font()).horizontalAdvance(
                self.who_lbl.text())
        time_w = 0
        if self._time_visible:
            time_w = QFontMetrics(
                self.time_lbl.font()).horizontalAdvance(
                self.time_lbl.text())
        text_w = max(text_w, self._image_w)
        avatar_w = 0
        if self._avatar is not None and self._group_head:
            avatar_w = _AVATAR_SIZE + _AVATAR_GAP
        w = max(150, min(_BUBBLE_MAX_W,
                         max(text_w, who_w, time_w) + 38 + avatar_w))
        if getattr(self, "_stream_lbl", None) is not None:
            floor = max(340, getattr(self, "_stream_w_floor", 0))
            w = max(w, min(_BUBBLE_MAX_W, floor))
            self._stream_w_floor = w
        self._content_w = w
        self.setFixedWidth(w)
        self.setProperty("content_w", w)
        return w

    @Property(int)
    def content_w(self):
        return self._content_w

    # -- text -------------------------------------------------
    def _sync_accessible_description(self):
        text = " ".join(str(self._plain_text or "").split())
        self.setAccessibleDescription(text[:1000])

    def set_text(self, new_text):
        """Replace the message body (edit / regenerate) and refit."""
        self._plain_text = new_text if isinstance(new_text, str) else ""
        self._sync_accessible_description()
        self._build_body_widgets(
            _split_segments_full(self._plain_text))
        self._refit_width()

    def highlight_match(self, query):
        """Highlight every occurrence of the find query in this
        bubble's body, in place (P3 §4.2/A16h): the matching text
        gets an amber wash, the rest of the message is untouched.
        Code blocks are skipped; a streaming bubble is skipped
        (its label is replaced by the finished body)."""
        if not query or self._stream_lbl is not None:
            return
        self._find_query = query
        self._rebuild_body(highlight=query)

    def clear_highlight(self):
        """Remove a find highlight, restoring the plain body."""
        if self._find_query is None:
            return
        self._find_query = None
        self._rebuild_body()

    # -- streaming --------------------------------------------
    def start_streaming(self):
        """Replace the body with the live stream label and start
        the caret blink (2px accent bar, blinking well under 3Hz)
        plus a gentle opacity shimmer on the in-progress line."""
        for w in self._body_widgets:
            w.setVisible(False)
        self._plain_text = ""
        self._sync_accessible_description()
        if self._stream_lbl is None:
            self._stream_lbl = QLabel()
            self._stream_lbl.setWordWrap(True)
            self._stream_lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.LinksAccessibleByMouse)
            self._stream_lbl.setOpenExternalLinks(True)
            self._stream_lbl.setObjectName("bubbleText")
            self._stream_lbl.setTextFormat(Qt.TextFormat.RichText)
            self._content_layout.insertWidget(
                self._body_index(), self._stream_lbl)
            effect = QGraphicsOpacityEffect(self._stream_lbl)
            effect.setOpacity(1.0)
            self._stream_lbl.setGraphicsEffect(effect)
            self._caret_timer = QTimer(self)
            self._caret_timer.setInterval(350)
            self._caret_timer.timeout.connect(self._blink_caret)
            self._caret_timer.start()
        self._stream_lbl.setVisible(True)
        self._stream_w_floor = max(340, self.width())
        self._refit_width(self._plain_text)
        self._update_time_visibility()

    def _caret_html(self):
        """The streaming caret: a 2px-ish accent bar at the end of
        the in-progress line (a narrow space with an accent
        background — Qt rich text has no 2px border on a span)."""
        return ('<span style="background-color:' + ACCENT
                + ';color:' + ACCENT + ';font-size:8px">'
                + '&nbsp;</span>')

    def _blink_caret(self):
        """Caret blink + shimmer tick: the caret toggles, and the
        in-progress line breathes between full and 88% opacity —
        about 1.4Hz, well under the 3Hz ceiling."""
        if self._stream_lbl is None:
            return
        self._caret_on = not self._caret_on
        html = self._stream_html
        if self._caret_on:
            html = html + self._caret_html()
        self._stream_lbl.setText(
            '<div style="line-height:150%">' + html + '</div>')
        effect = self._stream_lbl.graphicsEffect()
        if effect is not None:
            effect.setOpacity(1.0 if self._caret_on else 0.88)

    def update_stream(self, html, plain_text):
        if self._stream_lbl is None:
            self.start_streaming()
        if not isinstance(html, str):
            html = ""
        if not isinstance(plain_text, str):
            plain_text = ""
        self._plain_text = plain_text
        self._stream_html = html
        # P3: the last-word cyan tint is deleted — the in-progress
        # line is shown plain, with the caret + shimmer carrying
        # the "still going" state.
        display = html + (self._caret_html() if self._caret_on else "")
        self._stream_lbl.setText(
            '<div style="line-height:150%">' + display + '</div>')
        self._refit_width(plain_text)

    def finish_stream(self, final_text: str):
        """The reply is done (or stopped): the streaming label
        goes and the full text renders through the normal
        segment pipeline — markdown, code blocks, everything.
        P3 keeps the caret timer stop here (the caret is a
        streaming-only affordance)."""
        if self._stream_lbl is not None:
            if self._caret_timer is not None:
                self._caret_timer.stop()
                self._caret_timer.deleteLater()
                self._caret_timer = None
            self._content_layout.removeWidget(self._stream_lbl)
            self._stream_lbl.deleteLater()
            self._stream_lbl = None
            self._stream_html = ""
        for w in self._body_widgets:
            w.setVisible(True)
        self.set_text(final_text)
        self._refit_width()
        self._update_time_visibility()

    def set_streaming_done(self):
        """Compatibility path (kept for callers): finish the stream
        without rebuilding from stored text."""
        if self._stream_lbl is not None:
            if self._caret_timer is not None:
                self._caret_timer.stop()
                self._caret_timer.deleteLater()
                self._caret_timer = None
            self._content_layout.removeWidget(self._stream_lbl)
            self._stream_lbl.deleteLater()
            self._stream_lbl = None
            self._stream_html = ""
            for w in self._body_widgets:
                w.setVisible(True)
            self._refit_width()
            self._update_time_visibility()

    # -- grouping / identity ----------------------------------
    def set_group_head(self, head):
        """Only the first message of a run shows the sender label
        — and, for the assistant, the 32px orb avatar. Hiding the
        avatar narrows the bubble by 40px (always safe against the
        viewport cap); showing it re-fits to the full width."""
        self.who_lbl.setVisible(bool(head))
        self._group_head = bool(head)
        if self._avatar is not None:
            self._avatar.setVisible(bool(head))
        self._refit_width()

    def set_time_visible(self, visible):
        """Only the last message of a run shows a timestamp — and
        then only on hover/focus (see _update_time_visibility)."""
        self._time_visible = bool(visible)
        self._update_time_visibility()

    def _update_time_visibility(self):
        """Timestamps are mono 10.5px, bottom-right, shown only
        when this bubble is the group tail AND the pointer is
        over it or it has focus."""
        if self.time_lbl is None:
            return
        show = self._time_visible and (
            self._hovered or self.hasFocus())
        self.time_lbl.setVisible(show)

    def set_dimmed(self, dimmed):
        """P3: a no-op, kept for the call sites. Old messages are
        NEVER dimmed — the 60% rule is deleted, and _chat_dimmed
        stays False so the transcript fade-in always ends at full
        opacity."""
        self._chat_dimmed = False

    # -- speaking equaliser ------------------------------------
    def set_speaking(self, active):
        """Show the speaking equaliser inside this bubble while
        VYUK is speaking it (P3 §4.2). The feed is wired by the
        speech services (outside P3's files): the bubble being
        spoken gets set_speaking(True) + set_eq_data() on each
        telemetry tick, and set_speaking(False) when she stops."""
        if active and self._eq_row is None:
            row = QWidget()
            row.setObjectName("bubbleEqRow")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 2, 0, 2)
            lay.setSpacing(6)
            self._eq = MiniEq()
            self._eq.setFixedHeight(20)
            lay.addWidget(self._eq)
            lay.addStretch()
            self._content_layout.insertWidget(
                self._content_layout.count() - 1, row)
            self._eq_row = row
        if self._eq_row is not None:
            self._eq_row.setVisible(bool(active))

    def set_eq_data(self, energy, bands):
        """One speaking-telemetry tick (0..1 energy + per-band
        magnitudes) for the in-bubble equaliser."""
        if self._eq is not None:
            self._eq.set_data(energy, bands)

    # -- quote / status / versions ------------------------------
    def set_quote(self, quote_text: str):
        """The quote anchor: one quiet line above the body —
        the first line of the message being answered, in quotes.
        A flat button, so it is keyboard-focusable; tapping it
        jumps back to the quoted message."""
        try:
            if not isinstance(quote_text, str) \
                    or not quote_text.strip():
                return
            self._quote_text = quote_text
            if self._quote_btn is None:
                btn = QPushButton()
                btn.setFlat(True)
                # The quote anchor is a button, not a label, so
                # the QLabel#muted rule never coloured it — and
                # its left alignment lives in the QSS template
                # (QPushButton#bubbleQuote), not an inline style
                # call: the audit2s1 cap (144) binds every inline
                # style call in gui/*.py, comments included.
                btn.setObjectName("bubbleQuote")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(
                    lambda: self._emit_action("quote_jump"))
                self._quote_btn = btn
                self._content_layout.insertWidget(1, btn)
            _first = str(quote_text).strip().split("\n")[0]
            if len(_first) > 60:
                _first = _first[:57] + "…"
            self._quote_btn.setText(f"“{_first}”")
            self._quote_btn.setVisible(True)
        except Exception:  # noqa: BLE001
            pass

    def set_status(self, kind: str, text: str, show_retry: bool = False):
        """The stopped / failed line under a reply: plain words
        about what happened, with a Retry beside it when the
        turn can be tried again. ``kind`` is "stopped", "failed"
        or "queued"; ``text`` is the plain-words line. Passing
        an empty text clears the row.
        P3 (§4.2): the kind picks the treatment — the label
        carries bubbleStatusStopped (muted pill) or
        bubbleStatusFailed (inline danger) so the sheet styles
        it; other kinds keep the plain muted line."""
        try:
            if not isinstance(text, str) or not text.strip():
                self._status_kind = ""
                self._status_text = ""
                if self._status_row is not None:
                    self._status_row.setVisible(False)
                return
            text = " ".join(text.split())[:500]
            self._status_kind = kind if kind in (
                "stopped", "failed", "queued") else ""
            self._status_text = text
            if self._status_row is None:
                self._status_row = self._foot_row()
                self._status_lbl = QLabel()
                self._status_lbl.setWordWrap(True)
                self._status_row.layout().addWidget(self._status_lbl, 1)
                self._status_retry = QPushButton("Retry")
                self._status_retry.setObjectName("bubbleAction")
                self._status_retry.setCursor(
                    Qt.CursorShape.PointingHandCursor)
                self._status_retry.setAccessibleName("Retry this reply")
                self._status_retry.clicked.connect(
                    lambda: self._emit_action("retry"))
                self._status_row.layout().addWidget(self._status_retry)
            if kind == "stopped":
                self._status_lbl.setObjectName("bubbleStatusStopped")
            elif kind == "failed":
                self._status_lbl.setObjectName("bubbleStatusFailed")
            else:
                self._status_lbl.setObjectName("muted")
            _repolish(self._status_lbl)
            self._status_lbl.setText(text)
            self._status_retry.setVisible(bool(show_retry))
            self._status_row.setVisible(True)
            # A failed reply has no body to show — hide the
            # empty prose label so the row is the bubble.
            if kind == "failed" and not self._plain_text.strip():
                for w in self._body_widgets:
                    w.setVisible(False)
            self._refit_width()
        except Exception:  # noqa: BLE001
            pass

    def set_versions(self, count: int, active: int, note: str = ""):
        """The flip control: "‹ 1 of 2 ›" with a plain-words
        note ("Edited — new answer", "Regenerated") when the
        active version is not the original. Hidden when there
        is only one version — nothing to flip between."""
        try:
            if not isinstance(count, int) or isinstance(count, bool) \
                    or not isinstance(active, int) \
                    or isinstance(active, bool):
                return
            count = max(1, min(count, 100000))
            active = max(0, min(active, count - 1))
            self._version_count = count
            self._version_active = active
            if count <= 1:
                if self._version_row is not None:
                    self._version_row.setVisible(False)
                return
            if self._version_row is None:
                self._version_row = self._foot_row()
                lay = self._version_row.layout()
                prev = QPushButton("‹")
                prev.setObjectName("bubbleAction")
                prev.setCursor(Qt.CursorShape.PointingHandCursor)
                prev.setAccessibleName("Previous version")
                prev.clicked.connect(
                    lambda: self._emit_action("flip_prev"))
                lay.addWidget(prev)
                self._version_lbl = QLabel()
                self._version_lbl.setObjectName("muted")
                lay.addWidget(self._version_lbl)
                nxt = QPushButton("›")
                nxt.setObjectName("bubbleAction")
                nxt.setCursor(Qt.CursorShape.PointingHandCursor)
                nxt.setAccessibleName("Next version")
                nxt.clicked.connect(
                    lambda: self._emit_action("flip_next"))
                lay.addWidget(nxt)
                self._version_note = QLabel()
                self._version_note.setWordWrap(True)
                self._version_note.setObjectName("muted")
                lay.addWidget(self._version_note, 1)
            self._version_lbl.setText(f"{active + 1} of {count}")
            self._version_note.setText(note or "")
            self._version_note.setVisible(bool(note))
            self._version_row.setVisible(True)
            self._refit_width()
        except Exception:  # noqa: BLE001
            pass

    def _foot_row(self):
        """A row inside the bubble frame, inserted above the
        timestamp (which stays the bottom-most line)."""
        row = QFrame()
        row.setObjectName("bubbleFootRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        # The timestamp is the last item in the content layout;
        # foot rows go immediately above it.
        self._content_layout.insertWidget(
            self._content_layout.count() - 1, row)
        return row

    def _copy_payload(self, plain):
        body = self._plain_text if isinstance(
            self._plain_text, str) else ""
        if plain and body.strip():
            body = strip_markdown_plain(body)
        parts = []
        quote = getattr(self, "_quote_text", "")
        if isinstance(quote, str) and quote.strip():
            parts.append("> " + " ".join(quote.split())[:500])
        if body.strip():
            parts.append(body)
        if self._has_image:
            parts.append("[image]")
        source = getattr(self, "_source_text", "")
        if isinstance(source, str) and source.strip():
            parts.append(
                "Source: " + " ".join(source.split())[:500])
        kind = getattr(self, "_status_kind", "")
        status = getattr(self, "_status_text", "")
        if kind == "stopped":
            parts.append("[stopped - partial reply]")
        elif kind == "queued":
            parts.append("[queued - not sent yet]")
        elif kind == "failed":
            parts.append("[failed] " + (
                status if isinstance(status, str) else ""))
        return "\n".join(parts).strip()

    def _copy_text(self):
        if self._stream_lbl is not None:
            self._emit_action("copy_partial")
            return
        payload = self._copy_payload(False)
        if payload:
            QGuiApplication.clipboard().setText(payload)
        else:
            self._emit_action("copy_empty")

    def _copy_plain_text(self):
        if self._stream_lbl is not None:
            self._emit_action("copy_partial")
            return
        payload = self._copy_payload(True)
        if payload:
            QGuiApplication.clipboard().setText(payload)
        else:
            self._emit_action("copy_empty")

    def _read_aloud(self):
        if self._msg_label is not None:
            self._msg_label.setProperty("spoken", True)
            self._spoken = True
            if self._on_chat_action is not None:
                self._on_chat_action("read_aloud", self)

    # -- hover action bar --------------------------------------
    def _make_action_button(self, icon, acc_name, acc_desc, slot):
        """One 28px icon button in the hover action bar (P3 §4.2):
        icon only, no text — the accessible name + tooltip carry
        the label, and the bar sits above the bubble so it never
        covers the message text."""
        btn = QPushButton()
        btn.setObjectName("bubbleAction")
        btn.setIcon(icon)
        btn.setIconSize(QSize(16, 16))
        btn.setFixedSize(28, 28)
        btn.setAccessibleName(acc_name)
        btn.setAccessibleDescription(acc_desc)
        btn.setToolTip(acc_desc)
        btn.clicked.connect(slot)
        btn.installEventFilter(self)
        self._actions_bar.layout().addWidget(btn)
        self._action_buttons.append(btn)
        return btn

    def _show_actions(self):
        """Show the bar above the bubble on hover/focus."""
        if not self._actions_bar.isVisible():
            self._actions_bar.setVisible(True)

    def _hide_actions(self):
        """Hide the bar again — unless a bar button has focus
        (the user is tabbing through it)."""
        if self._actions_bar.isVisible():
            self._actions_bar.setVisible(False)

    def _maybe_hide_actions(self):
        """Hide the bar unless focus is on one of its buttons, or
        on the bubble itself."""
        fw = QApplication.focusWidget()
        if fw is self or fw in self._action_buttons:
            return
        self._hide_actions()
        self._update_time_visibility()

    def _schedule_hide_actions(self):
        """Defer the hide — the mouse can move onto the bar
        (a layout item, so the bar stays visible while the
        pointer is inside the message unit) and the focus check
        above guards tabbing."""
        QTimer.singleShot(0, self._maybe_hide_actions)

    def _fit_actions_row(self):
        """Kept for callers that still place the actions row —
        the bar is a layout item now, so there is nothing to
        place."""
        return

    def _place_actions(self):
        """Kept for callers that still place the actions row —
        the bar is a layout item now, so there is nothing to
        place."""
        return

    def _show_overflow_menu(self):
        menu = QMenu(self)
        copy_plain = menu.addAction("Copy as plain text")
        copy_plain.triggered.connect(self._copy_plain_text)
        if not self._is_user:
            read_aloud = menu.addAction("Read aloud")
            read_aloud.triggered.connect(self._read_aloud)
        quote_act = menu.addAction("Quote")
        quote_act.triggered.connect(lambda: self._emit_action("quote"))
        if self._pinned:
            pin_act = menu.addAction("Unpin message")
            pin_act.triggered.connect(
                lambda: self._emit_action("unpin"))
        else:
            pin_act = menu.addAction("Pin message")
            pin_act.triggered.connect(
                lambda: self._emit_action("pin"))
        if self._is_user:
            edit_act = menu.addAction("Edit message")
            edit_act.triggered.connect(lambda: self._emit_action("edit"))
        if self._btn_overflow is not None:
            pos = self._btn_overflow.mapToGlobal(
                QPoint(0, self._btn_overflow.height()))
        else:
            pos = self.mapToGlobal(QPoint(0, 0))
        menu.exec(pos)
        menu.deleteLater()

    def set_pinned_state(self, pinned):
        self._pinned = bool(pinned)

    def _tab_tail(self):
        """Return the last focusable in this message unit
        (for the transcript's tab chain)."""
        if self._status_retry is not None \
                and self._status_retry.isVisible():
            return self._status_retry
        return self._action_buttons[-1] \
            if self._action_buttons else self

    def _emit_action(self, action):
        if self._on_chat_action is not None:
            self._on_chat_action(action, self)

    # -- events -------------------------------------------------
    def enterEvent(self, event):
        self._hovered = True
        self._show_actions()
        self._update_time_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._maybe_hide_actions()
        self._update_time_visibility()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._show_actions()
        self._update_time_visibility()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._maybe_hide_actions()
        self._update_time_visibility()
        super().focusOutEvent(event)

    def changeEvent(self, event):
        if event.type() in (QEvent.Type.FontChange,
                            QEvent.Type.StyleChange):
            self._refit_width()
        super().changeEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.FocusOut:
            self._schedule_hide_actions()
            self._update_time_visibility()
        return super().eventFilter(obj, event)


def _apply_highlight(html_body: str, query: str) -> str:
    """Wrap every case-insensitive occurrence of the find query in
    the rendered body HTML in an amber wash (P3 §4.2/A16h). The
    query is escaped first, so a query containing markup can
    never break the document; queries containing markup
    characters are skipped outright (the bubble is still found
    by the transcript — only the in-place highlight is skipped)."""
    if not query or any(c in query for c in "<>&\""):
        return html_body
    escaped = _html.escape(query, quote=True)
    pattern = _re.compile(_re.escape(escaped), _re.IGNORECASE)
    wash = with_alpha(AMBER, 64)
    return pattern.sub(
        lambda m: (f'<span style="background-color:{wash};'
                   f'color:{TEXT}">{m.group(0)}</span>'),
        html_body)


__all__ = [
    "ChatBubble",
    "system_line_widget",
]
