# Build commands for this repo (AGENTS.md "Commands").
#   make test      offline: terraform validate for every Terraform root, then pytest
#   make lint      ruff check, ruff format --check, terraform fmt -check -recursive
#   make test-aws  real AWS tests (ABC Bank account); only when a story says so
#
# Run from an environment with requirements-dev.txt installed, or set PYTHON.

PYTHON ?= python
TERRAFORM ?= terraform

# Every directory under infra/ with a versions.tf is a Terraform root.
TF_ROOTS := $(shell find infra -name versions.tf -not -path '*/.terraform/*' -exec dirname {} \; | sort)

.PHONY: test lint test-aws

test:
	@set -e; for root in $(TF_ROOTS); do \
		echo "terraform validate: $$root"; \
		$(TERRAFORM) -chdir=$$root init -backend=false -input=false -lockfile=readonly >/dev/null; \
		$(TERRAFORM) -chdir=$$root validate; \
	done
	$(PYTHON) -m pytest

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(TERRAFORM) fmt -check -recursive

test-aws:
	ABC_RUN_AWS_TESTS=1 $(PYTHON) -m pytest -m aws infra/tests
