# Beauty Booking

Локальный фундамент приложения Marhabo Makeup. Доступны страницы-заготовки и проверка состояния API и PostgreSQL. Бронирования, Telegram-бот и авторизация ещё не реализованы. Административная страница содержит только статическую заглушку.

## Запуск на macOS через Docker

Установите Docker Desktop и запустите его. В терминале из корня проекта выполните

```sh
cp .env.example .env
docker compose up --build -d
docker compose exec backend alembic upgrade head
docker compose exec backend pytest -q
docker compose exec frontend npm run build
```

Откройте http://localhost:5173 и http://localhost:8000/api/health. Документация API доступна по http://localhost:8000/docs.

```sh
docker compose ps
docker compose logs -f backend frontend
docker compose down
```

Данные PostgreSQL сохраняются в Docker volume. Не используйте `down -v`, если данные нужны.

## Локальный backend без контейнера приложения

Нужны Python 3.12+ и запущенный PostgreSQL. Настройте DATABASE_URL в .env. При использовании контейнера БД можно запустить только db.

```sh
cp .env.example .env
docker compose up -d db
python3 -m venv backend/.venv
source backend/.venv/bin/activate
pip install -r backend/requirements-dev.txt
set -a
source .env
set +a
cd backend
alembic upgrade head
pytest -q
uvicorn app.main:app --reload
```

В другом терминале из корня проекта, с Node.js 20+ и npm

```sh
cd frontend
npm install
npm run dev
```

Проверка сборки выполняется командой `npm run build` в frontend. Начальная миграция создаёт только историю Alembic; бизнес-таблицы появятся на следующем этапе.
