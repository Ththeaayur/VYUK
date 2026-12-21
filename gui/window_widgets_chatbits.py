# Refactor Phase 1 step 5: moved verbatim from gui/window_widgets.py (split by family).
from pathlib import Path
from .style import ACCENT, BG, LINE_STRONG, TYPE_CARD_TITLE
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import (
    Property,
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QParallelAnimationGroup,
    QPauseAnimation,
    QPropertyAnimation,
    QSequentialAnimationGroup,
    QSize,
    Qt,
    QTimer,
    Signal,
)
import math
import sys
from .style import ACCENT, ACCENT_2, BG, DANGER, OK, TEXT, TEXT_MUTED
from .style_tokens import ICON_SIZES, MONO_FONT_STACK
from .design_system.palette import parse_color, with_alpha


_ASSETS = Path(__file__).resolve().parent / "assets"
if getattr(sys, "_MEIPASS", None):
    _ASSETS = Path(sys._MEIPASS) / "gui" / "assets"


# ------------------------------------------------------------ P3: painted icons
def _painted_icon(kind: str, color: str, size: int = 16) -> QIcon:
    """A small glyph painted with QPainter — for stems the bundled
    Phosphor set does not carry (plus, three-dots, copy,
    regenerate, filled square). Real vector icons, never text
    glyphs (§3.5): a text "■" or "···" renders differently on
    every machine. ``color`` is a token value passed by the
    caller; ``size`` is one of the §3.5 scale (16/20/24)."""
    if size not in ICON_SIZES:
        raise ValueError(
            f"icon size must be one of {ICON_SIZES}, got {size!r}")
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.GlobalColor.transparent)
    pix.setDevicePixelRatio(2)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(2, 2)
    u = size / 20.0
    c = size / 2.0
    col = QColor(color)
    if kind == "plus":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(
            int(c - 6 * u), int(c - 1.3 * u), int(12 * u), int(2.6 * u),
            1.3 * u, 1.3 * u)
        painter.drawRoundedRect(
            int(c - 1.3 * u), int(c - 6 * u), int(2.6 * u), int(12 * u),
            1.3 * u, 1.3 * u)
    elif kind == "dots":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        for dx in (-6.0, 0.0, 6.0):
            painter.drawEllipse(
                int(c + dx * u - 2.2 * u), int(c - 2.2 * u),
                int(4.4 * u), int(4.4 * u))
    elif kind == "copy":
        pen = QPen(col, 1.8 * u, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            int(c - 7 * u), int(c - 4 * u), int(11 * u), int(12 * u),
            2 * u, 2 * u)
        painter.drawRoundedRect(
            int(c - 4 * u), int(c - 7 * u), int(11 * u), int(12 * u),
            2 * u, 2 * u)
    elif kind == "regenerate":
        pen = QPen(col, 2 * u, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        r = 6.5 * u
        painter.drawArc(
            int(c - r), int(c - r), int(2 * r), int(2 * r),
            45 * 16, 270 * 16)
        # Arrowhead at the arc's end (315° in Qt's angles): the
        # tip sits on the circle, the triangle points along the
        # tangent (up-right there).
        tip_x = c + r * 0.7071
        tip_y = c + r * 0.7071
        painter.save()
        painter.translate(tip_x, tip_y)
        painter.rotate(-45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        path = QPainterPath()
        path.moveTo(0, 0)
        path.lineTo(-7 * u, -4.5 * u)
        path.lineTo(-7 * u, 4.5 * u)
        path.closeSubpath()
        painter.drawPath(path)
        painter.restore()
    elif kind == "square-filled":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(
            int(c - 7 * u), int(c - 7 * u), int(14 * u), int(14 * u),
            2 * u, 2 * u)
    else:
        raise ValueError(f"unknown painted icon {kind!r}")
    painter.end()
    return QIcon(pix)


class _PaintedOrbDisc(QWidget):
    """Fallback orb mark: a painted radial disc in the theme
    accent. Used only when the mini-orb canvas cannot be built;
    the real avatar is _orb_avatar_widget() below."""

    def __init__(self, size: int = 32, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event):  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        grad = QRadialGradient(
            self.width() / 2.0, self.height() / 2.0,
            self.width() / 2.0)
        grad.setColorAt(0.0, QColor(ACCENT))
        grad.setColorAt(0.55, QColor(ACCENT_2))
        edge = QColor(ACCENT_2)
        edge.setAlpha(0)
        grad.setColorAt(1.0, edge)
        painter.setBrush(grad)
        painter.drawEllipse(0, 0, self.width(), self.height())


def _orb_avatar_widget(size: int = 32) -> QWidget:
    """A 32px orb mark for an assistant bubble / send ack (P3 §4.2).

    The mini-orb canvas, static: its 33 ms timer is stopped so a
    long transcript does not run one timer per bubble — the live
    state is carried by the speaking equaliser and the streaming
    caret, not by fifty breathing orbs. Falls back to a painted
    disc when the canvas cannot be built."""
    try:
        from .mini_orb import _AuraMiniCanvas
        canvas = _AuraMiniCanvas()
        canvas.setFixedSize(size, size)
        canvas._static = True
        try:
            canvas.set_state("IDLE")
        except Exception:  # noqa: BLE001 — the default state still paints
            pass
        timer = getattr(canvas, "timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001 — a stopped timer is a bonus
                pass
        return canvas
    except Exception:  # noqa: BLE001 — painted disc, never a crash
        return _PaintedOrbDisc(size)

class WaveformWidget(QWidget):
    """Live voice waveform for the dock (Phase 2).

    Command Deck Phase E (§9.2 Waveform): the dock carries 48
    cyan bars — the same canonical count as the orb's EQ halo —
    in the same 104 px widget, so the bars go thin (1.5 px bar,
    0.66 px gap: 48 bars span ~103 px). The accent is the cyan
    token; the idle shimmer and band resampling are unchanged.
    """

    _BAR_COUNT = 48

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(104, 30)
        self._bands = [0.0] * self._BAR_COUNT
        self._targets = [0.0] * self._BAR_COUNT
        self._accent = QColor(ACCENT)
        self._phase = 0.0

    def set_accent(self, color: QColor):
        self._accent = color

    def update_data(self, energy: float, bands):
        self._phase += 0.35
        src = bands if bands and len(bands) >= 16 else [0.0] * 16
        for i in range(self._BAR_COUNT):
            b = src[int(i / self._BAR_COUNT * 15)]
            idle = 0.06 + 0.04 * abs(__import__("math").sin(self._phase + i * 0.7))
            self._targets[i] = max(idle, min(1.0, b * 1.4 + energy * 0.25))
            self._bands[i] += (self._targets[i] - self._bands[i]) * 0.35
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        bar_w, gap = 1.5, 0.66
        mid = self.height() / 2
        for i, v in enumerate(self._bands):
            h = 3 + v * (self.height() - 6)
            x = i * (bar_w + gap)
            painter.setBrush(QColor(self._accent.red(), self._accent.green(),
                                    self._accent.blue(), 90 + int(v * 165)))
            painter.drawRoundedRect(int(x), int(mid - h / 2), int(bar_w), int(h), 0.75, 0.75)

class MiniEq(QWidget):
    """Tiny equaliser that animates inside VYUK's bubble while she speaks."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(52, 13)
        self._values = [0.2] * 5

    def set_data(self, energy: float, bands):
        src = bands if bands and len(bands) >= 5 else [energy] * 5
        picks = [src[1], src[4], src[7], src[10], src[13]] if len(src) >= 14 else list(src[:5])
        self._values = [max(0.12, min(1.0, v * 1.5 + energy * 0.3)) for v in picks]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(125, 211, 252, 210))
        for i, v in enumerate(self._values):
            h = 2 + v * 10
            painter.drawRoundedRect(i * 10, int(13 - h), 4, int(h), 2, 2)

class ThinkingSkeleton(QWidget):
    """The thinking state (P3 §4.2): a skeleton of the coming reply
    — three grey bars + "Thinking…" — not three dots in a grey box.
    The bars pulse in sequence; the window's existing thinking
    timer drives it through set_phase(), and set_accent() is kept
    for the call sites that pass the orb's accent (the bars stay
    muted grey by design)."""

    _BAR_W = 26
    _BAR_GAP = 6
    _BAR_H = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self._accent = QColor(ACCENT)
        fm = QFontMetrics(self.font())
        text_w = fm.horizontalAdvance("Thinking…")
        self.setFixedSize(
            3 * self._BAR_W + 2 * self._BAR_GAP + 8 + text_w, 20)

    def set_accent(self, color: QColor):
        try:
            if color is not None and color.isValid():
                self._accent = QColor(color)
        except Exception:  # noqa: BLE001 — the bars stay muted
            pass

    def set_phase(self, phase: int):
        self._phase = float(phase) * 0.55
        self.update()

    def paintEvent(self, event):  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        cy = self.height() / 2.0
        for i in range(3):
            wave = 0.5 + 0.5 * math.sin(
                2 * math.pi * (self._phase - i * 0.8) / 4.5)
            bar_col = QColor(TEXT_MUTED)
            bar_col.setAlpha(60 + int(120 * wave))
            painter.setBrush(bar_col)
            x = i * (self._BAR_W + self._BAR_GAP)
            painter.drawRoundedRect(
                int(x), int(cy - self._BAR_H / 2),
                self._BAR_W, self._BAR_H, 4, 4)
        painter.setPen(QColor(TEXT_MUTED))
        painter.setFont(self.font())
        text_x = 3 * self._BAR_W + 2 * self._BAR_GAP + 8
        painter.drawText(text_x, int(cy + 5), "Thinking…")


# The thinking indicator's old name: _show_thinking_bubble and
# the window re-export still construct ThinkingDots, so the name
# stays as an alias for the skeleton — same constructor, same
# set_phase / set_accent surface.
ThinkingDots = ThinkingSkeleton

class _ActivitySparkline(QWidget):
    """v5.17 (Ears A13): seven days of listening vs speaking time,
    two slim bars per day (green = listening, indigo = speaking),
    painted from the per-day seconds the telemetry tick accrues.
    A quiet widget: no text, the tooltip carries the totals."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(96, 24)
        self._days: dict[str, list] = {}
        self.setToolTip("Listening / speaking time, last 7 days")

    def set_days(self, days: dict):
        self._days = days or {}
        try:
            import datetime as _dt
            today = _dt.date.today()
            total_l = total_s = 0
            for back in range(7):
                rec = self._days.get((today - _dt.timedelta(days=back)).isoformat(), [0, 0])
                total_l += int(rec[0]); total_s += int(rec[1])
            self.setToolTip(
                f"Last 7 days — listening {total_l // 60}m {total_l % 60}s · "
                f"speaking {total_s // 60}m {total_s % 60}s")
        except Exception:  # noqa: BLE001
            pass
        self.update()

    def paintEvent(self, event):  # noqa: N802 (Qt name)
        try:
            import datetime as _dt
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            today = _dt.date.today()
            recs = []
            peak = 60.0
            for back in range(6, -1, -1):
                rec = self._days.get((today - _dt.timedelta(days=back)).isoformat(), [0, 0])
                recs.append(rec)
                peak = max(peak, float(rec[0]) + float(rec[1]))
            base = self.height() - 3
            painter.setPen(QColor(*parse_color(TEXT)[:3], 40))
            painter.drawLine(0, base, self.width(), base)
            slot = self.width() / 7.0
            for i, rec in enumerate(recs):
                x = i * slot + slot * 0.22
                w = slot * 0.24
                hl = (float(rec[0]) / peak) * (self.height() - 6)
                hs = (float(rec[1]) / peak) * (self.height() - 6)
                if hl > 0.5:
                    painter.setBrush(QColor(OK))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(int(x), int(base - hl), int(w), int(hl), 1, 1)
                if hs > 0.5:
                    painter.setBrush(QColor(ACCENT))
                    painter.drawRoundedRect(int(x + w + 1), int(base - hs), int(w), int(hs), 1, 1)
            painter.end()
        except Exception:  # noqa: BLE001 — a sparkline must never break the page
            pass

def _highlight_code_html(code: str, language: str) -> str | None:
    """Pygments HTML for one code block, dark-native.

    The existing highlighter (Pygments) with its dark "monokai"
    style, nowrap, no classes: bare spans, no wrapper, no
    background — the block keeps CODE_BG from the sheet.
    core/chat_render.highlight_code is NOT reused here: it pins
    the light default style (a near-white background, dark-red
    strings), which is unreadable on the dark code panel. None
    when Pygments is absent — the caller falls back to plain text.
    """
    if len(code or "") > 200000:
        return None
    try:
        from pygments import highlight as _hl
        from pygments.formatters import HtmlFormatter as _HF
        from pygments.lexers import (
            TextLexer as _TL,
            get_lexer_by_name as _lex,
        )
    except Exception:  # noqa: BLE001 — no Pygments, plain text
        return None
    try:
        lexer = _lex(language or "text")
    except Exception:  # noqa: BLE001 — unknown language, plain text
        lexer = _TL()
    try:
        return _hl(code, lexer,
                    _HF(nowrap=True, noclasses=True, style="monokai"))
    except Exception:  # noqa: BLE001 — never break a bubble
        return None


class _CodeBlock(QFrame):
    """A fenced code block inside a chat bubble (P3 §4.2): the
    language name is shown (never stripped), syntax-coloured by
    language, line numbers in the gutter, a Copy button, and a
    Show more / Show less toggle past 10 lines (then it scrolls
    inside). Copy takes the original code, never the gutter."""

    _MAX_LINES = 10

    def __init__(self, code: str, language: str = "text", parent=None):
        super().__init__(parent)
        self.setObjectName("codeBlock")
        self._code = code
        self._language = (language or "text").strip() or "text"
        self._line_count = max(1, code.count("\n") + 1)
        self._expanded = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        head = QHBoxLayout()
        lbl = QLabel(self._language)
        lbl.setObjectName("codeHead")
        head.addWidget(lbl)
        head.addStretch()
        self._more_btn = None
        if self._line_count > self._MAX_LINES:
            more = QPushButton("Show more")
            more.setObjectName("bubbleAction")
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setAccessibleDescription(
                "Show the whole code block")
            more.clicked.connect(self._toggle_expand)
            head.addWidget(more)
            self._more_btn = more
        btn = QPushButton("Copy")
        btn.setObjectName("bubbleAction")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setAccessibleDescription("Copy this code block")
        btn.clicked.connect(self._copy)
        head.addWidget(btn)
        lay.addLayout(head)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        gutter = QPlainTextEdit()
        gutter.setObjectName("codeGutter")
        gutter.setPlainText("\n".join(
            str(i + 1) for i in range(self._line_count)))
        gutter.setReadOnly(True)
        gutter.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        gutter.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        gutter.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        gutter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        digits = len(str(self._line_count))
        gutter.setFixedWidth(
            gutter.fontMetrics().horizontalAdvance("9" * digits) + 8)
        body.addWidget(gutter)
        self._gutter = gutter
        edit = QTextEdit()
        edit.setAccessibleName("Code")
        edit.setTabChangesFocus(True)
        edit.setObjectName("codeText")
        edit.setReadOnly(True)
        edit.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        html = _highlight_code_html(code, self._language)
        if html is None:
            edit.setPlainText(code)
        else:
            # <pre> keeps the newlines: setHtml would collapse
            # them to spaces. The mono stack + size are set
            # inline so the pre never falls back to another face.
            edit.setHtml(
                f'<pre style="font-family:{MONO_FONT_STACK};'
                f'font-size:12.5px;margin:0">{html}</pre>')
        edit.verticalScrollBar().valueChanged.connect(
            self._sync_gutter_scroll)
        body.addWidget(edit, 1)
        lay.addLayout(body)
        self._edit = edit
        self._apply_height()

    def _sync_gutter_scroll(self, value: int):
        try:
            self._gutter.verticalScrollBar().setValue(value)
        except Exception:  # noqa: BLE001 — the gutter never breaks
            pass

    def _toggle_expand(self):
        self._expanded = not self._expanded
        if self._more_btn is not None:
            self._more_btn.setText(
                "Show less" if self._expanded else "Show more")
        self._apply_height()

    def _apply_height(self):
        try:
            lh = self._edit.fontMetrics().lineSpacing()
            lines = (min(self._line_count, 40) if self._expanded
                     else min(self._MAX_LINES, self._line_count))
            height = lines * lh + 14
            self._edit.setFixedHeight(height)
            self._gutter.setFixedHeight(height)
        except Exception:  # noqa: BLE001 — a stale height never breaks
            pass

    def _copy(self):
        try:
            if self._code:
                QGuiApplication.clipboard().setText(self._code)
        except Exception:  # noqa: BLE001
            pass

class _ComposerEdit(QTextEdit):
    """Phase 2 (chatbox #3): the dock composer — multi-line and
    auto-growing (1–8 lines, P3 §4.1: 56 px single-line, 196 px
    at 8 lines). Enter sends; Shift+Enter makes a new line. Keeps
    the small QLineEdit-shaped surface the rest of the window
    already uses: text(), setText(), clear()."""

    _MAX_CHARS = 100000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.on_send = None
        self.on_recall = None
        self.on_attach_refused = None
        self.on_text_capped = None
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.textChanged.connect(self._adjust_height)
        # Audit-2 slice 1 (UI-06): textChanged alone leaves a stale
        # height when the panel is resized under a multiline draft —
        # rewrapping changes the document size without editing text.
        # documentSizeChanged fires on every relayout, so the height
        # tracks the wrapped document in both directions.
        try:
            self.document().documentLayout().documentSizeChanged.connect(
                self._adjust_height)
        except Exception:  # noqa: BLE001
            pass
        self._adjust_height()

    def text(self) -> str:
        return self.toPlainText()

    def _call_hook(self, hook):
        if hook is not None:
            try:
                hook()
            except Exception:
                pass

    def setText(self, value: str):  # noqa: N802 (Qt naming)
        text = value if isinstance(value, str) else ""
        if len(text) > self._MAX_CHARS:
            text = text[:self._MAX_CHARS]
            self._call_hook(self.on_text_capped)
        self.setPlainText(text)

    def canInsertFromMimeData(self, source):  # noqa: N802 (Qt naming)
        try:
            if source is not None and (source.hasImage()
                                       or source.hasUrls()):
                return True
        except Exception:
            return False
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):  # noqa: N802 (Qt naming)
        _text = source.text() if source is not None \
            and source.hasText() else ""
        _url_text = ""
        if source is not None and source.hasUrls():
            _url_text = "\n".join(
                url.toString() for url in list(source.urls())[:20])
        if source is not None and (source.hasImage()
                                   or source.hasUrls()):
            _has_file_url = False
            if source.hasUrls():
                try:
                    _has_file_url = any(
                        url.isLocalFile()
                        for url in list(source.urls())[:100])
                except Exception:
                    _has_file_url = False
            if source.hasImage() or _has_file_url:
                self._call_hook(self.on_attach_refused)
                if not (_text and _text.strip() != _url_text.strip()):
                    return
            elif not (_text and _text.strip() != _url_text.strip()):
                self._call_hook(self.on_attach_refused)
                return
        if source is not None and source.hasText():
            selected = len(self.textCursor().selectedText())
            room = self._MAX_CHARS - len(self.toPlainText()) + selected
            text = source.text()
            if room <= 0:
                self._call_hook(self.on_text_capped)
                return
            if len(text) > room:
                text = text[:room]
                self._call_hook(self.on_text_capped)
            self.insertPlainText(text)
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):  # noqa: N802 (Qt naming)
        # S12 (C2): Up/Down walk the sent-message history when the
        # window's recall hook offers a line (it declines while a
        # draft is being typed, so cursor movement is untouched).
        if (event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
                and self.on_recall is not None
                and not (event.modifiers() & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier
                    | Qt.KeyboardModifier.ShiftModifier))):
            try:
                offered = self.on_recall(
                    -1 if event.key() == Qt.Key.Key_Up else 1)
            except Exception:
                offered = None
            if isinstance(offered, str):
                self.setText(offered)
                cursor = self.textCursor()
                cursor.movePosition(cursor.MoveOperation.End)
                self.setTextCursor(cursor)
                event.accept()
                return
        if event.text() and event.text().isprintable() \
                and not (event.modifiers() & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier)):
            selected = len(self.textCursor().selectedText())
            if len(self.toPlainText()) - selected \
                    + len(event.text()) > self._MAX_CHARS:
                self._call_hook(self.on_text_capped)
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.isAutoRepeat():
                event.accept()
                return
            if event.modifiers() & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier):
                event.accept()
                return
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                selected = len(self.textCursor().selectedText())
                if len(self.toPlainText()) - selected + 1 \
                        > self._MAX_CHARS:
                    self._call_hook(self.on_text_capped)
                    event.accept()
                    return
                super().keyPressEvent(event)
                return
            if self.on_send is not None:
                try:
                    self.on_send()
                except Exception:
                    pass
            event.accept()
            return
        super().keyPressEvent(event)

    def _adjust_height(self):
        try:
            doc_h = int(self.document().size().height())
        except Exception:  # noqa: BLE001
            doc_h = 22
        line = max(18, self.fontMetrics().lineSpacing())
        new_h = max(44, min(doc_h + 20, line * 8 + 20))
        # No-op guard: a height set issued from a document-layout
        # signal must not re-enter layout when already correct.
        if new_h != self.height():
            self.setFixedHeight(new_h)



# ------------------------------------------------------------ v5.45 F8 chip
_AURA_CHIP_SIZE = 28

_aura_chip_pixmap_cache = None

def _aura_chip_pixmap():
    """The compact Aura identity mark for her chat bubbles (F8).

    Rendered ONCE from the shipped master (gui/assets/vyuk_icon.png
    — the F3 Aura render) and cached at module level: every her-
    bubble shares this single QPixmap, no per-bubble re-render.
    The chip is a static pixmap — no animation of any kind — so
    reduced-motion needs nothing further from it. A missing master
    degrades to an empty (transparent) chip, never a crash."""
    global _aura_chip_pixmap_cache
    if _aura_chip_pixmap_cache is not None:
        return _aura_chip_pixmap_cache
    pm = QPixmap(str(_ASSETS / "vyuk_icon.png"))
    if pm.isNull():
        pm = QPixmap(_AURA_CHIP_SIZE, _AURA_CHIP_SIZE)
        pm.fill(Qt.GlobalColor.transparent)
    else:
        pm = pm.scaled(
            _AURA_CHIP_SIZE, _AURA_CHIP_SIZE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
    _aura_chip_pixmap_cache = pm
    return pm


class SendAckRow(QWidget):
    """The in-transcript send acknowledgement (P3 §4.2): an orb
    flare in the transcript — a small orb mark + "Sent" — shown
    the moment a message is sent, gone ~1.5 s later. It inserts
    itself at the end of the chat layout and removes itself; it
    never touches the transcript tree. The hook lives in
    _send_typed_message (window_chat_session_typed.py, outside
    P3's files): one line, SendAckRow.show_after(self.chat_layout).
    """

    _LIFETIME_MS = 1500

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(8)
        lay.addWidget(_orb_avatar_widget(28))
        lbl = QLabel("Sent")
        lbl.setObjectName("chatMsgTime")
        lay.addWidget(lbl)
        lay.addStretch()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self._LIFETIME_MS)
        self._timer.timeout.connect(self.deleteLater)
        self._timer.start()

    @staticmethod
    def show_after(chat_layout):
        """Insert the ack at the end of a chat layout, or None
        when there is no layout to attach to."""
        try:
            if chat_layout is None:
                return None
            row = SendAckRow()
            chat_layout.addWidget(row)
            return row
        except Exception:  # noqa: BLE001 — the ack never breaks send
            return None
