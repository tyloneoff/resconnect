# RES Connect

RES Connect — платформа самообслуживания для VPN-сервиса на базе Remnawave. Включает веб-кабинет, Telegram-ботов, API для управления подписками и устройствами, интеграции с Remnawave и платёжной системой.

## DevOps-практики

- Docker и Docker Compose для контейнеризации сервисов, изоляции сети, хранения данных и healthchecks.
- GitHub Actions для автоматической проверки Python-кода, frontend и Docker Compose.
- Caddy как reverse proxy и точка завершения TLS.
- Alembic для управления схемой PostgreSQL, preflight-проверки, shadow- и canary-режимы для контролируемых релизов.
- Идемпотентность платёжных операций, очередь уведомлений с повторными попытками, разграничение полномочий сервисов.

## Стек

Docker · Docker Compose · GitHub Actions · Caddy · PostgreSQL · Python · FastAPI · aiogram · SQLAlchemy · Alembic · Next.js · TypeScript · Remnawave · Bedolaga

[Архитектура проекта](docs/current-state.md)
