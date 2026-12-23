# Результаты приёмки локального прототипа

[Сценарии TC-01–33](README.md) · [Трассировка](../05-traceability.md)

Стенд: Python 3.12, две независимые PostgreSQL 17.12, два процесса Uvicorn, Chromium. Для потери ответов и ACK используется управляемый HTTP-транспорт; отдельный тест выполняет обмен по настоящему HTTP, а браузерный тест проходит весь пользовательский сценарий до двух версий заключения.

Локальный прогон 23.12.2026: 60 passed, без пропущенных тестов (включая Chromium); 115 примеров OpenAPI и все 8 маршрутов. pip check без конфликтов; pip-audit не обнаружил известных уязвимостей в runtime-наборе. Три предупреждения относятся к устаревающим интерфейсам TestClient/httpx и jsonschema.RefResolver, не к ошибкам тестов.

Обозначения: **пройдена ключевая проверка** — автоматический тест подтверждает основной ожидаемый результат; **частично** — не все варианты из исходной формулировки исполнены. Сами сценарии и тестовые функции не обязаны быть взаимно однозначными.

| TC | Проверка | Реализация / свидетельство |
|---|---|---|
| 01 | Основная проверка пройдена | test_referral_booking_both_databases, test_browser_full_workflow |
| 02 | Основная проверка пройдена | test_direction_required_fields_and_reverse_access, test_real_responses_for_all_eight_operations |
| 03 | Основная проверка пройдена | test_direction_required_fields_and_reverse_access, test_agreement_expiry_boundary_and_unlisted_service |
| 04 | Основная проверка пройдена | test_search_modes_and_pagination, test_hidden_and_unresolved_rejected, test_agreement_admin_schedule_and_audit_scope |
| 05 | Основная проверка пройдена | test_search_bounds_and_multiple_agreements, test_search_modes_and_pagination |
| 06 | Основная проверка пройдена | test_booking_idempotency_historical_reads, test_live_http_two_mis |
| 07 | Основная проверка пройдена | test_stale_search_and_wrong_service, test_hidden_and_unresolved_rejected |
| 08 | Основная проверка пройдена | test_stale_search_and_wrong_service |
| 09 | Основная проверка пройдена | test_hidden_and_unresolved_rejected, test_search_bounds_and_multiple_agreements, test_stale_search_and_wrong_service |
| 10 | Основная проверка пройдена | test_two_partner_race |
| 11 | Основная проверка пройдена | test_internal_and_partner_share_capacity |
| 12 | Основная проверка пройдена | test_rollback_between_booking_and_outbox_then_replay |
| 13 | Основная проверка пройдена | test_booking_idempotency_historical_reads, test_concurrent_same_key_replays_one_appointment |
| 14 | Частично | test_booking_idempotency_historical_reads — изменение тела и типа; изменение целевого ресурса/МО отдельно не прогонялось |
| 15 | Основная проверка пройдена | test_rejected_key_remains_rejected_after_slot_freed |
| 16 | Основная проверка пройдена | test_sender_recovery_same_key_and_no_second_booking[after] |
| 17 | Основная проверка пройдена | test_committed_processing_can_resume, test_sender_recovery_same_key_and_no_second_booking[before], test_concurrent_same_key_replays_one_appointment |
| 18 | Частично | test_processing_worker_and_auth_failure_during_reconciliation, тесты потери ответа и rollback; 403 в процессе сверки отдельно не инъецирован |
| 19 | Основная проверка пройдена | test_integration_credentials_are_scoped, test_local_role_and_other_org_cannot_use_referral, test_role_and_object_guards |
| 20 | Основная проверка пройдена | test_cancel_after_restart[CANCEL_BOOKING-AWAITING_BOOKING] |
| 21 | Основная проверка пройдена | test_cancel_after_restart[CANCEL_REFERRAL-CANCELLED], test_early_cancel_event_does_not_change_intent |
| 22 | Основная проверка пройдена | test_cancel_without_appointment, test_awaiting_local_cancel_avoids_second_peer_command |
| 23 | Основная проверка пройдена | test_past_booked_slot_cannot_be_cancelled, test_completed_and_versioned_conclusion_history |
| 24 | Основная проверка пройдена | test_no_show_allows_new_slot_without_old_event_regression, test_same_referral_different_slots |
| 25 | Основная проверка пройдена | test_completed_and_versioned_conclusion_history, test_live_http_two_mis, test_browser_full_workflow |
| 26 | Основная проверка пройдена | test_gap_recovery_keeps_both_conclusions, test_outbox_lost_ack_retains_event |
| 27 | Основная проверка пройдена | test_gap_recovery_keeps_both_conclusions, test_result_after_agreement_expiry_and_late_book_reply |
| 28 | Основная проверка пройдена | test_cancel_permitted_after_agreement_revoked, test_result_after_agreement_expiry_and_late_book_reply, test_stale_search_and_wrong_service |
| 29 | Частично | test_audit_has_scope_separate_from_remote_actor, test_agreement_admin_schedule_and_audit_scope, test_login_rate_limit_and_body_size — состав журнала и отсутствие данных в ошибке; журналы инфраструктуры не проверялись |
| 30 | Основная проверка пройдена | test_contract_examples_and_route_declarations, test_real_responses_for_all_eight_operations, test_strict_wire_timestamp, test_login_rate_limit_and_body_size |
| 31 | Частично | test_contract_examples_and_route_declarations, test_real_responses_for_all_eight_operations — проверка реализации против фиксированного v1; совместимость будущего изменения требует отдельной версии и проверки |
| 32 | Основная проверка пройдена | test_event_arrives_before_booking_response |
| 33 | Основная проверка пройдена | test_invalid_contract_states, test_real_responses_for_all_eight_operations, test_gap_recovery_keeps_both_conclusions, test_live_http_two_mis |

## Ограничения стенда

- Сопоставление пациентов и услуг производится по тестовым справочникам; ранее открытые бизнес-решения не подменены предположениями о рабочей клинике.
- Защита HTTP включает ролевые/объектные права, ограничение запросов/размера тела, cookie HttpOnly/SameSite и CSRF. В проекте не настроен внешний TLS-прокси, нет инфраструктурного аудита или проверки соответствия медицинскому законодательству.
- PostgreSQL-проверка использует реальные отдельные базы. Docker Compose отдельно проверяется CI: в локальной облачной среде Docker отсутствует.
- Результат аудита Python-зависимостей относится к зафиксированному набору packages на дату проверки; он не является доказательством отсутствия всех уязвимостей.

## Проверки версии 1.0.0

К исходному протоколу добавлены TC-34–37: доступ к справочнику и сохранение соответствий, отключение связи после поиска, повторная запись после смены соответствия, отказ выдачи и потеря ответа браузеру. Проверки включены в `tests/test_sender.py`, `tests/test_contract.py` и `tests/test_browser.py`.

Точный результат сборки проверяется в [GitHub Actions](https://github.com/Siubhan/MedRoute/actions/workflows/test.yml). Ручная приёмка версии 1.0.0 на пользовательской Windows выполняется отдельно; CI использует две PostgreSQL 17 и Chromium в Linux.
