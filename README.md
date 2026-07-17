# Система контроля обновлений клиентов

Внутреннее Django-приложение для отдела сопровождения ПО. MVP загружает клиентские Excel-файлы и XML-файлы дистрибутивов, связывает данные по нормализованному `Distr no.`, хранит историю обновлений и помогает находить клиентов с нерегулярными обновлениями.

## Документация

- [Обзор проекта](docs/PROJECT_OVERVIEW.md)
- [Модель данных](docs/DATA_MODEL.md)
- [Поэтапный план](docs/IMPLEMENTATION_PLAN.md)
- [Отчеты по фазам](docs/PHASE_REPORTS.md)
- [Phase 1 Validation Report](docs/PHASE_1_VALIDATION_REPORT.md)
- [XML Import & History](docs/XML_IMPORT.md)
- [Client Excel Import](docs/EXCEL_IMPORT.md)
- [Status Engine](docs/STATUS_ENGINE.md)
- [Core Interface](docs/CORE_INTERFACE.md)
- [Analytics & Export](docs/ANALYTICS_EXPORT.md)
- [Deployment & Security](docs/DEPLOYMENT_SECURITY.md)
- [Local Artifacts](docs/LOCAL_ARTIFACTS.md)
- [MVP Closure Report](docs/MVP_CLOSURE_REPORT.md)
- [Operator Quickstart](docs/MVP_OPERATOR_QUICKSTART.md)

## Локальный запуск через Docker

```bash
cp .env.example .env
docker compose -p updatescontrol up --build
```

После запуска приложение будет доступно на `http://localhost:8000`.

## Проверки

```bash
docker compose -p updatescontrol exec -T web python manage.py check
docker compose -p updatescontrol exec -T web python manage.py makemigrations --check --dry-run
docker compose -p updatescontrol exec -T web python manage.py migrate
docker compose -p updatescontrol exec -T web python manage.py test
```
