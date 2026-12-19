# Hands-on walkthrough: a payment ledger that never double-charges and fails over on purpose

Payment systems have three hard rules: **never lose money, never create money, never charge twice**. This project builds those rules as small, testable Python pieces (a double-entry ledger, an idempotency store, a failover scorer) and the AWS foundations around them (queue with DLQ, DynamoDB idempotency table, Route 53 failover, a fault-injection experiment). You will run each piece with real output and learn how RTO and RPO are measured.

Time: about 2 hours. Python 3.11+ for the local part; Terraform 1.6+ and a lab AWS account for the cloud part.

> Scope note: this repository demonstrates the *patterns and the measurement*, with in-memory stand-ins for the database and queue. It is not a payment processor and nothing here has been load-tested; any RTO/RPO figure you see comes from the sample data in the tests, not from a deployed system.

---

## Vocabulary

| Term | Meaning |
|---|---|
| **Double-entry** | Every transaction is a set of lines that **sums to zero**: money leaves one account and arrives in another |
| **Minor units** | Amounts are integers (cents), never floats, so there are no rounding errors |
| **Idempotency key** | A client-supplied unique ID; retrying with the same key must not repeat the action |
| **RTO** | Recovery Time Objective: how long the service is down in a failure (here: under 60 s) |
| **RPO** | Recovery Point Objective: how much data you can lose (here: under 1 s of replication lag) |

---

## Step 1. Tests

```powershell
git clone https://github.com/Maarioon/Zero-Downtime-Multi-Region-Payment-Ledger-Platform.git
cd Zero-Downtime-Multi-Region-Payment-Ledger-Platform
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest -q
```

---

## Step 2. The ledger (`ledger/ledger.py`)

`Ledger.post(txn_id, lines)` accepts a list of `(account, amount)` lines and:

- returns `False` if the `txn_id` was already posted (a **duplicate redelivery is harmless**),
- raises `LedgerError("transaction does not balance")` unless the lines sum to exactly zero and there are at least two,
- otherwise appends every line **together** (all lines or none).

`balance(account)` is the sum of that account's lines. Real output:

```python
led.post("t3", [("a", -30), ("b", 20), ("fees", 10)])   # True   (split payment with a fee line)
led.post("t2", [("a", -30), ("b", 20)])                  # LedgerError: transaction does not balance
```

Because every transaction sums to zero, **the sum of all entries is always zero**, no matter how many transactions: a one-line integrity check you can run in production (`sum(all entries) == 0`).

---

## Step 3. Idempotency (`ledger/idempotency.py` and `submit_payment`)

Clients retry, networks duplicate, queues redeliver. `submit_payment(store, queue, key, payer, payee, amount)`:

1. rejects `amount <= 0`,
2. calls `store.begin(key)`: only the **first** caller for a key owns it,
3. enqueues one settlement job and stores the result.

Real output, one submission then retries with the same key:

```text
first call           -> {'status': 'accepted', 'result': {'txn_id': 'k1', 'accepted': True}}
three retries        -> ['replayed', 'replayed', 'replayed']
jobs in the queue    -> 1
```

The retries get back the **stored result** without creating new work. In production `begin` is a DynamoDB `PutItem` with `ConditionExpression: attribute_not_exists(pk)` (see the `payment-idempotency` table with TTL on `expires_at`), which is atomic across concurrent requests; the in-memory class here is not thread safe and is only a model.

A deeper point: `begin` marks the key `IN_PROGRESS` and a crash between `begin` and `complete` would leave it stuck. Production code needs a lease timeout. That is exercise 3.

---

## Step 4. Settlement worker (`settle`)

`settle(ledger, queue)` drains the queue and posts `(payer, -amount)` and `(payee, +amount)` for each job. Because `post` ignores duplicate `txn_id`s, even if the same job is delivered twice the money moves once:

```text
settle(ledger, queue)  -> 1 job posted
balance(shop)  = 500    balance(alice) = -500
```

Two layers of protection therefore exist: idempotency at the API (no duplicate job) and idempotency at the ledger (no duplicate posting). Either alone is not enough, because failures can happen between them.

---

## Step 5. Measure RTO and RPO (`ledger/failover.py`)

`measure(fault_at, healthy_samples, lag_samples_s)` turns experiment evidence into numbers:

- `healthy_samples` are `(timestamp, serving_ok)` readings from a synthetic canary hitting the API every few seconds.
- RTO is the time from the **first failure after the fault** to the **first success after it**.
- RPO is the **maximum replica lag** seen (seconds), because that is the data a failover could lose.
- Targets: `rto_ok` if RTO is under 60 s; `rpo_ok` if RPO is under 1 s.

Real runs:

```text
good drill: fault at 11, failures at 12 and 30, recovery at 55, lag max 0.4 s
  -> {'rto_s': 43.0, 'rpo_s': 0.4, 'rto_ok': True,  'rpo_ok': True}
bad drill:  failure at 12, recovery at 90, lag 1.5 s
  -> {'rto_s': 78.0, 'rpo_s': 1.5, 'rto_ok': False, 'rpo_ok': False}
never recovered -> ValueError: service never recovered in the observation window
```

Raising instead of returning a flattering number when the service never recovered is deliberate: a drill that ends in an outage must not produce a passing report.

---

## Step 6. The infrastructure (`terraform/main.tf`)

| Resource | Purpose |
|---|---|
| `aws_kms_key.secrets` (rotation on) and `aws_secretsmanager_secret.db` | Customer-managed key encrypts the database credentials secret |
| `aws_sqs_queue.settlement` and `settlement_dlq` | Settlement jobs; after 3 failed receives a job moves to the DLQ; both encrypted |
| `aws_dynamodb_table.idempotency` | Key `pk`, on-demand billing, TTL on `expires_at`, point-in-time recovery |
| `aws_route53_zone.primary` | The DNS zone for `var.domain` |
| `aws_route53_health_check.primary` | HTTPS `/health` every 10 s, unhealthy after 2 failures (about 20 s to detect) |
| `aws_route53_record.primary` and `.dr` | **Failover routing**: `api.<domain>` answers with the primary until its health check fails, then the DR target; TTL 30 s keeps client caches short |
| `aws_cloudwatch_metric_alarm.rollback_5xx` | More than 10 target 5xx in two 1-minute periods |
| `aws_iam_role.fis` and a Fault Injection Service experiment | Stops 50 % of the ECS `api` tasks in cluster `payments` on a schedule you trigger; stop condition is the 5xx alarm |

Failover time is the sum of: detection (about 20 s) plus DNS TTL (30 s) plus client behaviour. That arithmetic is why the RTO target is 60 seconds.

Defaults are placeholders: `primary_dns_name`, `dr_dns_name` and `domain` use `example` names. A real deployment needs a domain you own and real ALB hostnames; this Terraform does not create the VPC, the ALBs, the ECS service or the Aurora database, so it is a **foundation plus drill harness**, not a complete platform.

```powershell
cd terraform
terraform init
terraform validate
terraform plan -out tfplan
```

Review the plan carefully: Route 53 zones and KMS keys cost money and the zone must be delegated before DNS works. Apply only in a lab.

---

## Step 7. Run a game day

1. Start the synthetic canary against `api.<domain>` and log `(timestamp, ok)` every 5 s.
2. Record Aurora replica lag (CloudWatch `AuroraReplicaLag`) every 10 s.
3. Start the FIS experiment. Note `fault_at`.
4. When recovered, call `measure(fault_at, samples, lags)` and attach the output to the incident record.
5. If `rto_ok` or `rpo_ok` is false, that is a finding to fix, not a number to hide.

## Exercises

1. Add a property test: random valid transactions never make `sum(entries)` non-zero.
2. Make `Ledger.post` reject a `txn_id` reused with *different* lines (a conflicting duplicate), not just ignore it.
3. Add a lease timeout to `IdempotencyStore.begin` so an `IN_PROGRESS` key older than N seconds can be retaken.
4. Add refunds as a new transaction type that reverses an earlier one.
5. Write a CloudWatch alarm on DLQ depth.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `terraform apply` wants a domain | Placeholder `payments.example.com` | Set `-var domain=` to one you own |
| Health check never healthy | `*.example.internal` is not resolvable | Point it at a real public HTTPS endpoint |
| Duplicate postings in a test | Different `txn_id` per retry | Use the idempotency key as the `txn_id` |
| FIS experiment fails to start | Missing permissions or alarm ARN | Check the `payments-fis` role policy |

## Clean up

```powershell
terraform destroy
```
