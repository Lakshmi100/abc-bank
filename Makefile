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

# Each root is initialised in a throwaway TF_DATA_DIR, so a root's own
# .terraform/ (which may hold a saved S3 backend) is never read and the
# target stays offline.
test:
	@set -e; for root in $(TF_ROOTS); do \
		echo "terraform validate: $$root"; \
		data_dir=$$(mktemp -d); \
		trap 'rm -rf "$$data_dir"' EXIT; \
		TF_DATA_DIR=$$data_dir $(TERRAFORM) -chdir=$$root init -backend=false -input=false -lockfile=readonly >/dev/null; \
		TF_DATA_DIR=$$data_dir $(TERRAFORM) -chdir=$$root validate; \
		rm -rf "$$data_dir"; \
		trap - EXIT; \
	done
	$(PYTHON) -m pytest

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(TERRAFORM) fmt -check -recursive

test-aws:
	ABC_RUN_AWS_TESTS=1 $(PYTHON) -m pytest -m aws infra/tests
