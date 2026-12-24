# Тесты Python и чем они проверяются в Rust

Всего 295: перенесены 223, не нужны 58, остаются на Python 14. Один тест Rust часто проверяет то же, что несколько на Python.
`api::имя` – файл `src/tests/api.rs`, `asr.rs: имя` – тест внутри `src/asr.rs`. Тесты Python не удаляются, пока жива программа на Python.

Запуск: `cargo test --profile quick --lib` (без моделей, записей и сети). Модель, звук, микрофон и скачивание в них поддельные – `src/testing.rs`.
Настоящее распознавание проверяют `tests/stop.rs` и `tests/live.rs` на записи (README.md).

## test_app.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| options_change_only_while_idle_and_unknown_keys_dropped | перенесён | `api::settings_change_only_while_the_queue_is_idle` |
| add_remove_rename_cancel | перенесён | `api::a_recording_is_added_renamed_removed_and_brought_back` |
| add_messages_one_many_mixed_unsupported | перенесён | `api::what_cannot_be_added_is_said` |
| added_message_lists_and_limits_names | перенесён | `api.rs: what_is_said_about_added_files` |
| default_model_goes_to_settings_and_idle_queue | перенесён | `api::the_default_model_goes_to_new_and_idle_queues_only` |
| devices_named_by_kind_and_reason_is_not_shown | не нужен | названия видеокарт даёт сам Vulkan |
| gpu_titles_by_vendor | перенесён | `models.rs: a_card_is_called_by_its_short_name` |
| review_save_writes_next_to_recording_and_applies | перенесён | `api::saved_edits_go_to_the_files_and_voices` |
| review_apply_waits_for_the_recording_in_work | перенесён | `api::edits_wait_for_the_recording_in_work_and_look_again` |
| review_tab_draft_only_for_the_same_transcript | перенесён | `api::a_draft_belongs_to_the_transcript_it_was_made_for` |
| review_save_drops_draft_and_refuses_a_replaced_transcript | перенесён | `api::saved_edits_go_to_the_files_and_voices` |
| review_stays_with_its_model_after_another_is_chosen | перенесён | `api::edits_stay_with_the_model_they_were_opened_for` |
| recording_with_open_review_is_not_renamed | перенесён | `api::edits_stay_with_the_model_they_were_opened_for` |
| default_model_only_for_a_new_queue | перенесён | `api::the_default_model_goes_to_new_and_idle_queues_only` |
| gpu_titles_arc_and_apu | перенесён | `models.rs: a_card_is_called_by_its_short_name` |
| intel_without_openvino_can_be_chosen_but_start_sends_to_settings | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| missing_downloads_block_start_and_are_listed_for_the_window | перенесён | `models::missing_models_block_the_start_and_are_listed` |
| choose_model_fits_device_and_language | перенесён | `api::a_chosen_model_drops_the_language_it_does_not_know` |
| whisper_on_nvidia_needs_cublas_from_settings | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| openvino_row_only_with_intel_graphics | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| gigaam_v4_language_is_automatic_only | перенесён | `pipeline.rs: a_language_stays_with_models_that_know_it` |
| me_first_run_skip_rename_with_voice_and_queue | перенесён | `api::the_user_names_themselves` |
| dictaphone_recording_goes_first_with_own_speakers_and_starts | перенесён | `dictaphone::a_recording_goes_first_with_its_own_speakers_and_is_recognized` |
| unlike_voice_under_known_name_is_asked_not_saved | перенесён | `api::an_unlike_voice_under_a_known_name_is_asked_about` |
| namesakes_answer_renames_other_person_and_reapplies | перенесён | `api::an_unlike_voice_under_a_known_name_is_asked_about` |
| apply_with_unlike_voices_asks_the_page | перенесён | `api::an_unlike_voice_under_a_known_name_is_asked_about` |
| failed_apply_brings_the_draft_back | перенесён | `api::a_file_open_elsewhere_brings_the_edits_back` |
| apply_into_a_file_open_elsewhere_says_so | перенесён | `api::a_file_open_elsewhere_brings_the_edits_back` |
| queue_started_or_resumed_during_live_text_waits_for_it | перенесён | `dictaphone::the_queue_waits_while_live_text_is_on` |
| live_text_switched_off_and_on_at_once_keeps_its_beginning | перенесён | `dictaphone::live_text_switched_off_and_on_at_once_keeps_its_beginning` |
| participants_of_the_recording_go_to_its_queue_item | перенесён | `dictaphone::participants_of_the_recording_go_to_its_queue_item` |
| result_lines_for_the_recorder_with_and_without_speakers | перенесён | `api::ready_text_with_and_without_speakers` |
| rename_person_in_people_queue_and_finished_transcripts | перенесён | `api::a_person_is_renamed_in_people_the_queue_and_ready_transcripts` |
| download_blocks_start_and_openvino_rechecks_devices | перенесён | `models::download_and_start` |
| closing_hides_the_window_while_the_place_is_saved | перенесён | `dictaphone::closing_waits_for_the_stop_pressed_just_before` |
| why_a_present_card_does_not_work_is_shown_in_settings | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| start_downloads_what_is_missing_and_then_starts | перенесён | `models::download_and_start` |
| cancelled_download_stops_at_the_next_piece_and_nothing_starts | перенесён | `models::a_cancelled_download_starts_nothing` |
| removed_recording_comes_back_to_its_place | перенесён | `api::a_recording_is_added_renamed_removed_and_brought_back` |
| delete_one_transcript_keeps_the_recording_and_the_others | перенесён | `api::one_transcript_is_deleted_and_the_others_stay` |
| text_without_speakers_is_not_ready_when_speakers_are_asked | перенесён | `queue::text_without_speakers_is_not_ready_when_speakers_are_asked` |
| retry_is_not_answered_by_another_models_transcript | перенесён | `queue::retry_is_not_answered_by_another_models_transcript` |
| locked_file_keeps_the_whole_transcript | перенесён | `api::one_transcript_is_deleted_and_the_others_stay` |
| cancelling_one_download_does_not_touch_other_threads | не нужен | отмена передаётся в само скачивание, общей на потоки нет |
| start_waits_for_a_cancelled_download_to_let_go | перенесён | `models::start_waits_for_a_cancelled_download_to_let_go` |
| dropping_what_is_not_a_file_says_so | перенесён | `api::what_cannot_be_added_is_said` |
| look_is_saved_and_a_broken_value_falls_back | перенесён | `api::look_is_saved_and_a_broken_value_falls_back` |
| live_text_asks_for_the_model_the_queue_uses | перенесён | `dictaphone::live_text_needs_its_model` |

## test_asr.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| registry_and_device_check | перенесён | `asr.rs: a_discrete_card_wins_even_with_less_memory` |
| whisper_segment_converts_to_common_format | не нужен | другой движок Whisper |
| export_carries_stem_for_review_page | не нужен | страница правок прежних версий |
| whisper_shift_moves_segment_and_words_to_record_time | не нужен | другой движок Whisper; время проверяется на настоящей записи |
| default_model_and_whisper_size_flag | не нужен | командная строка Python; в Rust это отладочная программа |
| default_falls_back_to_whisper_for_what_gigaam_cannot_do | не нужен | командная строка Python; в Rust это отладочная программа |
| default_model_from_window_settings | перенесён | `api::the_default_model_goes_to_new_and_idle_queues_only` |

## test_bench_asr.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| tokens_normalise_case_punct_yo_and_hyphens | остаётся на Python | замеры точности – отдельный инструмент на Python |
| align_counts_sub_del_ins | остаётся на Python | замеры точности – отдельный инструмент на Python |
| compare_maps_speaker_numbers_and_tolerates_shifted_times | остаётся на Python | замеры точности – отдельный инструмент на Python |
| compare_window_and_lost_words | остаётся на Python | замеры точности – отдельный инструмент на Python |
| align_long_input_and_edge_cases | остаётся на Python | замеры точности – отдельный инструмент на Python |
| find_autos_takes_only_this_recordings_models | остаётся на Python | замеры точности – отдельный инструмент на Python |

## test_catalog.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| every_model_has_a_known_tag_and_speed | перенесён | `models.rs: a_missing_model_is_the_chosen_one` |
| gigaam_downloaded_only_with_all_cpu_files | перенесён | `models.rs: a_missing_model_is_the_chosen_one` |
| whisper_downloaded_by_its_cache_folder | перенесён | `models.rs: a_missing_model_is_the_chosen_one` |
| openvino_cache_listed_only_when_present | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| delete_refuses_outside_models_folder | перенесён | `models::deleting_a_model_keeps_what_the_others_need` |

## test_core.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| assign_words_by_overlap_and_fixes_single_stray_word | перенесён | `speakers.rs: words_go_to_the_larger_overlap_and_a_stray_one_is_fixed` |
| assign_words_outside_segments_takes_nearest | перенесён | `speakers.rs: words_go_to_the_larger_overlap_and_a_stray_one_is_fixed` |
| to_turns_merges_same_speaker_within_gap | перенесён | `speakers.rs: a_pause_or_another_person_starts_a_turn` |
| renumber_orders_by_first_long_segment | перенесён | `speakers.rs: numbers_follow_the_first_long_turn` |
| match_profiles_is_greedy_and_unique | перенесён | `speakers.rs: a_name_goes_to_one_person_only` |
| render_and_export_roundtrip | перенесён | `speakers.rs: edits_come_back_as_turns` |
| bench_compare_counts_edits | остаётся на Python | замеры точности – отдельный инструмент на Python |
| one_participant_with_one_person_without_voice_is_named_without_matching | перенесён | `roles::one_marked_person_without_a_saved_voice_is_named_at_once` |
| one_participant_with_saved_voice_is_checked | перенесён | `roles::a_saved_voice_decides_who_it_is_and_only_among_the_marked` |
| people_limit_voice_matching_to_them | перенесён | `roles::a_saved_voice_decides_who_it_is_and_only_among_the_marked` |
| stages | перенесён | `pipeline::people_reach_roles_and_their_voices_are_learned` |

## test_cudalibs.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| fetch_keeps_only_two_libraries_and_removes_the_wheel | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| cuda_installed_in_the_system_is_enough | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| loaded_library_is_deleted_at_the_next_start | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| broken_library_says_what_to_do | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| rtx50_without_int8_gets_float16 | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| card_is_tried_once_and_left_alone_after_a_missing_library | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |

## test_devices.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| cpu_threads_hybrid_takes_fast_core_threads | перенесён | `cpu.rs: threads_are_for_fast_cores` |
| cpu_hybrid_only_with_two_core_classes | перенесён | `cpu.rs: threads_are_for_fast_cores` |
| cpu_threads_plain_cpu_one_per_physical_core | перенесён | `cpu.rs: threads_are_for_fast_cores` |
| cpu_threads_unknown_layout_falls_back | перенесён | `cpu.rs: threads_are_for_fast_cores` |
| encoder_file_per_device | не нужен | у Rust один файл модели на все устройства |
| padding_keeps_one_input_length_per_bucket | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| unavailable_device_is_reported_before_loading | перенесён | `queue::without_the_chosen_video_card_the_processor_is_used` |
| run_log_has_numbers_only | перенесён | `queue::time_left_comes_from_the_log_of_runs` |
| fallback_model_fits_language_and_device | не нужен | командная строка Python; в Rust это отладочная программа |
| nvidia_without_nvidia_smi_asks_the_library | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| old_driver_blocks_rtx50 | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| recognition_is_pinned_to_fast_cores_only_when_it_fits_them | перенесён | `cpu.rs: whisper_gets_all_cores_and_gives_them_back` |
| pin_sets_and_releases_this_process | перенесён | `cpu.rs: whisper_gets_all_cores_and_gives_them_back` |
| full_speed_lifts_throttling_from_the_given_threads_only | не нужен | видно только замером скорости, проверено на встрече |
| cards_come_from_dxgi_and_powershell_is_the_fallback | не нужен | список видеокарт даёт Vulkan |
| dxgi_lists_real_cards_without_the_software_one | перенесён | `asr.rs: a_discrete_card_wins_even_with_less_memory` |

## test_download.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| resumes_after_dropped_connection_and_checks_sha | перенесён | `models.rs: a_cut_download_goes_on_and_a_wrong_file_is_refused` |
| complete_part_is_kept_not_downloaded_again | перенесён | `models.rs: a_cut_download_goes_on_and_a_wrong_file_is_refused` |
| oversized_part_restarts_even_on_last_attempt | перенесён | `models.rs: a_cut_download_goes_on_and_a_wrong_file_is_refused` |
| wrong_checksum_is_rejected | перенесён | `models.rs: a_cut_download_goes_on_and_a_wrong_file_is_refused` |

## test_errors.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| cli_prints_error_and_returns_1 | не нужен | командная строка Python; в Rust это отладочная программа |
| cli_passes_return_value_and_other_errors | не нужен | командная строка Python; в Rust это отладочная программа |
| progress_shows_soyka_error_without_class_name | перенесён | `progress.rs: file_shows_stages_and_the_end` |

## test_gigaam.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| group_merges_up_to_limit_and_pads_into_pauses | перенесён | `chunks.rs: pieces_end_on_the_longest_pause` |
| group_cuts_at_the_longest_pause_not_the_last_one | перенесён | `chunks.rs: pieces_end_on_the_longest_pause` |
| group_splits_overlong_speech_evenly | перенесён | `chunks.rs: pieces_end_on_the_longest_pause` |
| to_segments_breaks_on_sentence_end_gap_and_length | перенесён | `chunks.rs: phrases_end_on_a_full_stop_or_a_pause` |
| ctc_words_times_and_punctuation | не нужен | внутренности движка onnxruntime; в Rust – transcribe.cpp |
| sp_words_group_by_word_start_and_ignore_trailing_punct | не нужен | внутренности движка onnxruntime; в Rust – transcribe.cpp |
| numpy_rnnt_search_matches_model_graph | не нужен | внутренности движка onnxruntime; в Rust – transcribe.cpp |
| language_is_checked_before_any_work | перенесён | `pipeline.rs: a_language_stays_with_models_that_know_it` |
| expected_hashes_from_manifest_and_sha256sums | не нужен | внутренности движка onnxruntime; в Rust – transcribe.cpp |

## test_jobqueue.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| add_expands_folders_skips_other_files_and_duplicates | перенесён | `queue::folders_are_unfolded_and_the_same_recording_is_not_added_twice` |
| people_never_exceed_participants | перенесён | `queue::people_never_exceed_participants` |
| worker_runs_items_in_order_and_skips_done | перенесён | `queue::recordings_run_in_order_and_ready_ones_are_skipped` |
| stop_now_keeps_place_and_next_start_continues | перенесён | `queue::stop_keeps_the_place_and_the_next_start_goes_on` |
| stop_after_current_finishes_it_and_stops | перенесён | `queue::stop_after_the_current_one_finishes_it` |
| pause_holds_until_resume | перенесён | `queue::pause_holds_until_resumed` |
| rename_while_running_waits_for_the_end | перенесён | `queue::a_new_name_waits_for_the_end_of_recognition` |
| failed_item_is_marked_and_queue_goes_on | перенесён | `queue::a_failed_recording_is_marked_and_the_queue_goes_on` |
| model_that_does_not_load_stops_the_queue | перенесён | `queue::a_model_that_does_not_load_stops_the_queue` |
| missing_file_and_restart | перенесён | `queue::a_missing_file_and_starting_over` |
| estimates_from_runs_scaled_or_prior | перенесён | `queue::estimates_from_runs_scaled_or_prior` |
| snapshot_has_eta_and_run_log_feeds_it | перенесён | `queue::time_left_comes_from_the_log_of_runs` |
| model_loads_before_the_first_item_and_failure_stops | перенесён | `queue::a_model_that_does_not_load_stops_the_queue` |
| restart_survives_a_stop_over_a_full_result | перенесён | `queue::starting_over_stopped_halfway_goes_on_from_its_place` |
| error_wins_over_a_saved_place | перенесён | `queue::an_error_in_roles_wins_over_the_saved_place_and_retry_does_only_roles` |
| pause_pressed_between_items_holds_the_next | перенесён | `queue::pause_during_the_last_piece_holds_the_next_recording` |
| damaged_queue_file_and_settings_do_not_break_the_window | перенесён | `queue::an_unreadable_queue_is_kept_aside_and_told_about` |
| recognized_lists_models_with_finished_text | перенесён | `queue::only_finished_texts_of_this_recording_count` |
| result_of_a_named_model_whatever_is_chosen_now | перенесён | `queue::another_model_does_not_cancel_a_ready_transcript` |
| found_speakers_from_the_head_of_speakers_txt | перенесён | `queue::who_is_found_and_who_is_not` |
| item_of_an_old_queue_is_copied_into_its_folder_before_the_run | перенесён | `queue::a_recording_of_an_old_queue_moves_into_its_folder_before_the_run` |
| item_rules_live_in_one_place | перенесён | `queue::participants_change_only_while_the_recording_waits` |
| roles_models_needed_only_when_a_waiting_item_uses_speakers | перенесён | `queue::without_roles_models_speakers_are_refused_before_the_work` |
| people_rules_with_broken_settings_answer_instead_of_failing | перенесён | `api::damaged_settings_are_told_about_and_do_not_ask_to_download` |
| hold_keeps_the_queue_waiting_apart_from_the_users_pause | перенесён | `queue::the_dictaphone_holds_the_queue_apart_from_the_users_pause` |
| stop_is_not_stop_after_current | перенесён | `queue::stop_after_the_current_one_finishes_it` |

## test_live.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| resampler_keeps_speech_band_drops_high_and_has_no_seams | перенесён | `session.rs: resampling_in_pieces_is_seamless` |
| echo_is_same_words_at_the_same_time | перенесён | `session.rs: echo_is_the_same_words_at_the_same_time` |
| echo_from_speakers_is_dropped_own_words_kept_and_text_in_order | перенесён | `session::echo_of_the_speakers_is_dropped_and_own_words_are_kept` |
| draft_while_speaking_then_final_on_pause | перенесён | `session::a_draft_while_speaking_and_the_final_on_a_pause` |
| one_source_no_labels | перенесён | `session::a_draft_while_speaking_and_the_final_on_a_pause` |
| recorder_taps_every_written_piece_with_its_place | перенесён | `recorder.rs: a_track_keeps_its_place_and_silence` |
| tap_failure_does_not_break_recording | перенесён | `session::a_failure_inside_a_phrase_does_not_mark_it_heard` |
| hms | перенесён | `results.rs: time_and_subtitles_look_like_in_python` |
| lagging_or_broken_session_stops_taking_audio | перенесён | `session::a_session_that_cannot_keep_up_is_switched_off_once` |
| words_with_times_and_covered_spans_go_to_live_json | перенесён | `session::echo_of_the_speakers_is_dropped_and_own_words_are_kept` |
| second_session_keeps_first_one | перенесён | `session::the_second_session_keeps_the_first_one` |
| broken_or_foreign_live_json_is_ignored | перенесён | `session::a_draft_belongs_to_its_recording` |
| both_engines_of_the_model_are_accepted | перенесён | `pipeline::what_was_heard_live_is_not_recognized_again` |
| live_model_prefers_the_new_engine_and_falls_back | не нужен | движок один |
| room_everyone_in_microphone_is_told_apart_by_voice | перенесён | `session::everyone_in_the_room_is_told_apart_by_voice` |
| call_microphone_is_user_speakers_by_voice | перенесён | `session::in_a_call_the_microphone_is_the_user` |
| failure_inside_a_phrase_does_not_mark_it_heard | перенесён | `session::a_failure_inside_a_phrase_does_not_mark_it_heard` |
| live_json_belongs_to_its_recording_file | перенесён | `session::a_draft_belongs_to_its_recording` |

## test_live_voices.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| same_voice_joins_new_voice_is_next_speaker_short_phrase_has_none | перенесён | `voices.rs: phrases_go_to_the_closest_voice_and_names_come_later` |
| known_person_named_at_once_and_unknown_named_when_voice_builds_up | перенесён | `voices.rs: phrases_go_to_the_closest_voice_and_names_come_later` |
| call_mode_user_is_zero_and_not_matched_by_voice | перенесён | `voices.rs: in_a_call_the_user_is_only_the_microphone` |
| rename_merge_add_remove | перенесён | `voices.rs: participants_are_merged_added_and_removed` |
| people_for_queue_only_when_user_added_someone | перенесён | `voices.rs: phrases_go_to_the_closest_voice_and_names_come_later` |
| hint_names_go_to_speaker_with_most_overlap | перенесён | `speakers.rs: a_name_goes_to_one_person_only` |

## test_migrate.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| plan_changes_nothing_and_shows_what_will_be_done | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |
| apply_copies_outside_recording_and_moves_results | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |
| dictaphone_recordings_move_and_queue_follows | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |
| taken_place_and_twins_are_skipped_untouched | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |
| existing_target_file_is_not_overwritten | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |
| failure_midway_puts_the_recording_back | не нужен | перенос файлов самых первых версий; из прежней soyka переносит bring.rs со своим тестом |

## test_ovruntime.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| wheel_url_and_folder_follow_python_version | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| fetch_unpacks_only_openvino_and_removes_the_wheel | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| activate_appends_and_delete_removes | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| other_models_folder_drops_the_old_copy | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| delete_while_loaded_waits_for_the_next_start | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |
| fetch_clears_a_half_unpacked_leftover | не нужен | CUDA и OpenVINO в Rust нет: видеокарта – через Vulkan |

## test_people.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| learn_refuses_bad_names_and_matches_names_without_case | перенесён | `files::a_voice_learns_only_what_is_similar_and_new` |
| broken_voice_file_does_not_hide_the_others | перенесён | `files::a_broken_voice_does_not_hide_the_others` |

## test_pipeline.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| every_model_has_a_tag_whisper_with_size | перенесён | `models.rs: a_missing_model_is_the_chosen_one` |
| parse_and_find_keep_recordings_apart | перенесён | `results.rs: paths_and_back` |
| place_copies_outside_files_into_their_own_folder | перенесён | `results.rs: a_file_from_elsewhere_gets_its_own_folder_once` |
| copy_renamed_in_the_window_is_still_the_same_recording | перенесён | `files::a_renamed_copy_is_still_the_same_recording` |
| recording_stem_from_media_name_or_file_name | не нужен | имена файлов самых первых версий |
| run_writes_named_results_and_skips_when_done | перенесён | `pipeline::a_run_writes_named_files_and_a_ready_recording_is_skipped` |
| stop_now_keeps_text_so_far_and_run_is_not_done | перенесён | `pipeline::stop_keeps_the_text_so_far_and_the_next_run_goes_on` |
| stopped_run_continues_where_it_stopped | перенесён | `pipeline::stop_keeps_the_text_so_far_and_the_next_run_goes_on` |
| resume_refused_when_recording_changed_or_restart | перенесён | `pipeline.rs: a_stopped_place_is_restored_only_for_the_same_file` |
| pause_holds_until_resumed_from_another_thread | перенесён | `pipeline::pause_and_stop_from_another_thread` |
| one_person_skips_voice_segmentation | перенесён | `pipeline::people_reach_roles_and_their_voices_are_learned` |
| ctrl_c_saves_text_and_stops_the_queue | не нужен | командная строка Python; в Rust это отладочная программа |
| stop_during_roles_keeps_text | перенесён | `pipeline::stop_in_roles_keeps_the_text_and_then_only_roles_are_done` |
| stopped_rerun_leaves_previous_full_result | перенесён | `pipeline::a_stopped_rerun_leaves_the_previous_result` |
| no_speech_counts_as_done | перенесён | `pipeline::no_speech_counts_as_done` |
| text_time_excludes_audio_extraction | перенесён | `pipeline::the_time_of_text_excludes_preparing_the_sound` |
| after_stop_in_roles_only_roles_are_done_next_time | перенесён | `pipeline::stop_in_roles_keeps_the_text_and_then_only_roles_are_done` |
| pause_after_stop_does_not_hang | перенесён | `pipeline::pause_and_stop_from_another_thread` |
| damaged_partial_starts_over | перенесён | `pipeline::a_damaged_or_foreign_place_starts_over` |
| people_reach_roles | перенесён | `pipeline::people_reach_roles_and_their_voices_are_learned` |
| old_intonation_table_is_dropped_with_new_roles | перенесён | `pipeline::a_stopped_rerun_leaves_the_previous_result` |
| apply_review_writes_no_intonation | перенесён | `api::saved_edits_go_to_the_files_and_voices` |
| two_source_recording_gives_tracks_to_roles_and_feeds_users_voice | перенесён | `pipeline::separate_tracks_are_read_only_for_roles` |
| plain_recording_has_no_split | перенесён | `pipeline::people_reach_roles_and_their_voices_are_learned` |
| live_text_replaces_recognition_where_heard_and_keeps_sources | перенесён | `pipeline::what_was_heard_live_is_not_recognized_again` |
| live_text_is_ignored_for_another_model_or_restart | перенесён | `pipeline::what_was_heard_live_is_not_recognized_again` |
| own_speakers_setting_of_a_recording_wins | перенесён | `dictaphone::a_recording_goes_first_with_its_own_speakers_and_is_recognized` |
| mic_words_trusts_known_source | перенесён | `roles::a_known_source_is_not_guessed_again` |
| whole_recording_heard_live_skips_the_search_for_speech | перенесён | `pipeline::a_recording_heard_whole_needs_no_recognition` |
| names_from_live_reach_roles_and_named_voices_are_learned | перенесён | `pipeline::names_given_live_reach_roles_as_hints` |
| stop_while_preparing_audio_or_searching_speech | перенесён | `pipeline::stop_before_there_is_any_text` |

## test_places.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| data_folder_from_sources_portable_exe_and_installed_exe | не нужен | папка данных в Rust одна: %LOCALAPPDATA%\soyka-rust |
| settings_create_the_data_folder | перенесён | `files::folders_come_from_settings` |
| data_next_to_program_models_folder_from_settings | перенесён | `files::folders_come_from_settings` |
| broken_settings_say_what_to_do | перенесён | `files::damaged_settings_are_kept_aside_and_the_rest_survives` |
| role_models_download_once_and_only_the_model_is_unpacked | перенесён | `models.rs: only_the_model_is_taken_from_the_archive` |
| settings_shapes_and_paths | перенесён | `files::damaged_settings_are_kept_aside_and_the_rest_survives` |
| runner_fetches_role_models_before_recognition | перенесён | `queue::without_roles_models_speakers_are_refused_before_the_work` |
| recordings_folder_from_settings_and_voice_list | перенесён | `files::folders_come_from_settings` |
| default_model_setting | перенесён | `api::the_default_model_goes_to_new_and_idle_queues_only` |
| saving_from_several_threads_keeps_every_setting | перенесён | `files::saving_from_several_threads_keeps_every_setting` |

## test_player.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| whole_file_and_ranges | перенесён | `player.rs: a_piece_of_the_recording_and_only_by_the_secret_address` |
| wrong_token_unknown_id_and_missing_file | перенесён | `player.rs: a_piece_of_the_recording_and_only_by_the_secret_address` |
| rename_keeps_the_same_url_and_does_not_hold_the_file | перенесён | `files::the_player_keeps_its_address_after_a_rename_and_converts_once` |
| unsupported_formats_are_converted_once | перенесён | `files::the_player_keeps_its_address_after_a_rename_and_converts_once` |

## test_progress.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| hms_and_eta | перенесён | `progress.rs: file_shows_stages_and_the_end` |
| file_shows_stage_fraction_and_eta | перенесён | `progress.rs: file_shows_stages_and_the_end` |
| file_writes_are_throttled | перенесён | `progress.rs: file_shows_stages_and_the_end` |
| finish_lists_stage_times | перенесён | `progress.rs: file_shows_stages_and_the_end` |
| fail_names_the_stage | перенесён | `progress.rs: file_shows_stages_and_the_end` |
| tty_redraws_line_and_breaks_before_messages | не нужен | командная строка Python; в Rust это отладочная программа |
| log_mode_prints_full_lines_once_a_minute | не нужен | командная строка Python; в Rust это отладочная программа |
| update_returns_zero_for_sherpa_callback | не нужен | особенность вызова из Python |
| no_media_means_no_file | не нужен | командная строка Python; в Rust это отладочная программа |
| stage_list_follows_options | перенесён | `pipeline::people_reach_roles_and_their_voices_are_learned` |

## test_recorder.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| muted_source_writes_silence_of_the_same_length | перенесён | `recorder.rs: a_track_keeps_its_place_and_silence` |
| system_sound_gap_filled_by_clock_but_microphone_not | перенесён | `recorder.rs: a_track_keeps_its_place_and_silence` |
| new_name_in_own_folder_skips_taken_folders | перенесён | `dictaphone::one_source_is_missing_and_the_other_is_recorded` |
| one_source_missing_records_the_other_and_mix_is_called | перенесён | `dictaphone::one_source_is_missing_and_the_other_is_recorded` |
| nothing_to_record | перенесён | `dictaphone::nothing_to_record` |
| failed_mix_keeps_the_tracks | перенесён | `dictaphone::a_failed_mix_keeps_the_tracks_and_a_lost_device_is_told_about` |
| mix_two_tracks_into_one_m4a | перенесён | `files::a_dictaphone_recording_keeps_both_sources_apart` |
| both_sources_heard_keep_their_own_tracks | перенесён | `dictaphone::separate_tracks_are_kept_only_when_both_were_heard` |
| three_track_m4a_mix_first_sources_marked | перенесён | `files::a_dictaphone_recording_keeps_both_sources_apart` |
| first_chunk_lands_where_it_was_heard | перенесён | `recorder.rs: a_track_keeps_its_place_and_silence` |
| source_lost_midway_is_reported | перенесён | `dictaphone::a_failed_mix_keeps_the_tracks_and_a_lost_device_is_told_about` |
| part_tracks_are_not_recordings | перенесён | `queue::folders_are_unfolded_and_the_same_recording_is_not_added_twice` |
| ffmpeg_is_found_next_to_the_program_first | не нужен | проверяется установщиком: ffmpeg лежит внутри него |
| ffmpeg_error_says_why | перенесён | `files::a_file_that_is_not_sound_and_stop_during_reading` |
| stop_kills_ffmpeg_instead_of_waiting_for_it | перенесён | `files::a_file_that_is_not_sound_and_stop_during_reading` |

## test_rename.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| renames_recording_its_folder_all_models_results_and_names_inside | перенесён | `files::everything_of_the_recording_gets_the_new_name` |
| taken_folder_name_changes_nothing | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |
| recording_outside_its_folder_renames_only_itself_and_results | перенесён | `files::a_recording_outside_its_folder_takes_only_its_own` |
| bad_names_are_refused | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |
| failure_midway_puts_everything_back | перенесён | `rename.rs: a_busy_file_leaves_everything_as_it_was` |
| contents_failure_puts_names_and_contents_back | перенесён | `files::a_failure_at_any_step_puts_everything_back` |
| open_recording_is_reported_busy | перенесён | `files::a_failure_at_any_step_puts_everything_back` |
| case_only_and_same_name | перенесён | `rename.rs: folder_results_and_names_inside_follow` |
| missing_recording | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |
| partial_still_resumes_after_rename | перенесён | `files::everything_of_the_recording_gets_the_new_name` |
| name_of_another_recording_is_refused | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |
| same_name_other_extension_in_the_folder_is_refused | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |
| same_name_other_extension_outside_its_folder_keeps_results_in_place | перенесён | `files::a_recording_outside_its_folder_takes_only_its_own` |
| result_not_in_utf8_is_renamed_as_is | перенесён | `files::a_result_in_another_encoding_is_moved_as_is` |
| unreadable_result_after_moves_puts_everything_back | перенесён | `files::a_failure_at_any_step_puts_everything_back` |
| too_long_path_is_refused_before_anything | перенесён | `files::names_that_would_mix_recordings_up_are_refused` |

## test_review_js.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| unchanged_words_keep_their_time | остаётся на Python | проверяет страницу ui/ – она у программ общая |
| replaced_words_share_the_time_of_old_ones | остаётся на Python | проверяет страницу ui/ – она у программ общая |
| several_words_replaced_at_once | остаётся на Python | проверяет страницу ui/ – она у программ общая |
| deleted_and_inserted_at_edges | остаётся на Python | проверяет страницу ui/ – она у программ общая |

## test_ui_assets.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| ui_holds_the_current_design_files | остаётся на Python | проверяет страницу ui/ – она у программ общая |
| page_files_exist_and_go_into_the_build | остаётся на Python | проверяет страницу ui/ – она у программ общая |
| icons_used_by_the_window_exist | остаётся на Python | проверяет страницу ui/ – она у программ общая |

## test_split.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| own_words_echo_and_talking_over | перенесён | `speakers.rs: microphone_words_are_the_users_even_with_echo` |
| with_headphones_any_mic_speech_is_users | перенесён | `speakers.rs: microphone_words_are_the_users_even_with_echo` |
| split_segments_user_first_heard_gets_his_number | перенесён | `roles::in_a_call_only_the_others_are_told_apart` |
| their_word_without_their_segment_never_goes_to_user | перенесён | `roles::in_a_call_only_the_others_are_told_apart` |
| silent_speakers_are_not_a_two_source_recording | перенесён | `roles::silent_speakers_are_not_a_call` |
| users_voice_learns_only_similar_and_not_repeats | перенесён | `files::a_voice_learns_only_what_is_similar_and_new` |
| short_recording_without_voice_segments_is_one_speaker | перенесён | `roles::a_short_recording_without_voice_segments_is_one_speaker` |

## test_status.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| percent_once_a_second_but_the_end_always | перенесён | `models::download_and_start` |
| small_files_have_no_percent_and_messages_start_a_new_line | не нужен | командная строка Python; в Rust это отладочная программа |
| without_window_only_the_console | не нужен | командная строка Python; в Rust это отладочная программа |

## test_tcpp.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| words_open_on_a_space_and_end_on_a_letter | перенесён | `asr.rs: words_open_on_a_space_and_end_on_a_letter` |
| discrete_card_wins_even_with_less_memory | перенесён | `asr.rs: a_discrete_card_wins_even_with_less_memory` |
| card_is_named_in_the_window | не нужен | названия видеокарт даёт сам Vulkan |
| no_card_or_no_library_is_said_before_loading | перенесён | `queue::without_the_chosen_video_card_the_processor_is_used` |
| installed_library_loads_and_lists_the_processor | не нужен | проверяется на настоящей записи: rust/tests/stop.rs |
| recognize_gives_phrases_in_seconds | не нужен | проверяется на настоящей записи: rust/tests/stop.rs |
| card_failure_advises_the_processor_and_a_tiny_piece_is_skipped | перенесён | `queue::without_the_chosen_video_card_the_processor_is_used` |
| one_file_for_all_devices | перенесён | `models.rs: a_missing_model_is_the_chosen_one` |
| vulkan_without_a_model_picks_the_new_engine | не нужен | командная строка Python; в Rust это отладочная программа |

## test_totals.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| days_from_both_logs_without_counting_twice | перенесён | `files::days_are_counted_from_both_logs_once` |
| add_appends_today | перенесён | `files::days_are_counted_from_both_logs_once` |

## test_transcript.py

| Тест | | Где в Rust или почему нет |
|---|---|---|
| edits_hold_until_the_recording_is_recognized_again | перенесён | `transcript.rs: edits_win_until_the_recording_is_recognized_again` |
| old_edits_without_mark_hold_by_file_time_and_rename_keeps_it | перенесён | `files::old_edits_without_a_mark_hold_by_the_time_of_the_file` |
