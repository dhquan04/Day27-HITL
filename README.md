# Lab 27 — Churn Risk Human-in-the-Loop

This project demonstrates a checkpointed LangGraph workflow in which an agent
evaluates customer churn risk, proposes a retention action, and routes that
action using confidence thresholds and hard policy rules. Risky or uncertain
actions pause for an Approve, Reject, or Edit decision in Streamlit.

## Workflow

```text
Customer data
  → Agent reasoning
  → Confidence routing + hard policy
  → Auto-execute OR interrupt for human review
  → Approve / Reject / Edit
  → Resume graph
  → Audit trail
```

The agent is deterministic mock reasoning. It requires no API key and does not
change a real credit limit or send a real email.

## Requirements and installation

- Python 3.10+
- Docker Desktop only for the optional PostgreSQL backend

```bash
python -m venv .venv
pip install -r requirements.txt
```

On Windows PowerShell, activate the environment with:

```powershell
.\.venv\Scripts\Activate.ps1
```

## Configure PostgreSQL and `.env`

The PostgreSQL password is not downloaded or provided by Docker. You choose a
local development password and place it in `.env`. Never reuse a real account
password.

Create the local file from the committed template:

```powershell
Copy-Item .env.example .env
```

Open `.env` and replace `<SET_A_LOCAL_PASSWORD>` in both places with the same
local value:

```dotenv
POSTGRES_DB=hitl_audit
POSTGRES_USER=hitl
POSTGRES_PASSWORD=<YOUR_CHOSEN_LOCAL_PASSWORD>
DATABASE_URL=postgresql://hitl:<YOUR_CHOSEN_LOCAL_PASSWORD>@localhost:5432/hitl_audit
```

`POSTGRES_PASSWORD` initializes PostgreSQL, while `DATABASE_URL` lets the
Python application connect. `python-dotenv` loads `.env` automatically when the
application starts. Docker Compose also reads `.env` automatically.

The repository's `.gitignore` excludes `.env`; verify this before committing:

```bash
git check-ignore .env
```

If PostgreSQL was initialized previously with a different password, changing
only `.env` does not change the password stored in the existing database
volume. Use the original local password or explicitly reset the database user
password before changing `DATABASE_URL`.

Start and verify PostgreSQL:

```bash
docker compose up -d
docker compose ps
```

The `postgres` service should report `healthy`.

## Run the LangGraph workflow

Run the standalone low-risk example:

```bash
python demo.py
```

The graph uses `MemorySaver` and a unique `thread_id`. High-risk and uncertain
inputs stop before `execute_high_risk_action` and must be resumed after state is
updated with a human decision.

## Run the Streamlit interface

```bash
streamlit run app.py
```

Open the Workflow tab, enter Customer ID, Total Operating Income, and churn
probability, then select **Run evaluation**.

For a pending action:

- **Approve** executes the original proposed action.
- **Reject** aborts the proposed action.
- **Edit** shows the original-versus-edited diff and executes the replacement.

A Reviewer ID is required. Streamlit updates the checkpoint using the same
`thread_id` and calls `graph.invoke(None, config)` to resume execution.

## Routing and hard policy

The auto-execute threshold is `0.85`:

| Condition | Result |
| --- | --- |
| `increase_credit_limit` at any confidence | Mandatory human review |
| Low-risk action with confidence `>= 0.85` | Auto-execute |
| Low-risk action with confidence `< 0.85` | Human review |

For reviewer context, escalations are labelled **Suggest** from `0.70` to
`0.85` and **Ask** below `0.70`. Both labels route to the interrupted
`execute_high_risk_action` node required by the lab.

## Audit log

Without database configuration, audit entries are appended to
`audit_log.json`. The file begins as an empty JSON array and is never replaced
with a single event.

The optional PostgreSQL backend records workflow, proposal, routing, human
decision, and execution events. When `DATABASE_URL` exists in `.env`, the app
uses PostgreSQL automatically. Otherwise it uses the local JSON fallback. The
PostgreSQL table has a trigger that rejects `UPDATE` and `DELETE`. The Audit &
metrics tab supports session replay and CSV export.

## Complete system startup

After the one-time installation and `.env` setup:

```powershell
.\.venv\Scripts\Activate.ps1
docker compose up -d
streamlit run app.py
```

Then open the URL printed by Streamlit, normally `http://localhost:8501`.

To check the backend, open **Audit & metrics**. It should display `PostgreSQL`.
To stop the services without deleting audit data:

```bash
docker compose stop
```

## Verification

```bash
python -m unittest discover -s tests -v
```

The tests cover state persistence, agent output, policy override, confidence
routing, interrupts, Approve/Reject/Edit, audit append behavior, replay/export,
the Streamlit interface, and the deterministic 20-case A/B demonstration.

## Security

The repository must not contain API keys, access tokens, private keys, real
passwords, `.env`, or `.streamlit/secrets.toml`. Only `.env.example` with
placeholders is committed.
