# Модель данных

## Основная идея

Строка клиентского Excel хранится как `ClientDistribution`. Поле `distr_no` намеренно не уникально: если в Excel есть повторяющиеся номера, система должна сохранить обе строки и зарегистрировать ошибку качества данных.

История XML и событий обновления накапливается по нормализованному `distr_no`. Если номер клиента найден неоднозначно, XML импортируется и сохраняется, но получает статус сопоставления `AMBIGUOUS_CLIENT`.

## Сущности

### ClientDistribution

Карточка клиентского дистрибутива из Excel.

Важные поля:

- `distr_no`;
- `client_title`;
- `phone`;
- `contact_name`;
- `special`;
- `curator_code`;
- `curator_name`;
- `email`;
- `installation_date`;
- `payed_till`;
- `state`: `active`, `missing`, `archived`;
- `disappeared_at`;
- `archived_at`;
- `restored_at`.

### ClientPresenceHistory

История присутствия строки в полных Excel-списках: найден, исчез, архивирован, восстановлен.

### ImportBatch

Один запуск импорта Excel или XML. Хранит тип, статус, счетчики и итоговый JSON.

### ImportIssue

Единый журнал ошибок и предупреждений. Используется для отчетов импорта и раздела «Требует проверки».

Поля:

- `source`;
- `source_ref`;
- `issue_type`;
- `description`;
- `level`: `info`, `warning`, `error`;
- `context`.

### XmlImport

Факт импорта одного XML-файла.

Поля:

- `source_filename`;
- `file_distr_no`;
- `xml_distr_no`;
- `match_status`;
- `raw_xml_json`;
- `parser_version`;
- связь с `ImportBatch`;
- опциональная связь с `ClientDistribution`, если найден ровно один клиент.

### BankSnapshot

Снимок состояния информационного банка из `ib/RLAW398`.

Поля:

- `n_cat`;
- `n_texts`;
- `n3`;
- `n4`;
- `n5`;
- `n6`;
- `compliance`;
- `integrity_status`;
- `violations`.

Правила нормы:

- `nCat = nTexts`;
- `nCat = n3`;
- `nCat = n4`;
- `nCat = n5`;
- `n6 = 0`;
- `compliance = "=HOST"`.

`compliance="#HOST"` является отдельным нарушением.

### UpdateEvent

Накопительная история обновлений из `updates/u1...u10`.

Уникальность:

`distr_no + event_date + event_time + docs + kind + complect`.

Технически пустые записи не сохраняются:

- `date="0"`;
- `sysdate="0"`;
- `docs="0"`;
- `kind="-"`.

### StatusThreshold

Настройки порогов цветового статуса:

- зеленый до 31 дня;
- желтый до 61 дня;
- оранжевый до 75 дней;
- красный с 76 дней;
- архивирование исчезнувших записей через 92 дня.

## Индексы и ограничения

- `ClientDistribution.distr_no` индексируется, но не уникален.
- `UpdateEvent` имеет уникальное бизнес-ограничение для защиты от дублей.
- `XmlImport` индексируется по `xml_distr_no` и `match_status`.
- `BankSnapshot` индексируется по `distr_no`, `integrity_status`, `compliance`.
