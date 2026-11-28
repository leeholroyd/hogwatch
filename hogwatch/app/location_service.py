from sqlalchemy.orm import Session
from . import models, schemas
from typing import List, Optional

def get_locations(db: Session, skip: int = 0, limit: int = 100) -> List[models.Location]:
    return db.query(models.Location).offset(skip).limit(limit).all()

def get_location(db: Session, location_id: int) -> Optional[models.Location]:
    return db.query(models.Location).filter(models.Location.id == location_id).first()

def create_location(db: Session, location: schemas.LocationCreate) -> models.Location:
    db_location = models.Location(**location.model_dump())
    db.add(db_location)
    db.commit()
    db.refresh(db_location)
    return db_location

def update_location(db: Session, location_id: int, location: schemas.LocationCreate) -> Optional[models.Location]:
    db_location = db.query(models.Location).filter(models.Location.id == location_id).first()
    if db_location:
        for key, value in location.model_dump().items():
            setattr(db_location, key, value)
        db.commit()
        db.refresh(db_location)
    return db_location

def delete_location(db: Session, location_id: int) -> bool:
    db_location = db.query(models.Location).filter(models.Location.id == location_id).first()
    if db_location:
        db.delete(db_location)
        db.commit()
        return True
    return False

def get_active_locations(db: Session) -> List[models.Location]:
    return db.query(models.Location).filter(models.Location.is_active == True).all()

def get_location_hedgehogs(db: Session, location_id: int) -> List[models.Hedgehog]:
    return db.query(models.Hedgehog).filter(models.Hedgehog.current_location_id == location_id).all()

def get_location_transfer_history(db: Session, location_id: int) -> List[models.TransferLog]:
    """Get all hogs that were transferred out from this location"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.from_location_id == location_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_location_incoming_transfers(db: Session, location_id: int) -> List[models.TransferLog]:
    """Get all hogs that were transferred to this location"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.to_location_id == location_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()