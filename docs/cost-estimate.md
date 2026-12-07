# Production cost estimate (card 8.2)

> AWS infrastructure only, us-east-1, December 2026. No vendor price is included: the StarRocks
> vendor's license or BYOC fee is not public here, and we do not invent one. The Claude API line uses
> Anthropic's public price and our own measured tokens.

## The cluster we recommend
Shared-data on AWS (decided in the [sales handoff](onboarding/handoff.md#deployment-decision)):
data in S3, stateless compute nodes (CN) with a local cache.

| Part | Count | What the StarRocks docs say | Our choice |
|---|---|---|---|
| FE (metadata, planning) | 3 | "at least THREE Follower FE nodes"; "8 CPU cores and 16 GB RAM"; "100 GB" disk ([plan cluster](https://docs.starrocks.io/docs/deployment/preparation/plan_cluster/)) | m7i.2xlarge (8 vCPU, 32 GiB), 100 GB gp3 |
| CN (compute, cache) | 3 | BE/CN "16 CPU cores and 64 GB RAM"; the CN's local disk "is used to cache hot data" (same page) | m7i.4xlarge (16 vCPU, 64 GiB), 200 GB gp3 cache |
| Data | 68 GB in S3 | | |

- **Instance types are our choice.** The docs give cores and memory, not EC2 types. m7i is current
  x86 with AVX2, which StarRocks needs for its vectorized engine, and SSD storage, which Primary Key
  tables need ([prerequisites](https://docs.starrocks.io/docs/deployment/preparation/deployment_prerequisites/)).
  The smallest m7i with 16 GB is the 8-vCPU size, so the FE gets 32 GiB.
- **68 GB, measured:** `SHOW DATA` gives `fact_transactions` 18.295 GB for 295,655,790 rows on our
  cluster (Dec 7, 2026), with StarRocks' compression. The real volume of 1.1 billion rows is about 3.7 times
  that. In shared-data, S3 keeps the durability, so this is one copy.
- **CN cache of 200 GB:** the hot data is the last 3 months (about 11 GB) plus the MVs. 200 GB
  leaves room for month-end close and growth. This is a guess, not measured; the 9.2 card measures
  cache hits.

## AWS prices
From the official AWS Price List API files for us-east-1 (Linux, on-demand), published Nov 19 to
Dec 4, 2026. A month is counted as 730 hours.

| Item | Price | Source |
|---|---|---|
| m7i.2xlarge | $0.4032 an hour | [AmazonEC2 price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/us-east-1/index.json) |
| m7i.4xlarge | $0.8064 an hour | same |
| m7i.2xlarge / m7i.4xlarge, 1-year EC2 Instance Savings Plan, no upfront | $0.26672 / $0.53343 an hour | [Savings Plans price list](https://pricing.us-east-1.amazonaws.com/savingsPlan/v1.0/aws/AWSComputeSavingsPlan/20261204233339/us-east-1/index.json) |
| EBS gp3 (3,000 IOPS and 125 MB/s included) | $0.08 per GB-month | AmazonEC2 price list; [EBS pricing](https://aws.amazon.com/ebs/pricing/) |
| S3 Standard, first 50 TB | $0.023 per GB-month | [AmazonS3 price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/current/us-east-1/index.json) |
| Network Load Balancer | $0.0225 an hour + $0.006 per NLCU-hour | [AWSELB price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSELB/current/us-east-1/index.json); [ELB pricing](https://aws.amazon.com/elasticloadbalancing/pricing/) |
| Data between availability zones | $0.01 per GB | [AWSDataTransfer price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSDataTransfer/current/us-east-1/index.json) |

## Monthly estimate
| Item | Arithmetic | Monthly |
|---|---|---|
| 3 FE | 3 × $0.4032 × 730 | $883.01 |
| 3 CN | 3 × $0.8064 × 730 | $1,766.02 |
| EBS gp3 | (3 × 100 + 3 × 200) GB × $0.08 | $72.00 |
| S3 | 68 GB × $0.023 | $1.56 |
| NLB, 1 NLCU | ($0.0225 + $0.006) × 730 | $20.81 |
| **On-demand total** | | **$2,743.39** |
| **With the 1-year Savings Plan** on the 6 instances | 3 × $0.26672 × 730 + 3 × $0.53343 × 730 + the rest | **$1,846.70** |
| Month-end close: 2 more CN for 3 days, on-demand | 2 × $0.8064 × 72 | +$116.12 that month |

Shared-data lets month-end compute come and go: the extra CNs hold no data, so they can be removed
after the close ([architecture](https://docs.starrocks.io/docs/introduction/Architecture/)).

## The AI assistant (Claude API, public price)
- **Measured:** the eval run of Dec 7, 2026 cost $0.2528 for 96 answered questions, so
  **$0.00263 a question** (Claude Sonnet 5.5, effort low; $2 / $10 per million input / output
  tokens, cache reads $0.10). The run used 40,815 input, 11,025 output, 375,613 cache-read and
  9,332 cache-write tokens: per question 425, 115, 3,913 and 97.
- **At 300 agents × 10 questions a workday × 21 workdays** = 63,000 questions: **about $166 a
  month**.
- Eval questions are one turn. A real chat with follow-ups costs more per conversation. The answers
  log records tokens per question, so the real cost per sales agent comes from our own log
  ([`sql/reports/ai_cost_by_agent.sql`](../sql/reports/ai_cost_by_agent.sql)), not the Claude usage
  API, which groups only by key or workspace. Last 30 days, mostly eval runs: agent_0054 157
  questions $0.49, agent_0241 120 questions $0.28 (Dec 7).

## Not included
- The StarRocks vendor's license or BYOC fee.
- Traffic between availability zones: the rate is $0.01 per GB, but the volume is not measured.
- S3 requests, Kafka (Amazon MSK or the customer's own), backups and snapshots, monitoring, the
  chat backend's servers, support plans and tax.
