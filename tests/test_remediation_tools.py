import pytest
from sqlmodel import select

from app.models.configuration import ChangeSource, ConfigurationChange
from tools.common import ToolError
from tools.remediation_tools import find_supplier_mapping, reactivate_supplier_mapping


def test_reactivating_writes_an_admin_audit_row(incident):
    session = incident.session

    result = reactivate_supplier_mapping(session, 101, 501, 8001, approved_by="Priya", incident_number="INC-1001")
    session.commit()

    assert result.changed is True
    assert find_supplier_mapping(session, 101, 501, 8001).is_active is True
    change = session.get(ConfigurationChange, result.change_id)
    assert (change.field_name, change.old_value, change.new_value) == ("is_active", "0", "1")
    assert change.change_source == ChangeSource.ADMIN
    assert change.changed_by == "Priya via SupportOps AI INC-1001"
    assert change.entity_id == result.product_supplier_id


def test_an_already_active_mapping_is_left_alone(incident):
    session = incident.session
    find_supplier_mapping(session, 101, 501, 8001).is_active = True
    session.commit()
    changes_before = len(session.exec(select(ConfigurationChange)).all())

    result = reactivate_supplier_mapping(session, 101, 501, 8001, approved_by="Priya", incident_number="INC-1001")

    assert (result.changed, result.change_id) == (False, None)
    assert result.message == "Mapping already active, no change made"
    assert len(session.exec(select(ConfigurationChange)).all()) == changes_before


def test_another_customers_product_is_refused_without_revealing_it(incident):
    with pytest.raises(ToolError) as error:
        reactivate_supplier_mapping(incident.session, 101, 601, 8001, approved_by="Priya", incident_number="INC-1001")
    assert str(error.value) == "Product 601 not found for customer 101"


def test_another_customers_supplier_is_refused(incident):
    with pytest.raises(ToolError, match="Supplier 8101 not found for customer 101"):
        reactivate_supplier_mapping(incident.session, 101, 501, 8101, approved_by="Priya", incident_number="INC-1001")


def test_an_unmapped_supplier_is_refused(incident):
    with pytest.raises(ToolError, match="Supplier 8002 is not mapped to product 501"):
        reactivate_supplier_mapping(incident.session, 101, 501, 8002, approved_by="Priya", incident_number="INC-1001")
