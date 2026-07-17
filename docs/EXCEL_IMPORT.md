# Client Excel Import

## Назначение

Phase 3 реализует серверный импорт клиентских Excel-файлов `XLS` и `XLSX`. Основные точки входа:

- `updates.excel_importer.import_excel_content`;
- `updates.excel_importer.import_excel_path`;
- management-команда `import_excel`.

## Поддерживаемые режимы

### Полный актуальный список

Режим `full`:

- добавляет новые записи;
- обновляет существующие записи;
- не удаляет отсутствующие записи;
- переводит отсутствующие активные записи в состояние `missing`;
- сохраняет дату исчезновения в `disappeared_at`;
- добавляет событие в `ClientPresenceHistory`.

Архивирование через 3 месяца относится к Phase 4.

### Частичное обновление

Режим `partial`:

- добавляет новые записи;
- обновляет существующие записи;
- не меняет состояние клиентов, отсутствующих в файле.

## Нормализация Distr no.

`Distr no.` хранится как строка без ведущих нулей.

Примеры:

- `002445` -> `2445`;
- `02445` -> `2445`;
- `2445` -> `2445`.

## Колонки

Используются колонки:

- `Distr no.`;
- `Client title`;
- `Phone`;
- `Name Surname`;
- `Special`;
- `client_curator`;
- `E-mail`;
- `Installation date`;
- `Payed till`.

## Кураторы

- `16` -> `Inna`;
- `10` -> `Tatjana`.

Неизвестный код сохраняется в `curator_code`, но `curator_name` остается пустым. Импорт не блокируется.

## Качество данных

Строки без `Distr no.`:

- не импортируются;
- фиксируются в `ImportIssue` с типом `missing_distr_no`;
- увеличивают счетчик предупреждений.

Повторяющиеся `Distr no.`:

- не блокируют импорт;
- сохраняются отдельными строками `ClientDistribution`;
- фиксируются в `ImportIssue` с типом `duplicate_distr_no`;
- при повторном импорте той же строки не создают лишние копии благодаря `source_row_hash`.

## Команда для ручной проверки

```bash
docker compose -p updatescontrol exec -T web python manage.py import_excel /app/path/to/clients.xlsx --mode full
docker compose -p updatescontrol exec -T web python manage.py import_excel /app/path/to/clients.xlsx --mode partial
```
