"""Pack registrations moved verbatim out of core/tools_handlers.py
(Refactor Phase 1, Step 1: pack extraction).

Methods here are re-attached to ToolHandlersMixin via
inheritance, so the class surface is unchanged: every
tool's handler, signature and registration is identical.
"""

from .pack_registration import _record_pack_failure  # Phase 3 F2b: pack_registration moved to core/funnel/ (Phase 3 F3: file now in core/funnel/ (intra-package sibling))


class CorePacksMixin:
    def _register_default_tools(self):
        # 1. Launch Application
        self.register(
            name="launch_application",
            description="Launch or open a desktop application by common name (e.g., notepad, calculator, chrome, spotify, explorer) - or give the full path to a program (.exe, script, game) to launch that. Pass arguments to hand the app command-line arguments (e.g. a file path to open); Windows app links (Settings, WhatsApp) can't take arguments and will say so. On macOS it opens the .app by name (Google Chrome for 'chrome', TextEdit for 'notepad') via 'open -a', or a bundle path, and verifies the app is running.",
            parameters={
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "The name or command of the program to launch (e.g., 'notepad', 'calc', 'chrome')"
                    },
                    "arguments": {
                        "type": "string",
                        "description": "Command-line arguments to pass to the app, e.g. a file path or flags (default: none)"
                    }
                },
                "required": ["app_name"]
            },
            handler=self._tool_launch_app
        )

        # 2. Open URL
        self.register(
            name="open_url",
            description="Visit a website: open a web page or URL in the user's default browser — or in a named browser (chrome, edge, firefox) when the user asks for one. It opens in the system/default browser, which VYUK cannot see or drive afterwards — but the page is visible on screen, so click_anywhere can still click what is visible there (observe the screen, pick the link, then click it). To search, type or read on the page itself, use browser_control once the browser is connected. To read a page's text without opening it, browser_read; to save a file from a link, download_file.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The destination web address (e.g., 'https://google.com' or 'youtube.com')"
                    },
                    "browser": {
                        "type": "string",
                        "enum": ["default", "chrome", "edge", "firefox"],
                        "description": "Which browser to open it in (default: the system default browser)"
                    }
                },
                "required": ["url"]
            },
            handler=self._tool_open_url
        )

        # 3. System Time and Date
        self.register(
            name="get_current_time_date",
            description="Get the current local system date, time, and day of the week. For the time in another city use world_clock; for working out dates (days between, adding days, ages) use date_calculator.",
            parameters={"type": "object", "properties": {}},
            handler=self._tool_get_time_date
        )

        # 4. Volume Adjustment
        self.register(
            name="adjust_volume",
            description="Adjust or change master system audio volume up, down, or mute. Steps up/down or mutes, and the result reads back the final level (pycaw on Windows, CoreAudio master volume on macOS — one step is 5% there); for an exact percentage use set_volume_level, for one app only use app_volume, for play/pause and track keys use media_control.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["up", "down", "mute"],
                        "description": "Whether to turn the volume 'up', 'down', or toggle 'mute'."
                    },
                    "steps": {
                        "type": "integer",
                        "description": "Number of step increments (1 to 10). Defaults to 3.",
                    }
                },
                "required": ["action"]
            },
            handler=self._tool_adjust_volume
        )

        # 5. Lock Workstation (v5.30: absorbed lock_pc — one lock
        # tool, with the checked call and honest failure lines)
        self.register(
            name="lock_screen",
            description="Lock this PC immediately, putting it at the sign-in screen. Anything open stays open — you just have to sign back in. For sleep or shutdown instead, power_control.",
            parameters={"type": "object", "properties": {}},
            handler=self._tool_lock_screen
        )

        # 6. Store Memory Fact
        self.register(
            name="remember_user_fact",
            description="Store something the user asked you to remember — a preference, personal fact, habit, instruction, or any passing detail — into long-term persistent memory. Use this for EVERY 'remember this' request: never just say you will remember it, call this tool. Split the request into a short key and the value to remember. Facts are kept forever and recalled across days; for a note that belongs only to today's journal, use remember_today.",
            parameters={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["learned", "general", "preferences"],
                        "description": "Category for the fact: learned, general or preferences (default general)"
                    },
                    "key": {
                        "type": "string",
                        "description": "Key or label (e.g., 'user_name', 'favorite_editor', 'wifi_ssid')"
                    },
                    "value": {
                        "type": "string",
                        "description": "The information to remember"
                    }
                },
                "required": ["key", "value"]
            },
            handler=self._tool_remember_fact
        )

        # 7. Search Memory
        self.register(
            name="recall_memories",
            description="Search persistent long-term memory for previously stored facts or notes. Searches long-term facts and preferences; for what happened on a specific day, use recall_day.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keyword to look up in stored memories"
                    }
                },
                "required": ["query"]
            },
            handler=self._tool_recall_memories
        )
        # 10e (Wave 3 load-bearing fix-up): lesson tools —
        # list_lessons (read) + forget_lesson (confirm-gated),
        # over the PlaybookStore. The module owns its catalogue
        # via register_all (the undo_tools coordinator pattern);
        # this method only wires it in.
        try:
            from .. import lesson_tools as _lessons  # Phase 3 F3: file now in core/funnel/; import climbs one more level

            _lessons.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] lesson_tools module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'lesson_tools', e)
        # 17.1 (Wave 3): Phase 17 voice surface — vision_status
        # (read) + vision_download (confirm-gated), over the
        # Qwen3-VL-2B / Granite-Docling provisioner. The module
        # owns its catalogue via register_all (the lesson_tools
        # coordinator pattern); this method only wires it in.
        try:
            from .. import phase17_tools as _phase17

            _phase17.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] phase17_tools module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'phase17_tools', e)
        # 20 (Wave 3): Phase 20 voice surface — video cut/captions,
        # photo enhance/retouch, YouTube upload (confirm-gated).
        # The module owns its catalogue via register_all (the
        # phase17 coordinator pattern); this method only wires it in.
        try:
            from .. import phase20_tools as _phase20

            _phase20.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] phase20_tools module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'phase20_tools', e)
        # 21 (Wave 3): Phase 21 voice surface — printing/scanning,
        # 2FA codes, collaboration, capture, timers, focus,
        # terminal workflows, PC-to-PC, eyes mode, legacy
        # (confirm-gated where effectful). The module owns its
        # catalogue via register_all (the phase17 coordinator
        # pattern); this method only wires it in.
        try:
            from .. import phase21_tools as _phase21

            _phase21.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] phase21_tools module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'phase21_tools', e)

        # 22 (Wave 3): Phase 22 voice surface — practice mode,
        # review cycle, ledger/report reads, moveset tables
        # (confirm-gated where effectful). The module owns its
        # catalogue via register_all (the phase17 coordinator
        # pattern); this method only wires it in.
        try:
            from .. import phase22_tools as _phase22

            _phase22.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] phase22_tools module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'phase22_tools', e)

        # 15.5 (Wave 3b wiring fix, W-30–W-34): the second person
        # in the house — enrol, switch discipline, sharing,
        # removal, audit. The module owns its catalogue via
        # register_all (the phase17 coordinator pattern); this
        # method only wires it in.
        try:
            from .. import profiles as _profiles

            _profiles.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] profiles module failed to register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'profiles', e)

        # Wave 3a (wiring fix pass): proof-chain voice entries —
        # research_writeup / write_spreadsheet / fix_failing_test /
        # booking_trail / run_proof_chain over the proof_chains
        # glue (the phase17 coordinator pattern); this method only
        # wires it in.
        try:
            from .. import proof_chain_tools as _proof_chains

            _proof_chains.register_all(self)
        except Exception as e:  # noqa: BLE001
            print(f"[Tools] proof_chain_tools module failed to "
                  f"register: {e}")
            _record_pack_failure("_register_default_tools",
                                 'proof_chain_tools', e)

    def _register_extended_tools(self):
        """Registers the extended commercial feature tool set."""
        # 8. Web Search
        self.register(
            name="web_search",
            description="Perform a live internet search and return a factual summary; to save a result or a file it links to, download_file with that URL, or write_file with the text. The summary is followed by sourced results (title, source and snippet per result) so claims can be cited. Use for current events, facts, definitions. With mode='news', returns dated headlines from a news feed instead of instant answers.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search query"},
                    "max_results": {"type": "integer", "description": "How many sourced results to list (default 5, max 10)"},
                    "mode": {"type": "string", "enum": ["web", "news"], "description": "'web' (default) for instant answers plus sourced results, or 'news' for dated headlines"}
                },
                "required": ["query"],
            },
            handler=self._tool_web_search,
        )

        # 9. Weather
        self.register(
            name="get_weather",
            description="Get current weather conditions for a city or the user's current location, in Celsius (default) or Fahrenheit. Set hourly=true to also hear the next 8 hours (temperature, and rain chance where available). For sun-safety advice built on the forecast, uv_advice; for whether rain is coming, rain_from_forecast.",
            parameters={
                "type": "object",
                "properties": {
                    "location": {"type": "string", "description": "City name (e.g. 'London') or leave blank for current location"},
                    "units": {"type": "string", "enum": ["celsius", "fahrenheit"], "description": "'celsius' (default, wind in km/h) or 'fahrenheit' (wind in mph)"},
                    "hourly": {"type": "boolean", "description": "Also list the next 8 hours with temperature and rain chance (default false)"}
                },
                "required": [],
            },
            handler=self._tool_get_weather,
        )

        # 10. Set Reminder
        self.register(
            name="set_reminder",
            description="Set a reminder that VYUK speaks aloud after the specified number of minutes — or at a clock time when `at` is given ('17:30', today if ahead else tomorrow). For a plain timer use countdown; for focus work/break cycles use pomodoro; to measure elapsed time use stopwatch.",
            parameters={
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "The reminder message to speak"},
                    "minutes": {"type": "integer", "description": "How many minutes until the reminder fires (default: 5)"},
                    "at": {"type": "string", "description": "Clock time to fire at instead of minutes, 'HH:MM' 24-hour or '5:30 pm' — today if still ahead, else tomorrow"},
                },
                "required": ["message"],
            },
            handler=self._tool_set_reminder,
        )

        # 11. Read Clipboard
        self.register(
            name="read_clipboard",
            description="Read the text on the system clipboard. Long text is truncated with the total stated, secret-looking content (a lone key or token) is masked rather than shown whole, and a clipboard holding an image or files is reported as non-text.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=self._tool_read_clipboard,
        )

        # 12. Write File
        self.register(
            name="write_file",
            description="Write text to a file - including code: use this to write or rewrite a program, script, app or document file - replacing the file (or adding to its end with append=true). Creates parent directories if needed. The file must be inside a folder VYUK is allowed to use — a write outside the allowed folders is refused, and the refusal names them, so retry inside one of them. To change only part of an existing file use replace_in_file; to read a file back use read_file.",
            parameters={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Absolute or relative file path"},
                    "content": {"type": "string", "description": "Text content to write"},
                    "append": {"type": "boolean", "description": "true = add the content to the end of the file instead of replacing it (default false)"},
                },
                "required": ["filepath", "content"],
            },
            handler=self._tool_write_file,
        )

        # 13. Read File
        self.register(
            name="read_file",
            description="Read text content from a file on disk, one page at a time. Each answer states the file's total character count and which character range it carries; pass offset to read further into a long file. Binary files are reported as binary (with size and type), not returned as text.",
            parameters={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Absolute or relative file path to read"},
                    "offset": {"type": "integer", "description": "Character offset to start reading from (default 0). Use the offset named at the end of a previous read_file answer to page through a long file."},
                },
                "required": ["filepath"],
            },
            handler=self._tool_read_file,
        )

        # 14. System Info
        self.register(
            name="get_system_info",
            description="Get current system resource usage: CPU percentage, RAM usage, and disk space. Live usage right now — for what hardware is installed in the PC, use hardware_info. For the heaviest processes right now, top_processes.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=self._tool_get_system_info,
        )

    def _register_control_tools(self):
        """Registers the Hands + Eyes control pack (core/desktop/control.py)."""
        from ..desktop import control  # Phase 3 D4a: control hub moved to core/desktop/ (Phase 3 F3: file now in core/funnel/; import climbs one more level)

        self.register(
            name="type_text",
            description="Type text into whatever app is currently focused, as if typed on the keyboard. Focus the target window first (focus_window_by_text or launch_application); for text already on the clipboard, type_clipboard types it instead.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "The text to type into the focused app"}
                },
                "required": ["text"],
            },
            handler=control.type_text,
        )
        self.register(
            name="press_hotkey",
            description="Press a key or key combination, e.g. 'ctrl+c', 'ctrl+v', 'alt+tab', 'win+d', or a single key like 'enter'. For typing whole words and sentences, type_text; for mouse movement and clicks, mouse_control.",
            parameters={
                "type": "object",
                "properties": {
                    "keys": {"type": "string", "description": "Key combo separated by '+' (e.g. 'ctrl+shift+esc') or a single key name"}
                },
                "required": ["keys"],
            },
            handler=control.press_hotkey,
        )
        self.register(
            name="hold_key",
            description="Hold a key or key combination down — for walking forward in a game ('w', 3 seconds), holding a modifier while something else happens, or any input that needs a key HELD rather than tapped. duration_s holds for that many seconds then releases (0.1 to 10); omit duration_s to hold until release_key, with a hard auto-release at 10 seconds. A failsafe trip releases the key immediately. The result is unverified by nature: no OS read-back exists for whether the app acted on a held key.",
            parameters={
                "type": "object",
                "properties": {
                    "keys": {"type": "string", "description": "Key combo separated by '+' (e.g. 'w', 'shift') or a single key name"},
                    "duration_s": {"type": "number", "description": "Seconds to hold (0.1 to 10); omit to hold until release_key (auto-releases at 10 s)"},
                    "mode": {"type": "string", "enum": ["vk", "scancode"], "description": "Send as virtual-key (default) or scan-code events — the input ladder's deeper rung for apps that drop virtual-key input"},
                },
                "required": ["keys"],
            },
            handler=control.hold_key,
        )
        self.register(
            name="release_key",
            description="Release a key VYUK is holding — the end of a hold_key with no duration, or the rescue for a key whose release failed. A key VYUK was not recorded as holding still gets a key-up as a rescue (a no-op when the key is already up).",
            parameters={
                "type": "object",
                "properties": {
                    "keys": {"type": "string", "description": "Key combo separated by '+' (e.g. 'w', 'shift') or a single key name"}
                },
                "required": ["keys"],
            },
            handler=control.release_key,
        )
        from ..desktop import input_ladder as _input_ladder  # Phase 10d: the unified input ladder (thin entry point; existing tools do the work)

        self.register(
            name="input_attempt",
            description="Send one input through the unified input ladder: pre-flight (failsafe, password gate, UIPI integrity, anti-cheat wall, focus), then the rungs weakest to strongest — UIA pattern, SendInput virtual-key, SendInput scan-code, SendInput + timing — verifying after each rung and stepping up only when a rung silently drops the input. Halts with the reason when no rung verifies an effect; never claims an effect that was not verified. For plain typing use type_text; for a single hotkey press_hotkey; for a hold hold_key; for a drag drag_mouse. Windows-only.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["type", "click", "hotkey", "drag", "hold"], "description": "What to send: type text, click, press a hotkey, drag the mouse, or hold a key"},
                    "target": {"type": "string", "description": "Window title substring identifying the target app"},
                    "control": {"type": "string", "description": "UIA control name for the UIA rung (click/type)"},
                    "text": {"type": "string", "description": "Text for action 'type'"},
                    "keys": {"type": "string", "description": "Keys for action 'hotkey'/'hold', '+'-separated (e.g. 'ctrl+c', 'w')"},
                    "x": {"type": "integer", "description": "Click X (action 'click')"},
                    "y": {"type": "integer", "description": "Click Y (action 'click')"},
                    "x1": {"type": "integer", "description": "Drag start X (action 'drag')"},
                    "y1": {"type": "integer", "description": "Drag start Y (action 'drag')"},
                    "x2": {"type": "integer", "description": "Drag end X (action 'drag')"},
                    "y2": {"type": "integer", "description": "Drag end Y (action 'drag')"},
                    "duration_s": {"type": "number", "description": "Hold seconds for action 'hold' (0.1 to 10); omit for hold-until-release_key"},
                    "expect": {"type": "string", "description": "The effect to verify, e.g. 'a dialog titled Save As appears'"},
                    "title": {"type": "string", "description": "Target app/game title for the anti-cheat wall"},
                    "competitive": {"type": "boolean", "description": "True when the target is a competitive title (refuses by policy)"},
                    "anti_cheat": {"type": "boolean", "description": "True when the target runs an anti-cheat system (refuses by policy)"},
                },
                "required": ["action"],
            },
            handler=_input_ladder.input_attempt,
        )
        self.register(
            name="mouse_control",
            description="Control the mouse: move to coordinates, click, double-click, right-click, or scroll. Clicks identify the control under the point via UI Automation and report what was clicked. If the target is a named control or labelled button, prefer uia_click_control or click_element — they aim by name instead of coordinates.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["move", "click", "double_click", "right_click", "scroll"], "description": "Mouse action to perform"},
                    "x": {"type": "integer", "description": "X coordinate (for move, or to position before click/scroll)"},
                    "y": {"type": "integer", "description": "Y coordinate (for move, or to position before click/scroll)"},
                    "amount": {"type": "integer", "description": "Scroll steps for the scroll action (positive scrolls up, default 3)"},
                },
                "required": ["action"],
            },
            handler=self._tool_mouse_control,
        )
        self.register(
            name="run_command",
            description="Run a shell command - including running a program, script, app or game you just wrote (e.g. python game.py), installing packages, compiling, or building - and return its output. Destructive commands (recursive delete, shutdown, reg delete) are blocked unless confirm is true; disk format/wipe commands are always refused. Long output is head-truncated by default; pass tail=true to keep the END instead (logs, build output), and max_lines to first trim the output to that many lines from the same end. Pass working_directory to run inside a specific folder — a path that isn't an existing folder is refused and nothing runs. Pass background=true to launch a long command as a managed background job and get a job id back immediately; then call again with action='poll' (output since the last poll plus running/exited state), action='wait' (block up to timeout seconds for the final output tail and exit code), action='cancel' (kill the job's whole process tree) or action='list', with job_id set and command left empty — job actions never re-run the trust layer, which is applied once, at launch.",
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to run (leave empty when action is given)"},
                    "confirm": {"type": "boolean", "description": "Must be true to allow destructive-looking commands (default false)"},
                    "tail": {"type": "boolean", "description": "Keep the END of long output instead of the beginning (default false)"},
                    "max_lines": {"type": "integer", "description": "Trim output to at most this many lines (from the head, or the tail when tail=true); 0 = no line trim"},
                    "working_directory": {"type": "string", "description": "Folder to run the command in; must already exist (default: the app's current folder)"},
                    "background": {"type": "boolean", "description": "Launch as a managed background job and return its job id immediately instead of blocking (default false)"},
                    "action": {"type": "string", "enum": ["poll", "status", "wait", "cancel", "list"], "description": "Background-job action on job_id: poll/status, wait, cancel or list; leave unset to run a command"},
                    "job_id": {"type": "string", "description": "Background job id returned by a background=true launch (for action calls)"},
                    "timeout": {"type": "integer", "description": "For action='wait': maximum seconds to wait for the job to finish (default 30)"},
                },
                "required": ["command"],
            },
            handler=self._tool_run_command,
        )
        self.register(
            name="window_control",
            description="List open windows, or focus/minimize/maximize/close/move/resize a window whose title contains the given text, or work with virtual desktops: desktop_list lists them, desktop_switch switches to one, desktop_move moves the matched window to another desktop, desktop_pin/desktop_unpin pin or unpin it across desktops. Windows only. Move needs left + top (width/height optional, to move-and-resize in one call); resize needs width + height. For exact halves and quarters of the screen, window_snap; to keep a window visible on top, window_always_on_top.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "focus", "minimize", "maximize", "close", "move", "resize", "desktop_list", "desktop_switch", "desktop_move", "desktop_pin", "desktop_unpin"], "description": "Window action to perform"},
                    "title_substring": {"type": "string", "description": "Part of the window title to match (not needed for list)"},
                    # Phase 9b: the move/resize verbs (Phase 9a) get
                    # their coordinate properties named in the schema
                    # now — the 9a-deferred census exposure.
                    "left": {"type": "integer", "description": "For action 'move': the window's new left edge in screen pixels"},
                    "top": {"type": "integer", "description": "For action 'move': the window's new top edge in screen pixels"},
                    "width": {"type": "integer", "description": "For action 'resize' (or 'move' to resize at the same time): the window's new width in screen pixels"},
                    "height": {"type": "integer", "description": "For action 'resize' (or 'move' to resize at the same time): the window's new height in screen pixels"},
                },
                "required": ["action"],
            },
            handler=self._tool_window_control,
        )
        self.register(
            name="file_control",
            # v5.48 (programme item 27): deletes no longer go to a
            # per-folder _nova_trash — they move to VYUK's central
            # trash root, recorded in its manifest, and can be
            # restored via control.restore_from_trash.
            description="Real file management: list a folder, find files by glob pattern, copy/move/rename files, create folders, create a file with content - including code: use this to write a program, script, app or game file, then run it with run_command, get file info, or delete (moves to VYUK's central trash, recorded in the trash manifest and restorable, requires confirm). For reading a file's text, read_file; for searching inside files, search_file_contents.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "find", "copy", "move", "rename", "create_folder", "create_file", "delete", "info"], "description": "File operation to perform"},
                    "path": {"type": "string", "description": "Source file or folder path"},
                    "destination": {"type": "string", "description": "Destination path for copy/move/rename"},
                    "pattern": {"type": "string", "description": "Glob pattern for find (e.g. '*.pdf')"},
                    "content": {"type": "string", "description": "Text content for action 'create_file' — the new file is created with exactly this text (default empty)"},
                    "confirm": {"type": "boolean", "description": "Must be true for delete (default false)"},
                    "overwrite": {"type": "boolean", "description": "For copy/move/rename: allow replacing files that already exist at the destination (default false — existing destinations are refused and reported)"},
                },
                "required": ["action", "path"],
            },
            handler=control.file_control,
        )
        self.register(
            name="close_application",
            description="Close/terminate an application by process name (graceful terminate). Requires confirm=true. For one window of an app rather than the whole app, window_control closes a single window.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Process or app name to close (e.g. 'notepad', 'chrome')"},
                    "confirm": {"type": "boolean", "description": "Must be true to actually close the app (default false)"},
                },
                "required": ["name"],
            },
            handler=control.close_application,
        )
        self.register(
            name="media_control",
            description="Send media keys: play/pause, resume, next track, previous track, or stop. Media keys only — volume levels are adjust_volume (steps) or set_volume_level (exact %). To start music from nothing, use play_music. It steers whichever app is playing; to open a specific app first, launch_application.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop"], "description": "Media action"}
                },
                "required": ["action"],
            },
            handler=control.media_control,
        )
        # v5.52 (item 4): actually STARTING music — the ladder
        # lives in core/music_player.py (YouTube Music in her
        # controllable browser first since v5.57.1 -> Spotify
        # app via its URI protocol -> Spotify web only with an
        # existing session -> local files), with playback
        # verified by audio-session evidence and honest wording
        # when it can't be confirmed. v6.2.x: a new play stops
        # whatever is playing first (single-source guard).
        self.register(
            name="play_music",
            description="Play music — starts actual playback. For ANY request to play music or a named song, use THIS tool — never browser_control on YouTube/Spotify. Ladder: YouTube Music in VYUK's browser first, then the Spotify app (spotify: search URI for a request, a plain launch for a bare one), then Spotify web ONLY if already signed in there (it is a login-walled SPA; YouTube plays logged-out), then local files in the Music folder. Stops whatever is playing first, so only one source sounds at a time. Says honestly whether playback was confirmed by audio evidence. Track keys on what's already playing are media_control.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Song, artist, genre or mood to play (e.g. 'lofi beats', 'Despacito'); empty = just play/resume something"}
                },
                "required": [],
            },
            handler=self._tool_play_music,
        )
        # v5.52 (item 8): VYUK's OWN settings, changeable from
        # chat — theme, orb, voices, reply language and safe
        # behaviour toggles, over an explicit allowlist with
        # security-shaped settings refused as Settings-page-only
        # (core/app_settings.py owns the stores + semantics).
        self.register(
            name="app_settings",
            description="Get or change VYUK's OWN settings from chat — her theme and color, orb style, live_voice (the cloud brain's Google voice), local_voice (her on-device Kokoro voice), language (reply language), the toggles earcons, suggestions, tts_loudness, voice_auto_switch, calendar_quiet, briefing_enabled (the morning briefing on/off) and briefing_time (a time like 8 am or 07:30), show_boot (the boot screen — 'don't show the boot screen again'), private_mode (turns private mode on/off — she writes nothing down while it is on), and the per-provider monthly spending caps groq_cap, openai_cap, claude_cap, xai_cap, mistral_cap, deepseek_cap (a dollar amount like $10, or 'no cap' to remove one). 'Color' here means her theme colours. action 'get' with no setting lists them all. Writes go through the same stores Settings uses. Security-shaped settings (confirmation policy, failsafe, protected paths, keys) are NOT settable here — Settings-page-only by design. VOICE protocol (live sessions only): action 'set' PROPOSES instead of applying — the result names a proposal id; action 'confirm' with that id in value applies it, 'deny' declines it, 'undo' restores the last voice-applied change within a minute. Permission grants are NEVER by voice (loophole batch 4, L-28): action 'grant' with a permission id (microphone, camera, screen, files, browser, home_devices) in setting is refused and names Settings → Permissions, 'revoke' clears it, 'revoke_all' clears every session grant; a permission name in 'set' opens Settings instead. 'set' from chat applies directly.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["get", "set", "confirm", "deny", "undo", "grant", "revoke", "revoke_all"], "description": "get reads (one setting, or all), set changes one (live voice: proposes first), confirm/deny answer a proposal (proposal id in value), undo restores the last voice change, grant is refused (permissions are granted on screen only), revoke/revoke_all clear session grants"},
                    "setting": {"type": "string", "description": "theme, orb, live_voice, local_voice, language, earcons, suggestions, tts_loudness, voice_auto_switch, calendar_quiet, briefing_enabled, private_mode, briefing_time, show_boot (the boot screen), or a monthly spending cap (groq_cap, openai_cap, claude_cap, xai_cap, mistral_cap, deepseek_cap — 'openai cap' works too); for grant/revoke, a permission id (microphone, camera, screen, files, browser, home_devices)"},
                    "value": {"type": "string", "description": "For set: the new value (a theme/orb/voice/language name, on/off for a toggle, a time like 8 am for briefing_time, or a dollar amount like $10 for a cap). For confirm/deny: the proposal id from the propose result."}
                },
                "required": ["action"],
            },
            handler=self._tool_app_settings,
        )
        self.register(
            name="set_brightness",
            description="Set the screen brightness from 0 to 100. Windows only. To match the brightness to the room instead of a number, use screen_brightness_auto.",
            parameters={
                "type": "object",
                "properties": {
                    "level": {"type": "integer", "description": "Brightness level 0-100"}
                },
                "required": ["level"],
            },
            handler=control.set_brightness,
        )
        self.register(
            name="power_control",
            description="Power actions: shutdown or restart the computer (both require confirm=true), or put it to sleep. For locking without powering off, lock_screen.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["shutdown", "restart", "sleep"], "description": "Power action"},
                    "confirm": {"type": "boolean", "description": "Must be true for shutdown/restart (default false)"},
                },
                "required": ["action"],
            },
            handler=control.power_control,
        )
        self.register(
            name="write_clipboard",
            description="Copy text to the system clipboard, replacing whatever is on it now. The result confirms how much was copied and how the text starts, and the copy is verified by reading the clipboard back. With append=true, the text is added after the clipboard's current text instead of replacing it.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to put on the clipboard"},
                    "append": {"type": "boolean", "description": "Add the text after the clipboard's current text instead of replacing it (default false)"}
                },
                "required": ["text"],
            },
            handler=self._tool_write_clipboard,
        )
        self.register(
            name="open_path",
            description="Open a file or folder with its default app - opening a program or script file RUNS it (ask the user to confirm first)",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File or folder path to open"},
                    "confirm": {"type": "boolean", "description": "Must be true to run a program or script file (default false)"}
                },
                "required": ["path"],
            },
            handler=control.open_path,
        )
        self.register(
            name="take_screenshot",
            description="Capture a screenshot of the screen. With no save_path it is a look: the frame is shown to the model when the current session can view images, delivered as screen text to a text-only session, and reported honestly when no session can receive it. Pass save_path to save it to a file instead (a save shows the model nothing). Optionally wait first (for menus and hover states), mark where the cursor is, and pass mark_x and mark_y together to also draw a ring around that screen point. Scope is 'foreground' by default (the focused window); pass scope 'whole_desktop' for an explicit whole-desktop capture.",
            parameters={
                "type": "object",
                "properties": {
                    "save_path": {"type": "string", "description": "Optional file path to also save the screenshot to"},
                    "delay_seconds": {"type": "number", "description": "Wait this long before capturing (0–10, for menus/toasts that vanish)"},
                    "include_cursor": {"type": "boolean", "description": "Mark the cursor's position with an arrow in the image"},
                    "mark_x": {"type": "integer", "description": "X screen pixel to ring-mark (must be given with mark_y; default -1 = no mark)"},
                    "mark_y": {"type": "integer", "description": "Y screen pixel to ring-mark (must be given with mark_x; default -1 = no mark)"},
                    "scope": {"type": "string", "enum": ["foreground", "whole_desktop"], "description": "What to capture: 'foreground' (the focused window, the default) or 'whole_desktop' (the entire desktop)"},
                    "monitor": {"type": "string", "description": "One monitor to capture (index like '2', device name, 'main'/'primary', or 'next' from the focused window's monitor). Requires scope 'whole_desktop' — with 'foreground' the call refuses, since a monitor capture is a crop of the whole-desktop frame. An unknown monitor refuses honestly, naming the monitors present; it never falls back to another monitor"}
                },
                "required": [],
            },
            handler=self._tool_take_screenshot,
        )
        self.register(
            name="screen_look",
            description="Look at the screen right now in one call: captures a frame, shows it to the model when the current session can view images, returns an OCR summary of the visible text plus the active window's title, and numbers the visible controls ([1], [2], ...) - click one by its number with click_by_mark. Scope is 'foreground' by default (the focused window); pass scope 'whole_desktop' for an explicit whole-desktop capture. For saving a screenshot to a file instead, take_screenshot; for OCR alone, ocr_screen.",
            parameters={"type": "object", "properties": {"scope": {"type": "string", "enum": ["foreground", "whole_desktop"], "description": "What to capture: 'foreground' (the focused window, the default) or 'whole_desktop' (the entire desktop)"}}, "required": []},
            handler=self._tool_screen_look,
        )
        self.register(
            name="ask_screen",
            description="Ask what's on my screen: answer a question about the screen right now from what's actually visible — the active window, its text, and its controls. Say \"what's on my screen?\" for a description, or ask about something specific (\"ask my screen: what's the total?\"). The answer quotes the screen verbatim, or says honestly when nothing matches — never an invented answer. For a question about what the screen MEANS (a chart, a photo, handwriting), the on-device vision model answers when it is downloaded; only when it cannot, and only while signed in with Google, one screenshot goes to Gemini and the send is recorded in the privacy ledger. Read-only, free by design. A sensitive window is refused before capture.",
            parameters={"type": "object", "properties": {"question": {"type": "string", "description": "The question about the screen; empty asks for a description of what's on screen"}}, "required": ["question"]},
            handler=self._tool_ask_screen,
        )
        self.register(
            name="get_active_window",
            description="Get the title of the window the user is currently focused on. Windows only. For the controls inside that window use get_window_controls; to switch windows use focus_window_by_text.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=control.get_active_window,
        )
        self.register(
            name="ocr_screen",
            description="Read the text currently visible on screen using OCR (her bundled text-reading engine); to click text you read this way, click_text. For the text inside an image file, ocr_file.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=control.ocr_screen,
        )
        self.register(
            name="get_activity_log",
            description="Show VYUK's recent tool activity log (what tools were run and whether they succeeded); pass contains to see only the lines mentioning a word. The output ends with the privacy ledger — what left this machine (words, screenshots, mail, calendar) in plain sentences — so this is also the tool to answer 'what left my machine today?'. For Windows' own event history instead, system_event_log.",
            parameters={
                "type": "object",
                "properties": {
                    "lines": {"type": "integer", "description": "How many recent log lines to return (default 20)"},
                    "contains": {"type": "string", "description": "Optional: only lines containing this text (case-insensitive)"}
                },
                "required": [],
            },
            handler=control.get_activity_log,
        )

