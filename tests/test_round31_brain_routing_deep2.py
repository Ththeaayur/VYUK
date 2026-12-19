import copy
import unittest

try:
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.toolbox_tokens import (
        CORE_TOOL_PRIORITY, NEGATIVE_PAIRS, TOOL_SYNONYMS,
        keyword_scores, rank_tools_keyword, valid_rank_limit)
    from core.funnel.toolbox_embeddings import rank_tools
    from core.funnel.toolbox_declarations import (
        _unsupported_task_message, compute_resident_tool_names,
        gemini_decl_for_names)
    from core.funnel.toolbox_findcall import _find, _resident_names
    from core.funnel.tool_profiles import (
        DESKTOP_TOOL_PRIORITY, GIMMICK_TOOLS, profile_declarations,
        resident_names_for_profile)
    from core.brain.domain_routers import domain_router_membership
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")


HELD_OUT = [
    ('could you check if it will be sunny this weekend', 'get_weather'),
    ('my screen is way too bright at night', 'set_brightness'),
    ('make the speakers a bit quieter', 'adjust_volume'),
    ('jot down that the wifi password changed', 'notes'),
    ('ring my mum on the phone', 'phone_link_call'),
    ('text priya on whatsapp that i am late', 'social_send'),
    ('shoot rahul an email about friday', 'send_email'),
    ('any new messages in my inbox', 'get_unread_email'),
    ('am i free on saturday morning', 'find_free_slots'),
    ('how many rupees is fifty dollars', 'unit_convert'),
    ('turn this photo into a png', 'convert_image'),
    ('convert the format of this photo', 'convert_image'),
    ('change this image from jpg to png', 'convert_image'),
    ('switch to light mode', 'toggle_dark_mode'),
    ('turn on the light theme', 'toggle_dark_mode'),
    ('make the bedroom lamp brighter', 'home_control'),
    ('summarise my inbox for me', 'get_email_triage'),
    ('read my emails but do not reply to any', 'get_unread_email'),
    ('email priya do not whatsapp her', 'send_email'),
    ('whatsapp priya do not email her', 'social_send'),
    ('play some lofi beats', 'play_music'),
    ('wake me up at six tomorrow', 'set_reminder'),
    ('remind me to water the plants tonight', 'set_reminder'),
    ('how much space is left on my drive', 'drive_info'),
    ('which apps start when windows boots', 'list_startup_programs'),
    ('is this link dodgy', 'sniff_link'),
    ('where does this short link actually go', 'link_unshorten'),
    ('how strong is the password hunter2', 'password_strength'),
    ('count the words in this paragraph', 'text_stats'),
    ('what phase is the moon in tonight', 'moon_phase'),
    ('when does the sun go down today', 'sunrise_sunset'),
    ('split the dinner bill four ways', 'split_bill'),
    ('translate good morning into french', 'translations'),
    ('say hello in morse code', 'morse_translate'),
    ('what did i copy a minute ago', 'read_clipboard'),
    ('grab a picture of my screen', 'take_screenshot'),
    ('screenshot just the second screen', 'take_screenshot'),
    ('close the spotify window', 'close_application'),
    ('type my email address into the box', 'type_text'),
    ('press the windows key and d', 'press_hotkey'),
    ('what is eating all my memory', 'top_processes'),
    ('back up my photos folder', 'backup_files'),
    ('find duplicate copies of my files', 'find_duplicates'),
    ('how big is my downloads folder', 'folder_size'),
    ('clean out the junk files', 'clean_temp_files'),
    ('set a countdown for five minutes', 'countdown'),
    ('start timing my run', 'stopwatch'),
    ('what is my public ip', 'public_ip'),
    ('test how fast my connection is', 'speed_test'),
    ('lock the computer please', 'lock_screen'),
    ('put the computer to sleep', 'power_control'),
    ('change my wallpaper to the beach photo', 'set_wallpaper'),
    ('draw a cat wearing a hat', 'create_art'),
    ('write a little tune for me', 'compose_song'),
    ('search my notes for the plumber', 'ask_my_notes'),
    ('what does the contract pdf say about notice', 'ask_about_file'),
    ('merge all these pdfs into one', 'merge_pdfs'),
    ('zip up the project folder', 'zip_control'),
    ('print the boarding pass', 'print_file'),
    ('scan this receipt', 'scan_page'),
    ('forget my old address', 'forget_fact'),
    ('empty the trash bin', 'empty_recycle_bin'),
    ('keep the screen on while i present', 'keep_awake'),
    ('silence notifications for an hour', 'set_focus_assist'),
    ('make me a strong password', 'generate_password'),
    ('add milk to the grocery list', 'grocery_list'),
    ('how is my savings goal doing', 'savings_goal'),
    ('check the health of my disk', 'disk_health'),
    ('what graphics card do i have', 'gpu_info'),
    ('pin this window above everything', 'window_always_on_top'),
    ('show my bookmarks', 'browser_bookmarks'),
    ('when does this sites certificate expire', 'ssl_cert_info'),
    ('ping the router', 'ping_host'),
    ('which process is using port 8080', 'find_process_on_port'),
    ('safely eject the usb stick', 'eject_drive'),
    ('encode this in base64', 'base64_codec'),
    ('make this text all caps', 'case_convert'),
    ('generate a uuid for me', 'uuid_generate'),
    ('what does this cron expression mean', 'cron_explain'),
    ('convert ff from hex to decimal', 'base_convert'),
    ('spell my name in the nato alphabet', 'nato_spell'),
    ('calculate the tip on a 1200 rupee bill', 'tip_and_tax'),
    ('what is my bmi at 70 kilos', 'bmi_calculator'),
    ('monthly payment on a home loan', 'loan_payment'),
    ('scale this recipe for eight people', 'recipe_scale'),
    ('how long do i boil rice', 'cooking_time_per_weight'),
    ('find my lost phone', 'find_my_phone'),
    ('list my active timers', 'list_timers'),
    ('transcribe the meeting recording', 'transcribe_audio'),
    ('take a photo with the webcam', 'webcam_snapshot'),
    ('how worn is my battery', 'battery_health'),
    ('read the words on my screen', 'ocr_screen'),
    ('start a focus session', 'focus_session'),
    ('what is in the news today', 'get_news_headlines'),
    ('record a voice note', 'voice_note'),
    ('click the submit button', 'click_text'),
    ('run the test suite in my project', 'run_command'),
    ('that last answer was wrong', 'give_feedback'),
]


class HeldOutRankingTests(unittest.TestCase):
    def test_held_out_floors(self):
        top1 = top3 = 0
        for query, want in HELD_OUT:
            ranked = rank_tools_keyword(_registry, query, limit=8)
            if ranked and ranked[0] == want:
                top1 += 1
            if want in ranked[:3]:
                top3 += 1
        self.assertGreaterEqual(top1 / len(HELD_OUT), 0.80)
        self.assertGreaterEqual(top3 / len(HELD_OUT), 0.95)

    def test_sunny_reaches_weather(self):
        ranked = rank_tools_keyword(
            _registry, 'could you check if it will be sunny this weekend')
        self.assertEqual(ranked[0], 'get_weather')

    def test_light_theme_is_not_a_lamp(self):
        ranked = rank_tools_keyword(_registry, 'turn on the light theme')
        self.assertIn('toggle_dark_mode', ranked[:3])
        self.assertNotEqual(ranked[0], 'home_control')

    def test_wake_me_is_not_wake_on_lan(self):
        ranked = rank_tools_keyword(_registry, 'wake me at seven')
        self.assertNotIn('wake_on_lan', ranked[:3])


class NegativePairCoverageTests(unittest.TestCase):
    def test_every_forbidden_name_exists(self):
        names = {d['name'] for d in _registry.get_declarations()}
        for entry in NEGATIVE_PAIRS:
            for forbidden in entry['forbidden']:
                self.assertIn(forbidden, names, entry['id'])

    def test_every_synonym_key_exists(self):
        names = {d['name'] for d in _registry.get_declarations()}
        for key in TOOL_SYNONYMS:
            self.assertIn(key, names)

    def test_photo_format_conversion_not_abstained(self):
        self.assertIsNone(_unsupported_task_message(
            'convert the format of this photo'))
        ranked = rank_tools_keyword(
            _registry, 'convert the format of this photo')
        self.assertIn('convert_image', ranked[:3])

    def test_document_conversion_still_abstains(self):
        self.assertIsNotNone(_unsupported_task_message(
            'convert this word document to pdf'))
        self.assertIsNotNone(_unsupported_task_message(
            'turn this pdf into a word file'))

    def test_film_screen_abstains(self):
        self.assertIsNotNone(_unsupported_task_message(
            'film my screen for a tutorial'))

    def test_chess_abstains_without_music(self):
        self.assertIsNotNone(_unsupported_task_message(
            'play chess against me'))
        ranked = rank_tools_keyword(_registry, 'play chess against me')
        self.assertNotIn('play_music', ranked[:3])

    def test_forbidden_tools_never_listed_in_find(self):
        out = _find(_registry, 'whatsapp')
        self.assertIn('social_send', out)
        self.assertNotIn('send_email', out)
        self.assertNotIn('get_unread_email', out)


class RankShapeTests(unittest.TestCase):
    def test_limit_shapes(self):
        self.assertEqual(valid_rank_limit(-1), 0)
        self.assertEqual(valid_rank_limit(0), 0)
        self.assertEqual(valid_rank_limit(3), 3)
        self.assertEqual(valid_rank_limit(True), 8)
        self.assertEqual(valid_rank_limit(2.5), 8)
        self.assertEqual(valid_rank_limit('3'), 8)
        self.assertEqual(
            rank_tools_keyword(_registry, 'weather', limit=-1), [])
        self.assertEqual(rank_tools(_registry, 'weather', limit=-1), [])
        self.assertLessEqual(
            len(rank_tools_keyword(_registry, 'weather', limit=2.5)), 8)

    def test_non_string_query_scores_empty(self):
        self.assertEqual(keyword_scores(_registry, 123), {})
        self.assertEqual(keyword_scores(_registry, None), {})
        self.assertEqual(rank_tools_keyword(_registry, 123), [])

    def test_no_non_positive_ranked(self):
        for query in ('whatsapp', 'convert a pdf to word',
                      'play chess', 'record my screen'):
            scores = keyword_scores(_registry, query)
            for name in rank_tools_keyword(_registry, query, limit=8):
                self.assertGreater(scores[name], 0, (query, name))


class ResidentAndOfferedTests(unittest.TestCase):
    def test_resident_lists_exist_unique_no_gimmicks(self):
        names = {d['name'] for d in _registry.get_declarations()}
        for resident in (CORE_TOOL_PRIORITY, DESKTOP_TOOL_PRIORITY):
            self.assertEqual(len(resident), len(set(resident)))
            self.assertTrue(set(resident) <= names)
            self.assertFalse(set(resident) & GIMMICK_TOOLS)
        self.assertTrue(
            set(CORE_TOOL_PRIORITY) <= set(DESKTOP_TOOL_PRIORITY))

    def test_offered_sets_complete_without_duplicates(self):
        names = {d['name'] for d in _registry.get_declarations()}
        membership = domain_router_membership(_registry)
        routed = [t for group in membership.values() for t in group]
        self.assertEqual(len(routed), len(set(routed)))
        self.assertEqual(
            set(routed) | set(CORE_TOOL_PRIORITY) | {'use_toolbox'},
            names)
        for profile in ('assistant', 'desktop', 'full'):
            offered = [d['name']
                       for d in profile_declarations(_registry, profile)]
            self.assertEqual(len(offered), len(set(offered)), profile)
            self.assertIn('use_toolbox', offered)

    def test_resident_names_for_profile_shapes(self):
        self.assertEqual(resident_names_for_profile('assistant'),
                         CORE_TOOL_PRIORITY)
        self.assertEqual(resident_names_for_profile('desktop'),
                         DESKTOP_TOOL_PRIORITY)
        self.assertIsNone(resident_names_for_profile('full'))
        self.assertEqual(resident_names_for_profile('garbage'),
                         DESKTOP_TOOL_PRIORITY)

    def test_usage_count_shapes_never_crash_or_promote(self):
        known = [d['name'] for d in _registry.get_declarations()]
        for counts in ({'merge_pdfs': float('inf')},
                       {'merge_pdfs': float('nan')},
                       {'merge_pdfs': True},
                       {'merge_pdfs': 2.9},
                       {'merge_pdfs': '500'},
                       {123: 500},
                       'not-a-dict',
                       None):
            names = compute_resident_tool_names(
                counts, known_names=known)
            self.assertEqual(names, CORE_TOOL_PRIORITY, counts)

    def test_usage_promotion_still_works(self):
        known = [d['name'] for d in _registry.get_declarations()]
        names = compute_resident_tool_names(
            {'merge_pdfs': 500}, known_names=known)
        self.assertIn('merge_pdfs', names)
        self.assertEqual(len(names), len(CORE_TOOL_PRIORITY))

    def test_decl_cache_sees_in_place_parameter_edit(self):
        entry = _registry._tools['get_weather']
        saved = copy.deepcopy(entry['parameters'])
        try:
            props = entry['parameters'].get('properties', {})
            self.assertTrue(props)
            first = next(iter(props))
            props[first]['description'] = 'ER-MUTATED-DESC'
            decls = gemini_decl_for_names(_registry, ['get_weather'])
            self.assertIn('ER-MUTATED-DESC', str(decls))
        finally:
            entry['parameters'] = saved

    def test_resident_labelling_matches_profile(self):
        names = _resident_names(_registry)
        self.assertTrue(names)
        self.assertTrue(names <= {
            d['name'] for d in _registry.get_declarations()})


if __name__ == '__main__':
    unittest.main()
