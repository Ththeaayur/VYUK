"""MainWindow chat mixin: history (GUI split #9, move only).

History restore/clear, entry dates, clear-history. Bodies moved
verbatim from gui/window_chat.py; behaviour is unchanged.
"""

import datetime

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton

from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import memory_store
from voice_assistant.core.gui_facade import qsettings_get
from voice_assistant.core.gui_facade import qsettings_remove
from voice_assistant.core.gui_facade import qsettings_set


class ChatHistoryMixin:
    # --------------------------------------- chat history (v2.5)
    def _restore_chat_history(self, limit=30):
        """Put the most recent conversation back on screen at launch.

        The sessions themselves already write every transcript to
        the store's conversation_logs (both clients pair each
        on_transcript with a log_message), so this only READS: the
        last ``limit`` entries, under one quiet date divider. Any
        failure here must never block startup — worst case, a
        fresh chat.

        P3 (§5): the fetch asks for one row more than the limit —
        that probe row says whether older history exists, and the
        transcript offers a "Load older" button at its top when
        it does. "Load older" grows the limit by 30 and restores
        again (see _chat_load_older). Old messages are NEVER
        dimmed — the 60% rule is deleted, and day dividers are
        what separate old from new."""
        if not isinstance(limit, int) or isinstance(limit, bool) \
                or limit <= 0:
            limit = 30
        limit = min(limit, 420)
        try:
            fetched = memory_store.get_recent_history(limit + 1)
        except Exception:  # noqa: BLE001
            return
        if not isinstance(fetched, (list, tuple)):
            return
        fetched = [e for e in fetched if isinstance(e, dict)]
        if not fetched:
            return
        self._chat_history_limit = limit
        self._chat_history_has_older = len(fetched) > limit
        entries = fetched[-limit:] if len(fetched) > limit else fetched
        self._chat_history_oldest_id = (
            entries[0].get("id") if entries else None)
        try:
            # Phase 2 (chatbox #8/#9): restored bubbles carry their
            # real stored times, and a divider is inserted whenever
            # the calendar day changes inside the restored block —
            # not one label for the whole block. Bulk load: bubbles
            # land instantly, never animated.
            self._chat_bulk_loading = True
            self._chat_new_since_lbl = None
            try:
                last_day = None
                today = datetime.date.today()
                _seen_store_ids = set()
                for entry in entries:
                    role = entry.get("role")
                    role = role.strip().lower() \
                        if isinstance(role, str) else ""
                    content = entry.get("content")
                    if not isinstance(content, str) \
                            or not content.strip():
                        continue
                    if len(content) > 100000:
                        content = content[:100000] + (
                            "\n[older text cut off in this view]")
                    if role not in ("user", "assistant"):
                        continue
                    _sid = entry.get("id")
                    if isinstance(_sid, int) \
                            and not isinstance(_sid, bool):
                        if _sid in _seen_store_ids:
                            continue
                        _seen_store_ids.add(_sid)
                    day = self._history_entry_date(entry)
                    if day is not None and day != last_day:
                        last_day = day
                        if day == today:
                            label = "Earlier today"
                        elif day == today - datetime.timedelta(days=1):
                            label = "Yesterday"
                        else:
                            label = day.strftime("%d %b")
                        self._add_system(label)
                    when = self._history_entry_time(entry)
                    _store_id = entry.get("id")
                    if not isinstance(_store_id, int) \
                            or isinstance(_store_id, bool):
                        _store_id = None
                    if role == "user":
                        self._add_bubble("You", content, is_user=True,
                                         animate=False, time_str=when,
                                         store_id=_store_id)
                    elif role == "assistant":
                        self._add_bubble(config.assistant_name, content,
                                         is_user=False, animate=False,
                                         time_str=when,
                                         store_id=_store_id)
                if last_day is not None:
                    # The live divider must not repeat the newest
                    # restored day.
                    self._last_chat_day = last_day
                    # P3 (§5): the permanent header title names
                    # the newest day in view.
                    title = getattr(self, "_chat_title_lbl", None)
                    if title is not None:
                        if last_day == today:
                            title.setText("Today")
                        elif last_day == today - datetime.timedelta(
                                days=1):
                            title.setText("Yesterday")
                        else:
                            title.setText(
                                last_day.strftime("%d %b"))
                # P3 (§5): pins survive a Load-older rebuild —
                # _chat_load_older snapshots the pinned store ids
                # before clearing; re-apply them to the fresh
                # nodes (and their bubbles) here.
                pinned = getattr(
                    self, "_chat_pinned_store_ids", None) or set()
                if pinned:
                    try:
                        thread = self._chat_thread()
                    except Exception:  # noqa: BLE001
                        thread = None
                    if thread is not None:
                        for node in thread.visible_thread():
                            if node.store_id in pinned:
                                self._toggle_pin(node.id, True)
                    self._chat_pinned_store_ids = set()
                # P3 (§5): the "Load older" button sits at the top
                # of the transcript (index 1, after the leading
                # stretch) while older history exists.
                self._ensure_load_older_button()
                # Chat UI (2026-11-16): the "New since" hairline —
                # everything after the last message the user had
                # read when the app last closed. The hairline sits
                # after that message; the view settles on it
                # instead of the bottom, so the user lands where
                # they left off.
                self._chat_new_since_id = self._chat_insert_new_since(
                    entries)
            finally:
                self._chat_bulk_loading = False
        except Exception:  # noqa: BLE001
            self._chat_bulk_loading = False
        # UI-feel pass: the per-bubble scrolls fire before the
        # final layout settles, which could leave the restored
        # view parked mid-history with a bubble sliced at the
        # top edge. One unconditional settle, after layout — on
        # the "New since" hairline when one was placed, else at
        # the bottom.
        def _settle() -> None:
            try:
                bar = self.chat_scroll.verticalScrollBar()
                _marker = getattr(self, "_chat_new_since_lbl", None)
                if _marker is not None:
                    self.chat_scroll.ensureWidgetVisible(
                        _marker, 0, 40)
                else:
                    bar.setValue(bar.maximum())
                    # Nothing new to read — the newest message
                    # is seen, so the next launch has no hairline.
                    self._chat_mark_last_seen()
            except Exception:  # noqa: BLE001
                pass

        QTimer.singleShot(160, _settle)

    def _ensure_load_older_button(self):
        """(Re)create the "Load older" button at the top of the
        transcript (index 0) while older history exists. A Load-older rebuild clears the
        view, which deletes the previous button with it — but a
        restore WITHOUT a preceding clear (Back to latest with
        no saved tree) leaves the old button in the layout, so
        reuse it instead of stacking a second one."""
        has_older = getattr(
            self, "_chat_history_has_older", False) is True
        old = getattr(self, "_btn_load_older", None)
        if old is not None:
            still_there = False
            try:
                for i in range(self.chat_layout.count()):
                    if self.chat_layout.itemAt(i).widget() is old:
                        still_there = True
                        break
            except Exception:  # noqa: BLE001 — treat as gone
                still_there = False
            if still_there:
                if has_older:
                    old.setVisible(True)
                    return
                self.chat_layout.removeWidget(old)
                old.deleteLater()
                self._btn_load_older = None
                return
            self._btn_load_older = None
        if not has_older:
            return
        btn = QPushButton("Load older")
        btn.setObjectName("chipBtn")
        btn.setAccessibleName("Load older messages")
        btn.setToolTip("Load 30 more messages from history")
        btn.clicked.connect(self._chat_load_older)
        self._btn_load_older = btn
        self.chat_layout.insertWidget(0, btn)

    def _chat_load_older(self):
        """P3 (§5): load 30 more messages of history — the limit
        grows, the view clears, and the restore runs again with
        the wider window. Pins survive the rebuild (snapshotted
        by store id, re-applied by the restore); in-session
        regenerated versions do not — they live in the tree only,
        and the rebuild re-renders from the store. That is the
        price of an order-correct restore: the thread has no
        insert-at-front."""
        live = getattr(self, "_live_reply", None)
        queue = getattr(self, "_chat_queue", None)
        if (isinstance(queue, list) and queue) or (
                isinstance(live, dict)
                and live.get("finalized") is not True) \
                or getattr(self, "_chat_turn_in_flight",
                           False) is True:
            self._notify(
                "Wait for this reply and any queued messages "
                "before loading older history.")
            return
        current = getattr(self, "_chat_history_limit", 30)
        if not isinstance(current, int) \
                or isinstance(current, bool) or current <= 0:
            current = 30
        if isinstance(current, int) and current >= 420:
            self._notify(
                "Older messages are not loaded on screen - "
                "Find still searches the full history.")
            return
        limit = min(420, current + 30)
        pinned_ids = set()
        try:
            thread = self._chat_thread()
        except Exception:  # noqa: BLE001
            thread = None
        if thread is not None:
            try:
                for node in thread.pinned_messages():
                    if node.store_id is not None:
                        pinned_ids.add(node.store_id)
            except Exception:  # noqa: BLE001
                pass
        self._chat_pinned_store_ids = pinned_ids
        self._clear_chat_view()
        self._restore_chat_history(limit=limit)

    def _chat_insert_new_since(self, entries):
        """The "New since <date>" hairline (chat UI, 2026-11-16):
        after the last message the user had read when the app
        last closed, so the restore lands where they left off.
        Returns the last-seen id when a hairline was placed,
        else None. Nothing is placed when there is no last-seen
        id, when it is not among the restored entries, or when
        it already is the newest entry."""
        try:
            from PySide6.QtWidgets import QLabel as _QLabel
            from PySide6.QtCore import Qt as _Qt
            # Field-check fix #7 (U4 #31): the restore-time
            # hairline only understands store ids — read the
            # durable store mark first; the live-tree mark in
            # chat/last_seen_id does not survive a restart.
            # Marks written before the store key existed (and
            # marks set directly, as the hairline test does)
            # fall back to the single key.
            last_seen = None
            try:
                last_seen = qsettings_get(
                    "chat/last_seen_store_id", settings=self.settings)
            except Exception:  # noqa: BLE001
                last_seen = None
            if last_seen is None:
                last_seen = self._chat_last_seen_id()
            if last_seen is None or not entries:
                return None
            if isinstance(last_seen, bool) \
                    or not isinstance(last_seen, int):
                return None
            _ids = [e.get("id") for e in entries
                    if isinstance(e, dict)
                    and isinstance(e.get("id"), int)
                    and not isinstance(e.get("id"), bool)]
            if last_seen not in _ids or last_seen == _ids[-1]:
                return None
            _seen_entry = next(
                e for e in entries
                if isinstance(e, dict)
                and e.get("id") == last_seen
                and isinstance(e.get("id"), int)
                and not isinstance(e.get("id"), bool))
            _day = self._history_entry_date(_seen_entry)
            _label = ("New since " + _day.strftime("%a %d %b")
                      if _day is not None else "New since last visit")
            # The bubble rendering the last-seen entry, by its
            # stored row id.
            _bubble = None
            for _b in self._chat_bubbles():
                _node = self._chat_thread().get(
                    getattr(_b, "_chat_msg_id", None) or -1)
                if _node is not None \
                        and isinstance(_node.store_id, int) \
                        and not isinstance(_node.store_id, bool) \
                        and _node.store_id == last_seen:
                    _bubble = _b
                    break
            if _bubble is None:
                return None
            _idx = self._chat_row_index_for(_bubble)
            if _idx is None:
                return None
            lbl = _QLabel(_label)
            lbl.setObjectName("chatDivider")
            lbl.setAlignment(_Qt.AlignmentFlag.AlignCenter)
            self.chat_layout.insertWidget(_idx + 1, lbl)
            self._chat_new_since_lbl = lbl
            return last_seen
        except Exception:  # noqa: BLE001 — the hairline never breaks restore
            return None

    @staticmethod
    def _history_entry_date(entry) -> datetime.date | None:
        """The local calendar date of a conversation_logs entry. The
        table's timestamp is SQLite CURRENT_TIMESTAMP (UTC), so it is
        converted to local time before the date is taken."""
        if not isinstance(entry, dict):
            return None
        raw = entry.get("timestamp")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            parsed = datetime.datetime.fromisoformat(raw.strip())
            if parsed.tzinfo is None:
                parsed = parsed.replace(
                    tzinfo=datetime.timezone.utc)
            return parsed.astimezone().date()
        except (ValueError, OverflowError, OSError):
            return None
    @staticmethod
    def _history_entry_time(entry) -> str | None:
        """The local HH:MM of a conversation_logs entry (its
        stored timestamp is UTC), or None when unparseable —
        restored bubbles show their real time (chatbox #8)."""
        if not isinstance(entry, dict):
            return None
        raw = entry.get("timestamp")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            parsed = datetime.datetime.fromisoformat(raw.strip())
            if parsed.tzinfo is None:
                parsed = parsed.replace(
                    tzinfo=datetime.timezone.utc)
            return parsed.astimezone().strftime("%H:%M")
        except (ValueError, OverflowError, OSError):
            return None
    def _clear_chat_view(self):
        """Empty the on-screen chat (bubbles, cards, system lines) —
        every row leaves the layout."""
        while self.chat_layout.count():
            item = self.chat_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._delete_layout_items(item.layout())
        self._chat_has_messages = False
        self._last_nova_bubble = None
        # Phase 2 (chatbox #7): grouping state must not point at
        # bubbles that no longer exist — a stale _last_bubble
        # would be called on a deleted widget by the next add.
        self._last_bubble = None
        self._last_bubble_user = None
        self._group_break = True
        # A cleared chat is a fresh conversation: the next bubble
        # gets its day divider again, even on the same day the
        # restored history ended on.
        self._last_chat_day = None
        self._thinking_row = None
        self._thinking_bubble = None
        for attr in ("_suggest_row", "_quick_row"):
            row = getattr(self, attr, None)
            if row is not None:
                try:
                    row.setVisible(True)
                except Exception:  # noqa: BLE001
                    pass
        # Chat UI (2026-11-16): a cleared chat is a fresh
        # conversation in the tree too — a stale tree would
        # re-render the cleared messages on the next branch
        # switch. The live reply, the pending version target,
        # and the queue die with it; the undo row and the
        # new-since marker go as well.
        try:
            self._chat_thread().clear()
        except Exception:  # noqa: BLE001
            pass
        self._live_reply = None
        self._pending_version_target = None
        self._chat_queue = []
        self._chat_queue_ids = []
        self._chat_new_since_lbl = None
        self._chat_pruned_count = 0
        self._chat_pruned_lbl = None
        self._find_matches = []
        self._find_index = -1
        self._new_msgs_since = 0
        self._chat_first_new_msg_id = None
        self._chat_version_notes = {}
        self._editing_msg_id = None
        self._quoting_msg_id = None
        self._pre_edit_draft = None
        self._pre_edit_staged = None
        try:
            self._clear_deleted_undo()
        except Exception:  # noqa: BLE001
            pass
    @staticmethod
    def _delete_layout_items(layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                ChatHistoryMixin._delete_layout_items(item.layout())  # GUI split #9 INTENTIONAL: recursive call repointed from ChatMixin (same staticmethod object via the facade composition; the old class name does not exist in this module and importing the facade back would cycle)  # v5.50 item 43: was MainWindow._delete_layout_items (same staticmethod, now on this mixin)
    def _clear_chat_history(self):
        """Two-tap clear (the offline-pack pattern): the first tap
        arms, a second within ~4 s wipes the stored conversation
        and the on-screen chat with it. Build 6: the button left
        the Memory page for the "···" overflow, so the arming is
        reported on the page's status line instead of a button."""
        if getattr(self, "_history_clear_armed", False) is not True:
            self._history_clear_armed = True
            if hasattr(self, "btn_clear_history"):
                self.btn_clear_history.setText("Tap again to clear")
            label = getattr(self, "mem_export_label", None)
            if label is not None:
                label.setText(
                    "Tap again to clear the conversation history.")
                label.setVisible(True)
            QTimer.singleShot(4000, self._disarm_clear_history)
            return
        self._history_clear_armed = False
        if hasattr(self, "btn_clear_history"):
            self.btn_clear_history.setText("Clear conversation history")
        self._hide_clear_history_note()
        _saved_queue = getattr(self, "_chat_queue", None)
        _saved_queue = list(_saved_queue) \
            if isinstance(_saved_queue, list) else []
        _saved_ids = getattr(self, "_chat_queue_ids", None)
        _saved_ids = list(_saved_ids) \
            if isinstance(_saved_ids, list) else []
        _saved_in_flight = getattr(
            self, "_chat_turn_in_flight", False)
        stop = getattr(self, "_stop_live_reply", None)
        if stop is not None:
            try:
                stop()
            except Exception:
                pass
        self._chat_turn_in_flight = False
        self._chat_queue = []
        self._chat_queue_ids = []
        self._chat_stopped_generation = getattr(
            self, "_chat_send_generation", 0)
        try:
            # core.memory.memory has no dedicated clear for conversation_logs;
            # the deletion goes through the store's own connection
            # helper — the same one every store write uses — rather
            # than a second sqlite connection from the GUI.
            memory_store._execute("DELETE FROM conversation_logs")
        except Exception as exc:  # noqa: BLE001
            print(f"[History] clear failed: {exc}")
            self._chat_queue = _saved_queue
            self._chat_queue_ids = _saved_ids
            self._chat_turn_in_flight = _saved_in_flight
            self._add_system(
                "Conversation history could not be cleared - "
                "nothing was deleted. Check the disk and try "
                "again.")
            return
        history = getattr(self, "_transcript_history", None)
        if history is not None:
            try:
                history.clear()
            except Exception:  # noqa: BLE001
                pass
        self._sent_history = []
        self._recall_idx = None
        self._recall_shown = None
        try:
            qsettings_set("chat/composer_draft", "",
                          settings=self.settings)
            qsettings_remove("chat/last_seen_store_id",
                            settings=self.settings)
            qsettings_remove("chat/last_seen_id",
                            settings=self.settings)
        except Exception:  # noqa: BLE001
            pass
        if hasattr(self, "input_cmd"):
            self.input_cmd.clear()
        clear_staged = getattr(
            self, "_chat_clear_staged_files", None)
        if clear_staged is not None:
            try:
                clear_staged()
            except Exception:  # noqa: BLE001
                pass
        self._clear_chat_view()
        # An emptied chat is the empty state again: full hero,
        # starter chips (Phase 2, chatbox #1/#18).
        self._chat_has_messages = False
        self._refresh_chip_row()
        self._set_hero_collapsed(False)
        self._add_system("Conversation history cleared.")
    def _disarm_clear_history(self):
        if not getattr(self, "_history_clear_armed", False):
            return
        self._history_clear_armed = False
        if hasattr(self, "btn_clear_history"):
            try:
                self.btn_clear_history.setText("Clear conversation history")
            except RuntimeError:
                pass
        self._hide_clear_history_note()

    def _hide_clear_history_note(self):
        """Hide the arming note — only when it still shows the
        arming text, so an export/import note is never clobbered."""
        label = getattr(self, "mem_export_label", None)
        if label is not None and label.text() == (
                "Tap again to clear the conversation history."):
            label.setVisible(False)
