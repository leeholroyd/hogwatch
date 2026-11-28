from fastapi import FastAPI, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from typing import List
import os

from . import models, database
from .location_service import get_locations, create_location, get_location_hedgehogs, get_location_transfer_history, get_location_incoming_transfers
from .hedgehog_service import get_hedgehogs, get_hedgehog, create_hedgehog, update_hedgehog, get_hedgehogs_by_location, get_hedgehogs_in_care_at_location
from .transfer_service import get_transfers, create_transfer, complete_transfer, get_hedgehog_transfers, get_location_transfers

app = FastAPI(title="Hogwatch", description="Hedgehog Rescue Management System")

# Initialize database
models.Base.metadata.create_all(bind=database.engine)

@app.get("/")
async def root():
    return {"message": "Welcome to Hogwatch - Hedgehog Rescue Management System"}

# Location endpoints
@app.get("/locations/", response_model=List[models.Location])
def read_locations(skip: int = 0, limit: int = 100, db: Session = Depends(database.get_db)):
    locations = get_locations(db, skip=skip, limit=limit)
    return locations

@app.post("/locations/", response_model=models.Location)
def create_new_location(location: models.LocationCreate, db: Session = Depends(database.get_db)):
    return create_location(db, location)

@app.get("/locations/{location_id}/hedgehogs/", response_model=List[models.Hedgehog])
def read_location_hedgehogs(location_id: int, db: Session = Depends(database.get_db)):
    return get_location_hedgehogs(db, location_id)

@app.get("/locations/{location_id}/transfer-history/", response_model=List[models.TransferLog])
def read_location_transfer_history(location_id: int, db: Session = Depends(database.get_db)):
    return get_location_transfer_history(db, location_id)

@app.get("/locations/{location_id}/incoming-transfers/", response_model=List[models.TransferLog])
def read_location_incoming_transfers(location_id: int, db: Session = Depends(database.get_db)):
    return get_location_incoming_transfers(db, location_id)

# Hedgehog endpoints
@app.get("/hedgehogs/", response_model=List[models.Hedgehog])
def read_hedgehogs(skip: int = 0, limit: int = 100, db: Session = Depends(database.get_db)):
    return get_hedgehogs(db, skip=skip, limit=limit)

@app.post("/hedgehogs/", response_model=models.Hedgehog)
def create_new_hedgehog(hedgehog: models.HedgehogCreate, db: Session = Depends(database.get_db)):
    return create_hedgehog(db, hedgehog)

@app.get("/hedgehogs/{hedgehog_id}", response_model=models.Hedgehog)
def read_hedgehog(hedgehog_id: int, db: Session = Depends(database.get_db)):
    db_hedgehog = get_hedgehog(db, hedgehog_id)
    if db_hedgehog is None:
        raise HTTPException(status_code=404, detail="Hedgehog not found")
    return db_hedgehog

@app.put("/hedgehogs/{hedgehog_id}", response_model=models.Hedgehog)
def update_hedgehog_endpoint(hedgehog_id: int, hedgehog: models.HedgehogCreate, db: Session = Depends(database.get_db)):
    db_hedgehog = update_hedgehog(db, hedgehog_id, hedgehog)
    if db_hedgehog is None:
        raise HTTPException(status_code=404, detail="Hedgehog not found")
    return db_hedgehog

@app.get("/locations/{location_id}/hedgehogs/in-care/", response_model=List[models.Hedgehog])
def read_location_in_care_hedgehogs(location_id: int, db: Session = Depends(database.get_db)):
    return get_hedgehogs_in_care_at_location(db, location_id)

# Transfer endpoints
@app.get("/transfers/", response_model=List[models.TransferLog])
def read_transfers(skip: int = 0, limit: int = 100, db: Session = Depends(database.get_db)):
    return get_transfers(db, skip=skip, limit=limit)

@app.post("/transfers/", response_model=models.TransferLog)
def create_new_transfer(transfer: models.TransferLogCreate, db: Session = Depends(database.get_db)):
    return create_transfer(db, transfer)

@app.post("/transfers/{transfer_id}/complete/", response_model=models.TransferLog)
def complete_hedgehog_transfer(transfer_id: int, hedgehog_id: int, db: Session = Depends(database.get_db)):
    success = complete_transfer(db, transfer_id, hedgehog_id)
    if not success:
        raise HTTPException(status_code=400, detail="Failed to complete transfer")
    return get_transfer(db, transfer_id)

@app.get("/hedgehogs/{hedgehog_id}/transfers/", response_model=List[models.TransferLog])
def read_hedgehog_transfers(hedgehog_id: int, db: Session = Depends(database.get_db)):
    return get_hedgehog_transfers(db, hedgehog_id)

@app.get("/locations/{location_id}/transfers/", response_model=List[models.TransferLog])
def read_location_transfers(location_id: int, db: Session = Depends(database.get_db)):
    return get_location_transfers(db, location_id)

# Additional dashboard endpoints
@app.get("/dashboard/summary/")
async def get_dashboard_summary(location_id: int, db: Session = Depends(database.get_db)):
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