SHELL := /bin/bash
PYTHON ?= python3.12
VENV ?= .venv
BIN := $(VENV)/bin
SIE := $(BIN)/sie
PYTEST := $(BIN)/pytest
IMAGE ?= signal-intelligence:dev
CONTAINER ?= signal-intelligence
POLL ?= 30
DEBIAN_MIRROR ?= mirrors.tencent.com
PYPI_INDEX_URL ?= https://pypi.org/simple
VERSION ?= $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)
COMMIT ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo none)
BUILT ?= $(shell date -u +%Y-%m-%dT%H:%M:%SZ)

.PHONY: all help install build test lint run worker migrate docker docker-run docker-stop docker-restart docker-logs clean

all: test build

help:
	@printf '%s\n' \
	  'install         create .venv and install editable package with dev dependencies' \
	  'build           compile sources and print the CLI version' \
	  'test            run the full pytest suite' \
	  'lint            compile-check src and tests' \
	  'migrate         apply SQL migrations to SIE_DB_PATH' \
	  'run             run the resident worker (alias: worker)' \
	  'docker          build the container image' \
	  'docker-run      build and start the worker container with .env' \
	  'docker-stop     stop the worker container' \
	  'docker-restart  rebuild and recreate the worker container' \
	  'docker-logs     follow worker container logs' \
	  'clean           remove build artifacts and Python caches'

$(BIN)/python:
	$(PYTHON) -m venv $(VENV)

$(VENV)/.installed: $(BIN)/python pyproject.toml
	$(BIN)/python -m pip install --index-url "$(PYPI_INDEX_URL)" --upgrade pip
	$(BIN)/pip install --index-url "$(PYPI_INDEX_URL)" -e ".[dev]"
	@touch $(VENV)/.installed

install: $(VENV)/.installed

build: install
	$(BIN)/python -m compileall -q src
	$(SIE) --version

test: install
	$(PYTEST) -q

lint: install
	$(BIN)/python -m compileall -q src tests

run: install
	$(SIE) worker --poll $(POLL)

worker: run

migrate: install
	$(SIE) db migrate

docker:
	docker build \
		--build-arg DEBIAN_MIRROR=$(DEBIAN_MIRROR) \
		--build-arg PIP_INDEX_URL=$(PYPI_INDEX_URL) \
		--build-arg VERSION=$(VERSION) \
		--build-arg COMMIT=$(COMMIT) \
		--build-arg DATE=$(BUILT) \
		-t $(IMAGE) .

DOCKER_RUN = docker run -d --name $(CONTAINER) \
	--env-file .env \
	-e SIE_DB_PATH=/data/sie.db \
	-e SIE_BACKUP_DIR=/backup \
	-v sie-data:/data \
	-v sie-backup:/backup \
	--restart unless-stopped \
	$(IMAGE)

docker-run: docker
	-docker rm -f $(CONTAINER)
	$(DOCKER_RUN)

docker-stop:
	-docker stop $(CONTAINER)

docker-restart: docker
	-docker stop $(CONTAINER)
	-docker rm -f $(CONTAINER)
	$(DOCKER_RUN)

docker-logs:
	docker logs -f $(CONTAINER)

clean:
	rm -rf build dist .pytest_cache
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
