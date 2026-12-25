# HarnessFlow — thin orchestrator (PowerShell scripts underneath).
# Requires: pwsh or Windows PowerShell 5.1+
#
#   make doctor
#   make init NAME=demo
#   make import-delivery ZIP=path\to\delivery.zip
#   make confirm-baseline
#   make code-create
#   make audit-run
#   make confirm-gate DECISION=fail
#   make code-fix
#   make status

# Prefer pwsh if installed; otherwise Windows PowerShell 5.1
PWSH ?= powershell
HF   := $(PWSH) -NoProfile -ExecutionPolicy Bypass -File harnessflow.ps1

.PHONY: help doctor init import-delivery export-prd confirm-baseline \
	code-create audit-run confirm-gate code-fix status open

help:
	@$(HF) help

doctor:
	@$(HF) doctor

init:
	@$(HF) init $(if $(NAME),-Name $(NAME),) $(if $(RUN_ID),-RunId $(RUN_ID),)

import-delivery:
ifndef ZIP
	$(error Usage: make import-delivery ZIP=path/to/delivery.zip)
endif
	@$(HF) import-delivery -Zip "$(ZIP)" $(if $(RUN_ID),-RunId $(RUN_ID),)

export-prd:
ifndef SESSION_ID
	$(error Usage: make export-prd SESSION_ID=<id>)
endif
	@$(HF) export-prd -SessionId "$(SESSION_ID)" $(if $(RUN_ID),-RunId $(RUN_ID),)

confirm-baseline:
	@$(HF) confirm-baseline $(if $(RUN_ID),-RunId $(RUN_ID),)

code-create:
	@$(HF) code-create $(if $(RUN_ID),-RunId $(RUN_ID),) $(if $(REQUIREMENT),-Requirement "$(REQUIREMENT)",)

audit-run:
	@$(HF) audit-run $(if $(RUN_ID),-RunId $(RUN_ID),)

confirm-gate:
ifndef DECISION
	$(error Usage: make confirm-gate DECISION=pass|fail|inconclusive|accept-risk)
endif
	@$(HF) confirm-gate -Decision $(DECISION) $(if $(RUN_ID),-RunId $(RUN_ID),)

code-fix:
	@$(HF) code-fix $(if $(RUN_ID),-RunId $(RUN_ID),) $(if $(AUDIT_REPORT),-AuditReport "$(AUDIT_REPORT)",)

status:
	@$(HF) status $(if $(RUN_ID),-RunId $(RUN_ID),)

open:
	@$(HF) open $(if $(RUN_ID),-RunId $(RUN_ID),)
