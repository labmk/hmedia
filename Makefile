.PHONY: help test lint

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

# There is no run/stop/clean here since 7.00.0 (hmedia#281): the app runs only under HMC, which
# installs, updates and removes it; `make test` is the local check.

test: ## Run tests
	cd backend && pytest -v

test-cov: ## Run tests with coverage
	cd backend && pytest --cov=app --cov-report=html

test-unit: ## Run unit tests only
	cd backend && pytest -v -m "not integration"

lint: ## Run linter
	cd backend && python -m flake8 app/

format: ## Format code
	cd backend && python -m black app/

dev-backend: ## Run backend in development mode
	cd backend && uvicorn main:app --reload --host 0.0.0.0 --port 8000

install-deps: ## Install dependencies
	cd backend && pip install --require-hashes -r requirements.lock

db-init: ## Initialize database
	cd backend && python -c "from app.database import engine, Base; import asyncio; asyncio.run(Base.metadata.create_all(engine))"

plugin-list: ## List available plugins
	@ls -la plugins/ | grep -E '^d' | awk '{print $$NF}'