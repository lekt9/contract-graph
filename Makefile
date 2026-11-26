PYTHON ?= python3
CONTRACT = $(PYTHON) plugins/drive-contract/scripts/contract.py

.PHONY: check graph
check:
	$(CONTRACT) check

graph:
	$(CONTRACT) graph
