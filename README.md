# ClauseGuard — AI Contract Helper

ClauseGuard is a production-quality AI contract review and negotiation assistant built for freelancers and small businesses. Users upload a PDF or DOCX contract and an AI agent built with **Google ADK** and **Gemini** summarises key terms, flags risky clauses against a 9-point checklist, stores case notes, drafts negotiation emails, and answers follow-up questions in chat.

> **Disclaimer:** Every AI output in ClauseGuard displays: `AI assistance, not legal advice.`

---

## Features

- **Contract Upload & Extraction**: Upload `.pdf` or `.docx` contracts up to 10 MB with filename sanitisation, MIME/extension validation, and empty/scanned-PDF detection (`pypdf` + `python-docx`).
- **Structured Contract Summary**: Extracts parties, effective date, term, payment terms, key obligations, and termination conditions.
- **Hybrid Risk Analysis (Rules + LLM)**: Combines deterministic keyword/regex rules with Gemini review across 9 risk categories:
  1. Unlimited Liability
  2. One-Sided Indemnity
  3. Auto-Renewal
  4. Termination Without Notice
  5. Non-Compete
  6. IP Assignment
  7. Unfavourable Jurisdiction
  8. Late-Payment Penalties
  9. Unilateral Changes
- **Negotiation Email Generator**: Drafts a polite revision email referencing flagged clauses and safer alternatives, with one-click copy-to-clipboard.
- **Case Notes**: Create, edit, delete, and search case notes across all uploaded contracts.
- **Interactive Agent Chat**: Ask natural-language questions about any uploaded contract powered by a root Google ADK `Agent` with real tools.
- **Dual Storage Backend**:
  - `STORAGE_BACKEND=aws`: S3 for uploaded files + 2 DynamoDB tables for contracts, risk reports, and case notes (via IAM role / default `boto3` credential chain).
  - `STORAGE_BACKEND=local`: Local folder + JSON files for zero-AWS local development.
- **Single-Container Deployment & CI/CD**: FastAPI serves both the REST API (`/api/*`) and the responsive Tailwind/JS frontend (`/`) in one non-root Docker container, deployed via Jenkins -> Amazon ECR -> EC2.

---

## Architecture

```mermaid
flowchart LR
    subgraph UserFlow["Runtime Application Flow"]
        Browser["Browser (HTML + JS + Tailwind)"]
        EC2App["EC2 Docker Container (FastAPI + Google ADK)"]
        S3["Amazon S3 (Contract Files)"]
        DDB["Amazon DynamoDB (Contracts + Notes)"]
        SSM["AWS SSM Parameter Store (GEMINI_API_KEY)"]
        Gemini["Google Gemini API"]

        Browser -->|"HTTP :8000"| EC2App
        EC2App -->|"boto3 IAM Role"| S3
        EC2App -->|"boto3 IAM Role"| DDB
        EC2App -->|"Startup Secret Fetch"| SSM
        EC2App -->|"google-adk / google-genai"| Gemini
    end

    subgraph CICD["CI/CD Pipeline"]
        GitHub["GitHub (main branch)"]
        Jenkins["Jenkins (pytest + docker build)"]
        ECR["Amazon ECR"]
        EC2Host["Amazon EC2 (SSH Deploy + /health)"]

        GitHub -->|"Webhook Push"| Jenkins
        Jenkins -->|"docker push"| ECR
        Jenkins -->|"SSH deploy"| EC2Host
        ECR -->|"docker pull"| EC2Host
    end
```

---

## Repository Structure

```text
contract-helper/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI REST endpoints & static file serving
│   ├── agent.py         # Root Google ADK agent, 6 tools, 9 risk rules
│   ├── storage.py       # AWS (S3 + DynamoDB) and local storage backend
│   ├── models.py        # Pydantic schemas
│   └── static/
│       ├── index.html   # Single-page responsive Tailwind UI (4 views)
│       ├── app.js       # Frontend state, API calls, validation, spinners
│       └── styles.css   # Custom spinner & active nav styles
├── tests/
│   ├── test_storage.py     # Local storage + AWS moto S3/DynamoDB tests
│   ├── test_risk_rules.py  # Deterministic 9-category risk checklist tests
│   ├── test_agent.py       # ADK agent & tool tests (Gemini mocked)
│   └── test_api.py         # FastAPI endpoint & validation tests
├── Dockerfile              # python:3.12-slim, non-root user, HEALTHCHECK
├── .dockerignore
├── Jenkinsfile             # Checkout -> Test -> Build -> ECR -> EC2
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `STORAGE_BACKEND` | No | `aws` | `local` for local dev without AWS, `aws` for S3 + DynamoDB |
| `LOCAL_STORAGE_DIR` | No | `.local_data` | Directory used when `STORAGE_BACKEND=local` |
| `AWS_REGION` | When `aws` | `us-east-1` | AWS region for S3 and DynamoDB |
| `S3_BUCKET` | When `aws` | `""` | S3 bucket name for uploaded contract PDF/DOCX files |
| `DDB_CONTRACTS_TABLE` | When `aws` | `clauseguard-contracts` | DynamoDB table name for contracts, summaries, and risk reports |
| `DDB_NOTES_TABLE` | When `aws` | `clauseguard-notes` | DynamoDB table name for case notes |
| `GEMINI_API_KEY` | For AI calls | `""` | Gemini API key (fetched from SSM Parameter Store on EC2) |
| `GEMINI_MODEL` | No | `gemini-3.8-flash` | Gemini model ID used by Google ADK and `google-genai` |

---

## Local Setup

1. **Create and activate a virtual environment (Python 3.12+)**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Create `.env` from `.env.example`**

   ```bash
   cp .env.example .env
   ```

   Edit `.env` and set `STORAGE_BACKEND=local` and your real `GEMINI_API_KEY`.

3. **Run the server locally**

   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

   Open `http://127.0.0.1:8000` in your browser.

---

## How to Run Tests

All unit and integration tests mock Gemini calls and use `moto` for S3/DynamoDB, so no AWS account or API key is required to run `pytest`:

```bash
.venv/bin/pytest -v
# or: .venv/bin/python -m pytest -v
```

Test coverage includes:
- `tests/test_storage.py`: filename sanitisation, local storage CRUD, and AWS S3 + DynamoDB via `moto`.
- `tests/test_risk_rules.py`: all 9 risk categories plus benign contract check.
- `tests/test_agent.py`: DOCX text extraction, empty-file rejection, mocked Gemini summary/risks/email, case note tools, and ADK `Runner` chat.
- `tests/test_api.py`: health checks, upload size/type validation (`400`/`413`/`422`), full contract lifecycle, notes CRUD + search, chat endpoint, and static frontend serving.

---

## Running Locally with Docker

```bash
docker build -t clauseguard:local .
docker run --rm -p 8000:8000 \
  -e STORAGE_BACKEND=local \
  -e GEMINI_API_KEY="your-gemini-api-key" \
  clauseguard:local
```

Verify health:

```bash
curl http://127.0.0.1:8000/health
```

---

## AWS Setup Steps (Least Privilege)

Replace placeholders such as `<AWS_REGION>`, `<AWS_ACCOUNT_ID>`, and `<UNIQUE_BUCKET_NAME>` with your own values.

### 1. Create the S3 Bucket

```bash
# Note: For any region OTHER than us-east-1, add:
#   --create-bucket-configuration LocationConstraint=<AWS_REGION>
aws s3api create-bucket \
  --bucket <UNIQUE_BUCKET_NAME> \
  --region <AWS_REGION>

aws s3api put-public-access-block \
  --bucket <UNIQUE_BUCKET_NAME> \
  --public-access-block-configuration \
  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
```

### 2. Create the Two DynamoDB Tables

```bash
# Contracts table (PK: contract_id)
aws dynamodb create-table \
  --table-name clauseguard-contracts \
  --attribute-definitions AttributeName=contract_id,AttributeType=S \
  --key-schema AttributeName=contract_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --region <AWS_REGION>

# Case notes table (PK: contract_id, SK: note_id)
aws dynamodb create-table \
  --table-name clauseguard-notes \
  --attribute-definitions \
      AttributeName=contract_id,AttributeType=S \
      AttributeName=note_id,AttributeType=S \
  --key-schema \
      AttributeName=contract_id,KeyType=HASH \
      AttributeName=note_id,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST \
  --region <AWS_REGION>
```

### 3. Store the Gemini API Key in AWS SSM Parameter Store

```bash
aws ssm put-parameter \
  --name "/clauseguard/gemini-api-key" \
  --value "<YOUR_GEMINI_API_KEY>" \
  --type "SecureString" \
  --region <AWS_REGION>
```

### 4. Create the Amazon ECR Repository

```bash
aws ecr create-repository \
  --repository-name clauseguard \
  --region <AWS_REGION>
```

### 5. Create a Least-Privilege IAM Role for EC2

Save the following policy as `clauseguard-ec2-policy.json`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "S3ContractsAccess",
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::<UNIQUE_BUCKET_NAME>/contracts/*"
    },
    {
      "Sid": "DynamoDBContractsAndNotesAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:PutItem",
        "dynamodb:GetItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/clauseguard-contracts",
        "arn:aws:dynamodb:<AWS_REGION>:<AWS_ACCOUNT_ID>:table/clauseguard-notes"
      ]
    },
    {
      "Sid": "SSMReadGeminiKey",
      "Effect": "Allow",
      "Action": ["ssm:GetParameter"],
      "Resource": "arn:aws:ssm:<AWS_REGION>:<AWS_ACCOUNT_ID>:parameter/clauseguard/gemini-api-key"
    },
    {
      "Sid": "ECRPullAccess",
      "Effect": "Allow",
      "Action": [
        "ecr:GetAuthorizationToken",
        "ecr:BatchCheckLayerAvailability",
        "ecr:GetDownloadUrlForLayer",
        "ecr:BatchGetImage"
      ],
      "Resource": "*"
    }
  ]
}
```

Create the role, attach the policy, and create an instance profile:

```bash
aws iam create-role \
  --role-name clauseguard-ec2-role \
  --assume-role-policy-document '{
    "Version": "2012-10-17",
    "Statement": [{
      "Effect": "Allow",
      "Principal": {"Service": "ec2.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }]
  }'

aws iam put-role-policy \
  --role-name clauseguard-ec2-role \
  --policy-name clauseguard-least-privilege \
  --policy-document file://clauseguard-ec2-policy.json

aws iam create-instance-profile --instance-profile-name clauseguard-ec2-profile
aws iam add-role-to-instance-profile \
  --instance-profile-name clauseguard-ec2-profile \
  --role-name clauseguard-ec2-role
```

### 6. Launch EC2 & Security Group

1. Create a Security Group allowing:
   - Inbound TCP `22` (SSH) from **your IP** (and Jenkins server IP).
   - Inbound TCP `8000` (ClauseGuard HTTP) from `0.0.0.0/0` (or place behind an HTTPS ALB/Nginx reverse proxy).
2. Launch an Ubuntu 24.04 EC2 instance (`t3.small` recommended for smooth Docker pulls) with the `clauseguard-ec2-profile` IAM instance profile attached.
3. SSH into EC2 and install Docker + AWS CLI v2:

```bash
sudo apt-get update && sudo apt-get install -y docker.io curl unzip
sudo usermod -aG docker ubuntu
curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip"
unzip awscliv2.zip && sudo ./aws/install
```

---

## Jenkins CI/CD Setup

1. **Install Jenkins Plugins**:
   - `Pipeline`
   - `GitHub`
   - `Credentials Binding` & `Pipeline: AWS Steps` (for `AmazonWebServicesCredentialsBinding`)
   - `SSH Agent`
2. **Add the 2 Required Jenkins Credentials** (`Manage Jenkins -> Credentials -> System -> Global`):
   - `aws-ecr`: Kind = **AWS Credentials** (IAM user with `AmazonEC2ContainerRegistryPowerUser` policy).
   - `ec2-ssh-key`: Kind = **SSH Username with private key** (username `ubuntu`, private key `.pem` contents).
3. **Update `Jenkinsfile` environment variables** (or set them in Jenkins):
   - `AWS_ACCOUNT_ID`, `AWS_REGION`, `EC2_HOST`, `S3_BUCKET`.
4. **Enable GitHub Webhook for Automatic Builds**:
   - Create a Pipeline job pointing to your GitHub repo (`Jenkinsfile` from SCM).
   - Under Build Triggers, check **GitHub hook trigger for GITScm polling**.
   - In GitHub -> Repository **Settings -> Webhooks -> Add webhook**:
     - Payload URL: `http://<JENKINS_PUBLIC_HOST>:8080/github-webhook/`
     - Content type: `application/json`
     - Event: `Just the push event`

---

## Demo Steps (Viva / Presentation Walkthrough)

1. Open `http://<EC2_PUBLIC_IP>:8000` (or `http://127.0.0.1:8000` locally).
2. **Dashboard**: Click **Upload Contract** and upload a sample freelance PDF or DOCX contract. Observe validation if you test a `.txt` file or >10 MB file.
3. **Contract Detail**: Click **Analyse** to trigger text extraction, structured summary generation, and the 9-category risk report. Show the colour-coded `High`/`Medium`/`Low` badges and safer alternatives.
4. **Negotiation Email**: Click **Generate negotiation email** and use **Copy to clipboard**.
5. **Case Notes**: Switch to **Case Notes**, add a note (e.g. `"Ask client to cap liability at 1x fees"`), edit it, and search for `"liability"`.
6. **Agent Chat**: Switch to **Agent Chat**, click `"What happens if I terminate early?"`, and show the ADK agent answering from the stored contract text with `"AI assistance, not legal advice."`.
7. **Persistence Proof**: Restart the Docker container (`docker restart clauseguard`) and refresh the Dashboard to confirm all contracts, reports, and notes survive via S3 + DynamoDB.

---

## AWS Resource Cleanup

Run these commands when finished to avoid ongoing AWS charges:

```bash
# 1. Empty and delete the S3 bucket
aws s3 rm s3://<UNIQUE_BUCKET_NAME> --recursive
aws s3api delete-bucket --bucket <UNIQUE_BUCKET_NAME> --region <AWS_REGION>

# 2. Delete DynamoDB tables
aws dynamodb delete-table --table-name clauseguard-contracts --region <AWS_REGION>
aws dynamodb delete-table --table-name clauseguard-notes --region <AWS_REGION>

# 3. Delete SSM parameter and ECR repository
aws ssm delete-parameter --name "/clauseguard/gemini-api-key" --region <AWS_REGION>
aws ecr delete-repository --repository-name clauseguard --force --region <AWS_REGION>

# 4. Terminate EC2 instance
aws ec2 terminate-instances --instance-ids <EC2_INSTANCE_ID> --region <AWS_REGION>

# 5. Clean up IAM role and instance profile
aws iam remove-role-from-instance-profile \
  --instance-profile-name clauseguard-ec2-profile \
  --role-name clauseguard-ec2-role
aws iam delete-instance-profile --instance-profile-name clauseguard-ec2-profile
aws iam delete-role-policy --role-name clauseguard-ec2-role --policy-name clauseguard-least-privilege
aws iam delete-role --role-name clauseguard-ec2-role
```
