SCENARIO ?= nominal

.PHONY: up down proto certs train test load logs

.env:
	cp .env.example .env

certs:
	sh scripts/gen_certs.sh

up: .env certs
	docker compose up -d --build
	@echo "Stack started. model-service and anomaly-worker wait for a trained model: run 'make train' on a fresh clone, then 'docker compose ps' until everything is healthy."

down:
	docker compose down

proto:
	mkdir -p services/common/gen
	LOCAL_UID=$$(id -u) LOCAL_GID=$$(id -g) docker compose --profile tools run --rm --build proto \
		python -m grpc_tools.protoc -I proto \
		--python_out=services/common/gen --grpc_python_out=services/common/gen \
		proto/fraude/v1/fraude.proto
	touch services/common/gen/fraude/__init__.py services/common/gen/fraude/v1/__init__.py

train:
	docker compose --profile tools run --rm --build trainer

test:
	docker compose --profile tools run --rm --build --no-deps tests

load:
	sh scripts/run_load.sh $(SCENARIO)

logs:
	docker compose logs -f --tail=100
