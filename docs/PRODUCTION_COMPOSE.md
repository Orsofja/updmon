# Production Docker Compose

Этот документ описывает hardened Compose-конфигурацию для проверки
администратором. Локальный `docker-compose.yml` остается конфигурацией
разработки и не заменяется.

## Запуск

На сервере подготовьте локальный `.env` на основе `.env.production.example`,
затем запустите:

```bash
docker compose -p updmon --env-file .env -f docker-compose.prod.yml up -d --build
```

Проверка итоговой Compose-конфигурации без вывода значений секретов:

```bash
docker compose -p updmon --env-file .env -f docker-compose.prod.yml config --quiet
```

Миграции и сбор статических файлов:

```bash
docker compose -p updmon --env-file .env -f docker-compose.prod.yml exec web python manage.py migrate
docker compose -p updmon --env-file .env -f docker-compose.prod.yml exec web python manage.py collectstatic --noinput
```

Опциональный Nginx внутри Compose:

```bash
docker compose -p updmon --env-file .env -f docker-compose.prod.yml --profile nginx up -d
```

Опциональный запуск резервного копирования:

```bash
docker compose -p updmon --env-file .env -f docker-compose.prod.yml --profile backup run --rm backup
```

## Hardening

- Compose project name должен быть `updmon`. Это дает понятные имена вроде
  `updmon-web-1` без жестко заданных `container_name`.
- PostgreSQL не публикуется на host и хранит данные в постоянном volume
  `updmon_postgres_data`.
- Web-сервис по умолчанию публикуется только на `127.0.0.1`. При необходимости
  администратор может изменить `UPDMON_WEB_BIND` и `UPDMON_WEB_PORT` в серверном
  `.env`.
- Секреты читаются только из серверного `.env`. Рабочий `.env` нельзя
  коммитить.
- Для долгоживущих сервисов включен `restart: unless-stopped`.
- PostgreSQL и web имеют healthcheck. Web ожидает готовности PostgreSQL через
  `depends_on: condition: service_healthy`.
- Docker-логи ротируются через `json-file` с лимитами `max-size: 10m` и
  `max-file: 5`.
- Gunicorn пишет access/error logs в stdout/stderr и использует graceful timeout
  для корректного завершения.
