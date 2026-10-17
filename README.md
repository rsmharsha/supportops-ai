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
4. Copy `.env.example` to `.env` and fill in `DATABASE_URL`. Aiven's Service URI needs two changes: start it with `mysql+pymysql://` instead of `mysql://`, and remove `?ssl-mode=REQUIRED`.
5. Check the database connection:
   ```bash
   uv run python -m scripts.check_db_connection
   ```
6. Create the tables:
   ```bash
   uv run python -m scripts.create_tables
   ```
7. Reset the lab database to healthy seed data (drops every table first, and only runs against `supportops_lab`):
   ```bash
   uv run python -m scripts.reset_environment
   ```
8. Run replenishment for a customer (101, 102 or 103) and read the result in `logs/application.log`:
   ```bash
   uv run python -m scripts.run_replenishment 101
   ```
9. Build the knowledge base in Pinecone (needs the OpenAI and Pinecone settings in `.env`; creates the index if it does not exist):
   ```bash
   uv run python -m scripts.index_knowledge
   ```
10. Play Scenario 01 (resets the database, then breaks replenishment for BRK-102 and opens ticket TKT-1001). Add `--keep-learned-incidents` to keep incidents resolved in earlier runs searchable, so the new investigation can learn from them:
   ```bash
   uv run python -m simulations.scenario_01_supplier_inactive
   ```
11. Investigate the ticket with the SupportOps AI agents (needs `OPENAI_MODEL` in `.env`; costs a few cents):
   ```bash
   uv run python -m scripts.investigate_ticket --ticket TKT-1001
   ```
12. Approve or reject the proposed fix. Approving applies it, validates every affected location, writes the customer reply, resolves the incident and adds it to the knowledge base. When the root cause was the customer's own change, approval needs their confirmation:
   ```bash
   uv run python -m scripts.decide_action --incident INC-1001 --approve --by "Your Name" --note "Fix matches the RCA" --customer-confirmed --confirmation-note "Customer confirmed the change was unintended"
   uv run python -m scripts.decide_action --incident INC-1001 --reject --by "Your Name" --note "Reason"
   ```
13. If the reply or indexing step did not finish, complete it (also retries a failed indexing):
   ```bash
   uv run python -m scripts.resolve_incident --incident INC-1001
   ```
14. Open the SupportOps AI dashboard (ticket list, investigation with live progress, evidence, RCA, approve or reject, validation and the customer reply). The sidebar's Demo controls reset the lab and replay Scenario 01:
   ```bash
   uv run python -m streamlit run dashboard/streamlit_app.py
   ```
15. Start the API and open the interactive docs at http://127.0.0.1:8000/docs:
   ```bash
   uv run uvicorn app.main:app --reload
   ```
16. Run the tests. They use in-memory SQLite, fake agents and a fake Pinecone index, so they need no credentials and cost nothing:
   ```bash
   uv run pytest
   ```
   The end-to-end test also runs against real MySQL when `TEST_DATABASE_URL` in `.env` points at a separate database whose name ends in `_test` (for example `supportops_test` on the same Aiven service). It rebuilds that database on every run and refuses to run against `DATABASE_URL`. Without the setting it is skipped.

   One more end-to-end test uses the real OpenAI agents and the real knowledge base (it only reads Pinecone, the resolved incident goes to a fake index). It costs a few cents and the agents' wording varies, so it only runs on request:
   ```bash
   uv run pytest -m live
   ```

## Known limitations

- The dashboard has no login. The approver is a plain name field, so anyone with access to it can approve a fix under any name. A real deployment would put it behind single sign-on and take the approver from the signed-in user.

## Status

Work in progress.
