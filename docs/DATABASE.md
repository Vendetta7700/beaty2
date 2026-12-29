# Модель PostgreSQL

Основная бизнес-модель одного календаря. Внутренние ключи bigint identity, внешние идентификаторы сущностей UUID unique. Моменты timestamptz, локальное расписание time, цены NUMERIC(12,2) в TJS.

## Таблицы

* studio_settings: id PK CHECK (id=1), name, description, city, country, timezone, language, slot_minutes, buffer_minutes, currency DEFAULT 'TJS', contacts JSONB, cancellation_cutoff_minutes DEFAULT 1440, notification_settings JSONB, updated_at.
* schedule_revision: id PK CHECK (id=1), revision bigint. Обе singleton-строки создаются миграцией.
* services: id, public_id, name, description, image_url nullable, price, currency, duration_minutes, active, archived_at nullable, временные метки. Использованная услуга архивируется, её FK сохраняется.
* clients: id, public_id, name, phone, created_at, updated_at, merged_into_id nullable FK clients. Телефон не уникален.
* telegram_identities: id, telegram_user_id bigint unique, client_id nullable unique FK clients, временные метки. Отдельная сущность; NULL означает отсутствие подтверждённой связи. Уникальность client_id и telegram_user_id обеспечивает максимум одну связь с каждой стороны.
* client_phone_history: id, client_id FK, old_phone, new_phone, actor_type, actor_client_id, actor_telegram_identity_id, changed_at, request_id. Содержит персональные данные и имеет собственный срок хранения.
* telegram_link_requests: id, client_id FK, identity_id FK, status (pending, approved, rejected, cancelled), created_at, decided_at nullable, decided_by_telegram_identity_id nullable FK telegram_identities, reason nullable. Для смены номера предусмотрены phone_change_requests с proposed_phone, client_id, status и аналогичными датами решения.
* client_merge_events: id, source_client_id, target_client_id, actor_type, actor_client_id, actor_telegram_identity_id, reason, created_at. telegram_relink_history хранит identity_id, old_client_id, new_client_id, actor_type, actor_client_id, actor_telegram_identity_id, reason, created_at.
* weekly_schedule: weekday PK, is_open, start_time nullable, end_time nullable. schedule_exceptions: id, local_date unique, is_open, start_time nullable, end_time nullable, note. time_blocks: id, starts_at, ends_at, reason nullable.
* bookings: id, public_id, client_id FK, service_id FK, created_by_type, created_by_telegram_identity_id, client_name, phone, comment nullable, service_name, price, currency, duration_minutes, buffer_minutes, starts_at, ends_at, occupied_until, status, request_key UUID, request_fingerprint, limit_override_reason nullable, временные метки. Автор создания независим от владельца карточки. Уникальность (created_by_type, created_by_telegram_identity_id, request_key) для повторов одного автора.
* booking_events: id, booking_id FK, domain_event_id bigint NOT NULL UNIQUE FK domain_events.id ON DELETE RESTRICT, previous_status nullable, new_status, actor_type, actor_client_id nullable FK clients, actor_telegram_identity_id nullable FK telegram_identities, reason nullable, created_at. Событие записывается с изменением заявки.
* domain_events: id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, operation_id UUID NOT NULL, event_type TEXT NOT NULL, aggregate_type TEXT NOT NULL, aggregate_id BIGINT NOT NULL, occurred_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL, schema_version SMALLINT NOT NULL, request_id UUID NULL. UNIQUE (operation_id, event_type, aggregate_type, aggregate_id).
* notification_outbox: id, event_id FK domain_events ON DELETE RESTRICT, recipient_telegram_id, notification_type, payload, status, attempt_count, cycle_attempt_count, cycle_number, max_attempts, next_attempt_at, lease_until nullable, lease_id nullable, sent_at nullable, failed_at nullable, error_category nullable, last_error_code nullable, created_at, updated_at. Уникальность (event_id, recipient_telegram_id, notification_type). notification_attempts: id, outbox_id FK, cycle_id FK, attempted_at, result, error_category nullable, provider_message_id nullable.
 

## Ограничения

NOT NULL для обязательных полей. slot_minutes и duration_minutes > 0, buffer_minutes и cancellation_cutoff_minutes >= 0, price >= 0, currency = 'TJS'. status бронирования входит в pending, confirmed, rejected, cancelled, completed, no_show. ends_at > starts_at, occupied_until >= ends_at. occupied_until — хранимый вычисляемый столбец, равный ends_at плюс снимок буфера. Для открытого дня оба локальных времени заданы и start_time < end_time; для закрытого оба NULL. time_blocks.ends_at > starts_at.

```sql
ALTER TABLE bookings ADD CONSTRAINT bookings_no_overlap
EXCLUDE USING gist (
  tstzrange(starts_at, occupied_until, '[)') WITH &&
) WHERE (status IN ('pending', 'confirmed'));
```

GiST индекс создаётся ограничением. btree_gist не нужен для одного календаря. При добавлении календарей потребуется сравнение calendar_id WITH = и btree_gist. Для календаря индекс (starts_at, status), для истории (client_id, starts_at DESC), для очереди (status, next_attempt_at).


## Инициализация

Начальные настройки — Asia/Dushanbe, TJS, понедельник–суббота 09:00–18:00, воскресенье закрыто, шаг 30 минут, буфер 0, отмена 1440 минут, max_attempts 5. Повторная инициализация не перезаписывает изменения.

## Вычисляемый конец резерва

Столбец bookings.occupied_until типа timestamptz задаётся как STORED generated column

```sql
occupied_until timestamptz GENERATED ALWAYS AS (
  ((ends_at AT TIME ZONE 'UTC') + make_interval(mins => buffer_minutes))
  AT TIME ZONE 'UTC'
) STORED
```

ends_at и buffer_minutes обязательны, буфер неотрицателен. Промежуточная арифметика выполняется над timestamp без зоны в UTC. Значение столбца не передаётся при вставке или изменении. Снимок буфера сохраняется в bookings. EXCLUDE использует вычисленный конец резерва. Для SQLAlchemy 2 предусмотрен Computed с persisted=True, столбец создаётся до EXCLUDE.

Фактическая проверка выражения на PostgreSQL 16 не проводилась. При подготовке миграции проверить создание столбца и EXCLUDE, изменение ends_at и buffer_minutes, одинаковый результат при разных TimeZone, границы соседних интервалов и конкурентную вставку. См. [документацию PostgreSQL 16](https://www.postgresql.org/docs/16/ddl-generated-columns.html).


# Database Security Addendum — Beauty Booking

Этот раздел дополняет основную модель PostgreSQL. Он не заменяет существующие бизнес-таблицы.

## 1. sessions

Сессия принадлежит Telegram identity, а не непосредственно Telegram ID.

```sql
CREATE TABLE sessions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telegram_identity_id BIGINT NOT NULL
        REFERENCES telegram_identities(id) ON DELETE RESTRICT,

    token_hash BYTEA NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL,
    last_activity_at TIMESTAMPTZ NOT NULL,
    idle_expires_at TIMESTAMPTZ NOT NULL,
    absolute_expires_at TIMESTAMPTZ NOT NULL,

    revoked_at TIMESTAMPTZ NULL,
    revocation_reason TEXT NULL,

    CONSTRAINT sessions_token_hash_length
        CHECK (octet_length(token_hash) = 32),

    CONSTRAINT sessions_expiration_order
        CHECK (absolute_expires_at > created_at),

    CONSTRAINT sessions_idle_expiration
        CHECK (idle_expires_at <= absolute_expires_at)
);

CREATE INDEX sessions_identity_created_idx
    ON sessions (telegram_identity_id, created_at DESC);

CREATE INDEX sessions_active_idx
    ON sessions (telegram_identity_id, absolute_expires_at)
    WHERE revoked_at IS NULL;
```

Исходный session token не хранится.

В таблице отсутствуют role, IP и User-Agent.

Idle и absolute timeout определяются SECURITY.md. `idle_expires_at` пересчитывается при допустимом продлении активности, но никогда не превышает `absolute_expires_at`.

## 2. csrf_tokens

```sql
CREATE TABLE csrf_tokens (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    session_id BIGINT NOT NULL
        REFERENCES sessions(id) ON DELETE CASCADE,

    token_hash BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,

    CONSTRAINT csrf_token_hash_length
        CHECK (octet_length(token_hash) = 32),

    CONSTRAINT csrf_token_unique
        UNIQUE (session_id, token_hash)
);

CREATE INDEX csrf_tokens_session_created_idx
    ON csrf_tokens (session_id, created_at, id);
```

Максимум 10 действительных токенов на сессию.

Создание токена выполняется в транзакции:
1. Заблокировать строку sessions через FOR UPDATE.
2. Проверить действительность сессии.
3. Удалить лишние старые токены, если их количество достигло лимита.
4. Вставить новый токен.
5. Зафиксировать транзакцию.

Порядок удаления: `created_at`, затем `id`.

При отзыве сессии CSRF-токены можно удалить. В любом случае они недействительны после отзыва сессии.

## 3. initdata_replays

```sql
CREATE TABLE initdata_replays (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    key_version SMALLINT NOT NULL,
    fingerprint BYTEA NOT NULL,
    consumed_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,

    CONSTRAINT initdata_fingerprint_length
        CHECK (octet_length(fingerprint) = 32),

    CONSTRAINT initdata_replay_expiration
        CHECK (expires_at > consumed_at),

    CONSTRAINT initdata_replay_unique
        UNIQUE (key_version, fingerprint)
);

CREATE INDEX initdata_replays_expiration_idx
    ON initdata_replays (expires_at);
```

Fingerprint вычисляется через HMAC-SHA-256 с отдельным `INITDATA_FINGERPRINT_KEY`.

Входные данные — канонический `data_check_string` после проверки Telegram-подписи.

Исходный initData не сохраняется.

Срок действия replay-записи — 24 часа.

### Ротация ключа

Backend поддерживает активный и ещё действующие предыдущие версии ключа.

При аутентификации:
1. Вычислить fingerprint всеми действующими версиями ключа.
2. Попытаться зарегистрировать все fingerprint в одной транзакции.
3. При конфликте уникальности хотя бы одной версии отклонить запрос.
4. Создать сессию в той же транзакции.

Старый ключ сохраняется, пока не истекут все записи, для которых он необходим.

Ротация должна выполняться согласованно на всех экземплярах backend.

## 4. audit_events

Существующую таблицу audit_events необходимо расширить и привести к единой структуре.

```sql
CREATE TABLE audit_events (
    event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_uuid UUID NOT NULL UNIQUE,

    event_type TEXT NOT NULL,

    entity_type TEXT NULL,
    entity_id BIGINT NULL,

    actor_type TEXT NOT NULL,
    actor_client_id BIGINT NULL
        REFERENCES clients(id) ON DELETE RESTRICT,

    actor_telegram_identity_id BIGINT NULL
        REFERENCES telegram_identities(id) ON DELETE RESTRICT,

    occurred_at TIMESTAMPTZ NOT NULL,
    result TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    request_id UUID NULL,

    CONSTRAINT audit_actor_type_check
        CHECK (actor_type IN ('client', 'admin', 'system', 'anonymous')),

    CONSTRAINT audit_actor_reference_check
        CHECK (
            (actor_type = 'client'
                AND actor_client_id IS NOT NULL)
            OR
            (actor_type = 'admin'
                AND actor_client_id IS NULL
                AND actor_telegram_identity_id IS NOT NULL)
            OR
            (actor_type IN ('system', 'anonymous')
                AND actor_client_id IS NULL
                AND actor_telegram_identity_id IS NULL)
        )
);
```

Для клиента Telegram identity указывается дополнительно, если она известна. Для администратора обязательна Telegram identity.

`entity_type` и `entity_id` допускают NULL для событий безопасности, не связанных с конкретной бизнес-записью.

Для существующей таблицы миграция должна:
- сохранить существующие записи;
- перенести timestamp в occurred_at;
- преобразовать actor_id в однозначные ссылки;
- обработать старые события, у которых невозможно достоверно установить тип автора;
- не выдумывать ссылки на сущности при миграции.

Рекомендуемые индексы:

```sql
CREATE INDEX audit_events_entity_idx
    ON audit_events (entity_type, entity_id, occurred_at DESC);

CREATE INDEX audit_events_actor_client_idx
    ON audit_events (actor_client_id, occurred_at DESC);

CREATE INDEX audit_events_actor_identity_idx
    ON audit_events (actor_telegram_identity_id, occurred_at DESC);

CREATE INDEX audit_events_type_time_idx
    ON audit_events (event_type, occurred_at DESC);
```

## 5. Правила аудита

Используются два взаимодополняющих механизма:

1. Сервисный слой записывает смысловое событие бизнес-операции.
2. PostgreSQL triggers фиксируют фактические изменения критических строк.

Смысловое событие и бизнес-изменение создаются в одной транзакции.

Триггерная запись также создаётся в той же транзакции.

Триггеры используют transaction-local контекст:
- actor_type;
- actor_client_id;
- actor_telegram_identity_id;
- request_id.

Контекст передаётся сервисом через `set_config(..., true)` или эквивалентный transaction-local механизм.

Функции триггеров принадлежат отдельной роли владельца миграций. Обычная роль приложения не должна иметь права изменять функции или отключать триггеры.

Важное ограничение: transaction-local контекст не защищает от подделки со стороны скомпрометированной роли приложения с произвольным SQL-доступом.

Триггерные события используют типы `db.row_inserted`, `db.row_updated`, `db.row_deleted`.

Смысловые события используют отдельные типы бизнес-операций. Outbox ссылается на смысловое событие, а не на универсальное событие изменения строки.

В metadata нельзя помещать Bot Token, session token, CSRF token, исходный initData и другие секреты.

## 6. Изменения bookings

Добавить:

```sql
ALTER TABLE bookings
    ADD COLUMN fingerprint_key_version SMALLINT NOT NULL;
```

`request_fingerprint`:
- BYTEA NOT NULL;
- длина строго 32 байта;
- вычисляется HMAC-SHA-256;
- использует отдельный `BOOKING_FINGERPRINT_KEY`.

Уникальность:

```sql
UNIQUE (created_by_type, created_by_telegram_identity_id, request_key)
```

### Идемпотентность

Порядок обработки:

1. Начать транзакцию.
2. Найти заявку по `created_by_type`, `created_by_telegram_identity_id`, `request_key`.
3. Если заявка найдена, вычислить fingerprint с версией ключа из существующей записи.
4. При совпадении вернуть существующую заявку без повторного создания события и уведомления.
5. При несовпадении вернуть 409.
6. Если заявки нет, продолжить создание.
7. Заблокировать карточку клиента.
8. Проверить лимиты, доступность времени и актуальность услуги.
9. Вычислить новый fingerprint с текущей версией ключа.
10. Создать заявку, domain_events, историю статуса, смысловое audit_events и outbox в одной транзакции.

При конфликте уникального ограничения транзакция откатывается. Исходная заявка читается в новой транзакции и проверяется по fingerprint.

### Ротация BOOKING_FINGERPRINT_KEY

Старые версии ключей хранятся, пока существуют записи, для проверки повторов которых они необходимы.

Для уже существующего `request_key` fingerprint вычисляется с версией ключа из найденной записи.

Для нового `request_key` применяется активная версия ключа.

Секреты не хранятся в PostgreSQL.

## 7. Дополнительные ограничения существующих таблиц

Следующие ограничения должны быть включены в окончательные миграции.

### weekly_schedule

```sql
CHECK (weekday BETWEEN 1 AND 7),

CHECK (
    (is_open = TRUE
        AND start_time IS NOT NULL
        AND end_time IS NOT NULL
        AND start_time < end_time)
    OR
    (is_open = FALSE
        AND start_time IS NULL
        AND end_time IS NULL)
)
```

### schedule_exceptions

```sql
CHECK (
    (is_open = TRUE
        AND start_time IS NOT NULL
        AND end_time IS NOT NULL
        AND start_time < end_time)
    OR
    (is_open = FALSE
        AND start_time IS NULL
        AND end_time IS NULL)
)
```

### clients

```sql
CHECK (merged_into_id IS NULL OR merged_into_id <> id)
```

Защита от циклов при объединении карточек выполняется транзакционно под блокировками. Одного CHECK недостаточно для обнаружения циклов из нескольких записей.

### bookings

```sql
CHECK (price >= 0),
CHECK (duration_minutes > 0),
CHECK (buffer_minutes >= 0),
CHECK (ends_at > starts_at),
CHECK (occupied_until >= ends_at),
CHECK (octet_length(request_fingerprint) = 32),
CHECK (created_by_type IN ('client', 'admin'))
```

Допустимые статусы: `pending`, `confirmed`, `rejected`, `cancelled`, `completed`, `no_show`.

`created_by_telegram_identity_id` ссылается на `telegram_identities.id` с ON DELETE RESTRICT.

### time_blocks

```sql
CHECK (ends_at > starts_at)
```

## 8. Существующие правила, которые сохраняются

- Внутренние ключи — BIGINT identity.
- Публичные UUID используются только там, где необходим внешний идентификатор.
- Моменты времени хранятся как TIMESTAMPTZ.
- Рабочие часы хранятся как локальное TIME.
- Все денежные значения используют NUMERIC(12,2).
- Валюта — TJS.
- `occupied_until` — STORED generated column.
- Пересечения активных заявок предотвращаются EXCLUDE constraint.
- `booking_events`, `domain_events`, смысловое `audit_events` и `notification_outbox` записываются в одной транзакции.
- Исторические связи не удаляются каскадно.
- Изменения буфера студии не изменяют снимки существующих заявок.
- Сроки хранения персональных данных остаются предметом отдельного юридического согласования.

## Порядок обработки конфликтов вставки

Два запроса с одинаковым ключом могут столкнуться как с UNIQUE, так и с EXCLUDE. После отката при любом из этих конфликтов повторно прочитать заявку по (created_by_type, created_by_telegram_identity_id, request_key). Если она найдена, сравнить содержимое с сохранённым отпечатком по правилам раздела «Идемпотентность». Вернуть исходную заявку либо 409 при различии. Если ключ не найден и причиной было пересечение, вернуть 409 занятого интервала. Повтор не создаёт события и уведомления.

## Исходный запрос при объединении карточек

Отпечаток заявки относится к исходным переданным бизнес-полям. Для сравнения используются исходные идентификаторы карточки и услуги, начало в UTC и введённые поля заявки; серверные снимки цены, длительности и статуса в запрос не входят. При переносе заявки на другую карточку отпечаток и авторство не пересчитываются. Повтор с исходным ключом сравнивается с сохранённым отпечатком до проверки актуальности карточки для новой заявки.

## Доставка уведомлений

Начальный max_attempts равен 5 и хранится в настройках уведомлений. Лимит max_attempts фиксируется в задании при создании. После исчерпания попыток задание получает failed. Постоянный отказ доставки также завершает автоматические попытки. При временном сбое следующая попытка планируется с экспоненциальной задержкой и случайным разбросом; retry_after задаёт минимальную задержку.

Worker выбирает готовые задания через FOR UPDATE SKIP LOCKED, фиксирует lease_id и lease_until и завершает транзакцию до обращения к Telegram. При записи результата проверяется, что lease_id всё ещё принадлежит worker. Просроченная аренда освобождается для повторного захвата. Несколько worker могут обрабатывать разные задания параллельно.

Успешное задание повторно не ставится в очередь. Ручной повтор failed использует существующее задание и сохраняет журнал прошлых попыток. Если Telegram принял сообщение, но worker не успел записать sent_at, повторная отправка может создать дубль. Доставка ровно один раз не гарантируется. Ошибка доставки не отменяет бронирование.

## Интервалы блокировки

time_blocks проверяются по фактическому интервалу визита. Под schedule_revision FOR UPDATE изменение блокировки выявляет конфликты с pending и confirmed и показывает их администратору. После явного подтверждения существующие записи сохраняются. Создание новой заявки под FOR SHARE проверяет актуальные блокировки. Буфер может совпадать с time_blocks. Проверка между таблицами выполняется в общей транзакции; EXCLUDE ограничивает пересечения внутри bookings.


# Техническое дополнение к модели PostgreSQL

Это дополнение уточняет требования к идемпотентности, авторству, PostgreSQL permissions, rate limiting, доменным событиям, Outbox, блокировкам и миграциям.

Если положения этого дополнения противоречат предыдущим разделам DATABASE.md, применяются положения дополнения.

## 1. Booking request fingerprint

### 1.1. Назначение

`request_fingerprint` обеспечивает проверку идентичности повторного запроса создания бронирования.

Fingerprint не заменяет уникальность `request_key` и не является механизмом авторизации.

### 1.2. Алгоритм

Используется HMAC-SHA-256 с отдельным секретом `BOOKING_FINGERPRINT_KEY`.

Секрет хранится вне PostgreSQL, в защищённом окружении backend.

В таблице bookings хранятся:

- `request_fingerprint BYTEA`;
- `fingerprint_key_version SMALLINT`;
- `fingerprint_format_version SMALLINT`.

Fingerprint должен иметь длину 32 байта.

### 1.3. Канонизация

Первоначальный формат — `booking-request-v1`.

Порядок полей фиксирован:

1. `client_id`;
2. `service_id`;
3. `starts_at`;
4. `client_name`;
5. `phone`;
6. `comment`.

Правила:

- UUID кодируются в каноническом текстовом представлении в нижнем регистре.
- `starts_at` приводится к UTC и представляется с точностью до микросекунд.
- Текст кодируется в UTF-8 и нормализуется Unicode NFC.
- Пробелы по краям имени и комментария удаляются согласно правилам API.
- `NULL` и пустая строка различаются.
- Телефон нормализуется backend по единому принятому формату до формирования fingerprint.
- Порядок полей не зависит от порядка JSON-ключей.
- Значения кодируются однозначно с явным указанием типа, длины и значения. Простое соединение строк через разделитель запрещено.

Формат сериализации является частью `fingerprint_format_version`. Его изменение требует новой версии формата.

Серверные значения, назначаемые при создании заявки, не включаются:

- цена;
- длительность;
- валюта;
- буфер;
- статус;
- внутренние timestamps;
- идентификатор автора.

### 1.4. Проверка повторов

Для существующего `request_key` backend сравнивает fingerprint повторного запроса с сохранённым значением.

- Совпадение означает повтор того же запроса.
- Несовпадение означает конфликт идемпотентности и возвращает HTTP 409.
- Повтор не создаёт вторую заявку и не повторяет бизнес-операцию.

Fingerprint вычисляется только после проверки авторизации и определения допустимого `client_id`.

### 1.5. Ротация ключей

При ротации:

- каждая версия ключа имеет собственный идентификатор;
- старые ключи сохраняются, пока существуют записи, для проверки которых они необходимы;
- при переходном периоде backend должен уметь вычислять fingerprint с действующими версиями ключей;
- новые записи используют текущую версию;
- удаление старой версии допускается только после проверки зависимостей.

Нельзя менять версию ключа у существующей записи без пересчёта fingerprint.

### 1.6. Миграция

Нельзя добавлять `fingerprint_key_version NOT NULL` и `fingerprint_format_version NOT NULL` одной операцией к заполненной таблице.

Миграция:

1. Добавить nullable-колонки.
2. Развернуть совместимый код.
3. Записывать версии для новых заявок.
4. Обработать старые записи, если их fingerprint можно достоверно восстановить.
5. Отдельно определить поведение записей без восстановимого fingerprint.
6. Проверить данные.
7. Только после проверки вводить необходимые ограничения.

Нельзя назначать старым записям фиктивные версии ключей или форматов.

## 2. Авторство операций

### 2.1. Бронирования

`client_id` обозначает владельца заявки.

Автор создания заявки определяется отдельно:

- `created_by_type`;
- `created_by_telegram_identity_id`.

`created_by_type` принимает значения `client` или `admin`.

`created_by_telegram_identity_id` ссылается на `telegram_identities.id`.

Для клиентского создания указывается Telegram identity клиента.

Для административного создания указывается Telegram identity администратора.

CHECK constraint должен запрещать недопустимые комбинации автора и идентификатора.

Система не должна трактовать `client_id` как автора операции.

### 2.2. История и аудит

В `booking_events` и `audit_events` используются явные поля:

- `actor_type`;
- `actor_client_id`;
- `actor_telegram_identity_id`.

Типы автора:

- `client`;
- `admin`;
- `system`.

Для `client` требуется клиентская карточка и Telegram identity.
Для `admin` требуется Telegram identity.
Для `system` пользовательские идентификаторы могут быть NULL.

Допустимые комбинации фиксируются CHECK constraints.

Если автор старого события неизвестен, его нельзя подменять случайным или фиктивным идентификатором.

## 3. PostgreSQL roles и permissions

Используются отдельные роли:

- `bb_owner` — владелец схемы и объектов;
- `bb_migrator` — выполнение миграций;
- `bb_app` — обычная работа приложения;
- `bb_audit_owner` — владелец защищённых функций аудита.

`bb_app` не получает:

- CREATE или ALTER для схемы приложения;
- права отключать или изменять триггеры;
- права изменять функции аудита;
- права удалять или изменять audit_events;
- права выполнять произвольные административные операции.

Миграции выполняются отдельной учётной записью, не используемой runtime-приложением.

### 3.1. SECURITY DEFINER

Для функций с `SECURITY DEFINER` обязательны:

- фиксированный безопасный `search_path`;
- квалификация объектов именами схем;
- отсутствие недоверенных схем в `search_path`;
- минимальные полномочия владельца функции;
- ограниченный список ролей с правом `EXECUTE`;
- запрет публичного выполнения, если оно не требуется.

Функции и триггеры аудита принадлежат отдельной защищённой роли.

Важно: разделение ролей и триггеры не гарантируют достоверность actor context при полной компрометации backend. Приложение с доступом к БД может попытаться подменить transaction-local GUC. Это ограничение фиксируется как остаточный риск.

## 4. Rate limiting

Создаётся таблица `rate_limit_counters`.

Поля:

- `id`;
- `rule_key`;
- `subject_type`;
- `subject_hash`;
- `window_start`;
- `request_count`;
- `updated_at`.

Типы субъекта:

- `telegram_identity`;
- `client`;
- `session`;
- `ip`.

Ограничения:

- UNIQUE (`rule_key`, `subject_type`, `subject_hash`, `window_start`);
- `request_count > 0`;
- `window_start` — начало фиксированного UTC-окна;
- `subject_hash` формируется HMAC с отдельным секретом;
- открытые IP-адреса, Telegram ID и session token в таблице не хранятся.

Счётчик обновляется атомарно посредством `INSERT ... ON CONFLICT DO UPDATE`.

Проверка лимита и увеличение счётчика должны быть согласованы транзакционно. Превышение лимита не должно увеличивать счётчик без определённой политики учёта отклонённых запросов.

Используется фиксированное минутное окно. На границе окон возможен кратковременный всплеск запросов; это осознанный компромисс MVP.

Очистка старых окон выполняется периодической задачей с ограниченными пакетами удаления.

Для IP-ограничения до Telegram-аутентификации доверяются только адреса, полученные от явно настроенных reverse proxy. Произвольный `X-Forwarded-For` не считается доверенным.

## 5. Разделение событий

Используются три независимых механизма.

### 5.1. booking_events

Хранит бизнес-историю конкретного бронирования.

Примеры:

- создано;
- подтверждено;
- отклонено;
- отменено;
- завершено;
- отмечено как no_show.

### 5.2. audit_events

Хранит историю действий и изменений, имеющих значение для безопасности и ответственности.

Включает бизнес-аудит и технические события БД.

Технические события триггеров не должны автоматически становиться основаниями для отправки уведомлений.

### 5.3. domain_events

Поля и уникальность определены в основной модели таблиц выше. operation_id обозначает одну бизнес-операцию; при повторе используется результат исходной операции. События создаются вместе с изменением бизнес-состояния. booking_events.domain_event_id — обязательная уникальная ссылка на domain_events.id с ON DELETE RESTRICT. notification_outbox.event_id ссылается на domain_events.id с ON DELETE RESTRICT. Технические события audit_events не создают задания доставки.

## 6. Notification Outbox

notification_outbox хранит текущее состояние задания. notification_outbox_cycles хранит историю циклов, notification_attempts — отдельные попытки. Поля основной модели перечислены выше.

notification_outbox_cycles: id bigint PK, outbox_id bigint NOT NULL FK notification_outbox.id ON DELETE RESTRICT, cycle_number integer NOT NULL, max_attempts integer NOT NULL, started_at timestamptz NOT NULL, ended_at timestamptz NULL. UNIQUE (outbox_id, cycle_number), CHECK (cycle_number > 0), CHECK (max_attempts > 0).

notification_attempts: id bigint PK, outbox_id bigint NOT NULL FK notification_outbox.id ON DELETE RESTRICT, cycle_id bigint NOT NULL FK notification_outbox_cycles.id ON DELETE RESTRICT, attempted_at timestamptz NOT NULL, result text NOT NULL, error_category text NULL, provider_message_id text NULL. Попытка относится к циклу того же задания. Уникальность задания — (event_id, recipient_telegram_id, notification_type).

Авторитетный номер и лимит цикла хранятся в notification_outbox_cycles. cycle_number и max_attempts в outbox — текущие копии. При создании задания и ручном повторе под блокировкой строки outbox в одной транзакции создаётся цикл и обновляются копии. Ручной повтор допускается только для failed. Общий attempt_count сохраняется, cycle_attempt_count обнуляется. Для sent повтор запрещён.

Захват через FOR UPDATE SKIP LOCKED устанавливает lease_id и lease_until, не увеличивая счётчики. При начале фактической отправки увеличиваются оба счётчика и фиксируется попытка. Результат принимается только при актуальном lease_id. При истечении аренды незавершённая попытка получает неизвестный результат. Если лимит исчерпан, статус failed, иначе задание доступно для повтора.

Временные ошибки используют exponential backoff с jitter, Retry-After задаёт минимальную задержку. Постоянная ошибка переводит задание в failed. После исчерпания лимита текущего цикла статус также failed. Telegram может принять сообщение до сбоя worker; если результат не сохранён, повтор может дать дубль. Exactly-once доставка не гарантируется.

## 7. Блокировки расписания

Используется единый порядок блокировок:

1. `schedule_revision`;
2. строки клиентов;
3. строки бронирований;
4. строки временных блоков.

Если блокируется несколько строк одного типа, блокировка выполняется в стабильном порядке по первичному ключу.

Создание бронирования:

- получает `schedule_revision FOR SHARE`;
- блокирует строку клиента для проверки лимитов;
- проверяет доступность и пересечения;
- создаёт заявку и связанные события в одной транзакции.

Изменение расписания и временных блоков:

- получает `schedule_revision FOR UPDATE`;
- проверяет существующие активные бронирования;
- выполняет изменение;
- увеличивает `schedule_revision` в той же транзакции.

Все операции, затрагивающие несколько перечисленных сущностей, должны соблюдать общий порядок блокировок.

EXCLUDE constraint остаётся окончательной защитой от пересечений между активными бронированиями.

## 8. Временные блоки

Все хранимые time_blocks считаются активными до удаления. Любые блоки одного календаря не должны пересекаться независимо от причины. Отдельного поля статуса нет. Границы полуоткрытые [).

Для одного календаря ограничение имеет вид

EXCLUDE USING gist (tstzrange(starts_at, ends_at, '[)') WITH &&)

starts_at и ends_at обязательны, ends_at > starts_at. Ограничение применяется ко всем строкам time_blocks. Пересечения с bookings проверяются отдельно под schedule_revision FOR UPDATE. Администратор может явно подтвердить блок, конфликтующий с существующим визитом, с фиксацией решения в истории. Существующая запись сохраняется. Проверяется фактический визит, без технического буфера.

## 9. Политика удаления и внешние ключи

Применяются следующие принципы:

- услуги, использованные в бронированиях, архивируются, а не удаляются;
- бронирования не удаляются физически в обычных операциях;
- booking_events сохраняют историю;
- audit_events не удаляются ролью приложения;
- клиентские карточки удаляются или обезличиваются только по утверждённой процедуре;
- Telegram identity может быть отвязана без уничтожения необходимой истории;
- CSRF tokens могут удаляться каскадно вместе с сессией;
- сессии могут удаляться после отзыва или истечения срока согласно политике хранения.

`ON DELETE CASCADE` допускается только для действительно зависимых технических записей.

Для исторических и бизнес-связей по умолчанию применяется `RESTRICT` либо `SET NULL`, если потеря ссылки допустима и не нарушает смысл истории.

Для каждого FK в основном DDL должна быть явно указана политика удаления.

Сроки хранения персональных данных не определяются этим дополнением.

## 10. Миграции

Для изменения существующей базы применяется последовательность:

**Expand → Migrate → Validate → Contract**

1. Добавление новых nullable-колонок и таблиц.
2. Развёртывание совместимого кода.
3. Перенос или заполнение существующих данных.
4. Проверка целостности и полноты.
5. Добавление строгих ограничений.
6. Удаление старых полей отдельной миграцией после проверки.

Миграции должны учитывать заполненную production-базу.

Нельзя предполагать, что таблицы пустые.

Для больших таблиц предпочтительно добавлять ограничения через подходящие промежуточные механизмы PostgreSQL, например `NOT VALID` с последующей проверкой там, где это поддерживается.

Каждая миграция должна иметь понятный порядок применения, проверяемые предусловия и документированную стратегию восстановления.

## 11. Обязательная проверка PostgreSQL 16

Следующие конструкции нельзя считать проверенными до выполнения тестов на PostgreSQL 16:

- generated column `occupied_until`;
- EXCLUDE constraint для активных бронирований;
- EXCLUDE constraint для временных блоков;
- выражения преобразования времени и часовых поясов;
- конкурентные транзакции создания бронирований;
- параллельное создание бронирования и временного блока;
- порядок блокировок;
- атомарное увеличение rate limit counters;
- функции SECURITY DEFINER;
- права ролей и доступность триггеров аудита;
- миграции существующих строк.

Проверка должна включать автоматические SQL-тесты, а не только визуальный просмотр DDL.

## Связи доменных событий

booking_events.domain_event_id и notification_outbox.event_id ссылаются на domain_events.id с ON DELETE RESTRICT. Повтор исходной бизнес-операции не создаёт нового события или задания доставки. Правила циклов и попыток определены в разделе 6.

## Авторство бизнес-истории

Для booking_events, client_phone_history, client_merge_events и telegram_relink_history actor_type имеет значения client, admin, system. actor_client_id ссылается на clients.id, actor_telegram_identity_id — на telegram_identities.id, обе ссылки ON DELETE RESTRICT. CHECK допускает только пары: client — обе заданы; admin — только Telegram identity; system — обе NULL. Для решений по telegram_link_requests и phone_change_requests decided_by_telegram_identity_id ссылается на telegram_identities.id ON DELETE RESTRICT и заполняется при решении администратора. До решения поле NULL. Создатель заявки и владелец карточки остаются отдельными полями.
