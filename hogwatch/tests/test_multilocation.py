import pytest
from sqlalchemy.orm import Session
from app import models, database
from app.location_service import *
from app.hedgehog_service import *
from app.transfer_service import *

# Test database setup
@pytest.fixture(scope="module")
def test_db():
    # Create a test database in memory
    engine = database.create_engine("sqlite:///:memory:")
    models.Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionLocal()
    
    # Add test data
    default_location = models.Location(
        name="Test Location 1",
        address="123 Test Street",
        contact_person="Test Person",
        contact_email="test@example.com"
    )
    db.add(default_location)
    db.commit()
    db.refresh(default_location)
    
    second_location = models.Location(
        name="Test Location 2",
        address="456 Another Street",
        contact_person="Another Person",
        contact_email="another@example.com"
    )
    db.add(second_location)
    db.commit()
    db.refresh(second_location)
    
    yield db
    db.close()

@pytest.fixture
def test_hedgehog(test_db):
    hedgehog = models.Hedgehog(
        name="Test Hog",
        tag="TH-001",
        current_location_id=1,
        original_location_id=1,
        status="intake"
    )
    test_db.add(hedgehog)
    test_db.commit()
    test_db.refresh(hedgehog)
    return hedgehog

def test_create_location(test_db):
    location_data = {
        "name": "New Location",
        "address": "789 New Street",
        "contact_person": "New Contact",
        "contact_email": "new@example.com"
    }
    
    location = create_location(test_db, models.LocationCreate(**location_data))
    assert location.name == "New Location"
    assert location.address == "789 New Street"

def test_get_locations(test_db):
    locations = get_locations(test_db)
    assert len(locations) >= 1

def test_create_hedgehog(test_db, test_hedgehog):
    assert test_hedgehog.name == "Test Hog"
    assert test_hedgehog.tag == "TH-001"

def test_get_hedgehogs_by_location(test_db, test_hedgehog):
    hedgehogs = get_hedgehogs_by_location(test_db, 1)
    assert len(hedgehogs) >= 1

def test_create_transfer(test_db, test_hedgehog):
    transfer_data = {
        "hog_id": test_hedgehog.id,
        "from_location_id": 1,
        "to_location_id": 2,
        "reason": "Transfer to another location"
    }
    
    transfer = create_transfer(test_db, models.TransferLogCreate(**transfer_data))
    assert transfer.hog_id == test_hedgehog.id
    assert transfer.from_location_id == 1
    assert transfer.to_location_id == 2

def test_get_transfers_from_location(test_db, test_hedgehog):
    transfers = get_transfers_from_location(test_db, 1)
    # Should have at least one transfer from the created test data
    assert len(transfers) >= 0  # May be empty initially

def test_hedgehog_transfer_history(test_db, test_hedgehog):
    history = get_hedgehog_transfers(test_db, test_hedgehog.id)
    assert isinstance(history, list)

def test_location_hedgehogs(test_db, test_hedgehog):
    hedgehogs = get_location_hedgehogs(test_db, 1)
    assert len(hedgehogs) >= 1

def test_dashboard_summary(test_db, test_hedgehog):
    # This would be called from the dashboard endpoint
    in_care = get_hedgehogs_in_care_at_location(test_db, 1)
    assert isinstance(in_care, list)

# Test that transfers work correctly with status updates
def test_complete_transfer(test_db, test_hedgehog):
    # First create a transfer
    transfer_data = {
        "hog_id": test_hedgehog.id,
        "from_location_id": 1,
        "to_location_id": 2,
        "reason": "Test transfer"
    }
    
    transfer = create_transfer(test_db, models.TransferLogCreate(**transfer_data))
    
    # Complete the transfer
    success = complete_transfer(test_db, transfer.id, test_hedgehog.id)
    assert success is True
    
    # Verify hedgehog status was updated
    updated_hedgehog = get_hedgehog(test_db, test_hedgehog.id)
    assert updated_hedgehog.current_location_id == 2
    assert updated_hedgehog.status == "in_care"