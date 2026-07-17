# Deployment & Security

## Назначение

Phase 7 подготавливает проект к рабочему развертыванию на удаленном сервере.

## Production-переменные

Используйте `.env.production.example` как основу для рабочего `.env`.

Обязательные изменения:

- заменить `DJANGO_SECRET_KEY`;
- заменить `POSTGRES_PASSWORD`;
- указать реальный домен в `DJANGO_ALLOWED_HOSTS`;
- указать HTTPS-адрес в `CSRF_TRUSTED_ORIGINS`.

## Запуск

```bash
docker compose -p updatescontrol --env-file .env up -d --build db web
docker compose -p updatescontrol --env-file .env exec -T web python manage.py migrate
docker compose -p updatescontrol --env-file .env exec -T web python manage.py collectstatic --noinput
docker compose -p updatescontrol --env-file .env --profile production up -d nginx
```

## HTTPS

Для HTTPS добавлен пример `nginx/production.conf`.

Перед использованием:

1. заменить `updates.example.com` на реальный домен;
2. разместить сертификаты:
   - `/etc/nginx/certs/fullchain.pem`;
   - `/etc/nginx/certs/privkey.pem`;
3. подключить production-конфиг вместо `nginx/default.conf` в Docker Compose или на серверном Nginx.

Можно использовать сертификаты Let's Encrypt.

## Безопасность Django

Production-переменные включают:

- `DJANGO_DEBUG=0`;
- HTTPS redirect;
- secure cookies;
- HSTS;
- `SECURE_PROXY_SSL_HEADER` для работы за Nginx.

## Резервные копии

Добавлен скрипт `scripts/backup_postgres.sh`.

Пример запуска из контейнерной сети:

```bash
docker compose -p updatescontrol --env-file .env --profile backup run --rm backup
```

На практике удобнее запускать `pg_dump` из отдельного cron-контейнера или системного cron на сервере. Рекомендуемый минимум:

- ежедневный backup PostgreSQL;
- хранение 30 дней;
- отдельная копия вне сервера;
- периодическая проверка восстановления.

## Журналирование

Django пишет логи в stdout/stderr контейнера. Их можно собирать стандартным Docker logging driver или внешним агентом сервера.

## Первичный hardening сервера

- SSH только по ключам;
- отдельный пользователь для приложения;
- firewall с открытыми `80/443` и закрытым PostgreSQL наружу;
- регулярные обновления ОС;
- мониторинг свободного места;
- проверка срока действия TLS-сертификата.
