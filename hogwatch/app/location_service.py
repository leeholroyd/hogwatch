from sqlalchemy.orm import Session
from .models import Location, Hedgehog, TransferLog
from typing import List, Optional

def get_locations(db: Session, skip: int = 0, limit: int = 100) -> List[Location]:
    return db.query(Location).offset(skip).limit(limit).all()

def get_location(db: Session, location_id: int) -> Optional[Location]:
    return db.query(Location).filter(Location.id == location_id).first()

def create_location(db: Session, location_data: Location) -> Location:
    db_location = Location(**location_data.__dict__)
    db.add(db_location)
    db.commit()
    db.refresh(db_location)
    return db_location

def update_location(db: Session, location_id: int, location_data: Location) -> Optional[Location]:
    db_location = db.query(Location).filter(Location.id == location_id).first()
    if db_location:
        for key, value in location_data.__dict__.items():
            setattr(db_location, key, value)
        db.commit()
        db.refresh(db_location)
    return db_location

def delete_location(db: Session, location_id: int) -> bool:
    db_location = db.query(Location).filter(Location.id == location_id).first()
    if db_location:
        db.delete(db_location)
        db.commit()
        return True
    return False

def get_active_locations(db: Session) -> List[Location]:
    return db.query(Location).filter(Location.is_active == True).all()

def get_location_hedgehogs(db: Session, location_id: int) -> List[Hedgehog]:
    return db.query(Hedgehog).filter(Hedgehog.current_location_id == location_id).all()

def get_location_transfer_history(db: Session, location_id: int) -> List[TransferLog]:
    """Get all hogs that were transferred out from this location"""
    return db.query(TransferLog)\
        .filter(TransferLog.from_location_id == location_id)\
        .order_by(TransferLog.transfer_date.desc())\
        .all()

def get_location_incoming_transfers(db: Session, location_id: int) -> List[TransferLog]:
    """Get all hogs that were transferred to this location"""
    return db.query(TransferLog)\
        .filter(TransferLog.to_location_id == location_id)\
        .order_by(TransferLog.transfer_date.desc())\
        .all()