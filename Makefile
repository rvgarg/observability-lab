PY ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: up drill-cpu drill-memory drill-crash drills test down

up:
	docker compose up -d --build --wait

drill-cpu: up
	$(PY) -m chaos.drill cpu

drill-memory: up
	$(PY) -m chaos.drill memory

drill-crash: up
	$(PY) -m chaos.drill crash

drills: up
	$(PY) -m chaos.drill all

test:
	$(PY) -m pytest -q

down:
	docker compose down -v
