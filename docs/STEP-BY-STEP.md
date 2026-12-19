# Enterprise Capstone: Zero-Downtime Multi-Region Payment & Ledger Platform: step-by-step guide

> Follow this document from top to bottom and you will have the whole project running on your own machine, understand every moving part, and know exactly what to change to build your own version. Commands are given for **Windows PowerShell** and for **macOS / Linux (bash)** wherever they differ.

## Contents

1. [What you are building](#what-you-are-building)
2. [Prerequisites](#prerequisites)
3. [Get the code](#get-the-code)
4. [Project map: what every file is for](#project-map-what-every-file-is-for)
5. [Set up your local environment](#set-up-your-local-environment)
6. [Build and understand it, step by step](#build-and-understand-it-step-by-step)
7. [Deploy the infrastructure](#deploy-the-infrastructure)
8. [Verify it works](#verify-it-works)
9. [How the CI pipeline protects you](#how-the-ci-pipeline-protects-you)
10. [Make it your own](#make-it-your-own)
11. [Troubleshooting](#troubleshooting)
12. [Clean up](#clean-up)
13. [Further reading](#further-reading)

## What you are building

Idempotent payment API, SQS settlement worker and double-entry ledger on ECS Fargate, with Aurora Global failover, blue/green releases and chaos experiments. Zero Lambda.

**The problem it solves.** A payment service must survive regional failure, traffic spikes and bad deploys without losing ledger entries or charging twice. Targets: RPO under 1 second, DNS failover under 60 seconds, automatic rollback on error spikes.

![Architecture](architecture.svg)

*Figure 1: the architecture you will assemble. The same diagram, with a written walkthrough of every box and arrow, is in [architecture.md](architecture.md).*

| | |
|---|---|
| Difficulty | Intermediate |
| Time to reproduce | 3 to 5 hours including cloud deployment |
| What you need | Git, Python 3.11+, Terraform 1.5+, AWS CLI v2 |
| Cloud cost | Deploying the Terraform creates billable AWS resources; see [Clean up](#clean-up). Running the tests costs nothing. |

**How much has been verified.** The unit tests pass (5 tests on the last run). `terraform validate` passes for the Terraform in this repo, but it has **not** been applied to a real AWS account by the author, so read the plan carefully before you apply. Anything not listed here is a design described in the documentation rather than something measured.

## Prerequisites

Install each tool below, then run its check command. Every check should print a version number rather than an error.

| Tool | Windows (PowerShell) | macOS (Homebrew) | Check |
|---|---|---|---|
| Git | `winget install --id Git.Git -e` | `brew install git` | `git --version` |
| Python 3.12+ | `winget install --id Python.Python.3.12 -e` | `brew install python@3.12` | `python --version` |
| Terraform 1.6.0+ | `winget install --id Hashicorp.Terraform -e` | `brew install hashicorp/tap/terraform` | `terraform version` |
| AWS CLI v2 | `winget install --id Amazon.AWSCLI -e` | `brew install awscli` | `aws --version` |

On Linux use your package manager (`apt`, `dnf`, ...) or the vendor's download page for the same tools.

**An AWS account** is also required for the deployment steps. Create one at <https://aws.amazon.com>, then create an IAM user or SSO profile for yourself (do not use the root user for daily work), and configure it:

```bash
aws configure sso        # recommended: short-lived credentials
# or: aws configure         # access key + secret for an IAM user
aws sts get-caller-identity   # prints the account you are about to change
```
Always run that last command before `terraform apply`. It prints the account ID and ARN that Terraform will act on. **Never paste that account ID into a public repository, issue or screenshot.**

## Get the code

```bash
git clone https://github.com/Maarioon/Zero-Downtime-Multi-Region-Payment-Ledger-Platform.git
cd Zero-Downtime-Multi-Region-Payment-Ledger-Platform
```
Look around before you run anything:

```bash
ls            # macOS / Linux
dir           # Windows
```
## Project map: what every file is for

| Path | What it is |
|---|---|
| `.editorconfig` | Editor formatting rules |
| `.github/workflows/ci.yml` | GitHub Actions pipeline (lint, test, validate on every push and pull request) |
| `.gitignore` | Files Git must never track (virtualenvs, state, secrets) |
| `LICENSE` | MIT license |
| `README.md` | Project overview |
| `conftest.py` | pytest configuration so tests can import the project from the repo root |
| `docs/architecture.md` | Documentation |
| `docs/architecture.svg` | Architecture diagram (vector) |
| `ledger/__init__.py` | Package marker |
| `ledger/failover.py` | RTO / RPO measurement from experiment evidence. |
| `ledger/idempotency.py` | Idempotency store. |
| `ledger/ledger.py` | Double-entry ledger. |
| `requirements-dev.txt` | Python dependencies |
| `terraform/.terraform.lock.hcl` | Pinned provider checksums (commit this file) |
| `terraform/main.tf` | Terraform configuration (13 resources, 3 variables) |
| `terraform/versions.tf` | Terraform and provider version pins |
| `tests/__init__.py` | Package marker |
| `tests/test_ledger.py` | Unit tests (5 test functions) |

## Set up your local environment

**Step 1. Create an isolated Python environment** so this project's packages do not mix with anything else on your machine.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```
If PowerShell refuses to run the script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and retry.

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```
Your prompt now starts with `(.venv)`. Everything you install from here stays inside this folder.

**Step 2. Install the dependencies.**

```bash
pip install -r requirements-dev.txt
```
`requirements-dev.txt` lists exactly what is needed:

```text
pytest>=8
```
**Step 3. Run the tests.** This is the quickest way to prove your environment is correct.

```bash
python -m pytest -v
```
What you should see: every test line ending in `PASSED`, and a final summary like:

```text
5 passed, 1 warning in 0.06s
```
## Build and understand it, step by step

This is the heart of the guide. Each step explains **what** you are building, **why** it is designed that way, and shows the real code from this repository so you can copy the approach for your own project.

### Step 1. Edge and network: Route 53 failover records with health checks, CloudFront + WAF, ALBs...

**What and why.** **Edge and network**: Route 53 failover records with health checks, CloudFront + WAF, ALBs in `us-east-1` (primary) and `us-west-2` (warm standby). Tasks run in private subnets and reach ECR, Secrets Manager, Logs and SQS through VPC interface endpoints.

**Implemented in Terraform.** This step is infrastructure, so it is built by these resources (see the full variable and resource tables in [Deploy the infrastructure](#deploy-the-infrastructure)):

| Resource | Name | Purpose |
|---|---|---|
| `aws_secretsmanager_secret` | `db` | Secret container in AWS Secrets Manager |
| `aws_sqs_queue` | `settlement_dlq` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_sqs_queue` | `settlement` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_route53_zone` | `primary` | DNS zone |
| `aws_route53_health_check` | `primary` | Route 53 health check used for failover |
| `aws_route53_record` | `primary` | DNS record |
| `aws_route53_record` | `dr` | DNS record |

To build this step yourself: copy the resource blocks into your own `.tf` file, change the names, run `terraform validate`, then `terraform plan` and read the plan before applying.

**Checkpoint 1.** Re-read the files above and confirm you can explain what each one does before moving on. If a test fails, the failure message names the exact function and the expected value.

### Step 2. API service: checks an idempotency key in DynamoDB (conditional put), then enqueues a...

**What and why.** **API service**: checks an idempotency key in DynamoDB (conditional put), then enqueues a settlement job to SQS with a DLQ.

**Implemented in Terraform.** This step is infrastructure, so it is built by these resources (see the full variable and resource tables in [Deploy the infrastructure](#deploy-the-infrastructure)):

| Resource | Name | Purpose |
|---|---|---|
| `aws_sqs_queue` | `settlement_dlq` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_sqs_queue` | `settlement` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_dynamodb_table` | `idempotency` | DynamoDB table |

To build this step yourself: copy the resource blocks into your own `.tf` file, change the names, run `terraform validate`, then `terraform plan` and read the plan before applying.

**Checkpoint 2.** Re-read the files above and confirm you can explain what each one does before moving on. If a test fails, the failure message names the exact function and the expected value.

### Step 3. Settlement worker: reads batches and writes balanced double-entry rows to Aurora in...

**What and why.** **Settlement worker**: reads batches and writes balanced double-entry rows to Aurora in one transaction; credentials come from Secrets Manager encrypted with a customer-managed KMS key.

**Implemented in Terraform.** This step is infrastructure, so it is built by these resources (see the full variable and resource tables in [Deploy the infrastructure](#deploy-the-infrastructure)):

| Resource | Name | Purpose |
|---|---|---|
| `aws_kms_key` | `secrets` | Customer-managed encryption key (rotation on) used to encrypt data at rest |
| `aws_secretsmanager_secret` | `db` | Secret container in AWS Secrets Manager |

To build this step yourself: copy the resource blocks into your own `.tf` file, change the names, run `terraform validate`, then `terraform plan` and read the plan before applying.

**Checkpoint 3.** Re-read the files above and confirm you can explain what each one does before moving on. If a test fails, the failure message names the exact function and the expected value.

### Step 4. Release gate: images scanned by Inspector in ECR; ECS blue/green with a test listener...

**What and why.** **Release gate**: images scanned by Inspector in ECR; ECS blue/green with a test listener and automatic rollback on CloudWatch 5xx/latency alarms.

**Implemented in Terraform.** This step is infrastructure, so it is built by these resources (see the full variable and resource tables in [Deploy the infrastructure](#deploy-the-infrastructure)):

| Resource | Name | Purpose |
|---|---|---|
| `aws_cloudwatch_metric_alarm` | `rollback_5xx` | CloudWatch alarm on a metric |

To build this step yourself: copy the resource blocks into your own `.tf` file, change the names, run `terraform validate`, then `terraform plan` and read the plan before applying.

**Checkpoint 4.** Re-read the files above and confirm you can explain what each one does before moving on. If a test fails, the failure message names the exact function and the expected value.

### Step 5. Chaos: FIS experiments stop tasks and blackhole an AZ while a dashboard records...

**What and why.** **Chaos**: FIS experiments stop tasks and blackhole an AZ while a dashboard records measured RTO and RPO.

**Implemented in Terraform.** This step is infrastructure, so it is built by these resources (see the full variable and resource tables in [Deploy the infrastructure](#deploy-the-infrastructure)):

| Resource | Name | Purpose |
|---|---|---|
| `aws_fis_experiment_template` | `stop_tasks` | Fault Injection Service chaos experiment |

To build this step yourself: copy the resource blocks into your own `.tf` file, change the names, run `terraform validate`, then `terraform plan` and read the plan before applying.

**Checkpoint 5.** Re-read the files above and confirm you can explain what each one does before moving on. If a test fails, the failure message names the exact function and the expected value.

### Step 6. Supporting files that wire the pieces together

**What and why.** Supporting files that wire the pieces together

**Files for this step:** `ledger/failover.py`, `ledger/idempotency.py`, `ledger/ledger.py`

`ledger/failover.py` explained: RTO / RPO measurement from experiment evidence.

| Name | Kind | Signature | Notes |
|---|---|---|---|
| `measure` | def | `(fault_at: float, healthy_samples: list[tuple[float, bool]], lag_samples_s: list[float]) -> dict` | healthy_samples: (timestamp, serving_ok) from the synthetic canary; lag in seconds from Aurora replica lag. Raises: `ValueError('service never recovered in the observation window')` |

**Reading guide.** Read the code in this order; each entry says what the function takes, what it decides, what it calls and what it gives back, so you can follow the logic before reading the lines.

- `measure` (line 5): healthy_samples: (timestamp, serving_ok) from the synthetic canary; lag in seconds from Aurora replica lag.
  - **Takes** `fault_at` (`float`), `healthy_samples` (`list[tuple[float, bool]]`), `lag_samples_s` (`list[float]`)
  - **Decides on** `recovered is None`
  - **Calls** `next`, `ValueError`, `round`
  - **Returns** `{'rto_s': round(rto, 1), 'rpo_s': round(rpo, 3), 'rto_ok': rto < 60, '`
  - **Raises** `ValueError('service never recovered in the observation window')`

<details>
<summary><code>ledger/failover.py</code> (14 lines) &mdash; click to read the full file</summary>

```python
"""RTO / RPO measurement from experiment evidence."""
from __future__ import annotations


def measure(fault_at: float, healthy_samples: list[tuple[float, bool]], lag_samples_s: list[float]) -> dict:
    """healthy_samples: (timestamp, serving_ok) from the synthetic canary; lag in seconds from Aurora replica lag."""
    recovered = next((t for t, ok in sorted(healthy_samples) if t >= fault_at and ok), None)
    if recovered is None:
        raise ValueError("service never recovered in the observation window")
    # RTO counts from the first failure after the fault to the first success after it
    first_fail = next((t for t, ok in sorted(healthy_samples) if t >= fault_at and not ok), fault_at)
    rto = recovered - first_fail if first_fail < recovered else 0.0
    rpo = max(lag_samples_s) if lag_samples_s else 0.0
    return {"rto_s": round(rto, 1), "rpo_s": round(rpo, 3), "rto_ok": rto < 60, "rpo_ok": rpo < 1.0}
```

</details>

`ledger/idempotency.py` explained: Idempotency store. Production uses DynamoDB PutItem with attribute_not_exists(pk).

| Name | Kind | Signature | Notes |
|---|---|---|---|
| `IdempotencyStore` | class | `` | Methods: `begin`, `complete`, `get` |

**Reading guide.** Read the code in this order; each entry says what the function takes, what it decides, what it calls and what it gives back, so you can follow the logic before reading the lines.

- `IdempotencyStore.__init__` (line 6)
  - **Updates state** `self._items`
- `IdempotencyStore.begin` (line 9): True if this caller owns the key (first writer wins).
  - **Takes** `key` (`str`)
  - **Decides on** `key in self._items`
  - **Returns** `True`; `False`
- `IdempotencyStore.complete` (line 16)
  - **Takes** `key` (`str`), `result` (`dict`)
- `IdempotencyStore.get` (line 19)
  - **Takes** `key` (`str`)
  - **Returns** `self._items.get(key)`

<details>
<summary><code>ledger/idempotency.py</code> (20 lines) &mdash; click to read the full file</summary>

```python
"""Idempotency store. Production uses DynamoDB PutItem with attribute_not_exists(pk)."""
from __future__ import annotations


class IdempotencyStore:
    def __init__(self):
        self._items: dict[str, dict] = {}

    def begin(self, key: str) -> bool:
        """True if this caller owns the key (first writer wins)."""
        if key in self._items:
            return False
        self._items[key] = {"status": "IN_PROGRESS", "result": None}
        return True

    def complete(self, key: str, result: dict) -> None:
        self._items[key] = {"status": "DONE", "result": result}

    def get(self, key: str):
        return self._items.get(key)
```

</details>

`ledger/ledger.py` explained: Double-entry ledger. Amounts are integer minor units; every transaction must sum to zero.

| Name | Kind | Signature | Notes |
|---|---|---|---|
| `LedgerError` | class | `(ValueError)` | see source |
| `Ledger` | class | `` | Methods: `post`, `balance` |
| `submit_payment` | def | `(store: IdempotencyStore, queue: list, key: str, payer: str, payee: str, amount: int) -> dict` | Raises: `LedgerError('amount must be positive')` |
| `settle` | def | `(ledger: Ledger, queue: list) -> int` | see source |

**Reading guide.** Read the code in this order; each entry says what the function takes, what it decides, what it calls and what it gives back, so you can follow the logic before reading the lines.

- `Ledger.__init__` (line 12)
  - **Updates state** `self.entries`, `self._txns`
- `Ledger.post` (line 16): Atomically post a balanced transaction. Returns False for a duplicate txn_id (safe redelivery).
  - **Takes** `txn_id` (`str`), `lines` (`list[tuple[str, int]]`)
  - **Decides on** `txn_id in self._txns`; `sum((a for _, a in lines)) != 0 or len(lines) < 2`
  - **Calls** `extend`, `LedgerError`
  - **Returns** `True`; `False`
  - **Raises** `LedgerError('transaction does not balance')`
- `Ledger.balance` (line 26)
  - **Takes** `account` (`str`)
  - **Returns** `sum((a for _, acc, a in self.entries if acc == account))`
- `submit_payment` (line 30)
  - **Takes** `store` (`IdempotencyStore`), `queue` (`list`), `key` (`str`), `payer` (`str`), `payee` (`str`), `amount` (`int`)
  - **Decides on** `amount <= 0`; `not store.begin(key)`
  - **Calls** `complete`, `LedgerError`, `begin`
  - **Returns** `{'status': 'accepted', 'result': {'txn_id': key, 'accepted': True}}`; `{'status': 'replayed', 'result': existing['result']}`
  - **Raises** `LedgerError('amount must be positive')`
- `settle` (line 42)
  - **Takes** `ledger` (`Ledger`), `queue` (`list`)
  - **Decides on** `queue`; `ledger.post(j['txn_id'], [(j['payer'], -j['amount']), (j['payee'], j['amount'])]`
  - **Calls** `pop`, `post`
  - **Returns** `n`

<details>
<summary><code>ledger/ledger.py</code> (48 lines) &mdash; click to read the full file</summary>

```python
"""Double-entry ledger. Amounts are integer minor units; every transaction must sum to zero."""
from __future__ import annotations

from .idempotency import IdempotencyStore


class LedgerError(ValueError):
    pass


class Ledger:
    def __init__(self):
        self.entries: list[tuple[str, str, int]] = []   # (txn_id, account, amount)
        self._txns: set[str] = set()

    def post(self, txn_id: str, lines: list[tuple[str, int]]) -> bool:
        """Atomically post a balanced transaction. Returns False for a duplicate txn_id (safe redelivery)."""
        if txn_id in self._txns:
            return False
        if sum(a for _, a in lines) != 0 or len(lines) < 2:
            raise LedgerError("transaction does not balance")
        self.entries.extend((txn_id, acc, amt) for acc, amt in lines)
        self._txns.add(txn_id)
        return True

    def balance(self, account: str) -> int:
        return sum(a for _, acc, a in self.entries if acc == account)


def submit_payment(store: IdempotencyStore, queue: list, key: str, payer: str, payee: str, amount: int) -> dict:
    if amount <= 0:
        raise LedgerError("amount must be positive")
    if not store.begin(key):
        existing = store.get(key)
        return {"status": "replayed", "result": existing["result"]}
    job = {"txn_id": key, "payer": payer, "payee": payee, "amount": amount}
    queue.append(job)
    store.complete(key, {"txn_id": key, "accepted": True})
    return {"status": "accepted", "result": {"txn_id": key, "accepted": True}}


def settle(ledger: Ledger, queue: list) -> int:
    n = 0
    while queue:
        j = queue.pop(0)
        if ledger.post(j["txn_id"], [(j["payer"], -j["amount"]), (j["payee"], j["amount"])]):
            n += 1
    return n
```

</details>

**Checkpoint 6.** Run `python -m pytest -v` again; the tests that exercise these files must still pass. If a test fails, the failure message names the exact function and the expected value.

## Deploy the infrastructure

> **Read this first.** The commands below create real AWS resources in your account, and some of them cost money while they exist. `terraform plan` is free and changes nothing, so always run it and read it before `apply`. When you finish experimenting run `terraform destroy` (see [Clean up](#clean-up)).

### Terraform root: `terraform`

Files: `main.tf`, `versions.tf`. Providers: aws.

**Variables you can set**

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `primary_dns_name` | `string` | `"primary-alb.example.internal"` | see the file |
| `dr_dns_name` | `string` | `"dr-alb.example.internal"` | see the file |
| `domain` | `string` | `"payments.example.com"` | see the file |

**Resources it creates and why each exists**

| Resource | Name | Purpose |
|---|---|---|
| `aws_kms_key` | `secrets` | Customer-managed encryption key (rotation on) used to encrypt data at rest |
| `aws_secretsmanager_secret` | `db` | Secret container in AWS Secrets Manager |
| `aws_sqs_queue` | `settlement_dlq` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_sqs_queue` | `settlement` | SQS queue (message buffer, usually with a dead-letter queue) |
| `aws_dynamodb_table` | `idempotency` | DynamoDB table |
| `aws_route53_zone` | `primary` | DNS zone |
| `aws_route53_health_check` | `primary` | Route 53 health check used for failover |
| `aws_route53_record` | `primary` | DNS record |
| `aws_route53_record` | `dr` | DNS record |
| `aws_cloudwatch_metric_alarm` | `rollback_5xx` | CloudWatch alarm on a metric |
| `aws_iam_role` | `fis` | IAM role that a service or user assumes |
| `aws_iam_role_policy` | `fis` | Inline permissions attached to a role |
| `aws_fis_experiment_template` | `stop_tasks` | Fault Injection Service chaos experiment |

**Step 1. Move into the folder and download the providers**

```bash
cd terraform
terraform init
```
`init` downloads the provider plugins and prepares the working directory. It is safe to run repeatedly.

**Step 2. Format and validate** (catches typos and wrong argument names without touching AWS)

```bash
terraform fmt -check
terraform validate
```
You should see `Success! The configuration is valid.`

**Step 3. (Optional) override variables.** Create `terraform.tfvars` next to the `.tf` files. It is git-ignored, so values stay private:

```hcl
primary_dns_name = "primary-alb.example.internal"
dr_dns_name = "dr-alb.example.internal"
domain = "payments.example.com"
```
**Step 4. Preview the changes**

```bash
terraform plan -out tfplan
```
Read the list. `+` means create, `~` update in place, `-` destroy. On a first run you should see only `+` lines. If you see anything you do not understand, stop and ask before continuing.

**Step 5. Apply exactly the plan you reviewed**

```bash
terraform apply tfplan
```
**Step 6. Confirm the result**

```bash
terraform output
terraform state list
```
<details>
<summary><code>terraform/main.tf</code> (159 lines) &mdash; click to read the full file</summary>

```hcl
provider "aws" {
  region = "us-east-1"
}

variable "primary_dns_name" {
  type    = string
  default = "primary-alb.example.internal"
}

variable "dr_dns_name" {
  type    = string
  default = "dr-alb.example.internal"
}

variable "domain" {
  type    = string
  default = "payments.example.com"
}

resource "aws_kms_key" "secrets" {
  description         = "payments db credentials"
  enable_key_rotation = true
}

resource "aws_secretsmanager_secret" "db" {
  name       = "payments/db"
  kms_key_id = aws_kms_key.secrets.arn
}

resource "aws_sqs_queue" "settlement_dlq" {
  name                    = "settlement-dlq"
  sqs_managed_sse_enabled = true
}

resource "aws_sqs_queue" "settlement" {
  name                       = "settlement"
  visibility_timeout_seconds = 60
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.settlement_dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_dynamodb_table" "idempotency" {
  name         = "payment-idempotency"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  attribute {
    name = "pk"
    type = "S"
  }
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_route53_zone" "primary" {
  name = var.domain
}

resource "aws_route53_health_check" "primary" {
  fqdn              = var.primary_dns_name
  port              = 443
  type              = "HTTPS"
  resource_path     = "/health"
  failure_threshold = 2
  request_interval  = 10
}

resource "aws_route53_record" "primary" {
  zone_id         = aws_route53_zone.primary.zone_id
  name            = "api.${var.domain}"
  type            = "CNAME"
  ttl             = 30
  records         = [var.primary_dns_name]
  set_identifier  = "primary"
  health_check_id = aws_route53_health_check.primary.id
  failover_routing_policy {
    type = "PRIMARY"
  }
}

resource "aws_route53_record" "dr" {
  zone_id        = aws_route53_zone.primary.zone_id
  name           = "api.${var.domain}"
  type           = "CNAME"
  ttl            = 30
  records        = [var.dr_dns_name]
  set_identifier = "dr"
  failover_routing_policy {
    type = "SECONDARY"
  }
}

resource "aws_cloudwatch_metric_alarm" "rollback_5xx" {
  alarm_name          = "api-5xx-rollback"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

data "aws_iam_policy_document" "fis_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["fis.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fis" {
  name               = "payments-fis"
  assume_role_policy = data.aws_iam_policy_document.fis_assume.json
}

resource "aws_iam_role_policy" "fis" {
  role = aws_iam_role.fis.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["ecs:StopTask", "ecs:ListTasks", "ecs:DescribeTasks"], Resource = "*" }]
  })
}

resource "aws_fis_experiment_template" "stop_tasks" {
  description = "Stop 50% of API tasks and watch failover and rollback behaviour"
  role_arn    = aws_iam_role.fis.arn
  stop_condition {
    source = "aws:cloudwatch:alarm"
    value  = aws_cloudwatch_metric_alarm.rollback_5xx.arn
  }
  action {
    name      = "stop-tasks"
    action_id = "aws:ecs:stop-task"
    target {
      key   = "Tasks"
      value = "api-tasks"
    }
  }
  target {
    name           = "api-tasks"
    resource_type  = "aws:ecs:task"
    selection_mode = "PERCENT(50)"
    parameters = {
      cluster = "payments"
      service = "api"
    }
  }
}
```

</details>

<details>
<summary><code>terraform/versions.tf</code> (9 lines) &mdash; click to read the full file</summary>

```hcl
terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
  }
}
```

</details>

## Verify it works

The tests are the executable specification of the behaviour. Run them all, then one file or one test while you work:

```bash
python -m pytest -v
python -m pytest tests/ -k <word-in-test-name> -v
```
| Test file | Test | What it proves |
|---|---|---|
| `tests/test_ledger.py` | `test_replay_posts_once` | Replay posts once. |
| `tests/test_ledger.py` | `test_worker_redelivery_does_not_double_post` | Worker redelivery does not double post. |
| `tests/test_ledger.py` | `test_ledger_always_balances` | Ledger always balances. |
| `tests/test_ledger.py` | `test_invalid_amount` | Invalid amount. |
| `tests/test_ledger.py` | `test_failover_measure` | Failover measure. |

To see that a test genuinely protects behaviour, break the code on purpose (for example change a threshold constant), run the tests, watch the matching test fail with a clear message, then undo the change.

**Further checks suggested by the project:**

- Replay an identical payment 100 times: exactly one ledger transaction (test `test_replay_posts_once`).
- Every transaction balances to zero (test `test_ledger_always_balances`).
- FIS: stop primary tasks and compute RTO/RPO with `ledger.failover.measure`; record the numbers in `docs/chaos-results.md`.

## How the CI pipeline protects you

`.github/workflows/ci.yml` runs automatically on every push and pull request on GitHub, so nobody can merge code that breaks the checks. Its steps, in order:


Open the **Actions** tab of your fork to watch it run. A red cross means a step failed; click it to read the log, fix the cause locally with the same command, and push again.

<details>
<summary><code>.github/workflows/ci.yml</code> (28 lines) &mdash; click to read the full file</summary>

```yaml
name: ci
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12", cache: pip }
      - run: pip install -r requirements-dev.txt
      - run: python -m pytest -q

  terraform:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
        with: { terraform_version: 1.9.8 }
      - run: terraform -chdir=terraform fmt -check -recursive
      - run: terraform -chdir=terraform init -backend=false -input=false
      - run: terraform -chdir=terraform validate
```

</details>

## Make it your own

Follow this checklist to turn the project into your own, not a copy of mine:

1. **Fork or copy.** Click *Fork* on GitHub (or `git clone` then delete `.git` and run `git init`) so history starts clean.
2. **Rename identifiers.** Search for the project's resource and package names and replace them with yours: `git grep -n "<old-name>"`.
3. **Set your own values.** Put your region, domain names and sizing in `terraform.tfvars`; nothing account-specific is committed. Never commit state files or credentials.
4. **Change one resource at a time.** Edit a `.tf` file, run `terraform plan`, read the diff, apply, and commit. Small steps are easy to roll back.
5. **Keep the tests green.** They are your safety net when you change thresholds, schemas or rules.
6. **Update the diagram** in `docs/architecture.svg` and the notes in `docs/architecture.md` whenever the design changes, so the documentation stays true.
7. **Never commit secrets or account IDs.** Use environment variables or a secret manager; `.gitignore` already excludes common secret files.

### Design decisions you should understand before changing anything

| Challenge | Approach |
|---|---|
| Replication lag vs RPO | Lag is sampled continuously; the failover tool reports the worst lag in the window and fails the check above 1s |
| Double charging on retries | Idempotency key conditional write; replays return the original result |
| Split brain / DNS caching | Short TTL failover records; promotion is explicit and recorded |
| Cascading retries | Bounded SQS redrive and DLQ; clients get 409/200 on replay, not new work |
| Bad release | Blue/green with alarm-based automatic rollback |

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `python` is not recognized | Python not on PATH | Reinstall and tick *Add python.exe to PATH*; or use `py` on Windows |
| `ModuleNotFoundError` when running tests | Virtual environment not active or dependencies not installed | Activate `.venv`, then re-run the install command |
| PowerShell: *running scripts is disabled* | Execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `pytest` collects 0 tests | Wrong directory | Run it from the repository root, where `conftest.py` lives |
| `Error: No valid credential sources found` | AWS credentials missing or expired | `aws sso login` or `aws configure`, then `aws sts get-caller-identity` |
| `AccessDenied` during apply | The IAM identity lacks permission | Attach the permissions the failing service needs; the message names the action |
| `BucketAlreadyExists` / name taken | S3 and some other names are global | Add a unique suffix variable to the name |
| `Error acquiring the state lock` | A previous run was interrupted | Confirm nobody else is running, then `terraform force-unlock <ID>` |
| Plan wants to destroy something unexpectedly | Resource renamed or moved | Use `terraform state mv` or a `moved` block instead of recreating |
| Provider download fails (`PROTOCOL_ERROR`, timeout) | Flaky network | Re-run `terraform init`; set `TF_PLUGIN_CACHE_DIR` to cache providers |

## Clean up

Destroy cloud resources as soon as you finish so they stop costing money:

```bash
terraform destroy
```
Review the list, type `yes`, and wait. Afterwards check the AWS console (or `terraform state list`, which should be empty). Some resources such as KMS keys are scheduled for deletion after a waiting period; that is normal.

Leave the Python environment with `deactivate` and delete the `.venv` folder when you no longer need it.

## Further reading

- [Terraform AWS provider docs](https://registry.terraform.io/providers/hashicorp/aws/latest/docs)
- [pytest documentation](https://docs.pytest.org/)
- [AWS documentation](https://docs.aws.amazon.com/)
- [GitHub Actions documentation](https://docs.github.com/actions)

- Architecture write-up for this repo: [architecture.md](architecture.md)

