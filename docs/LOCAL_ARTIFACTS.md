# Local Artifacts

Локальные резервные копии, экспортированные XLSX и исходные acceptance-файлы с реальными клиентскими данными хранятся вне репозитория:

```text
E:\Documents\2026\Control-updates-local-artifacts\
```

Структура:

```text
backups\             PostgreSQL backup-файлы
exports\             XLSX-экспорты из приложения
acceptance-sources\  исходные Excel/XML для acceptance-проверок
```

В репозитории не должны храниться реальные клиентские XLS/XML, PostgreSQL dumps и рабочие XLSX-экспорты.

Синтетические тестовые фикстуры разрешено хранить в:

```text
updates/tests/fixtures/
tests/fixtures/
```

`.gitignore` игнорирует реальные данные и локальные артефакты, но оставляет возможность добавить синтетические fixture-файлы для автоматических тестов.
