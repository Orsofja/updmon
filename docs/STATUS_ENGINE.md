# Status Engine

## Назначение

Phase 4 реализует серверный расчет регулярности обновлений, независимую проверку состояния ИБ, архивирование исчезнувших клиентов и восстановление из архива.

Основные точки входа:

- `updates.status_engine.get_update_status`;
- `updates.status_engine.archive_missing_distributions`;
- `updates.status_engine.restore_distribution`;
- management-команда `archive_missing_clients`.

## Цветовой статус

Дата последнего обновления определяется по максимальной корректной дате и времени среди накопленных `UpdateEvent`, а не по позиции `u1` в последнем XML.

Правила по умолчанию берутся из `StatusThreshold`:

- `0-31` день: `green`, зеленый;
- `32-61` день: `yellow`, желтый;
- `62-75` дней: `orange`, оранжевый;
- `76+` дней: `red`, SOS;
- нет корректных событий: `gray`, нет данных.

`Payed till` не участвует в расчете цветового статуса.

## Целостность ИБ

Целостность ИБ уже сохраняется в `BankSnapshot.integrity_status` во время XML-импорта. Это отдельный показатель и не смешивается с цветовым статусом регулярности обновлений.

## Архивирование

`archive_missing_distributions` переводит записи из состояния `missing` в `archived`, если `disappeared_at` старше или равен порогу `StatusThreshold.archive_after_days`.

По умолчанию порог равен `92` дням.

История клиента и обновлений не удаляется.

## Восстановление

`restore_distribution` возвращает запись в состояние `active`, очищает `disappeared_at` и `archived_at`, записывает `restored_at` и добавляет событие в `ClientPresenceHistory`.

## Команда для ручной проверки

```bash
docker compose -p updatescontrol exec -T web python manage.py archive_missing_clients
```
