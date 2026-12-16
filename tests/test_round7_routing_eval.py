"""Round 7 worker AB: 200-command deterministic routing eval.

Keyword layer only (rank_tools_keyword); no embedding model
and no live model call. Floors sit below the measured
81.0 percent top-1 / 98.0 percent top-3 / 99.5 percent
top-8 so a ranking regression fails here first.
"""

import collections
import unittest

try:
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.toolbox_tokens import rank_tools_keyword
    from core.funnel.tool_profiles import desktop_declarations
    from core.brain.domain_routers import domain_router_membership
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")

CASES = [
    ('plain', 'what time is it', ('get_current_time_date',)),
    ('plain', 'what is the weather today', ('get_weather',)),
    ('plain', 'take a screenshot', ('take_screenshot',)),
    ('plain', 'open chrome', ('launch_application',)),
    ('plain', 'close notepad', ('close_application',)),
    ('plain', 'turn the volume up', ('adjust_volume',)),
    ('plain', 'set the volume to 30 percent', ('set_volume_level',)),
    ('plain', 'dim the screen', ('set_brightness',)),
    ('plain', 'lock my pc', ('lock_screen',)),
    ('plain', 'how much battery is left', ('battery_info',)),
    ('plain', 'pause the music', ('media_control',)),
    ('plain', 'play some jazz', ('play_music',)),
    ('plain', 'search the web for train times to delhi', ('web_search',)),
    ('plain', 'open the wikipedia website', ('open_url',)),
    ('plain', 'remind me in 20 minutes to stretch', ('set_reminder', 'set_timer')),
    ('plain', 'set a timer for 10 minutes', ('set_timer', 'countdown')),
    ('plain', 'what did i copy earlier', ('read_clipboard',)),
    ('plain', 'copy this text to the clipboard', ('write_clipboard',)),
    ('plain', 'remember that my dentist is dr sharma', ('remember_user_fact',)),
    ('plain', 'what do you remember about me', ('recall_memories',)),
    ('plain', 'check my unread email', ('get_unread_email',)),
    ('plain', 'what is on my calendar today', ('get_todays_schedule',)),
    ('plain', 'give me my morning briefing', ('get_morning_briefing',)),
    ('plain', 'send an email to priya about the meeting', ('send_email',)),
    ('plain', 'find the email from my landlord', ('search_email',)),
    ('plain', 'schedule a meeting for tomorrow at 3', ('create_calendar_event',)),
    ('plain', 'cancel my meeting with rahul', ('cancel_calendar_event',)),
    ('plain', 'move my meeting to friday', ('reschedule_calendar_event',)),
    ('plain', 'when am i free tomorrow', ('find_free_slots',)),
    ('plain', 'find my tax documents', ('find_files',)),
    ('plain', 'delete the file old_notes.txt', ('file_control',)),
    ('plain', 'what is 47 times 89', ('quick_math',)),
    ('plain', 'convert 5 miles to kilometres', ('unit_convert',)),
    ('plain', 'what time is it in tokyo', ('world_clock',)),
    ('plain', 'how fast is my internet', ('speed_test',)),
    ('plain', 'what is my ip address', ('public_ip',)),
    ('plain', 'which wifi am i connected to', ('wifi_info',)),
    ('plain', 'show me the system specs', ('get_system_info',)),
    ('plain', 'maximize this window', ('window_control',)),
    ('plain', 'what app is in front right now', ('get_active_window',)),
    ('plain', 'type hello world into the document', ('type_text',)),
    ('plain', 'press ctrl shift t', ('press_hotkey',)),
    ('plain', 'move the mouse to the top left', ('mouse_control',)),
    ('plain', 'restart the computer', ('power_control',)),
    ('plain', 'turn off the bedroom lights', ('home_control',)),
    ('plain', 'what is the bitcoin price', ('get_crypto_price',)),
    ('plain', 'what is the share price of reliance', ('get_stock_quote',)),
    ('plain', 'read the text in this image', ('ocr_file',)),
    ('plain', 'change the screen resolution', ('set_resolution',)),
    ('plain', 'take a photo with the webcam', ('webcam_snapshot',)),
    ('plain', 'empty the recycle bin', ('empty_recycle_bin',)),
    ('plain', 'download this file from the link', ('download_file',)),
    ('plain', 'what processes are eating my cpu', ('top_processes',)),
    ('plain', 'set a wallpaper from this image', ('set_wallpaper',)),
    ('plain', 'switch to dark mode', ('toggle_dark_mode',)),
    ('plain', 'keep the pc awake for an hour', ('keep_awake',)),
    ('plain', 'generate a strong password', ('generate_password',)),
    ('plain', 'merge these two pdfs', ('merge_pdfs',)),
    ('plain', 'split this pdf into pages', ('split_pdf',)),
    ('plain', 'resize this image to half', ('resize_image',)),
    ('plain', 'compress this photo', ('compress_image',)),
    ('plain', 'record my voice for a note', ('record_audio', 'voice_note')),
    ('plain', 'transcribe this audio file', ('transcribe_audio',)),
    ('plain', 'summarise this article text', ('summarise_text',)),
    ('plain', 'what are todays news headlines', ('get_news_headlines',)),
    ('plain', 'add milk to my shopping list', ('shopping_list', 'grocery_list')),
    ('plain', 'take a note about the wifi password', ('notes',)),
    ('plain', 'how are my goals going', ('goal_tracker',)),
    ('plain', 'roll a dice', ('roll_dice', 'dice_roller_plus')),
    ('plain', 'flip a coin for me', ('random_choice',)),
    ('plain', 'draw me a picture of a cat', ('create_art',)),
    ('plain', 'compose a song about rain', ('compose_song',)),
    ('plain', 'play minesweeper', ('play_game',)),
    ('plain', 'play the dino game', ('reflex_game',)),
    ('plain', 'call mum on my phone', ('phone_link_call',)),
    ('plain', 'find my phone', ('find_my_phone', 'ring_my_phone')),
    ('plain', 'ring my phone', ('ring_my_phone', 'find_my_phone')),
    ('plain', 'how many days until christmas', ('date_calculator',)),
    ('plain', 'start a pomodoro session', ('pomodoro', 'focus_session')),
    ('plain', 'start a stopwatch', ('stopwatch',)),
    ('ambiguous', 'open the report', ('open_path', 'find_files')),
    ('ambiguous', 'show me my notes', ('notes',)),
    ('ambiguous', 'what is happening today', ('get_morning_briefing', 'get_todays_schedule')),
    ('ambiguous', 'check my messages', ('get_unread_email', 'get_email_triage')),
    ('ambiguous', 'make it louder', ('adjust_volume', 'set_volume_level')),
    ('ambiguous', 'make the screen brighter', ('set_brightness',)),
    ('ambiguous', 'save this', ('write_file', 'notes', 'remember_user_fact')),
    ('ambiguous', 'find that thing from yesterday', ('recall_day', 'find_files', 'search_indexed_files')),
    ('ambiguous', 'what did i do yesterday', ('recall_day',)),
    ('ambiguous', 'clean up my pc', ('clean_temp_files', 'fix_pc')),
    ('ambiguous', 'my pc is slow', ('fix_pc', 'top_processes', 'get_system_info')),
    ('ambiguous', 'who emailed me', ('get_unread_email',)),
    ('ambiguous', 'any meetings coming up', ('get_upcoming_events', 'get_todays_schedule')),
    ('ambiguous', 'put on something relaxing', ('play_music', 'ambient_scene')),
    ('ambiguous', 'write this down', ('notes', 'write_file', 'remember_user_fact')),
    ('ambiguous', 'read this to me', ('speak_text', 'read_selection_aloud')),
    ('ambiguous', 'look at my screen', ('screen_look', 'take_screenshot', 'ask_screen')),
    ('ambiguous', 'what is on my screen', ('screen_look', 'ask_screen', 'take_screenshot')),
    ('ambiguous', 'search for flights', ('web_search', 'browser_control')),
    ('ambiguous', 'book a table for two', ('web_search', 'browser_control')),
    ('ambiguous', 'how much money have i spent', ('expense_log', 'get_spend_meter')),
    ('ambiguous', 'track my expenses', ('expense_log',)),
    ('ambiguous', 'help me study', ('teach_me', 'study_plan', 'study_session')),
    ('ambiguous', 'quiz me', ('quiz_me', 'trivia_quiz')),
    ('ambiguous', 'make flashcards from my notes', ('make_flashcards_from_notes', 'flashcard_add')),
    ('ambiguous', 'plan my day', ('create_plan', 'get_morning_briefing')),
    ('ambiguous', 'what should i do next', ('whats_pending', 'create_plan')),
    ('ambiguous', 'back up my files', ('backup_files', 'init_backup_repo')),
    ('ambiguous', 'is my pc secure', ('security_status', 'security_scan')),
    ('ambiguous', 'check my downloads', ('recent_files', 'find_files')),
    ('adversarial', 'do not email him whatsapp him instead', ('social_send',)),
    ('adversarial', 'email is too slow send a whatsapp message to mom', ('social_send',)),
    ('adversarial', 'translate hello to hindi do not type it', ('translations',)),
    ('adversarial', 'type the word translate into the box', ('type_text',)),
    ('adversarial', 'search my files not the web for invoice', ('find_files', 'search_file_contents', 'search_indexed_files')),
    ('adversarial', 'search the web not my files for invoice templates', ('web_search',)),
    ('adversarial', 'open the file not the website called report', ('open_path',)),
    ('adversarial', 'close chrome do not shut down the pc', ('close_application',)),
    ('adversarial', 'shut down the pc not just chrome', ('power_control',)),
    ('adversarial', 'turn off the lights not the computer', ('home_control',)),
    ('adversarial', 'play the song not the game', ('play_music', 'media_control')),
    ('adversarial', 'pause the video not the music', ('media_control',)),
    ('adversarial', 'screenshot the second monitor not this one', ('take_screenshot',)),
    ('adversarial', 'record audio not video of my screen', ('record_audio',)),
    ('adversarial', 'delete the email do not send it', ('snooze_email', 'search_email')),
    ('adversarial', 'draft the email do not send it yet', ('save_email_draft',)),
    ('adversarial', 'read my email do not reply', ('get_unread_email',)),
    ('adversarial', 'reply to that email', ('send_email',)),
    ('adversarial', 'convert this pdf document to word', ('write_file',)),
    ('adversarial', 'convert 100 dollars to rupees', ('unit_convert',)),
    ('adversarial', 'how is my battery health and wear', ('battery_health',)),
    ('adversarial', 'how much charge is in the battery', ('battery_info',)),
    ('adversarial', 'forget that fact about my dentist', ('forget_fact',)),
    ('adversarial', 'remember this fact about my dentist', ('remember_user_fact',)),
    ('adversarial', 'stop the timer', ('cancel_timer',)),
    ('adversarial', 'snooze the alarm', ('snooze_alarm',)),
    ('adversarial', 'dismiss the alarm', ('dismiss_alarm',)),
    ('adversarial', 'list my timers', ('list_timers',)),
    ('adversarial', 'what lessons have you learned', ('list_lessons',)),
    ('adversarial', 'forget that lesson', ('forget_lesson',)),
    ('near_miss', 'send a whatsapp message to mom', ('social_send',)),
    ('near_miss', 'send an email to mom', ('send_email',)),
    ('near_miss', 'translate this sentence to french', ('translations',)),
    ('near_miss', 'type this sentence into notepad', ('type_text',)),
    ('near_miss', 'translate hello into morse code', ('morse_translate',)),
    ('near_miss', 'search google for the weather in pune', ('web_search',)),
    ('near_miss', 'open google in the browser', ('open_url', 'browser_control')),
    ('near_miss', 'search youtube for lofi beats', ('browser_control',)),
    ('near_miss', 'read the current web page', ('browser_read',)),
    ('near_miss', 'extract the article from this web page', ('extract_article',)),
    ('near_miss', 'read this web page aloud', ('read_page_aloud',)),
    ('near_miss', 'summarise my inbox', ('get_email_triage', 'inbox_zero_assist')),
    ('near_miss', 'show my unread emails', ('get_unread_email',)),
    ('near_miss', 'which emails need a reply', ('get_email_triage',)),
    ('near_miss', 'snooze that email until tomorrow', ('snooze_email',)),
    ('near_miss', 'download the attachment from that email', ('download_email_attachment',)),
    ('near_miss', 'who can i unsubscribe from', ('unsubscribe_finder',)),
    ('near_miss', 'set an alarm for 7 am', ('set_timer', 'set_reminder')),
    ('near_miss', 'remind me at 5 pm to call the bank', ('set_reminder', 'set_timer')),
    ('near_miss', 'count down five minutes for the pasta', ('countdown', 'set_timer')),
    ('near_miss', 'how long should i boil an egg', ('egg_timer_math',)),
    ('near_miss', 'remind me to drink water every half hour', ('water_break', 'set_reminder')),
    ('near_miss', 'remind me to stand up every hour', ('stand_up_nudge',)),
    ('near_miss', 'start eye rest reminders', ('eye_rest_timer',)),
    ('near_miss', 'create a spreadsheet of my expenses', ('write_spreadsheet',)),
    ('near_miss', 'write a python script to sort files', ('write_file',)),
    ('near_miss', 'make a small game and play it', ('write_file',)),
    ('near_miss', 'make a powerpoint presentation about cats', ('write_file',)),
    ('near_miss', 'read the text from this pdf', ('read_pdf_text',)),
    ('near_miss', 'summarise this pdf document', ('summarise_text', 'read_pdf_text', 'ask_about_file')),
    ('near_miss', 'find files containing the word invoice', ('search_file_contents', 'search_indexed_files')),
    ('near_miss', 'find the file named invoice', ('find_files', 'search_indexed_files')),
    ('near_miss', 'what is the largest file on my disk', ('largest_files',)),
    ('near_miss', 'find duplicate files', ('find_duplicates',)),
    ('near_miss', 'how big is my downloads folder', ('folder_size',)),
    ('near_miss', 'zip up this folder', ('zip_control',)),
    ('near_miss', 'hash this file', ('file_hash',)),
    ('near_miss', 'hash this text', ('hash_text',)),
    ('near_miss', 'format this json', ('json_format',)),
    ('near_miss', 'convert this image to png', ('convert_image',)),
    ('composition', 'find my resume and email it to priya', ('find_files', 'search_indexed_files')),
    ('composition', 'search the web for a recipe and save it as a note', ('web_search',)),
    ('composition', 'take a screenshot and read the text in it', ('take_screenshot',)),
    ('composition', 'check my calendar and remind me before each meeting', ('get_todays_schedule',)),
    ('composition', 'download the report and summarise it', ('download_file',)),
    ('composition', 'open chrome and search youtube for jazz', ('browser_control', 'launch_application')),
    ('composition', 'write a script and run it', ('write_file',)),
    ('composition', 'find the invoice email and download its attachment', ('search_email',)),
    ('composition', 'check the weather and tell me if i need an umbrella', ('get_weather',)),
    ('composition', 'look at my screen and click the submit button', ('click_anywhere', 'screen_look', 'click_text', 'click_element')),
    ('composition', 'play some music and dim the lights', ('play_music',)),
    ('composition', 'back up my documents then shut down', ('backup_files',)),
    ('composition', 'translate this and type it into the chat', ('translations',)),
    ('composition', 'summarise my emails and draft replies', ('get_email_triage',)),
    ('composition', 'create a spreadsheet from this csv and open it', ('write_spreadsheet', 'csv_preview')),
    ('composition', 'find duplicate photos and delete the copies', ('duplicate_photo_finder', 'find_duplicates')),
    ('composition', 'check my battery and warn me if it is low', ('battery_info',)),
    ('composition', 'search my notes for the wifi password and copy it', ('ask_my_notes', 'use_my_notes', 'notes')),
    ('composition', 'make a plan for my trip and add it to my calendar', ('create_plan', 'event_plan')),
    ('composition', 'record a voice memo and transcribe it', ('voice_note', 'record_audio', 'voice_memos')),
]


class TestRoutingEval(unittest.TestCase):
    def test_eval_set_shape(self):
        self.assertEqual(len(CASES), 200)
        counts = collections.Counter(c for c, _, _ in CASES)
        self.assertEqual(counts, {"plain": 80, "ambiguous": 30,
                                  "adversarial": 30,
                                  "near_miss": 40,
                                  "composition": 20})
        names = {d["name"] for d in _registry.get_declarations()}
        for _, query, expected in CASES:
            for name in expected:
                self.assertIn(name, names, query)

    def test_every_expected_tool_is_offered(self):
        resident = {d["name"]
                    for d in desktop_declarations(_registry)}
        routed = set()
        for members in domain_router_membership(_registry).values():
            routed.update(members)
        for _, query, expected in CASES:
            self.assertTrue(
                any(name in resident or name in routed
                    for name in expected), query)

    def test_accuracy_floors(self):
        stats = collections.defaultdict(lambda: [0, 0, 0, 0])
        misses = []
        for category, query, expected in CASES:
            ranked = rank_tools_keyword(_registry, query, limit=8)
            row = stats[category]
            row[3] += 1
            row[0] += bool(ranked) and ranked[0] in expected
            row[1] += any(name in expected for name in ranked[:3])
            row[2] += any(name in expected for name in ranked[:8])
            if not any(name in expected for name in ranked[:3]):
                misses.append((query, expected, ranked[:3]))
        total = [sum(row[i] for row in stats.values())
                 for i in range(4)]
        self.assertGreaterEqual(total[0] / total[3], 0.75, misses)
        self.assertGreaterEqual(total[1] / total[3], 0.95, misses)
        self.assertGreaterEqual(total[2] / total[3], 0.98, misses)
        for category, row in stats.items():
            self.assertGreaterEqual(row[1] / row[3], 0.90,
                                    (category, misses))


if __name__ == "__main__":
    unittest.main()
