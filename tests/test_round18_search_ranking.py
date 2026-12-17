import collections
import os
import tempfile
import unittest

try:
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.toolbox_tokens import (
        TOOL_SYNONYMS, _negative_forbidden, rank_tools_keyword)
    from core.memory.knowledge import KnowledgeStore
    from core.memory.memory import MemoryStore
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")

CASES = [
    ('negation', 'do not open chrome open firefox instead', ('launch_application',)),
    ('negation', 'close spotify not chrome', ('close_application',)),
    ('negation', 'turn up the volume do not mute it', ('adjust_volume',)),
    ('negation', 'mute the sound do not pause the music', ('adjust_volume', 'set_volume_level', 'media_control')),
    ('negation', 'pause the music do not close spotify', ('media_control',)),
    ('negation', 'take a screenshot do not record the screen', ('take_screenshot',)),
    ('negation', 'record my voice not my screen', ('record_audio', 'voice_note')),
    ('negation', 'search my notes not the web for the wifi password', ('ask_my_notes', 'use_my_notes', 'notes')),
    ('negation', 'search the web not my notes for wifi routers', ('web_search',)),
    ('negation', 'email priya do not whatsapp her', ('send_email',)),
    ('negation', 'whatsapp priya do not email her', ('social_send',)),
    ('negation', 'read my unread email do not mark anything read', ('get_unread_email',)),
    ('negation', 'draft a reply do not send anything', ('save_email_draft',)),
    ('negation', 'delete that file do not move it to the recycle bin', ('file_control', 'shred_file')),
    ('negation', 'move the file do not delete it', ('file_control',)),
    ('negation', 'rename the file do not copy it', ('file_control', 'batch_rename')),
    ('negation', 'copy the file do not move the original', ('file_control',)),
    ('negation', 'lock the pc do not shut it down', ('lock_screen',)),
    ('negation', 'restart the pc do not shut it down', ('power_control',)),
    ('negation', 'put the pc to sleep do not turn it off', ('power_control',)),
    ('negation', 'turn off the fan not the lights', ('home_control',)),
    ('negation', 'dim the lights do not turn them off', ('home_control',)),
    ('negation', 'make the screen brighter do not change the resolution', ('set_brightness',)),
    ('negation', 'change the resolution do not touch the brightness', ('set_resolution',)),
    ('negation', 'set a timer not a reminder for ten minutes', ('set_timer', 'countdown')),
    ('negation', 'set a reminder not a timer for tomorrow', ('set_reminder',)),
    ('negation', 'cancel the timer do not cancel my reminder', ('cancel_timer',)),
    ('negation', 'snooze the alarm do not dismiss it', ('snooze_alarm',)),
    ('negation', 'dismiss the alarm do not snooze it', ('dismiss_alarm',)),
    ('negation', 'remember this fact do not write a note', ('remember_user_fact',)),
    ('negation', 'take a note do not remember it as a fact', ('notes',)),
    ('negation', 'forget that fact do not delete my notes', ('forget_fact',)),
    ('negation', 'translate this to hindi do not speak it aloud', ('translations',)),
    ('negation', 'speak this aloud do not translate it', ('speak_text',)),
    ('negation', 'type this into notepad do not copy it to the clipboard', ('type_text',)),
    ('negation', 'copy this to the clipboard do not type it anywhere', ('write_clipboard',)),
    ('negation', 'read what i copied do not paste anything', ('read_clipboard',)),
    ('negation', 'clear the clipboard do not copy anything new', ('clear_clipboard',)),
    ('negation', 'open the folder not the file inside it', ('open_path',)),
    ('negation', 'open the website not the local file', ('open_url',)),
    ('negation', 'download the file do not open it', ('download_file',)),
    ('negation', 'print this document do not email it', ('print_file', 'print_this')),
    ('negation', 'scan this page do not print it', ('scan_page',)),
    ('negation', 'merge the pdfs do not split them', ('merge_pdfs',)),
    ('negation', 'split the pdf do not merge anything', ('split_pdf',)),
    ('negation', 'resize the image do not crop it', ('resize_image',)),
    ('negation', 'crop the image do not resize it', ('crop_image',)),
    ('negation', 'compress the photo do not convert it', ('compress_image',)),
    ('negation', 'convert the image to png do not compress it', ('convert_image',)),
    ('negation', 'zip the folder do not delete the originals', ('zip_control',)),
    ('negation', 'back up my documents do not sync them', ('backup_files',)),
    ('negation', 'check the weather do not check the news', ('get_weather',)),
    ('negation', 'read the news headlines do not check the weather', ('get_news_headlines',)),
    ('negation', 'what time is it here not in tokyo', ('get_current_time_date',)),
    ('negation', 'what time is it in tokyo not here', ('world_clock',)),
    ('negation', 'convert dollars to rupees not miles to kilometres', ('unit_convert',)),
    ('negation', 'how much battery is left do not check battery health', ('battery_info',)),
    ('negation', 'check battery health not the charge level', ('battery_health',)),
    ('negation', 'play jazz do not play a game', ('play_music',)),
    ('negation', 'play minesweeper do not play music', ('play_game',)),
    ('negation', 'compose a song do not play one', ('compose_song',)),
    ('negation', 'draw a picture do not generate a wallpaper', ('create_art',)),
    ('negation', 'make a wallpaper do not draw a picture', ('make_wallpaper',)),
    ('negation', 'schedule a meeting do not cancel anything', ('create_calendar_event',)),
    ('negation', 'cancel the meeting do not reschedule it', ('cancel_calendar_event',)),
    ('negation', 'reschedule the meeting do not cancel it', ('reschedule_calendar_event',)),
    ('negation', 'show my calendar today not tomorrow', ('get_todays_schedule',)),
    ('negation', 'show upcoming meetings not todays schedule', ('get_upcoming_events',)),
    ('negation', 'call mum on the phone do not message her', ('phone_link_call',)),
    ('negation', 'message mum on whatsapp do not call her', ('social_send',)),
    ('negation', 'ring my phone do not call anyone', ('ring_my_phone', 'find_my_phone')),
    ('negation', 'maximize the window do not minimize it', ('window_control',)),
    ('negation', 'minimize this window do not close it', ('window_control',)),
    ('negation', 'close this window do not minimize it', ('close_application', 'window_control')),
    ('negation', 'instead of emailing him send a whatsapp message', ('social_send',)),
    ('negation', 'instead of searching the web search my files', ('find_files', 'search_file_contents', 'search_indexed_files')),
    ('negation', 'instead of a timer set a reminder', ('set_reminder',)),
    ('negation', 'no music just silence mute everything', ('adjust_volume', 'set_volume_level', 'media_control')),
    ('composition', 'find my passport scan and print it', ('find_files', 'search_indexed_files')),
    ('composition', 'check my email and summarise anything urgent', ('get_unread_email', 'get_email_triage')),
    ('composition', 'look at my calendar and find a free hour tomorrow', ('get_todays_schedule', 'get_upcoming_events', 'find_free_slots')),
    ('composition', 'take a screenshot and email it to priya', ('take_screenshot',)),
    ('composition', 'search the web for flights and note the cheapest', ('web_search',)),
    ('composition', 'open chrome go to youtube and play lofi', ('browser_control', 'launch_application')),
    ('composition', 'read this pdf and summarise the key points', ('read_pdf_text', 'summarise_text', 'ask_about_file')),
    ('composition', 'find duplicate files and tell me how much space they take', ('find_duplicates',)),
    ('composition', 'check disk space and clean temp files if low', ('drive_info', 'disk_health', 'clean_temp_files')),
    ('composition', 'write a poem and save it as a note', ('notes', 'write_file')),
    ('composition', 'translate this paragraph and type it into the document', ('translations',)),
    ('composition', 'record a voice note and send it to mum on whatsapp', ('voice_note', 'record_audio')),
    ('composition', 'check the weather and set a reminder to carry an umbrella', ('get_weather',)),
    ('composition', 'find the invoice in my email and download the attachment', ('search_email',)),
    ('composition', 'summarise my inbox and draft replies to the urgent ones', ('get_email_triage',)),
    ('composition', 'open the report spreadsheet and add todays expenses', ('open_path', 'find_files')),
    ('composition', 'back up my photos then empty the recycle bin', ('backup_files',)),
    ('composition', 'check my battery and dim the screen if it is low', ('battery_info',)),
    ('composition', 'search my notes for the landlord number and call him', ('ask_my_notes', 'use_my_notes', 'notes')),
    ('composition', 'create a presentation about cats and open it', ('write_file',)),
    ('composition', 'write a script to rename files and run it', ('write_file',)),
    ('composition', 'download the report pdf and read the first page', ('download_file',)),
    ('composition', 'check upcoming meetings and remind me before each', ('get_upcoming_events',)),
    ('composition', 'find files containing invoice and zip them', ('search_file_contents', 'search_indexed_files')),
    ('composition', 'take a photo with the webcam and set it as wallpaper', ('webcam_snapshot',)),
    ('composition', 'play some music and turn down the lights', ('play_music',)),
    ('composition', 'check the news and read the top headline aloud', ('get_news_headlines',)),
    ('composition', 'convert this image to png and resize it smaller', ('convert_image',)),
    ('composition', 'merge these pdfs and email the result', ('merge_pdfs',)),
    ('composition', 'scan this document and save it in my documents folder', ('scan_page',)),
    ('composition', 'look at my screen and tell me what app is open', ('get_active_window', 'screen_look', 'ask_screen')),
    ('composition', 'find my resume email it to priya and remind me tomorrow', ('find_files', 'search_indexed_files')),
    ('composition', 'check wifi speed and restart the router if slow', ('speed_test', 'wifi_info', 'network_quality')),
    ('composition', 'list my reminders and cancel the old ones', ('list_timers', 'whats_pending')),
    ('composition', 'read my notes about the trip and make a packing list', ('notes', 'ask_my_notes', 'use_my_notes')),
    ('composition', 'calculate my expenses this month and make a spreadsheet', ('expense_log',)),
    ('composition', 'search youtube for yoga and play the first video', ('browser_control',)),
    ('composition', 'open spotify and play my liked songs', ('launch_application', 'play_music')),
    ('composition', 'check stock price of reliance and note it down', ('get_stock_quote',)),
    ('composition', 'find the largest files and ask me before deleting', ('largest_files',)),
    ('composition', 'transcribe this recording and summarise it', ('transcribe_audio',)),
    ('composition', 'read the text in this screenshot and copy it', ('ocr_file', 'ocr_screen', 'screenshot_to_text_note')),
    ('composition', 'set a timer for pasta and play music while waiting', ('set_timer', 'countdown')),
    ('composition', 'check my calendar tomorrow and plan my day around it', ('get_upcoming_events', 'create_plan')),
    ('composition', 'download the attachment and open it', ('download_email_attachment',)),
    ('composition', 'find contact details for priya and email her', ('list_contacts', 'contact_card', 'search_email')),
    ('composition', 'zip my documents folder and back it up', ('zip_control',)),
    ('composition', 'check system info and tell me why the pc is slow', ('get_system_info', 'top_processes', 'fix_pc')),
    ('composition', 'open the browser search for train times and note them', ('browser_control', 'web_search')),
    ('composition', 'make flashcards from my notes and quiz me', ('make_flashcards_from_notes',)),
    ('trap', 'what is the exchange rate for dollars', ('unit_convert', 'web_search')),
    ('trap', 'how many rupees is 100 dollars', ('unit_convert',)),
    ('trap', 'convert 72 fahrenheit to celsius', ('unit_convert', 'oven_temp_convert')),
    ('trap', 'what temperature should i bake bread at in celsius', ('oven_temp_convert', 'cooking_time_per_weight')),
    ('trap', 'how long do i boil rice', ('cooking_time_per_weight', 'egg_timer_math')),
    ('trap', 'scale this recipe for 8 people', ('recipe_scale',)),
    ('trap', 'what can i substitute for butter', ('spice_substitute',)),
    ('trap', 'split the bill among four friends', ('split_bill',)),
    ('trap', 'calculate tip on a 1200 rupee bill', ('tip_and_tax',)),
    ('trap', 'what is my bmi', ('bmi_calculator',)),
    ('trap', 'compound interest on 50000 for 5 years', ('compound_interest', 'compound_growth')),
    ('trap', 'monthly payment for a home loan', ('loan_payment', 'loan_calculator')),
    ('trap', 'how much rent should each of us pay', ('rent_split',)),
    ('trap', 'when does the sun rise tomorrow', ('sunrise_sunset',)),
    ('trap', 'what phase is the moon tonight', ('moon_phase',)),
    ('trap', 'how far is delhi from mumbai', ('distance_between',)),
    ('trap', 'how long to drive 300 km at 60 kmph', ('speed_distance_time', 'journey_time')),
    ('trap', 'convert 5 pm ist to london time', ('timezone_convert', 'world_clock')),
    ('trap', 'what is the time difference between india and japan', ('timezone_convert', 'world_clock')),
    ('trap', 'spell my name in nato alphabet', ('nato_spell',)),
    ('trap', 'convert 2024 to roman numerals', ('roman_convert',)),
    ('trap', 'encode this text in base64', ('base64_codec',)),
    ('trap', 'decode this base64 string', ('base64_codec',)),
    ('trap', 'make this text uppercase', ('case_convert',)),
    ('trap', 'count words in this paragraph', ('text_stats',)),
    ('trap', 'how strong is this password', ('password_strength',)),
    ('trap', 'generate a uuid', ('uuid_generate', 'generate_uuid')),
    ('trap', 'explain this cron expression', ('cron_explain',)),
    ('trap', 'test this regex against the text', ('regex_test',)),
    ('trap', 'convert decimal 255 to hex', ('base_convert',)),
    ('trap', 'what is this ip subnet range', ('ip_subnet_calc',)),
    ('trap', 'check if this website is up', ('website_status',)),
    ('trap', 'when does the ssl certificate expire', ('ssl_cert_info',)),
    ('trap', 'ping google dot com', ('ping_host',)),
    ('trap', 'flush the dns cache', ('dns_flush',)),
    ('trap', 'renew my ip address', ('ip_renew',)),
    ('trap', 'which process is using port 8080', ('find_process_on_port',)),
    ('trap', 'list devices on my network', ('list_local_devices', 'scan_wifi_networks')),
    ('trap', 'scan for wifi networks', ('scan_wifi_networks',)),
    ('trap', 'connect to the home wifi', ('connect_wifi',)),
    ('trap', 'forget the cafe wifi network', ('forget_wifi',)),
    ('trap', 'show saved wifi passwords', ('saved_wifi_networks',)),
    ('trap', 'turn on bluetooth', ('bluetooth_devices', 'network_control')),
    ('trap', 'list bluetooth devices', ('bluetooth_devices',)),
    ('trap', 'eject the usb drive safely', ('eject_drive', 'safe_eject_all')),
    ('trap', 'how much free space on drive c', ('drive_info',)),
    ('trap', 'check disk health', ('disk_health',)),
    ('trap', 'list installed apps', ('list_installed_apps',)),
    ('trap', 'uninstall spotify', ('uninstall_app',)),
    ('trap', 'check for app updates', ('list_app_updates',)),
    ('trap', 'what starts automatically with windows', ('list_startup_programs',)),
    ('trap', 'disable spotify from startup', ('set_startup_program',)),
    ('trap', 'list windows services', ('service_control', 'list_services')),
    ('trap', 'restart the print spooler service', ('service_control',)),
    ('trap', 'show environment variables', ('env_var',)),
    ('trap', 'read the registry key for startup', ('registry_read',)),
    ('trap', 'create a system restore point', ('create_restore_point',)),
    ('trap', 'list restore points', ('list_restore_points',)),
    ('trap', 'check windows update status', ('windows_update_status',)),
    ('trap', 'what is keeping my pc awake', ('power_requests',)),
    ('trap', 'enable hibernate', ('hibernate_setting',)),
    ('trap', 'turn off fast startup', ('fast_startup_control',)),
    ('trap', 'list user accounts on this pc', ('list_users',)),
    ('trap', 'list installed fonts', ('list_fonts',)),
    ('trap', 'show my hardware specs', ('hardware_info', 'get_system_info')),
    ('trap', 'what gpu do i have', ('gpu_info', 'hardware_info')),
    ('trap', 'list device drivers', ('list_drivers',)),
    ('trap', 'set screen timeout to 10 minutes', ('set_screen_timeout',)),
    ('trap', 'change refresh rate to 144 hz', ('set_refresh_rate',)),
    ('trap', 'rotate the display to portrait', ('set_screen_rotation',)),
    ('trap', 'make this window always on top', ('window_always_on_top',)),
    ('trap', 'make this window transparent', ('window_opacity',)),
    ('trap', 'tile windows side by side', ('tile_windows',)),
    ('trap', 'move this window to the second monitor', ('move_window_to_monitor',)),
    ('trap', 'save my window layout', ('save_window_layout',)),
    ('trap', 'restore my window layout', ('restore_window_layout',)),
    ('trap', 'add a bookmark for this page', ('add_bookmark',)),
    ('trap', 'show my browser bookmarks', ('browser_bookmarks',)),
    ('trap', 'show browser history', ('browser_history',)),
    ('trap', 'extract the main article from this page', ('extract_article',)),
    ('trap', 'read this page aloud', ('read_page_aloud',)),
    ('trap', 'unshorten this link', ('link_unshorten',)),
    ('trap', 'check this link for safety', ('sniff_link', 'link_health_check', 'check_url_blocked')),
    ('trap', 'where is this ip address located', ('ip_geolocate',)),
    ('trap', 'show an archived version of this page', ('wayback_lookup',)),
    ('trap', 'summarise this youtube video', ('summarise_youtube_video',)),
    ('trap', 'transcribe this youtube video', ('transcribe_video', 'summarise_youtube_video')),
    ('paraphrase', 'crank up the sound a bit', ('adjust_volume',)),
    ('paraphrase', 'hush the speakers', ('adjust_volume', 'set_volume_level')),
    ('paraphrase', 'my screen is too dark', ('set_brightness',)),
    ('paraphrase', 'bring up chrome for me', ('launch_application',)),
    ('paraphrase', 'get rid of that app window', ('close_application',)),
    ('paraphrase', 'snap a picture of my screen', ('take_screenshot',)),
    ('paraphrase', 'grab a photo with the camera', ('webcam_snapshot',)),
    ('paraphrase', 'jot this down somewhere', ('notes',)),
    ('paraphrase', 'keep this in mind for later', ('remember_user_fact',)),
    ('paraphrase', 'what have you got stored about me', ('recall_memories',)),
    ('paraphrase', 'any new mail come in', ('get_unread_email',)),
    ('paraphrase', 'what does my day look like', ('get_todays_schedule', 'get_morning_briefing')),
    ('paraphrase', 'am i busy tomorrow afternoon', ('find_free_slots', 'get_upcoming_events')),
    ('paraphrase', 'put a meeting on my calendar friday', ('create_calendar_event',)),
    ('paraphrase', 'push my 3 pm meeting to 5 pm', ('reschedule_calendar_event',)),
    ('paraphrase', 'drop the meeting with rahul', ('cancel_calendar_event',)),
    ('paraphrase', 'wake me at six tomorrow', ('set_timer', 'set_reminder')),
    ('paraphrase', 'nudge me in half an hour', ('set_reminder', 'set_timer')),
    ('paraphrase', 'how long until my next meeting', ('get_upcoming_events', 'get_todays_schedule')),
    ('paraphrase', 'find that pdf about taxes', ('find_files', 'search_indexed_files')),
    ('paraphrase', 'where did i save the report', ('find_files', 'recent_files')),
    ('paraphrase', 'bin the old downloads', ('file_control', 'clean_temp_files')),
    ('paraphrase', 'tidy up my desktop files', ('file_control', 'organise_photos')),
    ('paraphrase', 'squeeze this photo down', ('compress_image',)),
    ('paraphrase', 'make this picture smaller', ('resize_image', 'compress_image')),
    ('paraphrase', 'turn this photo into a png', ('convert_image',)),
    ('paraphrase', 'stitch these pdfs together', ('merge_pdfs',)),
    ('paraphrase', 'break this pdf apart', ('split_pdf',)),
    ('paraphrase', 'put some tunes on', ('play_music',)),
    ('paraphrase', 'skip to the next track', ('media_control',)),
    ('paraphrase', 'hold the music for a sec', ('media_control',)),
    ('paraphrase', 'kill the lights in the bedroom', ('home_control',)),
    ('paraphrase', 'is it going to pour today', ('get_weather',)),
    ('paraphrase', 'whats happening in the world', ('get_news_headlines',)),
    ('paraphrase', 'look that up for me online', ('web_search',)),
    ('paraphrase', 'take me to the bbc website', ('open_url',)),
    ('paraphrase', 'ring mum up', ('phone_link_call',)),
    ('paraphrase', 'shoot priya a whatsapp', ('social_send',)),
    ('paraphrase', 'fire off an email to the team', ('send_email',)),
    ('paraphrase', 'save that as a draft for now', ('save_email_draft',)),
    ('paraphrase', 'how is the machine doing', ('get_system_info',)),
    ('paraphrase', 'what is hogging the cpu', ('top_processes',)),
    ('paraphrase', 'my internet feels sluggish', ('speed_test', 'network_quality')),
    ('paraphrase', 'which network am i on', ('wifi_info',)),
    ('paraphrase', 'how much juice is left in the laptop', ('battery_info',)),
    ('paraphrase', 'secure my computer while i step away', ('lock_screen',)),
    ('paraphrase', 'power down the machine', ('power_control',)),
    ('paraphrase', 'give the pc a reboot', ('power_control',)),
    ('paraphrase', 'darken the display a little', ('set_brightness',)),
    ('paraphrase', 'switch the look to dark', ('toggle_dark_mode', 'app_settings')),
    ('paraphrase', 'change the backdrop picture', ('set_wallpaper',)),
    ('paraphrase', 'keep the screen from sleeping', ('keep_awake',)),
    ('paraphrase', 'silence notifications for an hour', ('set_focus_assist',)),
    ('paraphrase', 'what did i copy just now', ('read_clipboard',)),
    ('paraphrase', 'stick this text on the clipboard', ('write_clipboard',)),
    ('paraphrase', 'wipe the clipboard clean', ('clear_clipboard',)),
    ('paraphrase', 'say that out loud', ('speak_text',)),
    ('paraphrase', 'read the selected text to me', ('read_selection_aloud',)),
    ('paraphrase', 'what does this image say', ('ocr_file', 'ocr_screen')),
    ('paraphrase', 'pull the words out of this photo', ('ocr_file',)),
    ('paraphrase', 'make me a strong password', ('generate_password',)),
    ('paraphrase', 'toss a coin', ('random_choice', 'coin_decision')),
    ('paraphrase', 'throw the dice', ('roll_dice', 'dice_roller_plus')),
    ('paraphrase', 'sketch a cat for me', ('create_art',)),
    ('paraphrase', 'write me a little tune', ('compose_song', 'generate_melody')),
    ('paraphrase', 'put milk on the grocery list', ('grocery_list', 'shopping_list')),
    ('paraphrase', 'add eggs to my shopping list', ('shopping_list', 'grocery_list')),
    ('paraphrase', 'how are my savings goals', ('savings_goal', 'goal_tracker')),
    ('paraphrase', 'log a 500 rupee expense', ('expense_log',)),
    ('paraphrase', 'what have i been spending on', ('expense_log',)),
    ('paraphrase', 'is this machine protected', ('security_status',)),
    ('paraphrase', 'run a security check', ('security_status',)),
    ('paraphrase', 'empty the trash bin', ('empty_recycle_bin',)),
    ('paraphrase', 'fetch that file from the link', ('download_file',)),
    ('paraphrase', 'archive this folder into a zip', ('zip_control',)),
    ('paraphrase', 'how big is that folder', ('folder_size',)),
    ('paraphrase', 'any copies of the same file lying around', ('find_duplicates',)),
    ('paraphrase', 'recent stuff i opened', ('recent_files',)),
    ('paraphrase', 'do the maths 128 divided by 8', ('quick_math',)),
    ('paraphrase', 'how many days till my birthday', ('date_calculator', 'birthday_radar')),
    ('paraphrase', 'start timing this', ('stopwatch',)),
    ('paraphrase', 'count down from sixty', ('countdown', 'set_timer')),
    ('paraphrase', 'focus mode for twenty five minutes', ('pomodoro', 'focus_session')),
]

HOLDOUT = [
    ('holdout', 'turn the fan speed up', ('home_control',)),
    ('holdout', 'what is the humidity in the bedroom', ('home_state', 'home_list', 'home_control')),
    ('holdout', 'show me all smart devices', ('home_list',)),
    ('holdout', 'is the front door locked', ('home_state', 'home_list')),
    ('holdout', 'how many unread messages on whatsapp', ('social_send', 'phone_notifications')),
    ('holdout', 'read my latest whatsapp message', ('social_send',)),
    ('holdout', 'what did priya say on whatsapp', ('social_send',)),
    ('holdout', 'archive this email', ('snooze_email', 'search_email', 'get_unread_email')),
    ('holdout', 'mark that email as unread', ('snooze_email', 'search_email')),
    ('holdout', 'forward this email to rahul', ('send_email',)),
    ('holdout', 'add priya to the meeting invite', ('update_calendar_event', 'event_guest')),
    ('holdout', 'who is invited to tomorrows meeting', ('get_upcoming_events', 'event_guest')),
    ('holdout', 'block two hours for deep work friday', ('create_calendar_event', 'focus_session')),
    ('holdout', 'how many meetings do i have this week', ('get_upcoming_events',)),
    ('holdout', 'rename this photo to beach sunset', ('file_control', 'batch_rename')),
    ('holdout', 'move all pdfs to the documents folder', ('file_control',)),
    ('holdout', 'show hidden files in this folder', ('find_files', 'open_path')),
    ('holdout', 'what changed in this folder recently', ('recent_files', 'folder_diff')),
    ('holdout', 'compare these two files', ('compare_files', 'text_diff')),
    ('holdout', 'what is different between these folders', ('folder_diff',)),
    ('holdout', 'extract images from this pdf', ('pdf_extract_images',)),
    ('holdout', 'rotate this pdf ninety degrees', ('rotate_pdf',)),
    ('holdout', 'how many pages in this pdf', ('pdf_info',)),
    ('holdout', 'remove metadata from this photo', ('strip_image_metadata',)),
    ('holdout', 'blur faces in this photo', ('photo_face_blur',)),
    ('holdout', 'make a collage of these photos', ('make_collage',)),
    ('holdout', 'add a watermark to this image', ('watermark_image',)),
    ('holdout', 'trim the first ten seconds of this audio', ('audio_trim',)),
    ('holdout', 'fade out this song at the end', ('audio_fade',)),
    ('holdout', 'speed up this recording', ('audio_speed_change',)),
    ('holdout', 'remove silence from this recording', ('silence_trim',)),
    ('holdout', 'cut the boring parts from this video', ('video_silence_cut',)),
    ('holdout', 'add captions to this video', ('video_captions',)),
    ('holdout', 'upload this video to youtube', ('upload_youtube_video',)),
    ('holdout', 'what is my public ip and location', ('public_ip', 'ip_geolocate')),
    ('holdout', 'trace the route to google', ('trace_route',)),
    ('holdout', 'is port 443 open on this host', ('check_port',)),
    ('holdout', 'list network adapters', ('network_adapters',)),
    ('holdout', 'turn on the vpn', ('vpn_control',)),
    ('holdout', 'wake the desktop pc over the network', ('wake_on_lan',)),
    ('holdout', 'share this folder on the network', ('list_network_shares', 'sync_folder')),
    ('holdout', 'how long has the pc been running', ('get_system_info', 'startup_time_report')),
    ('holdout', 'which apps crashed recently', ('app_crash_digest', 'system_event_log')),
    ('holdout', 'show recent system errors', ('system_event_log',)),
    ('holdout', 'schedule a task to run every morning', ('task_scheduler_control', 'save_routine')),
    ('holdout', 'what is using all the disk space', ('largest_files', 'folder_size_map', 'disk_write_hogs')),
    ('holdout', 'test my microphone', ('mic_check', 'calibrate_microphone')),
    ('holdout', 'test the speakers', ('speaker_check',)),
    ('holdout', 'how noisy is the room', ('room_noise_level',)),
    ('holdout', 'translate this meeting live', ('translate_meeting',)),
    ('holdout', 'start recording the meeting', ('start_meeting', 'record_audio')),
    ('holdout', 'summarise the meeting recording', ('summarise_meeting_recording',)),
    ('holdout', 'do not disturb me during the meeting', ('set_focus_assist',)),
    ('holdout', 'remind me to water plants every sunday', ('set_reminder', 'plant_care_log')),
    ('holdout', 'log that i drank two glasses of water', ('water_intake_math', 'habit_track')),
    ('holdout', 'track my daily steps goal', ('step_goal_math', 'habit_track')),
    ('holdout', 'how many calories in a banana', ('web_search',)),
    ('holdout', 'convert 3 cups to millilitres', ('unit_convert',)),
    ('holdout', 'what is fifteen percent of 2400', ('quick_math',)),
    ('holdout', 'spell necessary', ('spelling_bee', 'nato_spell')),
]

CLUSTERS = {
    "invoice": ("invoice payment total due rupees client billing amount tax",
                ["march website design", "april logo design",
                 "may hosting renewal", "june consulting hours",
                 "july photography shoot", "august writing project",
                 "september app prototype", "october video editing",
                 "november branding pack", "december support contract"]),
    "travel": ("trip flight hotel itinerary train airport journey booking",
               ["kyoto shrine bamboo", "goa beach shack",
                "manali snow trek", "kerala houseboat backwaters",
                "jaipur fort palace", "udaipur lake boat",
                "rishikesh river rafting", "hampi ruins temple",
                "coorg coffee estate", "ladakh mountain pass"]),
    "health": ("doctor appointment clinic report medicine checkup health",
               ["dentist cleaning teeth", "eye vision glasses",
                "blood test sugar", "knee physiotherapy exercise",
                "skin allergy cream", "ear hearing test",
                "heart ecg scan", "thyroid hormone levels",
                "vitamin deficiency diet", "back posture chair"]),
    "home": ("house rent maintenance society flat landlord repair",
             ["plumber leakage bathroom", "electrician wiring switch",
              "painter walls bedroom", "carpenter wardrobe door",
              "cleaner deep cleaning kitchen",
              "pest control cockroach", "water purifier filter",
              "air conditioner service", "balcony garden plants",
              "parking slot allotment"]),
    "work": ("meeting project deadline team client presentation report",
             ["quarterly sales review", "product launch plan",
              "hiring interview schedule", "budget approval finance",
              "design mockup feedback", "code release checklist",
              "customer support tickets", "marketing campaign ideas",
              "training session agenda", "office relocation plan"]),
    "food": ("recipe ingredients cooking kitchen taste spices dish",
             ["paneer butter masala", "biryani rice saffron",
              "dosa batter fermentation", "pasta tomato basil",
              "salad cucumber lemon", "soup mushroom cream",
              "cake chocolate baking", "curry coconut fish",
              "noodles hakka vegetables", "sandwich grilled cheese"]),
    "money": ("bank account savings investment interest balance finance",
              ["mutual fund sip", "fixed deposit maturity",
               "credit card statement", "home loan emi",
               "insurance premium renewal", "tax return deductions",
               "pension retirement corpus",
               "stock portfolio dividends", "emergency fund goal",
               "gold purchase savings"]),
    "study": ("exam notes chapter revision study questions syllabus",
              ["physics mechanics formulas",
               "chemistry organic reactions", "biology cell diagram",
               "history freedom movement", "geography rivers map",
               "maths algebra equations", "english grammar tenses",
               "computer science algorithms",
               "economics supply demand", "hindi poetry summary"]),
}

SEARCH_QUERIES = [
    ("invoice march website", {"invoice_0.txt"}),
    ("bill for logo design", {"invoice_1.txt"}),
    ("invoices payment due", {f"invoice_{i}.txt" for i in range(10)}),
    ("kyoto shrine", {"travel_0.txt"}),
    ("beach trip goa", {"travel_1.txt"}),
    ("houseboat kerala", {"travel_3.txt"}),
    ("dentist teeth cleaning", {"health_0.txt"}),
    ("doctor for knee pain physiotherapy", {"health_3.txt"}),
    ("blood sugar test", {"health_2.txt"}),
    ("plumber bathroom leakage", {"home_0.txt"}),
    ("air conditioner service", {"home_7.txt"}),
    ("quarterly sales meeting", {"work_0.txt"}),
    ("hiring interviews", {"work_2.txt"}),
    ("paneer recipe", {"food_0.txt"}),
    ("chocolate cake baking", {"food_6.txt"}),
    ("mutual fund investment", {"money_0.txt"}),
    ("home loan emi", {"money_3.txt"}),
    ("physics formulas exam", {"study_0.txt"}),
    ("algebra equations", {"study_5.txt"}),
    ("invoce march", {"invoice_0.txt"}),
    ("kyto shrine", {"travel_0.txt"}),
    ("dentst cleaning", {"health_0.txt"}),
    ("reciepe paneer", {"food_0.txt"}),
    ("the invoice from september for the app", {"invoice_6.txt"}),
    ("what about the houseboat trip", {"travel_3.txt"}),
    ("appointment for eyes and glasses", {"health_1.txt"}),
    ("repair the bathroom leakage", {"home_0.txt"}),
    ("presentation for product launch", {"work_1.txt"}),
    ("savings for emergency", {"money_8.txt"}),
    ("notes on organic chemistry", {"study_1.txt"}),
]


def _routing_stats(cases):
    stats = collections.defaultdict(lambda: [0, 0, 0, 0])
    misses = []
    for category, query, expected in cases:
        ranked = rank_tools_keyword(_registry, query, limit=8)
        row = stats[category]
        row[3] += 1
        row[0] += bool(ranked) and ranked[0] in expected
        row[1] += any(name in expected for name in ranked[:3])
        row[2] += any(name in expected for name in ranked[:8])
        if not any(name in expected for name in ranked[:3]):
            misses.append((query, expected, ranked[:3]))
    return stats, misses


class TestRoutingCorpus(unittest.TestCase):
    def test_corpus_shape_and_tools_exist(self):
        self.assertEqual(len(CASES), 298)
        self.assertEqual(len(HOLDOUT), 60)
        names = {d["name"] for d in _registry.get_declarations()}
        for _category, query, expected in CASES + HOLDOUT:
            for name in expected:
                self.assertIn(name, names, query)

    def test_synonym_table_shape(self):
        for name, phrases in TOOL_SYNONYMS.items():
            self.assertIsInstance(phrases, tuple, name)
            for phrase in phrases:
                self.assertIsInstance(phrase, str, name)
                self.assertTrue(phrase.strip(), name)

    def test_accuracy_floors(self):
        stats, misses = _routing_stats(CASES)
        total = [sum(row[i] for row in stats.values())
                 for i in range(4)]
        self.assertGreaterEqual(total[0] / total[3], 0.90, misses)
        self.assertGreaterEqual(total[1] / total[3], 0.97, misses)
        self.assertGreaterEqual(total[2] / total[3], 0.99, misses)
        for category, row in stats.items():
            self.assertGreaterEqual(row[1] / row[3], 0.90,
                                    (category, misses))

    def test_holdout_floors(self):
        stats, misses = _routing_stats(HOLDOUT)
        row = stats["holdout"]
        self.assertGreaterEqual(row[0] / row[3], 0.38, misses)
        self.assertGreaterEqual(row[1] / row[3], 0.58, misses)
        self.assertGreaterEqual(row[2] / row[3], 0.78, misses)

    def test_negated_signal_never_forbids(self):
        forbidden, _reasons = _negative_forbidden(
            "email priya do not whatsapp her")
        self.assertNotIn("send_email", forbidden)
        forbidden, _reasons = _negative_forbidden(
            "take a screenshot do not record the screen")
        self.assertNotIn("take_screenshot", forbidden)
        forbidden, _reasons = _negative_forbidden(
            "send a whatsapp message to mom")
        self.assertIn("send_email", forbidden)


class TestSearchRelevance(unittest.TestCase):
    def test_document_search_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = KnowledgeStore(db_path=os.path.join(tmp, "k.db"))
            for cluster, (shared, variants) in CLUSTERS.items():
                for index, variant in enumerate(variants):
                    title = f"{cluster}_{index}.txt"
                    body = (f"{shared}. Details about {variant}. "
                            "Notes and follow up actions recorded "
                            "here for reference.")
                    store.add_document("doc:" + title, title, body,
                                       source="/tmp/" + title)
            recall = mrr = top1 = 0.0
            misses = []
            for query, relevant in SEARCH_QUERIES:
                result = store.search(query, limit=10)
                ranked = []
                for item in result["results"]:
                    if item["title"] not in ranked:
                        ranked.append(item["title"])
                hits = len(set(ranked[:5]) & relevant)
                recall += hits / min(len(relevant), 5)
                top1 += bool(ranked) and ranked[0] in relevant
                for position, name in enumerate(ranked, 1):
                    if name in relevant:
                        mrr += 1 / position
                        break
                if not ranked or ranked[0] not in relevant:
                    misses.append((query, relevant, ranked[:3]))
            count = len(SEARCH_QUERIES)
            self.assertGreaterEqual(recall / count, 0.95, misses)
            self.assertGreaterEqual(mrr / count, 0.90, misses)
            self.assertGreaterEqual(top1 / count, 0.88, misses)

    def test_fact_search_natural_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(db_path=os.path.join(tmp, "m.db"))
            facts = [
                ("personal", "dentist",
                 "dentist is dr sharma in koregaon park"),
                ("personal", "doctor", "family doctor is dr patel"),
                ("preference", "coffee",
                 "likes filter coffee without sugar"),
                ("preference", "tea", "drinks masala tea in evening"),
                ("personal", "city", "lives in pune near baner"),
                ("work", "manager", "manager is priya nair"),
                ("personal", "car", "drives a white swift car"),
                ("personal", "bike", "rides a royal enfield bike"),
                ("preference", "music", "loves old hindi songs"),
                ("personal", "birthday", "birthday is on 14 march"),
            ]
            for category, key, value in facts:
                store.save_fact(category, key, value)
            expectations = [
                ("dentist", "dentist"),
                ("coffee preference", "coffee"),
                ("where does he live city", "city"),
                ("manager name", "manager"),
                ("vehicle car", "car"),
                ("songs music", "music"),
                ("birth date birthday", "birthday"),
                ("dentst", "dentist"),
                ("cofee", "coffee"),
            ]
            for query, key in expectations:
                hits = store.search_facts(query)
                self.assertTrue(hits, query)
                self.assertEqual(hits[0]["key"], key, query)
            self.assertEqual(store.search_facts("%"), [])
            self.assertEqual(store.search_facts("zzzzqqqq"), [])


if __name__ == "__main__":
    unittest.main()
