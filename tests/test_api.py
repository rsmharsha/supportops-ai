"""API tests against in-memory SQLite. get_session is overridden, so nothing here touches Aiven."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.api.dependencies import get_session
from app.main import app
from app.models.common import utc_now
from simulations.seed_data import seed_database


@pytest.fixture
def client():
    # TestClient calls the app from another thread, so SQLite must allow that and keep one shared connection.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, utc_now())

    def get_test_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_test_session
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_health_reports_database_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_returns_503_when_database_fails():
    # A file path inside a folder that does not exist makes SQLite fail on connect.
    broken_engine = create_engine("sqlite:///missing_folder/never_created.db")

    def get_broken_session():
        with Session(broken_engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_broken_session
    try:
        response = TestClient(app).get("/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "error"}


def test_inventory_lists_only_that_customers_rows(client):
    response = client.get("/customers/101/inventory")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 4
    assert {row["customer_id"] for row in rows} == {101}


def test_inventory_filters_by_product_and_warehouse(client):
    rows = client.get("/customers/101/inventory", params={"product_id": 501, "warehouse_id": 1}).json()
    assert [(row["product_id"], row["warehouse_id"], row["stock_qty"]) for row in rows] == [(501, 1, 20)]


def test_unknown_customer_returns_404(client):
    response = client.get("/customers/999/inventory")
    assert response.status_code == 404
    assert response.json()["detail"] == "Customer 999 not found"


def test_forecasts_default_to_the_current_month(client):
    rows = client.get("/customers/101/forecasts").json()
    scenario_row = next(row for row in rows if (row["product_id"], row["warehouse_id"]) == (501, 1))
    assert scenario_row["forecast_qty"] == 80
    assert scenario_row["forecast_period"] == utc_now().date().replace(day=1).isoformat()


def test_forecasts_for_a_month_without_data_are_empty(client):
    assert client.get("/customers/101/forecasts", params={"forecast_period": "2001-01-01"}).json() == []


def test_product_suppliers_show_active_flag(client):
    rows = client.get("/customers/101/products/501/suppliers").json()
    assert [(row["supplier_id"], row["is_active"]) for row in rows] == [(8001, True)]


def test_other_customers_product_returns_404(client):
    # Product 601 belongs to Nova Trucks, so Atlas must not see it.
    response = client.get("/customers/101/products/601/suppliers")
    assert response.status_code == 404


def test_replenishment_run_creates_recommendations(client):
    run_response = client.post("/customers/101/replenishment/runs")
    assert run_response.status_code == 200
    summary = run_response.json()
    assert (summary["generated"], summary["not_needed"], summary["skipped"]) == (2, 2, 0)
    assert len(summary["run_id"]) == 8

    rows = client.get("/customers/101/replenishment/recommendations", params={"product_id": 501}).json()
    assert [(row["warehouse_id"], row["supplier_id"], row["recommended_qty"]) for row in rows] == [(1, 8001, 70)]


def test_scoped_run_only_plans_the_requested_location(client):
    summary = client.post("/customers/101/replenishment/runs", json={"product_id": 501, "warehouse_id": 1}).json()
    assert (summary["generated"], summary["not_needed"], summary["skipped"]) == (1, 0, 0)


def test_run_with_zero_ids_is_rejected(client):
    # Swagger's old default body. It used to run silently and plan nothing.
    response = client.post("/customers/101/replenishment/runs", json={"product_id": 0, "warehouse_id": 0})
    assert response.status_code == 422


def test_empty_body_plans_the_whole_customer(client):
    summary = client.post("/customers/101/replenishment/runs", json={}).json()
    assert (summary["generated"], summary["not_needed"], summary["skipped"]) == (2, 2, 0)


def test_run_for_another_customers_product_returns_404(client):
    response = client.post("/customers/101/replenishment/runs", json={"product_id": 601})
    assert response.status_code == 404
    assert response.json()["detail"] == "Product 601 not found for customer 101"


def test_run_for_another_customers_warehouse_returns_404(client):
    response = client.post("/customers/101/replenishment/runs", json={"warehouse_id": 3})
    assert response.status_code == 404


def test_docs_example_body_is_empty():
    schema = TestClient(app).get("/openapi.json").json()
    assert schema["components"]["schemas"]["ReplenishmentRunRequest"]["examples"] == [{}]


def test_invalid_status_filter_is_rejected(client):
    response = client.get("/customers/101/replenishment/recommendations", params={"status": "DELETED"})
    assert response.status_code == 422
