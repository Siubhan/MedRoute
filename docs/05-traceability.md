# Матрица трассировки

[Цели и бизнес-правила](01-vision.md) · [Требования](02-requirements.md) · [Приёмочные сценарии](tests/README.md)

Связь от бизнес-целей и правил до модели, интерфейса интеграции и проверяемого результата. TC — проектные сценарии; фактическое покрытие локальной реализации приведено в [протоколе проверки](tests/execution.md).

## Требования → артефакты → приёмка

| Требование | Цели | Правила | Артефакты | Предмет проверки | TC |
|---|---|---|---|---|---|
| FR-01 | BG-01 | BR-04, BR-07 | [Статусы](03-lifecycle.md); [Доступ](04-access.md); [ERD: отправитель](erd/03-sender.mmd); [BPMN: запись](bpmn/03-to-be-booking.bpmn) | Локальная форма направления, POST appointments | TC-01, TC-02 |
| FR-02 | BG-04 | BR-01, BR-05 | [Доступ](04-access.md); [ERD: доступ](erd/01-partner-access.mmd); [BPMN: поиск](bpmn/02-to-be-search.bpmn); [API](api/openapi.yaml) | Локальная настройка, GET slots, POST appointments | TC-03 |
| FR-03 | BG-04 | BR-02, BR-03 | [Доступ](04-access.md); [ERD: доступ](erd/01-partner-access.mmd); [BPMN: поиск](bpmn/02-to-be-search.bpmn); [API](api/openapi.yaml) | Локальное расписание, GET slots, POST appointments | TC-04, TC-07 |
| FR-04 | BG-02, BG-04 | BR-01–03 | [BPMN: поиск](bpmn/02-to-be-search.bpmn); [ERD: доступ](erd/01-partner-access.mmd); [Seq: запись](sequence/01-booking.mmd); [API](api/openapi.yaml) | GET slots | TC-03, TC-04, TC-05, TC-36 |
| FR-05 | BG-01, BG-03 | BR-03, BR-04, BR-06 | [BPMN: запись](bpmn/03-to-be-booking.bpmn); [ERD: получатель](erd/02-receiver.mmd); [Seq: запись](sequence/01-booking.mmd); [API](api/openapi.yaml) | POST appointments | TC-06, TC-07, TC-08, TC-09, TC-10, TC-12, TC-13, TC-30 |
| FR-06 | BG-03 | BR-03, BR-06 | [BPMN: запись](bpmn/03-to-be-booking.bpmn); [ERD: получатель](erd/02-receiver.mmd); [Seq: гонка](sequence/02-slot-race.mmd); [API](api/openapi.yaml) | POST appointments; общая ёмкость | TC-10, TC-11, TC-12 |
| FR-07 | BG-01 | BR-04 | [BPMN: запись](bpmn/03-to-be-booking.bpmn); [Статусы](03-lifecycle.md); [Seq: запись](sequence/01-booking.mmd); [API](api/openapi.yaml) | 201 / определённый отказ | TC-06, TC-07, TC-08, TC-09, TC-10, TC-15, TC-33 |
| FR-08 | BG-01, BG-02 | BR-05, BR-06 | [Статусы](03-lifecycle.md); [ERD: отправитель](erd/03-sender.mmd); [Seq: отмена](sequence/04-cancel.mmd); [API](api/openapi.yaml) | POST cancel, POST appointments, POST events | TC-20, TC-21, TC-23, TC-24 |
| FR-09 | BG-01 | BR-04–07 | [BPMN: результат](bpmn/04-to-be-result.bpmn); [Статусы](03-lifecycle.md); [ERD: получатель](erd/02-receiver.mmd); [Seq: события](sequence/05-events.mmd); [API](api/openapi.yaml) | Локальный исход, GET appointment, POST events | TC-24, TC-25, TC-28 |
| FR-10 | BG-01 | BR-05, BR-07 | [BPMN: результат](bpmn/04-to-be-result.bpmn); [Статусы](03-lifecycle.md); [ERD: получатель](erd/02-receiver.mmd); [ERD: отправитель](erd/03-sender.mmd); [Seq: события](sequence/05-events.mmd); [API](api/openapi.yaml) | GET conclusions, POST events | TC-25, TC-26, TC-28, TC-33 |
| FR-11 | BG-04 | BR-01–03, BR-05, BR-07 | [Доступ](04-access.md); [ERD: доступ](erd/01-partner-access.mmd); [ERD: обмен](erd/04-exchange.mmd); [API](api/openapi.yaml) | Все операции; проверка МО, роли и объекта | TC-03, TC-04, TC-07, TC-08, TC-09, TC-19, TC-30 |
| FR-12 | BG-01 | BR-04, BR-07 | [Статусы](03-lifecycle.md); [ERD: отправитель](erd/03-sender.mmd); [Доступ](04-access.md); [BPMN: сверка](bpmn/03b-to-be-reconcile.bpmn); [Seq: сверка](sequence/03-reconcile.mmd); [API](api/openapi.yaml) | Список направлений, GET commands, GET appointment | TC-01, TC-06, TC-16, TC-17, TC-18, TC-19, TC-24, TC-32, TC-36 |
| FR-13 | BG-03 | BR-03, BR-04, BR-06 | [ERD: получатель](erd/02-receiver.mmd); [ERD: отправитель](erd/03-sender.mmd); [Seq: гонка](sequence/02-slot-race.mmd); [Seq: сверка](sequence/03-reconcile.mmd); [API](api/openapi.yaml) | Ключи POST appointments / cancel | TC-12, TC-13, TC-14, TC-15, TC-16, TC-17, TC-20, TC-27 |
| FR-14 | BG-03 | BR-04, BR-06 | [BPMN: сверка](bpmn/03b-to-be-reconcile.bpmn); [Статусы](03-lifecycle.md); [ERD: отправитель](erd/03-sender.mmd); [Seq: сверка](sequence/03-reconcile.mmd); [Seq: отмена](sequence/04-cancel.mmd); [API](api/openapi.yaml) | GET commands, replay исходного запроса | TC-16, TC-17, TC-18, TC-20, TC-21, TC-32 |
| FR-15 | BG-04 | BR-07 | [Доступ](04-access.md); [ERD: аудит](erd/README.md#аудит); [Правила API](api/README.md) | Аудит локальной операции и интеграционного обмена | TC-29 |
| FR-16 | BG-04 | BR-01, BR-03, BR-05 | [ERD: доступ](erd/01-partner-access.mmd); [ERD: получатель](erd/02-receiver.mmd); [BPMN: поиск](bpmn/02-to-be-search.bpmn); [Seq: отмена](sequence/04-cancel.mmd); [API](api/openapi.yaml) | Новое бронирование запрещено; доступ к существующему | TC-03, TC-08, TC-13, TC-28 |
| FR-17 | BG-01, BG-03 | BR-04, BR-05, BR-07 | [BPMN: результат](bpmn/04-to-be-result.bpmn); [ERD: получатель](erd/02-receiver.mmd); [ERD: отправитель](erd/03-sender.mmd); [Seq: события](sequence/05-events.mmd); [API](api/openapi.yaml) | GET appointment events, POST events, GET conclusions | TC-25, TC-26, TC-27, TC-32, TC-33 |
| FR-18 | BG-01 | BR-04, BR-06 | [Статусы](03-lifecycle.md); [ERD: отправитель](erd/03-sender.mmd); [Seq: отмена](sequence/04-cancel.mmd); [API](api/openapi.yaml) | Локальная отмена и POST cancel | TC-21, TC-22, TC-23 |
| FR-19 | BG-02, BG-04 | BR-01, BR-03, BR-05, BR-07 | [Доступ](04-access.md); [ERD](erd/README.md); [API](api/openapi.yaml) | Справочник, сохранение и отключение соответствия с проверкой МО, роли и UUID | TC-34, TC-35, TC-37 |
| NFR-01 | BG-03 | BR-03, BR-06 | [ERD: получатель](erd/02-receiver.mmd); [BPMN: запись](bpmn/03-to-be-booking.bpmn); [Seq: гонка](sequence/02-slot-race.mmd) | Транзакция, конкуренция, откат | TC-06, TC-10, TC-11, TC-12 |
| NFR-02 | BG-04 | BR-01–03, BR-05, BR-07 | [Доступ](04-access.md); [ERD: доступ](erd/01-partner-access.mmd); [ERD: обмен](erd/04-exchange.mmd); [API](api/openapi.yaml) | Авторизация МО и объекта, повторная проверка | TC-03, TC-04, TC-07, TC-08, TC-19, TC-28, TC-30 |
| NFR-03 | BG-04 | BR-07 | [Доступ](04-access.md); [ERD: аудит](erd/README.md#аудит); [Правила API](api/README.md) | Состав журнала, изоляция доступа | TC-29 |
| NFR-04 | BG-01, BG-03 | BR-04, BR-05, BR-06 | [BPMN: сверка](bpmn/03b-to-be-reconcile.bpmn); [BPMN: результат](bpmn/04-to-be-result.bpmn); [ERD: отправитель](erd/03-sender.mmd); [Seq: сверка](sequence/03-reconcile.mmd); [Seq: события](sequence/05-events.mmd); [API](api/openapi.yaml) | Сверка и восстановление доставки | TC-16, TC-17, TC-18, TC-26, TC-32 |
| NFR-05 | BG-01, BG-04 | BR-04 | [API](api/openapi.yaml); [Правила API](api/README.md) | Версионирование контракта; совместимость | TC-30, TC-31, TC-33 |

## Покрытие бизнес-правил

| Правило | Критерий | Ключевые сценарии |
|---|---|---|
| BR-01 | Разрешение только на указанную пару МО, услугу и срок | TC-03, TC-08, TC-19 |
| BR-02 | Только явно разрешённые партнёрские слоты | TC-04, TC-07 |
| BR-03 | Право и место перепроверяются при записи | TC-07–12 |
| BR-04 | Факт записи подтверждается получателем или сверкой | TC-06, TC-16–18, TC-32 |
| BR-05 | Истечение соглашения не уничтожает существующую запись | TC-13, TC-28 |
| BR-06 | Не более одной действующей записи, повтор после отмены/неявки | TC-16, TC-20–24 |
| BR-07 | Изоляция МО и связанных с направлением сведений | TC-19, TC-28–29 |

## Состояние проверок

| Проверка | Состояние |
|---|---|
| Трассировка целей, BR, FR и NFR | Все 4 цели, 7 BR, 19 FR и 5 NFR связаны с артефактами и сценариями |
| Статическая проверка OpenAPI | Структура OpenAPI 3.1 проверена Swagger Parser; для исходного v1.0; v1.1 добавляет GET /services и контрактные проверки |
| Приёмочные сценарии TC-01–37 | Исторические результаты TC-01–33 — в протоколе; дополнительные сценарии проверяются той же сборкой CI, включая браузер. |
| Совместимость двух реализаций v1 (NFR-05) | Фактические ответы двух МИС проверены относительно v1. Совместимость с будущими версиями — отдельная проверка при изменении контракта |

## Итоговая сверка

- Проверены 5 BPMN XML: достижимость узлов, направления потоков между участниками, ссылки на исходящие/входящие переходы и покрытие DI.
- Проверены 14 SVG на корректность XML и наличие редактируемого исходника; в трёх ERD сверено количество FK и связей.
- Проверены относительные ссылки Markdown, все требования связаны с TC. В OpenAPI уточнены допустимые статусы успешного ответа записи и отмены, число ревизий при создании и отсутствие заключения до завершения приёма. Примеры и негативные проверки схем повторены после изменений.
- Равенство номеров версий в событии CONCLUSION_REVISED относится к бизнес-валидации; одна JSON Schema не обеспечивает это сравнение. TC-33 включает эту проверку. В реализации равенство проверяется приложением; локальные HTTP- и браузерные прогоны приведены в протоколе.

## Открытые решения

- Идентификация пациента между МИС. Сопоставление справочников реализовано для действующих соглашений; согласование эквивалентности услуг остаётся ответственностью администратора интеграции. TC-06 предполагает однозначное сопоставление на тестовом стенде, TC-09 — отказ при его отсутствии.
- Действие соглашения на дату будущего приёма в дополнение к проверкам на момент поиска и записи. TC-03/08/28 проверяют согласованные правила, не вводят новое правило даты приёма.
- Перенос записи и срок действия направления, сроки хранения истории и интервалы повторов. Сценарии отмены и повторной записи не описывают самостоятельный API переноса.
