# SupportOps AI

SupportOps AI is a portfolio project that shows how AI agents can handle a technical support ticket from start to finish without being trusted blindly. It has two parts: a small simulated SaaS product for spare-parts replenishment, where realistic incidents can happen, and a support layer on top of it. When a customer opens a ticket, agents built with the OpenAI Agents SDK read the application log, the database, the customer's configuration history, the deployment history, internal docs and past incidents. An RCA agent correlates that evidence into a root cause and a remediation agent proposes a fix. A human approves or rejects it in a Streamlit dashboard. Plain Python then applies the approved fix and validates it against a fresh run of the product, an agent writes the reply to the customer, Python checks it, and the resolved incident is indexed in Pinecone so later investigations can find it. Deterministic checks sit after every step where an LLM's output could be incomplete or wrong.

> **Disclaimer.** Syncora Systems, the Syncora Service Parts Platform and all customers in this project (Atlas Machinery, Nova Trucks, Prime Equipment) are fictional. The data, suppliers, incidents and internal documents are made up for the demo. This project is not affiliated with, endorsed by or based on the systems of any real company.

## Contents

- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [How it works: ticket TKT-1001](#how-it-works-ticket-tkt-1001)
- [Design decisions](#design-decisions)
- [Problems found while building](#problems-found-while-building)
- [Project structure](#project-structure)
- [Setup](#setup)
- [Running the demo](#running-the-demo)
- [Testing](#testing)
- [Known limitations](#known-limitations)
- [Possible improvements](#possible-improvements)

## Screenshots

**Ticket list.** Tickets with their latest incident and status, and the demo controls in the sidebar.

![Ticket list](docs/images/ticket-list.png)

**Root cause analysis.** The causal chain, the cited evidence, and the v2.4.0 deployment listed as ruled out with its reason.

![Root cause analysis with the ruled-out deployment](docs/images/rca-ruled-out.png)

**Decision form.** The proposed fix, its verification plan, and the customer confirmation that approval requires because the customer's own import caused the problem.

![Proposed Fix](docs/images/proposed-fix.png)
![Decision form](docs/images/decision-form.png)

**Validation and reply.** Per-warehouse validation after the fix, and the reply to the customer.

![Validation result and customer reply](docs/images/validation-reply.png)

## Architecture

The project has three layers. The product produces evidence as it runs, and SupportOps AI investigates that evidence. Nothing is written for the AI by hand: the log lines come from the replenishment service itself.

```mermaid
flowchart TB
    subgraph product["1. Simulated product"]
        services["FastAPI routes and services<br/>inventory, forecasts, suppliers, replenishment"]
    end
    subgraph evidence["2. Support evidence"]
        log["Application log<br/>key=value lines with run_id and codes"]
        db[("MySQL on Aiven<br/>business data, configuration,<br/>change history, deployments")]
        kb[("Pinecone<br/>internal docs, past incidents")]
    end
    subgraph supportops["3. SupportOps AI"]
        workflow["Plain Python workflow<br/>orchestrator, checks, validation"]
        agents["Agents<br/>triage, investigation, RCA,<br/>remediation, reply"]
        tools["Tools<br/>read-only, plus one approved write"]
        dashboard["Streamlit dashboard<br/>human approval"]
    end
    services -- writes --> log
    services -- reads and writes --> db
    workflow -- runs --> agents
    agents -- call --> tools
    tools -- read --> log
    tools -- read --> db
    tools -- search --> kb
    dashboard -- calls --> workflow
```

The agent flow is run by `workflow/incident_workflow.py`, a plain Python orchestrator. Agents never call each other. Each one gets its input from the workflow, returns a typed Pydantic object, and the workflow saves it as an evidence row before deciding what runs next. Boxes with double side edges are plain Python, not agents, and rounded boxes are incident statuses.

```mermaid
flowchart TD
    ticket["Ticket"] --> triage["Triage Agent"]
    triage --> logs["Log Agent"]
    logs --> skips[["Computed skip summary<br/>(every affected warehouse)"]]
    skips --> database["Database Agent"]
    database --> config["Configuration Agent"]
    config --> deploycheck{"Deployment check?<br/>triage asked, or a run<br/>succeeded earlier"}
    deploycheck -- yes --> deploy["Deployment Agent"]
    deploycheck -- no --> knowledge
    deploy --> knowledge["Knowledge Agent<br/>docs and past incidents"]
    knowledge --> rca["RCA Agent<br/>no tools, cites evidence IDs"]
    rca --> rcacheck[["Add missing locations,<br/>drop unknown citations"]]
    rcacheck --> remediation["Remediation Agent<br/>proposes, changes nothing"]
    remediation --> proposalcheck[["Check parameters,<br/>apply confirmation rule,<br/>build verification plan"]]
    proposalcheck --> waiting(["AWAITING_APPROVAL"])
    waiting -- "Reject" --> rejected(["REJECTED"])
    waiting -- "Approve" --> fix[["Apply fix,<br/>rerun replenishment"]]
    fix --> validation[["Validate every<br/>affected location"]]
    validation -- fail --> reopened(["REOPENED"])
    validation -- pass --> reply["Communication Agent<br/>whitelisted brief only"]
    reply --> replycheck[["Check the reply"]]
    replycheck -- ok --> resolved(["RESOLVED<br/>and indexed in Pinecone"])
    replycheck -- "fails twice" --> manual(["NEEDS_MANUAL_ACTION"])
```

The Log, Database and Configuration agents only run when triage asks for them, and any of them can fail without stopping the investigation: the RCA is told which evidence is missing. A failed triage or RCA ends the run as INVESTIGATION_FAILED and the ticket can be investigated again.

## How it works: ticket TKT-1001

Scenario 01 (`simulations/scenario_01_supplier_inactive.py`) builds the incident from real actions against the product. It uses real current timestamps, with pauses so no two events share a second. Times below are relative to the healthy run.

| Time | Event |
|---|---|
| T minus 30 min | ReplenishmentService 2.4.0 is deployed: "Refactored supplier eligibility logic". This is a decoy. |
| T | Healthy replenishment run for Atlas Machinery. Part BRK-102 at Bengaluru DC gets a recommendation of 70 (stock 20, forecast 80, safety stock 10). Pune DC needs nothing (stock 120 already covers forecast 60 plus safety stock 10). |
| T plus 2 s | The customer's import `atlas_supplier_config.csv` sets supplier 8001 inactive for BRK-102. It was the only supplier. The change is recorded in `configuration_changes`, and the import writes no log line. |
| T plus 4 s | Next run: BRK-102 is skipped with `NO_ELIGIBLE_SUPPLIER` at both warehouses, and the Bengaluru recommendation is gone. |
| T plus 6 s | Atlas opens TKT-1001: "Part BRK-102 is not appearing in replenishment recommendations for Bengaluru DC since this morning, even though stock is very low." |

The investigation then runs as follows. The wording comes from the agents and varies between runs; the facts below are what the tests check.

1. **Triage** reads the ticket and decides it is a replenishment problem in ReplenishmentService for product 501 at warehouse 1. Because the ticket says the problem started recently, it asks for the deployment check.
2. **Log Agent** finds `NO_ELIGIBLE_SUPPLIER` for BRK-102 and the last successful run before it. The workflow also stores the computed skip summary, which shows the product is skipped at **both** Bengaluru DC and Pune DC, although the customer only mentioned Bengaluru.
3. **Database Agent** confirms the inputs are valid (stock 20, forecast 80, safety stock 10, expected quantity 70) and that no recommendation row exists.
4. **Configuration Agent** finds supplier 8001 inactive and the change history entry: `is_active` 1 to 0, source IMPORT, by `atlas_supplier_config.csv`, two seconds before the failed run.
5. **Deployment Agent** checks v2.4.0. It was deployed shortly before the problem, which makes it a plausible suspect, but a healthy run produced a recommendation after it, so it is ruled out.
6. **Knowledge Agent** finds the internal doc saying only active suppliers are eligible, and a seeded past incident with the same pattern (INC-0907). That incident belongs to a different customer, which the search result marks with `same_customer: false`. It can guide the investigation but never reaches the customer reply.
7. **RCA Agent** has no tools. It only correlates the evidence rows, each listed with its ID: root cause "a customer import deactivated the only supplier mapping", confidence high, v2.4.0 under `ruled_out` with the reason, and both warehouses as affected locations. Plain Python then checks the RCA against the skip summary. If the model had left Pune DC out, it would be added back with `added_by_check = true`.
8. **Remediation Agent** proposes `reactivate_supplier_mapping` for product 501 and supplier 8001, with mapping another supplier as the alternative if the removal was intentional. Plain Python checks that the mapping exists, belongs to this customer and is still inactive. It looks at the change history, sees the mapping was switched off by the customer's own IMPORT, and makes the action require customer confirmation. The incident is saved as AWAITING_APPROVAL and the run ends.

In the dashboard, an engineer reads the evidence and the RCA. Before approving, they must confirm with the customer that switching supplier 8001 off was a mistake, tick the confirmation box and note how the customer confirmed. Approval without it is refused.

After approval:

- The fix sets the mapping active again and writes its own `configuration_changes` row (source ADMIN, `changed_by` "<approver> via SupportOps AI INC-1001"), then reruns replenishment for the customer.
- Validation checks every affected location against the service's own formula: Bengaluru DC must have a GENERATED recommendation of exactly 70 and `RECOMMENDATION_GENERATED` in the new run's log. Pune DC must have no recommendation and `NO_REPLENISHMENT_NEEDED`, because it was affected by the missing supplier but has enough stock. If anything else shows up, the incident is REOPENED.
- The Communication Agent writes the reply from a brief built in plain Python. The reply is checked, the incident and ticket are set to RESOLVED, and the incident is indexed into Pinecone with generic wording (no customer, part, supplier or warehouse names in the text).

If the scenario is replayed with "Keep learned incidents", the next investigation of TKT-1001 finds the previous INC-1001 as a past incident of the same customer.

## Design decisions

- **An orchestrator in plain Python instead of agent handoffs.** The order of steps, what each agent sees and when to stop for approval are fixed in code, so a run can be tested, retried and explained step by step.
- **`customer_id` in the run context, never a tool parameter.** The workflow sets the tenant from the ticket, so the model cannot ask for another customer's data even by mistake, and tools answer "Product 601 not found for customer 101" without revealing who owns it.
- **Every finding is an evidence row, and the RCA cites evidence IDs.** Every claim in the root cause can be traced back to the log lines or query results it came from, and citations of IDs that do not exist are dropped and recorded as warnings.
- **Deterministic checks after the LLM.** The list of affected locations, the citations and the customer confirmation rule are checked in Python after the agents answer, because these are the places where a model's output was incomplete or wrong during development.
- **A whitelisted brief for the customer reply.** The Communication Agent only receives fields picked in Python (customer name, ticket, part, warehouses, a templated cause and action, outcomes), so internal codes, other tenants and evidence cannot leak into the reply, and a final check rejects them anyway.
- **Human approval before any write.** Investigation tools are read-only. The only write is in `tools/remediation_tools.py` and runs only after an engineer approves a specific, pre-checked action.

## Problems found while building

### The "null" log code

**What happened:** The Log Agent's search tool took the log code as free text. In one live run the model sent the string `"null"` instead of a real null, so the search looked for a code called "null" and matched nothing.

**Fix:** Parameters with a fixed set of valid values are now enums or `Literal` types, so the JSON schema only allows real codes or null.

**What I learned:** Free-text tool parameters invite values the code never expects. Constraining them in the schema is cheaper than handling every wrong value.

### Agents misjudging the customer's own import

**What happened:** The rule "ask the customer before undoing a change they made" depended on the RCA's `caused_by_customer_change` field. In a live run the agents set it to false although the change came from the customer's own import, so the fix could have been approved without asking the customer.

**Fix:** The workflow now also checks the change history in plain Python (`find_deactivating_change`). If the mapping was switched off by an IMPORT or USER change, confirmation is required whatever the agents said, and the override is noted in the evidence.

**What I learned:** A rule with safety consequences should not depend on a single field of LLM output when the same fact can be read from the data.

### The model dropping Pune DC from lists

**What happened:** The customer only mentioned Bengaluru DC, and in a live run the Log Agent listed only Bengaluru as affected, although the log showed Pune DC skipped as well. Pune would then never have been validated after the fix.

**Fix:** `summarize_product_skips` computes the latest status of the product at every warehouse in plain Python, and the workflow stores that result as its own evidence row. After the RCA, any currently skipped warehouse the model left out is added back with `added_by_check = true`.

**What I learned:** Models tend to anchor on what the customer reported. Complete lists should be computed and compared, not left to the model's summary.

## Project structure

```text
app/              simulated product: FastAPI routes, services, SQLModel models, logging, Pinecone access
simulations/      healthy seed data and Scenario 01
tools/            plain Python functions the agents call; read-only except remediation_tools.py
support_agents/   one file per agent: instructions, output model and run function, plus the SDK tool wrappers
workflow/         orchestrator, remediation, resolution, validation and recovery from interruptions
dashboard/        Streamlit app (UI only) and read-only view helpers
knowledge_base/   internal docs and seeded past incidents, indexed into Pinecone
scripts/          command-line entry points for setup and every demo step
tests/            pytest suite with fakes for the agents and Pinecone
```

## Setup

### What you need

- [uv](https://docs.astral.sh/uv/). It installs Python 3.12 from `.python-version` if you do not have it.
- An [Aiven](https://aiven.io/) MySQL 8 service.
- A [Pinecone](https://www.pinecone.io/) account (an API key is enough; the index is created by a script).
- An [OpenAI](https://platform.openai.com/) API key.

### Steps

1. Clone the repository and install the dependencies:
   ```bash
   uv sync
   ```
2. In the Aiven console, open your MySQL service, create a database called `supportops_lab` on the Databases tab, and download the CA certificate to `certs/ca.pem`.
3. Copy `.env.example` to `.env` and fill it in:

   | Setting | Value |
   |---|---|
   | `DATABASE_URL` | Aiven's Service URI with two changes: start it with `mysql+pymysql://` instead of `mysql://`, and remove `?ssl-mode=REQUIRED`. The database name at the end is `supportops_lab`. |
   | `DB_SSL_CA_PATH` | `certs/ca.pem` |
   | `TEST_DATABASE_URL` | Optional, for the real MySQL test. The same URL with a separate database such as `supportops_test`. |
   | `OPENAI_API_KEY` | Your OpenAI key |
   | `OPENAI_MODEL` | The model for every agent, `gpt-5.4-mini` in development |
   | `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` |
   | `PINECONE_API_KEY` | Your Pinecone key |
   | `PINECONE_INDEX_NAME` | `supportops-knowledge` |

   Agent runs are traced to the OpenAI dashboard. Set `OPENAI_AGENTS_DISABLE_TRACING=1` to turn that off.
4. Check the connection. It prints the MySQL version and the SSL cipher:
   ```bash
   uv run python -m scripts.check_db_connection
   ```
5. Create the tables:
   ```bash
   uv run python -m scripts.create_tables
   ```
6. Index the knowledge base into Pinecone. This creates a serverless index (AWS us-east-1, cosine) if it does not exist yet and rebuilds the `docs` namespace:
   ```bash
   uv run python -m scripts.index_knowledge
   ```

## Running the demo

### With the dashboard

```bash
uv run python -m streamlit run dashboard/streamlit_app.py
```

1. In the sidebar, click **Reset and run Scenario 01** and confirm. This drops and reloads every table in `supportops_lab`, empties the application log, clears the learned incidents in Pinecone and plays the scenario (about 10 seconds). Tick **Keep learned incidents** first to keep earlier resolutions searchable.
2. Select TKT-1001 and click **Investigate**. The agents run one after another, with live progress, in under a minute.
3. Open INC-1001 to see the triage, timeline, evidence, RCA, knowledge results and the proposed fix.
4. In the decision form, enter your name and a note, tick the customer confirmation and describe how the customer confirmed, then click **Approve**. The page shows the validation per warehouse and the customer reply.

While an action runs, every widget is disabled. If an action is interrupted anyway, the incident is left in a state that can be recovered. Incidents stuck for more than 15 minutes appear in the sidebar with a button to mark them failed or finish them.

### From the command line

```bash
uv run python -m simulations.scenario_01_supplier_inactive          # add --keep-learned-incidents to keep earlier resolutions
uv run python -m scripts.investigate_ticket --ticket TKT-1001
uv run python -m scripts.decide_action --incident INC-1001 --approve --by "Your Name" --note "Fix matches the RCA" --customer-confirmed --confirmation-note "Customer confirmed the change was unintended"
uv run python -m scripts.decide_action --incident INC-1001 --reject --by "Your Name" --note "Reason"
uv run python -m scripts.resolve_incident --incident INC-1001       # finishes an interrupted resolution or retries indexing
```

Other scripts: `scripts.reset_environment` resets the lab to healthy seed data without playing the scenario, `scripts.run_replenishment 101` runs replenishment for one customer (101, 102 or 103), and `scripts.try_agent log` runs one investigation agent (triage, log, database, configuration, deployment or knowledge) on TKT-1001 and prints its output.

The product also has an API. Start it and open http://127.0.0.1:8000/docs:

```bash
uv run uvicorn app.main:app --reload
```

### Cost

One full run of TKT-1001 (investigation, approval, reply and indexing) used 9 agent runs and 20 model requests: about 31,000 input tokens (6,000 of them cached), 3,500 output tokens and under 300 embedding tokens. At October 2026 prices for `gpt-5.4-mini` ($0.75 per million input tokens, $0.075 cached, $4.50 output) that is about **$0.035 per run**, almost all of it in the investigation. The numbers vary a little between runs because the agents choose their own tool calls. Embeddings for indexing the knowledge base cost a fraction of a cent. Aiven and Pinecone usage is small: one small database and fewer than 50 vectors.

## Testing

```bash
uv run pytest
```

The suite has 229 tests. They use in-memory SQLite, fake agents and a fake Pinecone index, so they need no credentials and cost nothing.

The end-to-end test in `tests/test_end_to_end.py` plays Scenario 01, investigates TKT-1001, approves the fix with the customer's confirmation and checks the result: incident and ticket RESOLVED, supplier 8001 active with its ADMIN audit row, validation passed at both warehouses, the reply stored, one vector in `resolved_incidents`, and the evidence rows in the expected order. The same flow runs in three variants:

| Variant | Database | Agents and Pinecone | When it runs |
|---|---|---|---|
| Default | In-memory SQLite | Fakes | Always |
| Real MySQL | The database in `TEST_DATABASE_URL` | Fakes | When `TEST_DATABASE_URL` is set |
| Live | In-memory SQLite | Real agents and real knowledge search; the resolved incident goes to a fake index | Only with `uv run pytest -m live` (about $0.035, output varies) |

The real MySQL variant exists because SQLite does not enforce foreign keys by default and handles JSON and dates differently. It rebuilds its database on every run, so it refuses to run if `TEST_DATABASE_URL` points at the same database as `DATABASE_URL` or if the database name does not end in `_test`. The live variant checks facts, not wording: the root cause is a configuration change, v2.4.0 is ruled out, both warehouses are affected, and validation passes.

Guards in `tests/conftest.py` apply to every test:

- Outside tests marked `live`, any call to the Agents SDK runner, the OpenAI client or the Pinecone client raises an error, so a test cannot reach a paid service by accident.
- `logs/application.log` is compared before and after the whole session, and the run fails if any test wrote to it. Tests write to a temporary log instead.

Line coverage of `app`, `tools`, `support_agents`, `workflow` and `dashboard` is 95%:

```bash
uv run pytest --cov=app --cov=tools --cov=support_agents --cov=workflow --cov=dashboard
```

Adding `scripts` and `simulations` brings it to 84%. The scripts are thin command-line wrappers and are tested through the functions they call.

## Known limitations

- **No login.** The approver is a plain name field in the dashboard, so anyone with access can approve a fix under any name.
- **One scenario.** Only Scenario 01 is built, and `reactivate_supplier_mapping` is the only fix that can be executed. Any other root cause ends in NEEDS_MANUAL_ACTION.
- **Simulated product.** The product is small and exists to produce realistic evidence. Its data, users and load are not realistic.
- **Sequential agents.** The investigation agents run one after another, so an investigation takes close to a minute.
- **Long actions run inside the Streamlit process.** The recovery checks cover interruptions, but a real system would run them in a background worker.

## Possible improvements

- Split the model setting into `OPENAI_MODEL_FAST` (triage, log, database, configuration, deployment, knowledge and communication agents) and `OPENAI_MODEL_REASONING` (RCA and remediation agents), each falling back to `OPENAI_MODEL`.
- More incident scenarios, for example a missing forecast for Nova Trucks (`FORECAST_MISSING`) or a disabled replenishment rule for Prime Equipment (`RULE_DISABLED`). Both would end in NEEDS_MANUAL_ACTION, because only supplier reactivation is automated.
- A Docker setup with a local MySQL option, so the project can run without an Aiven account.
- Sign-in for the dashboard, with the approver taken from the signed-in user.
- Run the independent investigation agents in parallel.
- Make mapping an alternative supplier an executable fix, with its own checks and validation.
- An evaluation set that runs the live flow over several scenarios and tracks whether the agents still reach the right root cause after prompt or model changes.
- Continuous integration that runs `uv run pytest` on every push. The default suite needs no secrets.

## License

MIT. See [LICENSE](LICENSE).
