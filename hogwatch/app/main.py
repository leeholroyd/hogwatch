from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List
import os

# Import models and database directly
from .models import Base, engine, SessionLocal
from .location_service import get_locations, create_location, get_location_hedgehogs, get_location_transfer_history, get_location_incoming_transfers
from .hedgehog_service import get_hedgehogs, get_hedgehog, create_hedgehog, update_hedgehog, get_hedgehogs_by_location, get_hedgehogs_in_care_at_location
from .transfer_service import get_transfers, create_transfer, complete_transfer, get_hedgehog_transfers, get_location_transfers

app = FastAPI(title="Hogwatch", description="Hedgehog Rescue Management System")

# Initialize database
Base.metadata.create_all(bind=engine)

@app.get("/")
async def root():
    return {"message": "Welcome to Hogwatch - Hedgehog Rescue Management System"}

# Location endpoints
@app.get("/locations/", response_model=List[dict])
def read_locations(skip: int = 0, limit: int = 100, db: Session = Depends(SessionLocal)):
    locations = get_locations(db, skip=skip, limit=limit)
    return [location.__dict__ for location in locations]

@app.post("/locations/", response_model=dict)
def create_new_location(location_data: dict, db: Session = Depends(SessionLocal)):
    # Create a Location object from the data
    from .models import Location
    location = Location(**location_data)
    return create_location(db, location).__dict__

@app.get("/locations/{location_id}/hedgehogs/", response_model=List[dict])
def read_location_hedgehogs(location_id: int, db: Session = Depends(SessionLocal)):
    hedgehogs = get_location_hedgehogs(db, location_id)
    return [hog.__dict__ for hog in hedgehogs]

@app.get("/locations/{location_id}/transfer-history/", response_model=List[dict])
def read_location_transfer_history(location_id: int, db: Session = Depends(SessionLocal)):
    transfers = get_location_transfer_history(db, location_id)
    return [transfer.__dict__ for transfer in transfers]

@app.get("/locations/{location_id}/incoming-transfers/", response_model=List[dict])
def read_location_incoming_transfers(location_id: int, db: Session = Depends(SessionLocal)):
    transfers = get_location_incoming_transfers(db, location_id)
    return [transfer.__dict__ for transfer in transfers]

# Hedgehog endpoints
@app.get("/hedgehogs/", response_model=List[dict])
def read_hedgehogs(skip: int = 0, limit: int = 100, db: Session = Depends(SessionLocal)):
    hedgehogs = get_hedgehogs(db, skip=skip, limit=limit)
    return [hog.__dict__ for hog in hedgehogs]

@app.post("/hedgehogs/", response_model=dict)
def create_new_hedgehog(hedgehog_data: dict, db: Session = Depends(SessionLocal)):
    from .models import Hedgehog
    hedgehog = Hedgehog(**hedgehog_data)
    return create_hedgehog(db, hedgehog).__dict__

@app.get("/hedgehogs/{hedgehog_id}", response_model=dict)
def read_hedgehog(hedgehog_id: int, db: Session = Depends(SessionLocal)):
    db_hedgehog = get_hedgehog(db, hedgehog_id)
    if db_hedgehog is None:
        raise HTTPException(status_code=404, detail="Hedgehog not found")
    return db_hedgehog.__dict__

@app.put("/hedgehogs/{hedgehog_id}", response_model=dict)
def update_hedgehog_endpoint(hedgehog_id: int, hedgehog_data: dict, db: Session = Depends(SessionLocal)):
    from .models import Hedgehog
    hedgehog = Hedgehog(**hedgehog_data)
    db_hedgehog = update_hedgehog(db, hedgehog_id, hedgehog)
    if db_hedgehog is None:
        raise HTTPException(status_code=404, detail="Hedgehog not found")
    return db_hedgehog.__dict__

@app.get("/locations/{location_id}/hedgehogs/in-care/", response_model=List[dict])
def read_location_in_care_hedgehogs(location_id: int, db: Session = Depends(SessionLocal)):
    hedgehogs = get_hedgehogs_in_care_at_location(db, location_id)
    return [hog.__dict__ for hog in hedgehogs]

# Transfer endpoints
@app.get("/transfers/", response_model=List[dict])
def read_transfers(skip: int = 0, limit: int = 100, db: Session = Depends(SessionLocal)):
    transfers = get_transfers(db, skip=skip, limit=limit)
    return [transfer.__dict__ for transfer in transfers]

@app.post("/transfers/", response_model=dict)
def create_new_transfer(transfer_data: dict, db: Session = Depends(SessionLocal)):
    from .models import TransferLog
    transfer = TransferLog(**transfer_data)
    return create_transfer(db, transfer).__dict__

@app.post("/transfers/{transfer_id}/complete/", response_model=dict)
def complete_hedgehog_transfer(transfer_id: int, hedgehog_id: int, db: Session = Depends(SessionLocal)):
    success = complete_transfer(db, transfer_id, hedgehog_id)
    if not success:
        raise HTTPException(status_code=400, detail="Failed to complete transfer")
    # Return the completed transfer
    from .models import TransferLog
    transfer = get_transfers(db, skip=0, limit=100)[0]  # This is a simplified approach
    return transfer.__dict__

@app.get("/hedgehogs/{hedgehog_id}/transfers/", response_model=List[dict])
def read_hedgehog_transfers(hedgehog_id: int, db: Session = Depends(SessionLocal)):
    transfers = get_hedgehog_transfers(db, hedgehog_id)
    return [transfer.__dict__ for transfer in transfers]

@app.get("/locations/{location_id}/transfers/", response_model=List[dict])
def read_location_transfers(location_id: int, db: Session = Depends(SessionLocal)):
    transfers = get_location_transfers(db, location_id)
    return [transfer.__dict__ for transfer in transfers]

# Additional dashboard endpoints
@app.get("/dashboard/summary/")
async def get_dashboard_summary(location_id: int, db: Session = Depends(SessionLocal)):
    """Get summary data for a location's dashboard"""
    # Get hedgehogs in care at this location
    in_care_hedgehogs = get_hedgehogs_in_care_at_location(db, location_id)
    
    # Get transfer history from this location
    transfer_history = get_location_transfer_history(db, location_id)
    
    # Get incoming transfers to this location
    incoming_transfers = get_location_incoming_transfers(db, location_id)
    
    return {
        "location_id": location_id,
        "in_care_count": len(in_care_hedgehogs),
        "transferred_out_count": len(transfer_history),
        "incoming_transfers_count": len(incoming_transfers),
        "total_hedgehogs": len(in_care_hedgehogs) + len(transfer_history)
    }

# Health check endpoint
@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "hogwatch"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)