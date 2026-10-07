from app.models.configuration import ProductSupplier
from app.services.replenishment_service import calculate_recommended_qty
from app.services.supplier_service import choose_supplier


def make_link(supplier_id: int, is_active: bool = True, is_preferred: bool = False, lead_time_days: int = 7):
    return ProductSupplier(
        customer_id=101,
        product_id=501,
        supplier_id=supplier_id,
        is_active=is_active,
        is_preferred=is_preferred,
        lead_time_days=lead_time_days,
    )


def test_scenario_01_numbers_give_70():
    assert calculate_recommended_qty(forecast_qty=80, safety_stock_qty=10, stock_qty=20) == 70


def test_stock_exactly_at_target_needs_nothing():
    assert calculate_recommended_qty(forecast_qty=80, safety_stock_qty=10, stock_qty=90) == 0


def test_stock_above_target_never_goes_negative():
    assert calculate_recommended_qty(forecast_qty=60, safety_stock_qty=10, stock_qty=120) == 0


def test_zero_stock_orders_the_full_target():
    assert calculate_recommended_qty(forecast_qty=40, safety_stock_qty=5, stock_qty=0) == 45


def test_no_supplier_when_none_are_active():
    assert choose_supplier([make_link(8001, is_active=False)]) is None
    assert choose_supplier([]) is None


def test_preferred_supplier_wins_over_shorter_lead_time():
    chosen = choose_supplier([make_link(8002, is_preferred=True, lead_time_days=14), make_link(8003, lead_time_days=5)])
    assert chosen.supplier_id == 8002


def test_shortest_lead_time_wins_without_a_preferred_supplier():
    chosen = choose_supplier([make_link(8002, lead_time_days=14), make_link(8003, lead_time_days=5)])
    assert chosen.supplier_id == 8003


def test_inactive_preferred_supplier_is_ignored():
    chosen = choose_supplier([make_link(8002, is_active=False, is_preferred=True), make_link(8003)])
    assert chosen.supplier_id == 8003
