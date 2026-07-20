# UpdMon v0.3.0 — финальный паспорт переноса на production

Дата финальной подготовки: 20.07.2026
Источник данных: локальная рабочая PostgreSQL-база Docker Compose project `updatescontrol`
Production/VPS в рамках подготовки не изменялись.

## 1. Release

Release commit создан локально и помечен tag `v0.3.0`. Точные hash release commit и соответствие tag фиксируются в финальном сообщении подготовки релиза.

Команда проверки release commit:

```bash
git rev-parse v0.3.0^{commit}
```

Команда проверки commit, на который указывает tag `v0.3.0`:

```bash
git rev-list -n 1 v0.3.0
```

## 2. Проверки релиза

Финальные проверки выполнены локально:

- Django check: `OK`;
- `makemigrations --check --dry-run`: `No changes detected`;
- Docker Compose config: `OK`;
- полный набор тестов: `131 tests`, результат `OK`;
- `git diff --check`: ошибок не обнаружено;
- staged-проверка секретов: совпадений не обнаружено;
- запрещенные staged-файлы: не обнаружены.

В commit не включены:

- `.env`;
- PostgreSQL dumps;
- exports;
- реальные исходные XLS/XLSX/XML;
- backup-каталоги;
- acceptance/demo-данные;
- скриншоты с клиентскими данными.

## 3. Изменения после v0.2.0

### Миграции

После `v0.2.0` добавлены миграции:

- `updates.0008_alter_clientdistribution_email`
  - расширение e-mail поля для нескольких адресов.
- `updates.0009_clientdistribution_distribution_version_and_more`
  - поля версии/сетевитости дистрибутива и технических данных из XML.
- `updates.0010_ignoreddistributionnumber`
  - таблица исключенных неопознанных Distr no. для удаленных placeholder.

В локальной базе применены все миграции `updates.0001`–`updates.0010`.

### Зависимости и Docker

Фактические изменения после `v0.2.0`:

- `requirements.txt`: не изменялся;
- `Dockerfile`: не изменялся;
- `docker-compose.prod.yml`: не изменялся;
- `.dockerignore`: не изменялся;
- `.env.production.example`: изменялся;
- `.env.example`: изменялся;
- `config/settings.py`: изменялся.

### Production-переменные

Новая production-переменная после `v0.2.0`:

- `DATA_UPLOAD_MAX_NUMBER_FILES=300`.

Она добавлена в:

- `.env.example`;
- `.env.production.example`;
- `config/settings.py`.

Остальной набор production-переменных не менялся.

## 4. PostgreSQL и Compose

Локальная PostgreSQL:

- database: `updates_control`;
- database user: `updates_control`;
- PostgreSQL: `16.14`;
- pg_dump: `16.14`;
- Docker image: `postgres:16-alpine`.

Локальный Compose:

- project: `updatescontrol`;
- DB service: `db`;
- DB container: `updatescontrol-db-1`;
- web container: `updatescontrol-web-1`;
- локальный web: `http://localhost:8000`.

## 5. Контрольные счетчики локальной базы

Финальные счетчики локальной рабочей базы:

- пользователей: `3`;
- активных пользователей: `3`;
- staff: `1`;
- superuser: `1`;
- клиентских записей: `610`;
- активных клиентских записей: `607`;
- архивных клиентских записей: `3`;
- уникальных Distr no.: `610`;
- XML-импортов: `604`;
- пакетов импорта: `7`;
- снимков ИБ: `600`;
- событий обновлений: `4817`;
- placeholder “дистрибутив без клиента”: `0`;
- групп дублирующихся Distr no.: `0`;
- записей в группах дублей: `0`;
- исключенных неопознанных Distr no.: `0`.

Все `610` клиентских записей, `604` XML-импорта, `7` пакетов импорта, `600` снимков ИБ и `4817` событий являются содержимым рабочей базы и предназначены для production.

База не является acceptance/demo-базой: используется рабочая база `updates_control`.

## 6. Пользователи и кураторы

Локальные пользователи без паролей и хэшей:

- `genaorlov` — staff: да, superuser: да, active: да;
- `Inna` — staff: нет, superuser: нет, active: да;
- `Tatjana` — staff: нет, superuser: нет, active: да.

Временный пользователь `t` проверен и удален.

Привязки кураторов подтверждены по данным базы:

- curator `10` → user `Tatjana`;
- curator `16` → user `Inna`.

## 7. Финальный database dump

Финальный dump создан из локальной рабочей базы после удаления временного пользователя и после проверки привязок кураторов.

Параметры dump:

- format: PostgreSQL custom-format;
- `--no-owner`;
- `--no-acl`;
- compression: gzip;
- dump version: `1.15-0`;
- dumped from database version: `16.14`;
- dumped by pg_dump version: `16.14`.

Путь на Windows:

```text
E:\Documents\2026\Control-updates-local-artifacts\release\updmon_v0.3.0_local_final.dump
```

Размер:

- `539491` байт;
- `0,51 MB`.

SHA-256:

```text
563442D779B6D159806D8ECA4C3F778C0D47FC98E976D7906FC8C7F814947C95
```

Первые строки успешной проверки `pg_restore --list`:

```text
;
; Archive created at 2026-07-20 17:42:41 UTC
;     dbname: updates_control
;     TOC Entries: 218
;     Compression: gzip
;     Dump Version: 1.15-0
;     Format: CUSTOM
;     Integer: 4 bytes
;     Offset: 8 bytes
;     Dumped from database version: 16.14
;     Dumped by pg_dump version: 16.14
;
```

Временный dump внутри контейнера удален после успешной проверки, копирования на Windows и расчета SHA-256.

Dump не добавлен в Git и не отправлен в GitHub.

## 8. Post-restore действия на production

После восстановления dump на production обязательно выполнить:

1. Проверить `python manage.py check`.
2. Проверить `showmigrations updates`: миграции до `0010` применены.
3. Сверить контрольные счетчики:
   - пользователи: `3`;
   - активные пользователи: `3`;
   - staff: `1`;
   - superuser: `1`;
   - клиенты: `610`;
   - активные записи: `607`;
   - архивные записи: `3`;
   - уникальные Distr no.: `610`;
   - XML-импорты: `604`;
   - пакеты импорта: `7`;
   - снимки ИБ: `600`;
   - события обновлений: `4817`;
   - placeholder: `0`;
   - дубли: `0`;
   - исключенные неопознанные номера: `0`.
4. Проверить список пользователей.
5. Проверить привязки:
   - curator `10` → `Tatjana`;
   - curator `16` → `Inna`.
6. Проверить вход администратора.
7. Проверить основные страницы:
   - дашборд;
   - дистрибутивы;
   - карточка клиента;
   - Требует проверки;
   - Архив;
   - Аналитика;
   - Импорт XML;
   - Управление пользователями.
8. Проверить массовую XML-загрузку до `300` файлов.
9. Проверить сохранение e-mail с несколькими адресами через `;`.
10. Проверить отображение технических данных XML в нижнем блоке карточки.
11. Проверить удаление ошибочного дубля только без собственной XML-истории.
12. Проверить связывание placeholder с существующим клиентом.

## 9. Важное предупреждение

В этом сценарии production database заменяется локальной вычищенной базой.

Перед восстановлением на production обязателен backup текущей production database.

После восстановления локальный dump становится новым production-источником истины.

Phase 8, автоматическое чтение папки XML, VPS и Cloudflare в рамках этого релиза не изменялись.
