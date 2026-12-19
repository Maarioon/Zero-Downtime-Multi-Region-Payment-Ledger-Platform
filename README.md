# Enterprise Capstone: Zero-Downtime Multi-Region Payment & Ledger Platform

> **New here? Start with the [step-by-step guide](docs/STEP-BY-STEP.md)** and the **[hands-on walkthrough](docs/WALKTHROUGH.md).** The guide walks through prerequisites, setup, building each component, deploying, verifying, troubleshooting and adapting the project to your own.

Idempotent payment API, SQS settlement worker and double-entry ledger on ECS Fargate, with Aurora Global failover, blue/green releases and chaos experiments. Zero Lambda.

![Architecture](docs/architecture.svg)

## Problem

A payment service must survive regional failure, traffic spikes and bad deploys without losing ledger entries or charging twice. Targets: RPO under 1 second, DNS failover under 60 seconds, automatic rollback on error spikes.

## Architecture

- **Edge and network**: Route 53 failover records with health checks, CloudFront + WAF, ALBs in `us-east-1` (primary) and `us-west-2` (warm standby). Tasks run in private subnets and reach ECR, Secrets Manager, Logs and SQS through VPC interface endpoints.
- **API service**: checks an idempotency key in DynamoDB (conditional put), then enqueues a settlement job to SQS with a DLQ.
- **Settlement worker**: reads batches and writes balanced double-entry rows to Aurora in one transaction; credentials come from Secrets Manager encrypted with a customer-managed KMS key.
- **Release gate**: images scanned by Inspector in ECR; ECS blue/green with a test listener and automatic rollback on CloudWatch 5xx/latency alarms.
- **Chaos**: FIS experiments stop tasks and blackhole an AZ while a dashboard records measured RTO and RPO.

| Component | Role |
|---|---|
| `ledger/idempotency.py` | Idempotency key store with conditional-put semantics |
| `ledger/ledger.py` | Double-entry posting, balance invariant, duplicate-safe settlement |
| `ledger/failover.py` | RTO/RPO calculation from experiment timestamps and replication lag samples |
| `terraform/` | Queues, KMS key, secret, Route 53 failover, FIS experiment template, rollback alarm |

## Operational challenges and how this design handles them

| Challenge | Approach |
|---|---|
| Replication lag vs RPO | Lag is sampled continuously; the failover tool reports the worst lag in the window and fails the check above 1s |
| Double charging on retries | Idempotency key conditional write; replays return the original result |
| Split brain / DNS caching | Short TTL failover records; promotion is explicit and recorded |
| Cascading retries | Bounded SQS redrive and DLQ; clients get 409/200 on replay, not new work |
| Bad release | Blue/green with alarm-based automatic rollback |

## Getting started

Full detail, with Windows and macOS/Linux commands, expected output and troubleshooting, is in the [step-by-step guide](docs/STEP-BY-STEP.md). The short version:

1. Install Git and Python 3.11+ (add Docker Desktop and Terraform if the guide's prerequisites list them).
2. Clone and enter the repo: `git clone https://github.com/Maarioon/Zero-Downtime-Multi-Region-Payment-Ledger-Platform.git` then `cd` into it.
3. Create and activate a virtual environment: `python -m venv .venv` then `.\.venv\Scripts\Activate.ps1` (Windows) or `source .venv/bin/activate` (macOS/Linux).
4. Install and test:

```bash
pip install -r requirements-dev.txt && python -m pytest
cd terraform && terraform init -backend=false && terraform validate
```

5. Continue with *Build and understand it, step by step* in the guide to run the stack, deploy and adapt it.

## How to prove it works

- Replay an identical payment 100 times: exactly one ledger transaction (test `test_replay_posts_once`).
- Every transaction balances to zero (test `test_ledger_always_balances`).
- FIS: stop primary tasks and compute RTO/RPO with `ledger.failover.measure`; record the numbers in `docs/chaos-results.md`.

## Layout

```
ledger/      idempotency, ledger, failover maths
terraform/   queues, KMS, DNS failover, FIS
tests/
```

## License

MIT
