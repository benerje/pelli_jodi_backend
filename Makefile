.PHONY: install lint test migrate downgrade seed-plans run worker beat compose-up compose-down

install:
	python3.13 -m venv .venv
	.venv/bin/pip install -r requirements/development.txt

lint:
	.venv/bin/ruff check app migrations tests scripts
	.venv/bin/mypy app

test:
	.venv/bin/pytest -q

migrate:
	.venv/bin/alembic upgrade head

downgrade:
	.venv/bin/alembic downgrade -1

seed-plans:
	.venv/bin/python -m scripts.seed_plans

run:
	.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

worker:
	.venv/bin/celery -A app.workers.celery_app:celery_app worker -Q notifications,media,ai,maintenance --loglevel=INFO

beat:
	.venv/bin/celery -A app.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/celerybeat-schedule

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down
