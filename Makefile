.PHONY: install browsers test lint format search review

install:
	uv sync --extra dev

browsers:
	uv run playwright install chromium

test:
	uv run pytest -q

lint:
	uv run ruff check src tests

format:
	uv run ruff format src tests

search:
	uv run rentx search --region $(REGION) --price-max $(PRICE_MAX)

review:
	uv run rentx review $(if $(LIMIT),--limit $(LIMIT))
