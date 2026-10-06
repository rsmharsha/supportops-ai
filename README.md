# SupportOps AI

SupportOps AI is an agentic technical-support platform for **Syncora Systems**, a fictional B2B SaaS company that sells the **Syncora Service Parts Platform** (aftermarket service-parts inventory, forecasting, replenishment and supplier management).

The project has two parts:

1. A small simulated product (FastAPI + MySQL) where realistic support incidents can happen.
2. An AI support layer that investigates customer tickets, finds the root cause, proposes a fix, waits for human approval, applies and validates the fix, and replies to the customer.

All customer names are fictional.

## Tech stack

Python 3.12, uv, FastAPI, SQLModel + PyMySQL, MySQL 8 on Aiven, OpenAI Agents SDK, Pinecone, Streamlit, pytest.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Install dependencies:
   ```bash
   uv sync
   ```
3. In the Aiven console, create a database called `supportops_lab` and download the CA certificate to `certs/ca.pem`.
4. Copy `.env.example` to `.env` and fill in `DATABASE_URL`.
5. Check the database connection:
   ```bash
   uv run python -m scripts.check_db_connection
   ```

## Status

Work in progress. See `PROGRESS.md` for the milestone checklist.
