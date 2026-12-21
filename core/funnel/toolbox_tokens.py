"""Tokens-search family split out of core/funnel/toolbox.py (B36 part 1 of 2):
tokenizer/stemmer, synonym expansion, keyword scoring, core-tool priority,
plus the negative-pair helpers keyword_scores needs. Pure functions; the
embedding, declaration, activity, and dispatcher families stay in the facade
until B37."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any


_TOKEN = re.compile(r"[a-z0-9]+")


#: The protocol the model is taught, appended to the system
#: instruction of a routed session.
#: Router-consistency batch (wiring audit WIR-11): the old text
#: described a use_toolbox-only world ("Every other tool is
#: reached through use_toolbox") while the route_* domain
#: routers are live. This version names the real surface:
#: core tools direct, domain routers for everything else,
#: use_toolbox offered directly for discovery.
ROUTER_PROMPT = (
    "TOOL ROUTER: this session loads only the core tools "
    "directly. Every other tool is reached through its domain "
    "router: call route_<domain> with tool set to the tool's "
    "name and args set to that tool's arguments. use_toolbox "
    "is also offered directly in this session for discovery "
    "when you do not know the domain or the tool: call it with "
    "action 'find' and a few words of what you want to do, "
    "then action 'describe' for the chosen tool's exact "
    "arguments if you need them, then action 'call' with the "
    "tool name and its arguments — or call the router directly "
    "when you already know the tool. Routers compose: a build "
    "is several router calls in sequence (create, then run, "
    "then check), not one call. Both paths run the real "
    "tool with the same confirmations, so a refusal either "
    "returns is final - report it, never retry around it, "
    "unless the refusal is a stale 'no tool' abstention that "
    "no longer matches the catalogue. "
    # v5.50 (programme item 45): the two round-economy shortcuts.
    "If a find result calls its top match a confident match, "
    "that tool's full declaration is already in the result — "
    "call it directly, no describe round needed. If a call "
    "fails argument validation, the result includes the tool's "
    "declaration — correct the arguments to match it and "
    "retry once."
)


def _tokens(text: str) -> set[str]:
    if not isinstance(text, str):
        return set()
    return set(_ordered_tokens(text))


@lru_cache(maxsize=65536)
def stem(token: str) -> str:
    """Conservative English stem: lowercases, then strips ONE
    derivational suffix (longest first) when the remaining stem
    keeps >= 3 chars, collapsing a doubled final letter left by
    -ing/-ed (running -> runn -> run). Also strips the
    comparative -er (louder -> loud) so synonym lookup sees the
    base word. Deliberately shallow — it exists to align
    inflections, not to be Porter. Applied to BOTH the query
    and the tool side, so consistent over-stemming is harmless."""
    t = (token or "").lower()
    t = {
        "minimise": "minimize", "minimised": "minimized",
        "maximise": "maximize", "maximised": "maximized",
        "organise": "organize", "organised": "organized",
        "summarise": "summarize", "summarised": "summarized",
        "customise": "customize", "recognise": "recognize",
        "behaviour": "behavior", "favourite": "favorite",
        "colour": "color", "colours": "colors",
    }.get(t, t)
    for suffix in ("ingly", "edly", "ing", "ed", "ies", "es", "er", "s"):
        if len(t) > len(suffix) + 2 and t.endswith(suffix):
            if suffix == "ies":
                return t[: -len(suffix)] + "y"
            if suffix == "es" and not (
                    t.endswith("sses")
                    or t[:-2].endswith(("x", "z", "ch", "sh"))):
                continue
            if suffix == "s" and t.endswith("ss"):
                continue
            base = t[: -len(suffix)]
            if suffix in ("ing", "ed") and len(base) >= 2 \
                    and base[-1] == base[-2]:
                base = base[:-1]
            return base
    return t


def _stemmed(text: str) -> set[str]:
    return {stem(t) for t in _tokens(text)}


QUERY_STOPWORDS = frozenset({
    "a", "an", "the", "to", "use", "with", "my", "me", "please",
    "can", "you", "i", "want", "need", "let", "do", "it", "is",
    "for", "of", "on", "in", "at", "no", "such", "any", "some",
    "what", "how", "when", "where", "are", "does", "and", "or",
    "if", "then", "than", "this", "that", "its", "there", "here",
    "not", "just", "only", "who", "why", "which", "was", "were",
    "be", "been", "did", "could", "would", "should", "will",
    "your", "yours", "mine", "these", "those", "but", "from",
    "by", "about", "into", "am", "have", "has", "had", "get",
    "show", "tell", "give", "check", "never", "dont",
})

STOPWORD_STEMS = frozenset(stem(w) for w in QUERY_STOPWORDS)


def query_stems(query: str) -> set[str]:
    return {stem(t) for t in _tokens(query)
            if t not in QUERY_STOPWORDS}


#: Natural phrasing -> tool vocabulary. Applied to the QUERY
#: side (expansion) so a user's word reaches tools described in
#: other words. Values are matched stemmed, like everything else.
WORD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "photo": ("picture", "image", "screenshot"),
    "picture": ("photo", "image", "screenshot"),
    "snap": ("screenshot", "capture", "photo"),
    "capture": ("screenshot", "record"),
    "shut": ("close", "power", "turn off"),
    "kill": ("close", "terminate", "end process"),
    "remove": ("delete", "erase"),
    "erase": ("delete", "remove"),
    "trash": ("delete", "recycle"),
    "find": ("search", "look up", "locate"),
    "search": ("find", "look up"),
    "locate": ("find", "search"),
    "open": ("launch", "start", "run"),
    "launch": ("open", "start", "run"),
    "start": ("open", "launch", "run"),
    "play": ("media", "music", "song"),
    "song": ("music", "play", "track"),
    "tune": ("music", "song"),
    "loud": ("volume", "sound", "audio"),
    "quiet": ("volume", "mute", "sound"),
    "sound": ("volume", "audio"),
    "bright": ("brightness", "display", "screen"),
    "dim": ("brightness", "display"),
    "mail": ("email", "inbox", "gmail"),
    "email": ("mail", "inbox", "gmail"),
    "inbox": ("email", "mail", "unread"),
    "note": ("notes", "remember", "write"),
    "remind": ("reminder", "alarm"),
    "reminder": ("remind", "alarm"),
    "alarm": ("reminder", "timer", "clock"),
    "timer": ("alarm", "countdown", "stopwatch"),
    "web": ("browser", "internet", "url", "website"),
    "website": ("web", "url", "browser", "page"),
    "page": ("website", "browser", "url"),
    "download": ("fetch", "save", "get"),
    "file": ("files", "folder", "document"),
    "folder": ("directory", "file", "path"),
    "document": ("file", "text", "doc"),
    "copy": ("clipboard", "duplicate"),
    "paste": ("clipboard", "insert"),
    "clipboard": ("copy", "paste"),
    "battery": ("power", "charge"),
    "charge": ("battery", "power"),
    "wifi": ("network", "wireless", "internet"),
    "internet": ("network", "wifi", "connection"),
    "network": ("wifi", "internet", "connection"),
    "weather": ("forecast", "temperature", "rain"),
    "sunny": ("weather", "forecast"),
    "sunshine": ("weather", "forecast"),
    "forecast": ("weather",),
    "rain": ("weather", "forecast"),
    "time": ("clock", "date"),
    "clock": ("time", "date"),
    "date": ("time", "day", "calendar"),
    "calendar": ("schedule", "events", "day"),
    "schedule": ("calendar", "events", "agenda"),
    "meeting": ("calendar", "schedule", "event"),
    "music": ("song", "play", "spotify", "track"),
    "video": ("media", "play", "youtube"),
    "lock": ("secure", "screen"),
    "sleep": ("power", "suspend"),
    "restart": ("reboot", "power"),
    "reboot": ("restart", "power"),
    "shutdown": ("power", "turn off"),
    "calculate": ("math", "calculator", "compute"),
    "math": ("calculate", "calculator"),
    "convert": ("conversion", "units"),
    "translate": ("language", "translation"),
    "speak": ("say", "voice", "tts", "read aloud"),
    "say": ("speak", "voice"),
    "read": ("open", "view", "speak"),
    "write": ("type", "create", "note"),
    "type": ("write", "keyboard", "text"),
    "text": ("type", "write", "message", "whatsapp"),
    "dm": ("whatsapp", "message"),
    "usd": ("dollar", "currency"),
    "inr": ("rupee", "currency"),
    "message": ("text", "send", "chat"),
    "send": ("message", "email", "share"),
    "price": ("cost", "quote", "stock", "crypto"),
    "stock": ("price", "quote", "share", "market"),
    "crypto": ("price", "bitcoin", "quote"),
    "news": ("headlines", "current events"),
    "screenshot": ("screen", "capture", "photo", "image"),
    "screen": ("display", "monitor", "screenshot"),
    "display": ("screen", "monitor", "brightness"),
    "monitor": ("screen", "display"),
    "window": ("app", "application"),
    "app": ("application", "program"),
    "program": ("app", "application"),
    "volume": ("sound", "audio", "loud"),
    "mute": ("volume", "silence", "sound"),
    "camera": ("webcam", "photo"),
    "webcam": ("camera",),
    "print": ("printer",),
    "scan": ("ocr", "read", "image"),
    "light": ("lamp",),
    "lamp": ("light",),
    "spreadsheet": ("excel", "xlsx", "sheet"),
    "ocr": ("scan", "text", "image"),
    "bin": ("delete", "trash", "recycle"),
    "sketch": ("draw", "picture", "art"),
    "fetch": ("download", "get"),
    "archive": ("zip", "backup", "compress"),
    "hush": ("mute", "quiet", "silence"),
    "pour": ("rain", "weather"),
    "backdrop": ("wallpaper", "background"),
    "tidy": ("clean", "organise", "organize"),
    "squeeze": ("compress", "shrink"),
    "stitch": ("merge", "join", "combine"),
    "nudge": ("remind", "reminder"),
    "busy": ("free", "calendar", "schedule"),
    "sluggish": ("slow", "speed"),
    "hogging": ("cpu", "process", "top"),
    "juice": ("battery", "charge"),
    "toss": ("flip", "coin", "random"),
    "throw": ("roll", "dice", "random"),
    "till": ("until", "days"),
    "copies": ("duplicate", "duplicates"),
    "secure": ("lock", "security", "protected"),
    "stored": ("remember", "memory", "recall"),
    "percent": ("math", "calculate"),
    "fan": ("home", "device", "switch"),
    "thermostat": ("home", "temperature", "heating"),
    "jacket": ("weather", "temperature", "outside"),
    "umbrella": ("weather", "rain"),
    "shares": ("stock", "price", "quote"),
    "google": ("search", "web", "internet"),
    "background": ("wallpaper", "desktop"),
    "standup": ("meeting", "calendar", "event"),
    "processor": ("cpu", "hardware"),
    "ram": ("memory", "hardware", "system"),
    "router": ("network", "wifi", "internet"),
    "modem": ("network", "wifi", "internet"),
    "dns": ("lookup", "resolve", "hostname"),
    "headphones": ("bluetooth", "audio", "device"),
    "earbuds": ("bluetooth", "audio", "device"),
}


_WORD_SYNONYMS_BY_STEM = {stem(key): values
                          for key, values in WORD_SYNONYMS.items()}


def _expand(tokens: set[str]) -> set[str]:
    """Query tokens plus their synonym tokens (all stemmed)."""
    out = set(tokens)
    for tok in list(tokens):
        for phrase in _WORD_SYNONYMS_BY_STEM.get(tok, ()):
            out |= _stemmed(phrase)
    return out


#: Per-tool synonym phrases (B6a): extra natural phrasing a tool
#: answers to, beyond its name + description. Data-driven — add
#: a row, the ranker and the local promotion scorer both see it.
TOOL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "take_screenshot": ("snap my screen", "capture the display", "show me my screen", "screen grab",
                        "screenshot the second monitor",
                        "screenshot another monitor",
                        "capture the external monitor",
                        "screenshot the other display",
                        "second monitor screenshot", 'snap my screen', 'picture of my screen'),
    "launch_application": ("open an app", "start a program", "run an application",
                           "open notepad", "open chrome", "open calculator",
                           "open spotify", "open discord", 'bring up an app', 'fire up an app'),
    "close_application": ("shut the app", "kill the program", "quit",
                          "close chrome", "shut down chrome",
                          "close the app", 'get rid of that window', 'shut that app',
                          "exit chrome", "exit the app",
                          "quit chrome", "quit the app"),
    "get_current_time_date": ("what time is it", "tell me the time", "current clock",
                              "what day is it", "what date is it",
                              "what day is it today", "what date is it today"),
    "world_clock": ("time in another city", "time zone",
                    "what time is it in", "time in tokyo",
                    "time in london", "time in new york"),
    "get_weather": ("weather tomorrow", "will it rain", "forecast today", "temperature outside",
                    "weather today", "weather outside", 'going to rain today', 'will it pour', 'rain today', 'weather and umbrella', 'need an umbrella'),
    "battery_info": ("how much battery is left", "battery is left", "how much charge", "battery level", "power left", 'juice left in the laptop', 'charge left', 'battery percentage'),
    "adjust_volume": ("louder", "quieter", "turn the sound up", "volume down", 'crank up the sound', 'hush the speakers', 'turn the sound down', 'mute everything'),
    "set_volume_level": ("set the loudness", "volume to a level"),
    "media_control": ("pause the music", "next song", "play pause",
                      "resume the music", "resume music",
                      "unpause the music", "resume playback", 'next track', 'skip track', 'previous track', 'hold the music', 'pause playback',
                      "stop the music", "stop music", "music off",
                      "pause music"),
    # v5.52 (item 4): starting music had NO tool before this.
    "play_music": ("play some focus music", "focus music", "play music", "play some music", "play a song",
                   "put on some music", "play some jazz",
                   "play despacito", "start music", 'put some music on', 'put on some tunes', 'play tunes'),
    # Phase 9b (2026-12-04): "play Minesweeper" must route to
    # play_game, not to play_music ("play" alone) or to the
    # parlour games — the ROUTE-01 precedent (a tool's own
    # capability phrases belong in its synonym row). "stop
    # playing" routes here too while a session runs; the stop
    # action is decided by the handler/typed hook, so the row
    # only ranks the tool, never starts anything by itself.
    "play_game": ("play minesweeper", "play a game of minesweeper",
                  "play minesweeper classic", "play a game on screen",
                  "play 2048", "play solitaire",
                  "play a game of solitaire",
                  "stop playing", "how's the game going"),
    # Phase 12 (Wave 3 load-bearing fix-up, 2026-12-05): "play
    # dino" must route to reflex_game, not to play_music ("play"
    # alone) or to play_game — the ROUTE-01 precedent (a tool's
    # own capability phrases belong in its synonym row).
    "reflex_game": ("play dino", "play the dino game",
                    "play chrome dino", "dino game"),
    # Phase 14c (Wave 3 load-bearing fix-up, 2026-12-05):
    # "call mum" must route to phone_link_call, not to the SIP
    # voice_agent — the ROUTE-01 precedent. The deterministic
    # voice matcher is the primary path; this row is the
    # model's fallback when it does not fire.
    "phone_link_call": ("call mum", "call on my phone",
                        "call someone on my phone",
                        "phone link call", 'ring mum up', 'call someone up', 'phone someone'),
    # 10c (Wave 3 load-bearing fix-up, 2026-12-05): "resume"
    # must route to the resume tools — the ROUTE-01 precedent.
    "resume_task": ("resume my task", "resume the task",
                    "pick up where I left off",
                    "continue the task that stopped"),
    "resume_goal": ("resume my goal", "resume the goal",
                    "continue the goal that stopped"),
    "list_interrupted": ("what was interrupted",
                         "what was I working on",
                         "what stopped", "show interrupted tasks"),
    # 10e (Wave 3 load-bearing fix-up, 2026-12-05): "lessons"
    # must route to the lesson tools — the ROUTE-01 precedent.
    "list_lessons": ("list lessons", "show my lessons",
                     "what have you learned",
                     "what lessons have you learned"),
    "forget_lesson": ("forget that lesson",
                      "forget the lesson about",
                      "unlearn that lesson"),
    "set_brightness": ("dim the screen", "brighter display", 'screen is too dark', 'screen too bright', 'darken the display',
                       "darker screen", "screen darker",
                       "dim screen"),
    "web_search": ("google this", "look it up online",
                   "search the internet", "book a table",
                   "restaurant booking", "reserve a table",
                   "search the web for", "compare hotels",
                   "hotels in"),
    "open_url": ("visit a website", "go to a page", "open a link", 'take me to the website', 'go to the website', "go to youtube", "open youtube", "go to a website"),
    "remember_user_fact": ("remember this", "don't forget", "save this fact", 'keep this in mind', 'remember for later'),
    "recall_memories": ("what do you remember", "what do you know about me", 'stored about me', 'what have you stored', 'got stored about me'),
    "set_reminder": ("remind me", "set an alarm for", 'wake me at', 'nudge me in', 'remind me in', 'nudge me', 'wake me', "remind me to call", "reminder to call"),
    "read_clipboard": ("what did i copy", "clipboard contents", 'what i copied', 'read the clipboard', 'clipboard contents'),
    "write_clipboard": ("copy this text", "put this on the clipboard", 'copy to the clipboard', 'copy this to the clipboard'),
    "translations": ("translate this text", "translate to hindi",
                     "translate into", "translation of this",
                     "translate this sentence", "translate hello",
                     "translate the text", "translate it to", 'translate this paragraph', 'translate a paragraph'),
    "window_control": ("move the window", "move this window",
                       "move window", "maximize", "minimize"),
    "get_active_window": ("what app is open", "current window",
                          "which app is in front",
                          "foreground app", "focused window"),
    "type_text": ("type this out", "write these words",
                  "keyboard input", "type text",
                  "type my address into this form",
                  "type into this form", "fill this form"),
    "press_hotkey": ("keyboard shortcut", "key combination"),
    "mouse_control": ("move the mouse", "click"),
    "get_system_info": ("computer specs", "how is my pc", "system status", 'how is the machine doing', 'machine status', 'pc health check', "is my pc healthy", "pc health"),
    # Audit fix Batch 2 (ROUTE-01): ocr_file and set_resolution
    # had no synonym rows, so their exact capability phrases
    # ("extract text from an image", "change display to …")
    # ranked below generic tools sharing one stem. Their own
    # descriptions state these capabilities verbatim.
    "ocr_file": ("extract text from an image", "read text from an image",
                 "ocr an image", "text in a photo", 'what does this image say', 'words out of this photo', 'read a photo'),
    "set_resolution": ("change the resolution", "display resolution",
                       "set display resolution", "screen resolution"),
    # v5.52 (item 8): her own settings live in chat now.
    "app_settings": ("change the theme", "change the color",
                     "change the colour", "change color",
                     "new theme", "change your voice",
                     "make your voice charon",
                     "switch to hindi", "change the orb",
                     "your settings", "vyuk settings"),
    "lock_screen": ("lock my pc", "secure the computer", 'secure my computer', 'lock up the pc'),
    "power_control": ("shutdown", "restart the computer", "turn off the pc", "reboot", 'power down the machine', 'give the pc a reboot', 'shut the machine down', 'put the pc to sleep', 'sleep the pc', 'pc to sleep'),
    "wifi_info": ("which wifi", "network details", "internet connection", 'which network', 'connected network', 'network am i on'),
    "get_todays_schedule": ("my day today", "meetings today", "agenda",
                            "what's my schedule today",
                            "my schedule today",
                            "show me my calendar",
                            "check my calendar",
                            "my calendar today", 'what does my day look like', 'my day look like'),
    # Round-3 fix Q6: the briefing tool owns the morning-briefing
    # ask ("give me my morning briefing", "what's on today") — the
    # bare schedule ask ("my day today") stays with
    # get_todays_schedule, so the two never fight over one phrase.
    "get_morning_briefing": ("morning briefing", "what's on today",
                            "my briefing today", "brief me"),
    "get_upcoming_events": ("what's coming up", "future meetings", 'next meeting when', 'how long until my next meeting', 'upcoming meetings'),
    # Stage 0 features batch 2 (Group E, 2026-11-22): the mail
    # and calendar actions — ROUTE-01 precedent, one row each.
    "find_free_slots": ("find a free slot", "when am I free",
                        "free time today", "find me time for a meeting", 'am i busy', 'when am i free'),
    "snooze_email": ("snooze this email", "remind me about this email",
                     "snooze that mail", "bring that email back later"),
    "cancel_calendar_event": ("cancel that meeting", "delete that event",
                              "cancel my meeting", "remove that event", 'drop the meeting', 'call off the meeting'),
    "reschedule_calendar_event": ("move that meeting", "reschedule that event",
                                  "push that meeting", "move my meeting"),
    # Stage 0 features batch 3 (Group F, 2026-11-22): the money
    # actions — ROUTE-01 precedent, one row each.
    "check_money_alerts": ("check my money alerts", "any money alerts",
                           "am I over budget", "what's renewing soon"),
    "portfolio_tracker": ("my portfolio", "what's my portfolio worth",
                          "my holdings", "what do I hold"),
    # Stage 0 features batch 4 (Group G, 2026-11-22): notes,
    # lists, goals and voice memos — ROUTE-01 precedent, one row
    # each.
    "notes": ("take a note", "show me my notes", "read my notes",
              "what did I note down", "note down", "jot down",
              "take notes", 'jot this down', 'jot it down',
              "note this down", "write a note", "write note",
              "new note"),
    "wishlist": ("my wishlist", "what's on my wishlist",
                 "add that to my wishlist"),
    "watchlist": ("my watchlist", "what should I watch",
                  "add that to my watchlist", "what have I watched"),
    "goal_tracker": ("my goals", "how is my goal going",
                     "track my goal", "what are my goals", 'my savings goals', 'how are my goals'),
    "voice_memos": ("my voice memos", "play my voice memo",
                    "what voice memos do I have", "play that memo"),
    "transcribe_audio": ("transcribe this audio", "transcribe the recording",
                         "transcribe my voice memo",
                         "transcribe this recording"),
    "transcribe_video": ("transcribe this video", "transcribe the video"),
    "get_unread_email": ("new mail", "unread messages",
                         "check my inbox", "my messages",
                         "new messages", "emailed me", "messages"),
    "get_email_triage": ("what needs a reply", "which emails need a reply",
                         "triage my inbox", "summarize my emails",
                         "summarise my inbox", "what's urgent in my mail", 'urgent emails', 'anything urgent in my inbox'),
    "save_email_draft": ("save an email draft", "save that as a draft",
                         "draft that email", "save a draft reply"),
    "search_email": ("find an email", "look through my mail"),
    "find_files": ("find my budget spreadsheet", "find the invoice", "in my files", "locate a file", "search my documents",
                   "find my document", "locate a document",
                   "find my resume", 'where did i save', 'find that file', 'locate my file', 'where did i save', 'where is my file'),
    "file_control": ("delete a file", "move a file", "rename",
                     "create a file", "make an app", 'bin the old files', 'tidy up files', 'delete old downloads', 'copy a file', 'copy the file', 'bin the files', "create a file called"),
    "quick_math": ("calculate", "what is the sum", "arithmetic",
                   "multiply", "square root", "divided by",
                   "add up numbers", "times", "plus", "minus"),
    # v5.52 (item 5): "search youtube for …" is a browser-driving
    # request (open the site, use its search) — web_search kept
    # outranking browser_control for it, which is how the model
    # ended up chaining open_url into a session-less search.
    "browser_control": ("control the browser", "web automation",
                        "search youtube", "search on youtube",
                        "search youtube for",
                        "open youtube and search for a video",
                        "watch a video on youtube", 'search youtube and play', 'play a youtube video'),
    "speak_text": ("say this aloud", "read this out", 'say that out loud', 'say this out loud', 'speak aloud', 'speak this aloud'),
    "create_plan": ("make a plan", "plan my day", "steps to"),
    "run_routine": ("run my routine", "do the routine",
                    "replay my routine", "replay a routine"),
    "list_routines": ("list my routines", "show my routines",
                      "what routines do i have"),
    "save_routine": ("save this routine", "save a routine",
                     "save my routine", "create a routine",
                     "make a routine"),
    # Round-3 fix #4 (T12): the plan runner — named distinctly
    # from run_routine so a plain "run my routine" still routes
    # to the planner's tool, and from create_plan so "make a
    # plan" still creates one instead of running it.
    "run_plan": ("run my plan", "run a plan"),
    # Field-check fix #32 (round-2 N5): the anticipation
    # routine runner — named distinctly from run_routine so a
    # plain "run my routine" still routes to the planner's
    # tool.
    "run_anticipation_routine": ("run my anticipation routine",
                                "run an anticipation routine"),
    # Fix #32 follow-up (2026-11-19): the three teach tools
    # had no synonym rows, so when fix #32 added
    # run_anticipation_routine (24 points for "teach me a
    # routine") the list/replay tools fell out of the top 8
    # for teach phrases — teach_list_sequences scored only
    # on its name (12) and teach_replay_sequence on name +
    # one description token (14). Same mechanism as the
    # ROUTE-01 precedent above (ocr_file / set_resolution):
    # a tool's own capability phrases belong in its synonym
    # row. "The routine I taught" is the list phrase and
    # "replay the routine I taught" the replay phrase; both
    # keep their generic rivals first — "list my routines"
    # still routes to list_routines (28 > 14) and "replay
    # my routine" still routes to run_routine. (Singular
    # "routine", not "routines": this stemmer maps the
    # plural to "routin" and the singular to "routine",
    # so the plural form would miss the singular query
    # token entirely — and would over-match "list my
    # routines" instead.)
    "teach_list_sequences": ("the routine I taught",
                            "show my taught sequences"),
    "teach_replay_sequence": ("replay the routine I taught",),
    # Tier 8 fix 0b: teach_record_sequence had NO synonym row,
    # so for its own canonical phrase "teach me a routine" it
    # scored only on its name (12) + description (4) = 16 and
    # ranked #10, outside the router's top 8 — while its two
    # sibling teach tools (list/replay) already had rows from
    # the fix #32 follow-up above. The row below lifts it to
    # 32 for that phrase (record-first, which is the intent:
    # teaching a routine means recording one). Guard rails
    # hold: "list my routines" still routes to list_routines
    # (the plural stem "routin" never matches the singular
    # "routine" in this row), "replay my routine" still
    # routes to run_routine (30 > ~8), and "remember how to
    # do this" shares no token with the row, so the deliberate
    # memory non-steal is untouched.
    "teach_record_sequence": ("teach me a routine",),
    "speed_test": ("how fast is my internet", "check connection speed", 'internet feels slow', 'internet is sluggish', 'connection speed test'),
    "public_ip": ("my ip address", "what is my ip"),
    "open_path": ("open this folder", "open the file",
                    "open my budget spreadsheet",
                    "open the spreadsheet", "open my spreadsheet"),
    "unit_convert": ("convert units", "how many in", 'exchange rate', 'currency conversion', 'how many rupees is', 'dollars to rupees'),
    "date_calculator": ("days between dates", "date difference",
                        "how many days until", "days until",
                        "days from today", 'days till', 'days until my birthday'),
    "get_crypto_price": ("bitcoin price", "crypto cost"),
    "get_stock_quote": ("share price", "stock cost", "market quote"),
    "home_control": ("turn off the lights", "turn on the lights",
                     "switch off the bedroom lights",
                     "switch on the bedroom lights",
                     "bedroom lights off", "smart lights",
                     "turn the lamp off", "turn the lamp on"),
    "create_art": ("draw me a picture", "draw a picture",
                   "draw something", "make a drawing",
                   "create artwork", "paint a picture",
                   "generate art", 'sketch a picture', 'sketch me', 'draw me', 'sketch', 'sketch a cat'),
    "compose_song": ("compose a song", "write a song",
                     "make a song", "create a song",
                     "compose music", "compose a tune", 'write a tune', 'little tune', 'make up a song'),
    "create_shortcut": ("put a shortcut on the desktop",
                        "add a shortcut", "desktop shortcut",
                        "make a shortcut", "create a shortcut"),
    "social_send": ("send a whatsapp message",
                    "whatsapp message", "message on whatsapp",
                    "send whatsapp", "whatsapp chat",
                    "whatsapp him", "whatsapp her",
                    "whatsapp someone", 'whatsapp', 'shoot a whatsapp',
                    "send a text", "text message", "direct message",
                    "dm someone", "message someone", "text someone",
                    "text him", "text her", "text them",
                    "text", "dm"),
    "send_email": ("reply to that email", "reply to an email",
                   "send a reply", "answer that email",
                   "email reply", 'send an email', 'email to', 'fire off an email', 'write an email to', 'email', 'email someone',
                   "mail someone", "mail him", "mail her",
                   "mail them", "send mail", "send a mail",
                   "mail"),
    "write_file": ("write a python script", "write code",
                   "create a script", "write a program",
                   "write a script", "python script file",
                   "make an app", "build an app", "create an app",
                   "make a game", "build a game", "create a game",
                   "make a program", "build a program",
                   "make a small game"),
    "create_calendar_event": ("schedule a meeting",
                              "add a meeting",
                              "add a meeting to my calendar",
                              "book a meeting",
                              "set up a meeting",
                              "create a calendar event",
                              "add an event to my calendar",
                              "schedule an appointment",
                              "make an appointment",
                              "book an appointment"),
    "write_spreadsheet": ("create a spreadsheet",
                          "make a spreadsheet",
                          "excel spreadsheet",
                          "spreadsheet file", "xlsx file",
                          "monthly budget in excel",
                          "build a spreadsheet"),
    "expense_log": ("track expenses", "log an expense",
                    "how much have i spent", "spending this month",
                    "expense total", "my expenses", 'what have i been spending', 'my spending'),
    "security_status": ("is my pc secure", "security posture",
                        "antivirus status", "defender status",
                        "am i protected", "firewall status", 'security check', 'is this machine protected', 'am i protected', 'run a security check'),
    "recent_files": ("recent files", "recently opened files",
                     "my downloads", "files i opened recently",
                     "downloads", "show downloads",
                     "downloads folder"),
    "whats_pending": ("what is pending", "what should i do next",
                      "anything waiting", "pending items",
                      "waiting reminders"),
    "backup_files": ("back up my files", "back up my documents",
                     "backup my files", "make a backup", 'back up my photos', 'back up my documents', 'backup my photos'),
    "browser_read": ("read the current page", "read this page",
                     "what does this page say", "page text"),
    "countdown": ("count down", "countdown timer",
                  "count down from"),
    "folder_size": ("how big is this folder", "folder size",
                    "size of my downloads folder",
                    "space this folder takes"),
    "find_duplicates": ("duplicate files", "find duplicates",
                        "duplicated files", 'copies of the same file', 'same file twice', 'duplicate copies'),
    "download_file": ("download the report", "download a file",
                      "download that file", 'fetch that file', 'fetch a file from a link', 'grab that download'),
    "ask_my_notes": ("search my notes", "what do my notes say",
                     "find in my notes", "ask my notes", 'search my notes for', 'in my notes'),
    "cancel_timer": ("stop the timer", "cancel the alarm",
                     "cancel my reminder"),
    "stopwatch": ("start a stopwatch", "time this",
                  "stopwatch lap", 'start timing', 'time this for me'),
    "pomodoro": ("pomodoro session", "focus rounds",
                 "pomodoro timer"),
    "random_choice": ("flip a coin", "pick at random",
                      "choose randomly", 'toss a coin', 'throw the dice'),
    "clean_temp_files": ("clean up", "clean my pc",
                         "temp files", "junk files",
                         "clear temp", 'clean up the pc', 'junk cleanup'),
    "search_file_contents": ("files containing",
                             "search inside files",
                             "search file contents",
                             "grep my files", 'files containing the word', 'containing invoice'),
    "use_toolbox": ("find a tool",),
    'merge_pdfs': ('merge pdfs', 'combine pdfs', 'join pdf files', 'stitch pdfs together'),
    'split_pdf': ('split a pdf', 'break a pdf apart', 'separate pdf pages'),
    'resize_image': ('make an image smaller', 'shrink an image', 'image dimensions'),
    'compress_image': ('compress a photo', 'squeeze a photo', 'reduce image size'),
    'convert_image': ('convert an image', 'image to png', 'photo to png', 'change image format'),
    'crop_image': ('crop a photo', 'crop an image'),
    'zip_control': ('zip a folder', 'archive a folder', 'compress a folder', 'unzip a file'),
    'print_file': ('print a document', 'print this file', 'send to the printer'),
    'print_this': ('print this page', 'print what is open'),
    'scan_page': ('scan a document', 'scan this page', 'scanner'),
    'forget_fact': ('forget that fact', 'forget a fact about', 'delete that memory'),
    'clear_clipboard': ('clear the clipboard', 'wipe the clipboard', 'empty the clipboard'),
    'empty_recycle_bin': ('empty the recycle bin', 'empty the trash'),
    'set_wallpaper': ('change the wallpaper', 'set a wallpaper', 'backdrop picture'),
    'make_wallpaper': ('make a wallpaper', 'generate a wallpaper'),
    'toggle_dark_mode': ('dark mode', 'switch to dark', 'light mode', 'light theme', 'dark theme', 'turn on the light theme'),
    'keep_awake': ('keep the pc awake', 'stop the screen sleeping', 'prevent sleep'),
    'set_focus_assist': ('focus assist', 'silence notifications', 'do not disturb'),
    'read_selection_aloud': ('read the selection aloud', 'read selected text'),
    'generate_password': ('generate a password', 'make a strong password', 'new password'),
    'grocery_list': ('grocery list', 'groceries list'),
    'shopping_list': (('shopping list',)),
    'savings_goal': ('savings goal', 'saving up for'),
    'top_processes': ('top processes', 'hogging the cpu', 'eating cpu', 'using the most cpu'),
    'network_quality': ('network quality', 'internet feels slow', 'connection quality'),
    'largest_files': ('largest files', 'biggest files on disk', 'largest files and', 'biggest files first'),
    'disk_health': ('disk health', 'drive health', 'smart status'),
    'drive_info': ('free space on drive', 'disk space', 'storage space left'),
    'list_installed_apps': ('installed apps', 'list programs installed'),
    'uninstall_app': ('uninstall an app', 'remove a program'),
    'list_app_updates': ('app updates', 'updates for my apps'),
    'list_startup_programs': ('startup programs', 'starts with windows', 'autostart programs', 'starts automatically', 'start automatically with windows'),
    'set_startup_program': ('disable startup program', 'enable startup program'),
    'service_control': ('windows service', 'restart a service', 'stop a service'),
    'list_services': ('list services', 'windows services'),
    'env_var': ('environment variables', 'env variables'),
    'registry_read': ('registry key', 'read the registry'),
    'create_restore_point': ('create a restore point', 'system restore point'),
    'list_restore_points': (('list restore points',)),
    'windows_update_status': ('windows update status', 'windows updates pending'),
    'power_requests': ('keeping the pc awake', 'preventing sleep', 'power requests', 'keeping my pc awake', 'what keeps the pc awake'),
    'hibernate_setting': ('hibernate setting', 'enable hibernate', 'disable hibernate'),
    'fast_startup_control': (('fast startup',)),
    'list_users': ('user accounts', 'list users on this pc'),
    'list_fonts': ('installed fonts', 'list fonts'),
    'hardware_info': ('hardware specs', 'computer hardware'),
    'gpu_info': ('graphics card', 'gpu model', 'what gpu'),
    'list_drivers': ('device drivers', 'driver list'),
    'set_screen_timeout': ('screen timeout', 'display turns off after'),
    'set_refresh_rate': ('refresh rate', 'hz display'),
    'set_screen_rotation': ('rotate the display', 'screen rotation', 'portrait display'),
    'window_always_on_top': ('always on top window', 'pin window on top'),
    'window_opacity': ('window transparency', 'transparent window', 'window opacity'),
    'tile_windows': ('tile windows', 'windows side by side'),
    'move_window_to_monitor': ('window to another monitor', 'move window to monitor'),
    'save_window_layout': (('save window layout',)),
    'restore_window_layout': (('restore window layout',)),
    'add_bookmark': ('add a bookmark', 'bookmark this page'),
    'browser_bookmarks': ('browser bookmarks', 'my bookmarks'),
    'browser_history': ('browser history', 'browsing history'),
    'extract_article': ('extract the article', 'article text from page'),
    'read_page_aloud': ('read the page aloud', 'read this webpage aloud'),
    'link_unshorten': ('unshorten a link', 'expand a short link', 'where does this link go'),
    'sniff_link': ('is this link safe', 'check a link', 'suspicious link'),
    'ip_geolocate': ('where is this ip', 'ip location', 'locate an ip address'),
    'wayback_lookup': ('archived version of a page', 'wayback machine', 'old version of this page'),
    'summarise_youtube_video': ('summarise a youtube video', 'youtube video summary'),
    'website_status': ('is this website up', 'website down check', 'site status'),
    'ssl_cert_info': ('ssl certificate', 'certificate expiry', 'https certificate'),
    'ping_host': ('ping a host', 'ping a server'),
    'dns_flush': ('flush dns', 'clear dns cache'),
    'dns_lookup': ('dns lookup', 'resolve a hostname'),
    'ip_renew': ('renew ip address', 'release and renew ip'),
    'find_process_on_port': ('process using a port', 'what is on port', 'port in use'),
    'list_local_devices': ('devices on my network', 'network devices', 'lan devices'),
    'scan_wifi_networks': ('scan wifi networks', 'available wifi networks', 'nearby wifi'),
    'connect_wifi': ('connect to wifi', 'join a wifi network'),
    'forget_wifi': ('forget a wifi network', 'remove saved wifi'),
    'saved_wifi_networks': ('saved wifi networks', 'wifi passwords'),
    'bluetooth_devices': ('bluetooth devices', 'paired bluetooth'),
    'eject_drive': ('eject a drive', 'safely remove usb'),
    'safe_eject_all': (('eject all drives',)),
    'base64_codec': ('base64 encode', 'base64 decode', 'encode base64'),
    'case_convert': ('uppercase text', 'lowercase text', 'title case', 'uppercase', 'make uppercase', 'all caps'),
    'text_stats': ('word count', 'count words', 'character count'),
    'password_strength': ('password strength', 'how strong is this password'),
    'uuid_generate': ('generate a uuid', 'new uuid'),
    'generate_uuid': ('generate uuid', 'random uuid'),
    'cron_explain': ('cron expression', 'explain cron'),
    'regex_test': ('test a regex', 'regular expression test'),
    'base_convert': ('decimal to hex', 'binary conversion', 'hex to decimal'),
    'roman_convert': ('roman numerals', 'to roman numerals'),
    'ip_subnet_calc': ('subnet calculator', 'ip subnet range'),
    'nato_spell': ('nato alphabet', 'spell in nato'),
    'morse_translate': ('morse code', 'translate to morse'),
    'split_bill': ('split the bill', 'share the bill'),
    'tip_and_tax': ('tip calculator', 'calculate a tip'),
    'bmi_calculator': ('body mass index', 'my bmi'),
    'compound_interest': (('compound interest',)),
    'loan_payment': ('loan payment', 'monthly loan repayment', 'emi calculator'),
    'loan_calculator': ('loan calculator', 'home loan calculation'),
    'rent_split': ('split the rent', 'rent share each'),
    'sunrise_sunset': ('sunrise time', 'sunset time', 'when does the sun rise'),
    'moon_phase': ('moon phase', 'phase of the moon'),
    'distance_between': ('distance between cities', 'how far is', 'distance from to'),
    'speed_distance_time': ('speed distance time', 'how long to drive'),
    'journey_time': ('journey time', 'travel time by road'),
    'timezone_convert': ('convert time zones', 'time difference between', 'ist to london time'),
    'oven_temp_convert': ('oven temperature conversion', 'bake at what temperature', 'fahrenheit to celsius oven'),
    'recipe_scale': ('scale a recipe', 'recipe for more people'),
    'spice_substitute': ('substitute ingredient', 'what can i substitute'),
    'cooking_time_per_weight': ('cooking time', 'how long to cook', 'boil rice how long'),
    'egg_timer_math': ('boil an egg how long', 'egg boiling time'),
    'ring_my_phone': ('ring my phone', 'make my phone ring'),
    'find_my_phone': ('find my phone', 'lost my phone'),
    'list_timers': ('list my timers', 'list my reminders', 'my active timers'),
    'ask_about_file': ('ask about a file', 'questions about this document', 'ask my files', 'summarise the report', 'what does the contract say'),
    'read_pdf_text': ('read a pdf', 'text from a pdf', 'pdf contents'),
    'summarise_text': ('summarise this text', 'summarize an article'),
    'webcam_snapshot': ('webcam photo', 'take a photo with the camera', 'camera snapshot'),
    'battery_health': ('battery health', 'battery wear', 'charge cycles'),
    'ocr_screen': ('read text on screen', 'screen text recognition', 'text on my screen', 'read the screen text'),
    'focus_session': ('focus session', 'focus mode timer'),
    'get_news_headlines': ('news headlines', 'what is happening in the world', 'latest news'),
    'record_audio': ('record my voice', 'record audio', 'audio recording'),
    'voice_note': ('voice note', 'record a voice note'),
    'set_timer': ('set a timer', 'timer for', 'wake me at'),
    'download_email_attachment': ('download the attachment', 'email attachment download'),
    'screenshot_to_text_note': ('screenshot to text', 'text in this screenshot'),
    'coin_decision': ('toss a coin', 'flip for it'),
    'roll_dice': ('throw the dice', 'roll the dice'),
    'dice_roller_plus': ('throw dice',),
    'click_text': ('click the settings button', 'click the button',
                   'click on the button', 'click that button'),
    'ask_screen': ('what is on my screen', "what's on my screen",
                   'what does this error message say',
                   'read my screen', 'what does my screen say'),
    'run_command': ('run the tests', 'run the tests in my project',
                    'run a command', 'run this command'),
    'what_can_i_say': ('what can i say', 'what can you do',
                       'what can i ask', 'how do i use vyuk',
                       'show me what you can do'),
    'give_feedback': ('that was wrong', 'that answer was wrong',
                      'report a problem', 'give feedback',
                      'send feedback'),
    'fix_failing_test': ('fix the failing test', 'fix the bug in my project'),
}


_EXTRA_TOOL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "home_control": ("turn the fan on", "fan on", "fan off",
                     "dim the lights", "hallway lights",
                     "front door locked", "door locked",
                     "set the thermostat", "thermostat to",
                     "living room fan", "turn on the fan"),
    "file_control": ("move the folder", "move a folder",
                     "move the invoices folder", "new folder",
                     "make a folder", "create a folder"),
    "quick_math": ("percent of", "percentage of"),
    "media_control": ("pause the video", "pause video",
                      "resume the video"),
    "adjust_volume": ("turn it up", "turn it down",
                      "a little louder", "a little quieter"),
    "get_upcoming_events": ("on my calendar tomorrow",
                            "calendar tomorrow",
                            "what is on my calendar"),
    "cancel_calendar_event": ("cancel the standup",
                              "cancel tomorrows standup",
                              "cancel the meeting tomorrow"),
    "translations": ("translate into japanese",
                     "how do you say", "say goodbye in",
                     "translate thank you"),
    "get_weather": ("need a jacket", "jacket today",
                    "need an umbrella today"),
    "search_email": ("check my email for", "emails from",
                     "email from", "search my inbox for"),
    "network_control": ("restart the router", "reboot the router",
                        "restart the modem"),
    "get_system_info": ("how much ram", "ram do i have",
                        "memory usage"),
    "hardware_info": ("what processor", "processor in this",
                      "cpu model", "how much ram is installed"),
    "set_startup_program": ("starting with windows",
                            "stop starting with windows",
                            "start with windows"),
    "wifi_info": ("local ip address", "ip address on the local",
                  "local network address"),
    "dns_lookup": ("look up the dns", "dns for"),
    "website_status": ("is this site down", "site down",
                       "website down", "is it down"),
    "search_file_contents": ("search my documents for",
                             "documents containing",
                             "search documents for the word"),
    "set_wallpaper": ("desktop background",
                      "change the background"),
    "process_control": ("kill the process", "kill process",
                        "terminate the process"),
    "window_control": ("minimise this window",
                       "maximise the window",
                       "minimize this window",
                       "maximize the window"),
    "virtual_desktop": ("second desktop", "switch desktop",
                        "other desktop"),
    "press_hotkey": ("press ctrl", "press control",
                     "press alt", "press the keys"),
    "read_clipboard": ("what is on my clipboard",
                       "on the clipboard"),
    "get_stock_quote": ("shares doing", "how are shares",
                        "share prices today"),
    "web_search": ("google the", "google what", "google how"),
    "launch_application": ("open task manager",
                           "open the task manager",
                           "open firefox", "task manager"),
    "recall_memories": ("what is my dentists name",
                        "what do you know about my"),
    "power_control": ("restart the pc", "restart pc",
                      "restart the computer"),
    "write_file": ("create a presentation",
                   "presentation about", "make a presentation"),
}
for _tool_name, _phrases in _EXTRA_TOOL_SYNONYMS.items():
    TOOL_SYNONYMS[_tool_name] = tuple(
        dict.fromkeys(TOOL_SYNONYMS.get(_tool_name, ()) + _phrases))


def tool_search_text(decl: dict) -> str:
    if not isinstance(decl, dict):
        return ""
    name = decl.get("name", "")
    if not isinstance(name, str):
        name = ""
    description = decl.get("description", "")
    if not isinstance(description, str):
        description = ""
    parts = [name.replace("_", " "), description]
    parts.extend(TOOL_SYNONYMS.get(name, ()))
    return " ".join(part for part in parts if part)


_KEYWORD_TOKEN_CACHE: dict = {}


def _registry_cache_key(registry: Any):
    generation = getattr(registry, "generation", None)
    tools_map = getattr(registry, "_tools", None)
    if isinstance(generation, int) and isinstance(tools_map, dict):
        return (id(registry), generation, len(tools_map),
                hash(tuple(
                    (name if isinstance(name, str) else "",
                     entry.get("description", "")
                     if isinstance(entry, dict)
                     and isinstance(
                         entry.get("description", ""), str)
                     else "")
                    for name, entry in tools_map.items())))
    return None


def _keyword_token_sets(registry: Any):
    cache_key = _registry_cache_key(registry)
    cached = _KEYWORD_TOKEN_CACHE.get("entry")
    if cache_key is not None and cached is not None \
            and cached[0] == cache_key and cached[2] is registry:
        return cached[1]
    try:
        raw_decls = registry.get_declarations()
    except Exception:
        return ((), {}, {}, {}, {})
    if not isinstance(raw_decls, (list, tuple)):
        return ((), {}, {}, {}, {})
    decls = [
        decl for decl in raw_decls
        if isinstance(decl, dict)
        and isinstance(decl.get("name"), str)
        and decl["name"].strip()]
    if cache_key is None:
        cache_key = hash(tuple(
            (d["name"],
             d.get("description", "")
             if isinstance(d.get("description", ""), str)
             else "")
            for d in decls))
        if cached is not None and cached[0] == cache_key \
                and cached[2] is registry:
            return cached[1]
    rows = []
    for decl in decls:
        name = decl["name"]
        if name == "use_toolbox":
            continue
        syn_text = " ".join(TOOL_SYNONYMS.get(name, ()))
        name_stems = frozenset(
            _stemmed(name.replace("_", " ")) - STOPWORD_STEMS)
        syn_phrases = tuple(
            frozenset(query_stems(phrase))
            for phrase in TOOL_SYNONYMS.get(name, ())
            if query_stems(phrase)
            and (len(query_stems(phrase)) >= 2
                 or len(_tokens(phrase)) == 1
                 or (phrase.split()[:1]
                     and phrase.split()[0].lower()
                     in ("what", "how", "when", "where", "who")
                     and not query_stems(phrase) <= name_stems)))
        rows.append((
            name,
            name_stems,
            frozenset(_stemmed(syn_text) - STOPWORD_STEMS)
            if syn_text else frozenset(),
            frozenset(_stemmed(
                decl.get("description", "")
                if isinstance(decl.get("description", ""), str)
                else "") - STOPWORD_STEMS),
            syn_phrases,
            frozenset(" ".join(dict.fromkeys(_ordered_tokens(phrase)))
                      for phrase in TOOL_SYNONYMS.get(name, ())),
        ))
    rows = tuple(rows)
    import math as _math
    from collections import Counter as _Counter

    document_frequency = _Counter()
    for _name, name_stems, syn_stems, desc_stems, _phrases, _exact \
            in rows:
        for stem in name_stems | syn_stems | desc_stems:
            document_frequency[stem] += 1
    total = len(rows)
    denominator = _math.log(1 + total / 2) or 1.0
    weights = {
        stem: 0.3 + 0.7 * _math.log(
            1 + total / (1 + count)) / denominator
        for stem, count in document_frequency.items()}
    stem_index: dict[str, list[int]] = {}
    exact_index: dict[str, list[int]] = {}
    name_to_row: dict[str, int] = {}
    for position, row in enumerate(rows):
        name_to_row[row[0]] = position
        stems = set(row[1]) | set(row[2]) | set(row[3])
        for phrase in row[4]:
            stems |= phrase
        for stem in stems:
            stem_index.setdefault(stem, []).append(position)
        for phrase in row[5]:
            exact_index.setdefault(phrase, []).append(position)
    entry = (rows, weights, stem_index, exact_index, name_to_row)
    _KEYWORD_TOKEN_CACHE["entry"] = (cache_key, entry, registry)
    return entry


_SPAN_STOP = frozenset({
    "instead", "just", "only", "but", "and", "then", "for",
    "with", "without",
})
_NEGATORS = frozenset({
    "not", "never", "dont", "doesnt", "didnt", "wont",
    "isnt", "arent",
})
_NEGATION_FILLER = frozenset({
    "ever", "really", "actually", "simply", "under",
    "circumstances", "point", "life", "whatsoever",
    "anymore", "all", "now",
})
_REFUSAL_VERBS = frozenset({"skip", "avoid", "forget"})
_POLARITY_EXCLUDE = frozenset({
    "instead", "don", "t", "without", "rather", "anything",
    "everything", "ever", "whatsoever", "anymore",
    "circumstances", "really", "actually", "simply",
})
_MERGED_TOKENS = {("whats", "app"): "whatsapp",
                  ("e", "mail"): "email"}


def _token_stream(query: str):
    if not isinstance(query, str):
        return [], set(), set(), set()
    tokens: list[str] = []
    boundaries: set[int] = set()
    hard_boundaries: set[int] = set()
    trailing_candidates: set[int] = set()
    previous_end = 0
    for match in _TOKEN.finditer(query.lower()):
        word = match.group()
        between = query[previous_end:match.start()]
        previous_end = match.end()
        merged = _MERGED_TOKENS.get(
            (tokens[-1], word)) if tokens else None
        if merged and between.strip() in ("", "-"):
            tokens[-1] = merged
            continue
        if tokens and any(ch in between for ch in ",;:!?.\n"):
            boundaries.add(len(tokens))
            if any(ch in between for ch in ",!?.\n"):
                hard_boundaries.add(len(tokens))
            if word in ("no", "not", "never") and (
                    any(ch in between for ch in "?.")
                    or "," in between):
                trailing_candidates.add(len(tokens))
        tokens.append(word)
    trailing = {pos for pos in trailing_candidates
                if pos == len(tokens) - 1
                or pos + 1 in boundaries}
    return tokens, boundaries, hard_boundaries, trailing


def _ordered_tokens(query: str) -> list[str]:
    return _token_stream(query)[0]


def _clause_boundaries(query: str) -> set[int]:
    return _token_stream(query)[1]


def _later_clause(tokens, boundaries, index) -> bool:
    for boundary in boundaries:
        if boundary > index + 1 and any(
                word not in QUERY_STOPWORDS
                for word in tokens[boundary:]):
            return True
    return False


def _negated_indices(tokens: list[str],
                     boundaries: frozenset | set = frozenset(),
                     hard_boundaries: frozenset | set = frozenset(),
                     trailing: frozenset | set = frozenset()) -> set[int]:
    negated: set[int] = set()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if index in trailing:
            negated.add(index)
            clause_start = 0
            for boundary in boundaries:
                if boundary < index:
                    clause_start = max(clause_start, boundary)
            taken = 0
            cursor = index - 1
            while cursor >= clause_start and taken < 4:
                if tokens[cursor] not in QUERY_STOPWORDS:
                    negated.add(cursor)
                    taken += 1
                cursor -= 1
            index += 1
            continue
        span = 0
        start = index + 1
        following = tokens[start] if start < len(tokens) else ""
        after = tokens[start + 1] if start + 1 < len(tokens) else ""
        if token == "instead" and following == "of":
            span = 2
            start += 1
        elif token == "rather" and following == "than":
            span = 2
            start += 1
        elif token in ("anything", "everything") \
                and following == "but":
            span = 2
            start += 1
        elif token == "without":
            if following == "doubt" or (
                    following == "a" and after == "doubt"):
                span = 0
            else:
                span = 2
        elif token == "no":
            if following not in ("doubt", "problem", "worries"):
                span = 2
        elif token == "not" and following == "only":
            span = 0
        elif token in _NEGATORS or (
                token in ("don", "doesn", "didn", "won",
                          "isn", "aren")
                and following == "t"):
            if following not in ("worry", "worried"):
                span = 2
            if token in ("don", "doesn", "didn", "won",
                         "isn", "aren"):
                start += 1
        elif token in _REFUSAL_VERBS and (
                index in boundaries
                or (index > 0 and tokens[index - 1] in (
                    "and", "then", "but"))
                or _later_clause(tokens, boundaries, index)):
            span = 2
        if not span or start in hard_boundaries:
            index += 1
            continue
        taken = 0
        cursor = start
        while cursor < len(tokens) and taken < span:
            if taken and cursor in boundaries:
                break
            word = tokens[cursor]
            if word in _SPAN_STOP:
                break
            if not taken and word in _NEGATION_FILLER:
                cursor += 1
                continue
            if word not in QUERY_STOPWORDS:
                negated.add(cursor)
                taken += 1
            cursor += 1
        index = max(cursor, index + 1)
    return negated


def _query_polarity(query: str):
    tokens, boundaries, hard, trailing = _token_stream(query)
    negated = _negated_indices(tokens, boundaries, hard, trailing)
    positive = {stem(word) for pos, word in enumerate(tokens)
                if pos not in negated
                and word not in QUERY_STOPWORDS
                and word not in _NEGATORS
                and word not in _POLARITY_EXCLUDE}
    refused = {stem(tokens[pos]) for pos in negated} - positive
    first_clause: set[str] = set()
    for pos, word in enumerate(tokens):
        if word in ("and", "then") and pos > 0:
            rest = [w for w in tokens[pos + 1:]
                    if w not in QUERY_STOPWORDS]
            if len(first_clause) >= 2 and len(rest) >= 2:
                break
            first_clause = set()
            continue
        if pos not in negated and word not in QUERY_STOPWORDS \
                and word not in _NEGATORS \
                and word not in _POLARITY_EXCLUDE:
            first_clause.add(stem(word))
    else:
        first_clause = set()
    return positive, refused, first_clause


def _positive_words(query: str) -> set[str]:
    tokens, boundaries, hard, trailing = _token_stream(query)
    negated = _negated_indices(tokens, boundaries, hard, trailing)
    return {word for pos, word in enumerate(tokens)
            if pos not in negated}


def _clause_initial_words(query: str) -> set[str]:
    tokens, boundaries, hard, trailing = _token_stream(query)
    negated = _negated_indices(tokens, boundaries, hard, trailing)
    starts = {0} | set(boundaries)
    starts.update(pos + 1 for pos, word in enumerate(tokens)
                  if word in ("and", "then", "but"))
    words: set[str] = set()
    for start in starts:
        cursor = start
        while cursor < len(tokens) and tokens[cursor] in (
                "please", "also", "then", "only", "not",
                "never"):
            cursor += 1
        if cursor >= len(tokens) or cursor in negated:
            continue
        word = tokens[cursor]
        if word in QUERY_STOPWORDS:
            continue
        words.add(word)
        if word == "send":
            for nxt in tokens[cursor + 1:cursor + 4]:
                if nxt in ("email", "mail", "whatsapp"):
                    if cursor + 1 + tokens[
                            cursor + 1:cursor + 4].index(
                                nxt) not in negated:
                        words.add(nxt)
                    break
                if nxt not in QUERY_STOPWORDS:
                    break
    return words


def keyword_scores(registry: Any, query: str) -> dict[str, float]:
    """B6(a) scores for every tool with a non-zero score:
    stemmed token overlap with stopwords dropped. Exact
    tool-name match wins outright; a typed token weighs name
    12, synonym-phrase 8, description 2, and a token that
    only arrived through WORD_SYNONYMS expansion weighs half
    (6/4/1), matching skill_search: the expansion is a guess
    and must never outrank the word the user typed. Each
    stem is scaled by an inverse-document-frequency weight
    (0.3 floor) so a discriminative word outranks a generic
    one shared by many tools. Negated words never score
    positively, and the first clause of a compound request
    scores double because it is the first step."""
    q_raw = _tokens(query)
    if not q_raw:
        return {}
    ordered = list(dict.fromkeys(_ordered_tokens(query)))
    exact_phrase = " ".join(ordered)
    core, refused, first_clause = _query_polarity(query)
    exact_name = query.strip().lower() if isinstance(query, str) else ""
    if not core and not exact_name:
        return {}
    expanded = (_expand(core) - core - refused) - STOPWORD_STEMS
    # Audit fix Batch 2 (ROUTE-01): the negative-pair table
    # (below) fires BEFORE scoring, so a known confusable
    # tool is pushed to the bottom of this ranking instead of
    # winning it on a shared stem ("convert" must not hand
    # document conversion to unit_convert). An exact-name
    # query is exempt: naming a tool is intent, not confusion.
    forbidden, _reasons = _negative_forbidden(query)
    initial = _clause_initial_words(query)
    rows, weights, stem_index, exact_index, name_to_row = \
        _keyword_token_sets(registry)

    def weighted(query_stems, row_stems) -> float:
        return sum(weights.get(stem, 1.0)
                   for stem in sorted(query_stems)
                   if stem in row_stems)

    candidates: set[int] = set()
    for stem in core | expanded | first_clause | refused:
        candidates.update(stem_index.get(stem, ()))
    candidates.update(exact_index.get(exact_phrase, ()))
    if exact_name in name_to_row:
        candidates.add(name_to_row[exact_name])
    for name in forbidden:
        if name in name_to_row:
            candidates.add(name_to_row[name])

    scores: dict[str, float] = {}
    for position in sorted(candidates):
        name, name_stems, syn_stems, desc_stems, syn_phrases, \
            exact_phrases = rows[position]
        score = 0.0
        if exact_name == name:
            score += 100
        score += 12 * weighted(core, name_stems)
        score += 6 * weighted(expanded, name_stems)
        if syn_stems:
            score += 8 * weighted(core, syn_stems)
            score += 4 * weighted(expanded, syn_stems)
            matched = sum(1 for phrase in syn_phrases
                          if phrase <= core)
            score += 8 * min(matched, 2)
            if exact_phrase in exact_phrases:
                score += 12
        score += 2 * weighted(core, desc_stems)
        score += weighted(expanded, desc_stems)
        if first_clause:
            score += 12 * weighted(first_clause, name_stems)
            score += 8 * weighted(first_clause, syn_stems)
            score += 2 * weighted(first_clause, desc_stems)
        if refused:
            penalty_stems = refused - (_expand(core) - core) \
                - {"her", "him", "them", "he", "she"}
            score -= 12 * len(
                penalty_stems & (name_stems | syn_stems))
            if exact_name != name and name_stems \
                    and name_stems <= refused:
                score = min(score, -1.0)
        if name in forbidden and exact_name != name:
            score -= NEGATIVE_PAIR_PENALTY
        if name == "social_send" and initial & {"text", "dm"}:
            score += 6
        if score:
            scores[name] = score
    return scores


#: The resident core set: the tools a routed session loads
#: directly (the same set the local brain leads with). The
#: canonical list lives HERE, in this dependency-light
#: module, because the router must never be hostage to the
#: local brain's import chain — v5.33's first live proof
#: found sessions silently unrouting when local_client's
#: numpy import failed in a minimal environment.
#: core/voice/local_client.py imports this tuple as its own
#: CORE_TOOL_PRIORITY, so there is still exactly one list.
CORE_TOOL_PRIORITY: tuple[str, ...] = (
    "get_current_time_date", "world_clock", "get_weather",
    "battery_info", "adjust_volume", "set_volume_level",
    "media_control", "set_brightness", "take_screenshot",
    "launch_application", "close_application", "web_search",
    "open_url", "remember_user_fact", "recall_memories",
    "recall_day", "remember_today", "set_reminder",
    "read_clipboard", "write_clipboard", "window_control",
    "get_active_window", "type_text", "press_hotkey",
    "mouse_control", "get_system_info", "app_settings", "lock_screen",
    "power_control", "network_control", "wifi_info",
    "get_todays_schedule", "get_morning_briefing", "get_upcoming_events",
    # Stage 0 features batch 2 (Group E): find_free_slots is a
    # read, so it joins the assistant profile — the effectful
    # three (snooze/cancel/reschedule) do not, the
    # send_email/create_calendar_event precedent.
    "find_free_slots",
    "get_unread_email",
    "get_email_triage",  # Phase 14 (14a): triage is a read, so it joins the assistant profile — save_email_draft does not (effectful, the send_email precedent)
    "search_email", "find_files", "file_control", "quick_math",
    "browser_control", "browser_read", "browser_click",
    "browser_type", "speak_text", "create_plan", "list_plans",
    "run_routine", "run_anticipation_routine", "run_plan", "list_routines", "keep_awake", "set_focus_assist",
    "get_activity_log", "date_calculator", "unit_convert", "speed_test",
    "public_ip", "notify_user", "open_path", "focus_session",
)


def core_tool_names() -> tuple[str, ...]:
    """The resident set (see CORE_TOOL_PRIORITY above)."""
    return CORE_TOOL_PRIORITY


def valid_rank_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        return 8
    return max(0, limit)


def rank_tools_keyword(registry: Any, query: str, limit: int = 8) -> list[str]:
    """B6(a)-only ranking: stemmed, synonym-expanded token
    overlap. Deterministic; ties keep registry order.
    Non-positive scores never rank: a negative-pair-forbidden
    tool is pushed below zero precisely so it cannot be
    offered as a match."""
    scores = {n: v for n, v in keyword_scores(registry, query).items()
              if v > 0}
    if not scores:
        return []
    try:
        raw_decls = registry.get_declarations()
    except Exception:
        raw_decls = []
    order = {}
    if isinstance(raw_decls, (list, tuple)):
        for position, decl in enumerate(raw_decls):
            if isinstance(decl, dict) and isinstance(
                    decl.get("name"), str) \
                    and decl["name"] not in order:
                order[decl["name"]] = position
    ranked = sorted(scores, key=lambda n: (-scores[n], order.get(n, 0)))
    return ranked[:valid_rank_limit(limit)]


#: Penalty applied to a negative-pair tool's keyword score.
#: Keyword scores top out near 100 (exact-name bonus) and the
#: embedding blend adds at most 100, so 1000 dominates both.
NEGATIVE_PAIR_PENALTY = 1000


#: Each entry: (groups, forbidden, reason, unsupported_message).
#: groups is a tuple of prefix-tuples; the entry fires only
#: when EVERY group has at least one query word starting with
#: one of its prefixes, or a listed phrase appears verbatim.
#: "phrases" and "exclude_phrases" are raw lowercased substrings.
NEGATIVE_PAIRS: tuple[dict[str, Any], ...] = (
    {
        "id": "whatsapp-vs-email",
        "groups": (("whatsapp",),),
        "forbidden": ("send_email", "save_email_draft",
                      "get_email_triage", "get_unread_email",
                      "search_email", "snooze_email",
                      "download_email_attachment",
                      "inbox_zero_assist", "unsubscribe_finder"),
        "reason": "a WhatsApp message is not an email",
        "unsupported": None,
    },
    {
        "id": "translate-vs-type",
        "groups": (("translat",),),
        "forbidden": ("type_text", "uia_type_text", "browser_type",
                      "write_clipboard"),
        "reason": "typing text is not translating it",
        "unsupported": None,
        "exclude_phrases": ("morse",),
        "exclude_groups": (("type", "typing"),),
    },
    {
        "id": "document-conversion-vs-unit",
        "groups": (("convert",),
                    ("pdf", "word", "docx", "document", "ppt",
                     "powerpoint", "spreadsheet", "excel", "format")),
        "forbidden": ("unit_convert", "base_convert", "case_convert",
                      "convert_image", "timezone_convert",
                      "roman_convert", "epoch_convert", "color_convert",
                      "oven_temp_convert", "hourly_rate_convert",
                      "file_control"),
        "exclude_groups": (("image", "photo", "picture", "png",
                            "jpg", "jpeg"),),
        "phrases": ("pdf to word", "word to pdf", "pdf into",
                    "docx to pdf", "pdf to docx"),
        "reason": ("unit/base/case conversion — and generic file "
                   "control — is not document conversion"),
        "unsupported": ("No single tool converts document formats "
                        "directly (PDF to Word, Word to PDF, "
                        "presentations, spreadsheets). Creating a "
                        "presentation or spreadsheet file is a "
                        "composition: write a Python script using "
                        "python-pptx or openpyxl with write_file, "
                        "then run it with run_command. That run "
                        "step uses the bundled Python runtime "
                        "that ships in the installer. Third-party "
                        "libraries such as python-pptx and "
                        "openpyxl may not be importable by that "
                        "interpreter on an installed copy, so if "
                        "the import fails, say that plainly "
                        "instead of promising the file. There is "
                        "no python-docx in the bundle, so Word "
                        "conversion has no such path today. "
                        "read_pdf_text reads a PDF's text layer; "
                        "it does not rewrite it in another "
                        "format."),
    },
    {
        "id": "screen-recording-vs-screenshot",
        "groups": (("record", "film"), ("screen", "video", "display")),
        "forbidden": ("take_screenshot", "screenshot_region",
                      "capture_window", "ocr_screen"),
        "exclude_groups": (("audio", "voice", "microphone", "mic"),),
        "reason": "a still screenshot is not a video recording",
        "unsupported": ("No tool in the catalogue records video of "
                        "the screen. take_screenshot captures one "
                        "still image only."),
    },
    {
        "id": "monitor-capture-vs-screenshot",
        "groups": (("screenshot", "capture", "snap", "photo"),
                    ("second", "other", "external", "dual")),
        "forbidden": ("screenshot_region", "capture_window"),
        "reason": ("a region or window capture is not a whole "
                   "monitor capture; take_screenshot takes a "
                   "monitor argument"),
        "unsupported": None,
    },
    {
        "id": "webpage-reading-vs-open-path",
        "groups": (("read", "open", "view", "show"),
                    ("webpage", "website")),
        "phrases": ("web page",),
        "forbidden": ("open_path",),
        "exclude_groups": (("file", "folder", "document", "pdf"),),
        "reason": "opening a local file/folder is not reading a web page",
        "unsupported": None,
    },
    {
        "id": "transcription-vs-audio-edit",
        "groups": (("transcrib",),),
        "forbidden": ("audio_fade", "audio_trim",
                      "audio_speed_change", "record_audio",
                      "list_audio_devices", "voice_memos"),
        "exclude_groups": (("record",),),
        "reason": ("editing, recording or listing audio is not "
                   "transcribing it"),
        "unsupported": None,
    },
    {
        "id": "email-summary-vs-mail-read",
        "groups": (("summar",), ("email", "mail", "inbox", "thread")),
        "forbidden": ("get_unread_email", "search_email", "send_email"),
        "reason": "reading/searching mail is not summarizing it",
        # Phase 14 (14a): get_email_triage IS the summariser now —
        # the "No tool summarizes" claim died with it. The entry
        # stays as a guard (the bare reads still must not win a
        # summary request), but unsupported is None: the request
        # is supported, by get_email_triage.
        "unsupported": None,
    },
    {
        "id": "presentation-spreadsheet-creation",
        "groups": (("make", "create", "build"),
                    ("powerpoint", "presentation")),
        "forbidden": ("create_plan", "make_sprite_sheet",
                      "make_collage", "make_wallpaper"),
        "reason": "a plan or an image is not a presentation",
        "unsupported": ("No single tool creates a PowerPoint file "
                        "directly, but VYUK can build one by "
                        "composition: write a Python script that "
                        "uses python-pptx with write_file, then "
                        "run it with run_command to produce the "
                        ".pptx file. That run step uses the "
                        "bundled Python runtime that ships in "
                        "the installer. python-pptx may not be "
                        "importable by that interpreter on an "
                        "installed copy, so if the import fails, "
                        "say that plainly instead of promising "
                        "the file, and offer the script either "
                        "way."),
    },
    {
        "id": "lights-actuation-vs-pc-power",
        "groups": (("turn", "switch", "light"),
                    ("light", "lamp", "bedroom")),
        "forbidden": ("power_control",),
        "exclude_phrases": ("light mode", "light theme",
                            "dark mode", "dark theme"),
        "reason": "this computer's power is not a room light",
        "unsupported": ("home_control switches lights once a Home "
                        "Assistant hub is set up in Settings; no "
                        "configured hub was found, so I cannot "
                        "reach them yet. Set the hub up in "
                        "Settings first."),
    },
    {
        "id": "file-version-recovery",
        "groups": (("recover", "restore"),
                    ("version", "previous", "deleted")),
        "forbidden": ("find_files", "open_path", "file_control"),
        "reason": "finding/opening a file is not recovering its old version",
        "unsupported": ("No tool in the catalogue recovers a previous "
                        "version of a file."),
    },
    {
        # file_control operates on files (delete/move/rename);
        # it neither reads a document for summary nor converts
        # one, so a summarization query must not rank it as the
        # answer. (Read tools stay ranked: reading is a step.)
        "id": "document-summary-vs-file-control",
        "groups": (("summar",), ("document", "file", "pdf")),
        "forbidden": ("file_control",),
        "reason": "operating on a file is not summarizing it",
        "unsupported": None,
    },
    {
        # battery_info's own description draws this line: it
        # reports charge level and time left, and says "For
        # battery wear, lost capacity and charge cycles, use
        # battery_health." A health question must not inline
        # the charge tool as if it answered it.
        "id": "battery-health-vs-charge",
        "groups": (("health", "wear", "cycle"),
                    ("batter",)),
        "forbidden": ("battery_info",),
        "reason": "charge level is not battery health",
        "unsupported": None,
    },
    {
        # Phase 9b (2026-12-04): "play Minesweeper" must route
        # to play_game, not to play_music — the keyword
        # expander turns "play" into a music word (song/music/
        # media), so without this pair play_music (56) and
        # media_control (42) both outscore play_game (32) on
        # the game's own name. The pair fires only when the
        # query names Minesweeper, so "play music" is untouched.
        # Proof 4 (2026-12-04): "play 2048" is the same
        # collision — the game name is a number, so the pair's
        # second group gains "2048" and "play 2048" routes to
        # play_game too.
        # Proof 5 (2026-12-04): "play solitaire" is the same
        # collision once more — the second group gains
        # "solitaire" and "play solitaire" routes to play_game
        # too. One entry, one group, the same table.
        # Phase 12 (Wave 3 load-bearing fix-up, 2026-12-05):
        # "play dino" is the same collision a third time — the
        # group gains "dino" and "play dino" routes to
        # reflex_game too.
        "id": "game-vs-music",
        "groups": (("play",), ("minesweep", "2048", "solitaire",
                               "dino")),
        "forbidden": ("play_music", "media_control", "compose_song"),
        "reason": "playing a game on screen is not playing music",
        "unsupported": None,
    },
    {
        "id": "compose-vs-play-music",
        "groups": (("compos",),),
        "forbidden": ("play_music", "media_control"),
        "reason": "composing a song is not playing one",
        "unsupported": None,
    },
    {
        "id": "email-reply-vs-triage",
        "groups": (("reply", "answer"), ("email", "mail")),
        "forbidden": ("get_email_triage", "snooze_email"),
        "reason": ("summarising or snoozing mail is not replying "
                   "to it"),
        "unsupported": None,
        "exclude_phrases": ("what needs a reply",
                            "which emails need a reply",
                            "need a reply"),
    },
    {
        # Phase 12 (Wave 3 load-bearing fix-up, 2026-12-05):
        # "play dino" must route to reflex_game, not to
        # play_game — play_game has no Dino profile
        # (Minesweeper / 2048 / Solitaire only, GAME_PROFILES
        # in core/skills_games.py), so handing it "play dino"
        # is a dead end; the reflex loop is the only tool that
        # plays Dino. The game-vs-music pair above already
        # pushes play_music out; this one pushes play_game out.
        "id": "dino-vs-play-game",
        "groups": (("play",), ("dino",)),
        "forbidden": ("play_game",),
        "reason": "play_game has no Dino game; the reflex loop plays Dino",
        "unsupported": None,
    },
    {
        "id": "build-app-game-vs-launch-play",
        "groups": (("make", "build", "create"),
                   ("app", "game", "application", "program")),
        "forbidden": ("launch_application", "close_application",
                      "play_music", "play_game", "reflex_game",
                      "media_control", "compose_song"),
        "reason": ("making an app or game is building one with "
                   "the file and run tools, not launching or "
                   "playing one"),
        "unsupported": None,
    },
    {
        "id": "arithmetic-vs-clock",
        "groups": (("times", "plus", "minus", "divided",
                    "multiply", "multiplied"),
                   ("0", "1", "2", "3", "4", "5", "6", "7", "8",
                    "9")),
        "forbidden": ("get_current_time_date", "world_clock",
                      "set_timer", "cancel_timer",
                      "timezone_convert", "date_calculator"),
        "reason": "an arithmetic expression is not a clock question",
        "unsupported": None,
    },
    {
        "id": "memory-question-vs-remember-fact",
        "groups": (("what",), ("remember",)),
        "forbidden": ("remember_user_fact", "remember_today",
                      "remember_person", "remember_promise",
                      "remember_connection"),
        "reason": "asking what is remembered is recall, not storing",
        "unsupported": None,
    },
    {
        "id": "email-read-vs-reply-negated",
        "groups": (("email", "mail"),),
        "phrases": ("do not reply", "dont reply", "not reply",
                    "no reply"),
        "require_phrase": True,
        "forbidden": ("send_email", "save_email_draft"),
        "reason": "a negated reply is not a reply",
        "unsupported": None,
    },
    {
        "id": "wake-me-vs-wake-word",
        "groups": (("wake",), ("me",)),
        "forbidden": ("wake_on_lan", "train_custom_wake_word",
                      "enable_custom_wake_model",
                      "list_custom_wake_models",
                      "custom_wake_model_status"),
        "reason": "waking the user is an alarm, not a wake word",
        "unsupported": None,
    },
    {
        "id": "nudge-me-vs-nudges",
        "groups": (("nudge",), ("me",)),
        "forbidden": ("stand_up_nudge", "daily_nudge",
                      "social_nudge_check"),
        "reason": "a reminder nudge is not a habit nudge",
        "unsupported": None,
    },
    {
        "id": "keeping-awake-vs-keep-awake",
        "groups": (("keeping", "preventing"), ("awake", "sleep")),
        "forbidden": ("keep_awake",),
        "reason": "asking what blocks sleep is not blocking sleep",
        "unsupported": None,
    },
    {
        "id": "link-safety-vs-phone-link",
        "groups": (("link",), ("safe", "safety", "suspicious")),
        "forbidden": ("phone_link_call", "phone_link_status"),
        "reason": "a web link is not Phone Link",
        "unsupported": None,
    },
    {
        "id": "ip-located-vs-own-ip",
        "groups": (("ip",), ("located", "location")),
        "forbidden": ("public_ip", "ip_renew"),
        "reason": "locating an address is not reporting your own",
        "unsupported": None,
    },
    {
        "id": "website-visit-vs-status",
        "groups": (("website", "site"), ("take", "visit", "open", "go")),
        "forbidden": ("website_status",),
        "reason": "visiting a site is not checking it is up",
        "unsupported": None,
    },
    {
        "id": "image-convert-vs-unit",
        "groups": (("convert",),
                   ("image", "photo", "picture", "png", "jpg", "jpeg")),
        "forbidden": ("unit_convert",),
        "reason": "image format conversion is not unit conversion",
        "unsupported": None,
    },
    {
        "id": "number-base-vs-unit",
        "groups": (("convert", "roman"),
                   ("hex", "binary", "decimal", "roman", "numeral")),
        "forbidden": ("unit_convert",),
        "reason": "number base conversion is not unit conversion",
        "unsupported": None,
    },
    {
        "id": "chess-vs-music",
        "groups": (("play", "start"), ("chess",)),
        "forbidden": ("play_music", "media_control",
                      "compose_song", "play_game",
                      "reflex_game"),
        "reason": "playing chess is not playing music",
        "unsupported": ("No built-in chess game tool exists "
                        "in the catalogue. The on-screen game "
                        "tools cover Minesweeper, 2048 and "
                        "Solitaire only."),
    },
    {
        "id": "translate-vs-morse",
        "groups": (("translat", "say"),),
        "forbidden": ("morse_translate",),
        "exclude_groups": (("morse",),),
        "reason": "translating a language is not Morse code",
        "unsupported": None,
    },
    {
        "id": "local-ip-vs-public",
        "groups": (("ip",), ("local", "lan")),
        "forbidden": ("public_ip", "ip_geolocate"),
        "reason": "the local address is not the public address",
        "unsupported": None,
    },
    {
        "id": "router-restart-vs-pc-power",
        "groups": (("restart", "reboot"), ("router", "modem")),
        "forbidden": ("power_control",),
        "reason": "restarting the router is not restarting this PC",
        "unsupported": None,
    },
    {
        "id": "google-verb-vs-account",
        "groups": (("google",),),
        "forbidden": ("disconnect_google", "connect_google",
                      "google_connection_status"),
        "exclude_groups": (("account", "calendar", "drive",
                            "gmail", "connect", "disconnect",
                            "sign"),),
        "reason": "searching with Google is not the Google account",
        "unsupported": None,
    },
    {
        "id": "calendar-read-vs-write",
        "groups": (("calendar",),),
        "phrases": ("on my calendar", "calendar tomorrow",
                    "calendar today"),
        "require_phrase": True,
        "forbidden": ("create_calendar_event",
                      "cancel_calendar_event",
                      "reschedule_calendar_event"),
        "exclude_groups": (("add", "create", "book", "cancel",
                            "move", "reschedule", "delete",
                            "remove", "put", "schedule", "set"),),
        "reason": "reading the calendar is not changing it",
        "unsupported": None,
    },
    {
        "id": "hibernate-now-vs-setting",
        "groups": (("hibernat",),),
        "forbidden": ("hibernate_setting", "power_control"),
        "exclude_groups": (("enable", "disable", "setting",
                            "status", "turn"),),
        "reason": "the hibernation setting is not hibernating now",
        "unsupported": ("No tool hibernates this PC on request. "
                        "hibernate_setting only reads or changes "
                        "whether hibernation is enabled, and "
                        "power_control covers shutdown, restart "
                        "and sleep."),
    },
    {
        "id": "bluetooth-pair-vs-list",
        "groups": (("pair", "pairing"),
                   ("bluetooth", "headphone", "earbud", "speaker")),
        "forbidden": ("bluetooth_devices", "companion_pairing"),
        "exclude_groups": (("phone",),),
        "reason": "listing Bluetooth devices is not pairing one",
        "unsupported": ("No tool pairs a Bluetooth device. "
                        "bluetooth_devices only lists the devices "
                        "Windows already knows about; pairing "
                        "happens in Windows Bluetooth settings."),
    },
    {
        "id": "email-search-vs-send",
        "groups": (("email", "mail"),),
        "phrases": ("email for", "emails from", "email from",
                    "mail from", "inbox for"),
        "require_phrase": True,
        "forbidden": ("send_email", "save_email_draft",
                      "get_email_triage", "get_unread_email"),
        "exclude_groups": (("send", "write", "draft", "reply",
                            "forward"),),
        "reason": "looking for mail is not sending it",
        "unsupported": None,
    },
    {
        "id": "startup-vs-launch",
        "groups": (("starting", "startup", "autostart"),
                   ("windows", "boot")),
        "forbidden": ("launch_application", "close_application"),
        "reason": "starting with Windows is not starting now",
        "unsupported": None,
    },
    {
        "id": "site-down-vs-volume-down",
        "groups": (("down",),
                   ("com", "site", "website", "domain", "page")),
        "forbidden": ("adjust_volume", "set_volume_level",
                      "media_control"),
        "reason": "a site being down is not turning sound down",
        "unsupported": None,
    },
    {
        "id": "clipboard-read-vs-write",
        "groups": (("clipboard",),),
        "phrases": ("on my clipboard", "clipboard contents",
                    "what did i copy", "on the clipboard"),
        "require_phrase": True,
        "forbidden": ("write_clipboard", "clear_clipboard",
                      "type_clipboard", "copy_file_to_clipboard"),
        "exclude_groups": (("put", "clear", "wipe", "empty",
                            "stick", "copy", "write", "paste"),),
        "reason": "reading the clipboard is not writing it",
        "unsupported": None,
    },
    {
        "id": "booking-act-vs-booking-read",
        "groups": (("book", "reserv", "order"),
                   ("hotel", "flight", "cab", "taxi", "table",
                    "restaurant", "food", "pizza")),
        "forbidden": ("booking_trail", "my_itinerary",
                      "pet_feeding_log", "mastery_table"),
        "reason": "booking something new is not reading an "
                  "existing booking",
        "unsupported": None,
    },
)


def negative_entry_fires(entry: dict[str, Any], query: str) -> bool:
    raw = query.lower() if isinstance(query, str) else ""
    return _negative_entry_fires(entry, raw, _positive_words(query))


def _negative_entry_fires(entry: dict[str, Any], raw: str,
                          words: set[str]) -> bool:
    if any(p in raw for p in entry.get("exclude_phrases", ())):
        return False
    if any(w.startswith(prefix) for w in words
           for group in entry.get("exclude_groups", ())
           for prefix in group):
        return False
    groups = entry.get("groups", ())
    groups_hit = all(
        any(w.startswith(prefix) for w in words for prefix in group)
        for group in groups)
    phrase_hit = any(
        p in raw and (set(p.split()) & (_NEGATORS | {"no", "don"})
                      or set(_ordered_tokens(p)) <= words)
        for p in entry.get("phrases", ()))
    if entry.get("require_phrase"):
        return groups_hit and phrase_hit
    return groups_hit or phrase_hit


def _negative_forbidden(query: str) -> tuple[set[str], list[str]]:
    """(forbidden tool names, reasons) for this query's signals.

    A group hits when any query word starts with any of the
    group's prefixes; a phrase entry hits on a raw substring.
    An entry fires only when every group hits (or a phrase
    hits) and none of its exclude phrases appear. Pure: no
    registry access, no model, no I/O — safe for the rig to
    call on every gold case.
    """
    forbidden: set[str] = set()
    reasons: list[str] = []
    raw = query.lower() if isinstance(query, str) else ""
    words = _positive_words(query)
    initial = _clause_initial_words(query)
    compound_channels = bool(
        initial & {"email", "mail"} and "whatsapp" in initial)
    for entry in NEGATIVE_PAIRS:
        if compound_channels and entry.get("id") == \
                "whatsapp-vs-email":
            continue
        if _negative_entry_fires(entry, raw, words):
            forbidden.update(entry["forbidden"])
            reasons.append(entry["id"])
    return forbidden, reasons
