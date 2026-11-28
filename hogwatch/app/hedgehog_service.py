from sqlalchemy.orm import Session
from . import models, schemas
from typing import List, Optional

def get_hedgehogs(db: Session, skip: int = 0, limit: int = 100) -> List[models.Hedgehog]:
    return db.query(models.Hedgehog).offset(skip).limit(limit).all()

def get_hedgehog(db: Session, hedgehog_id: int) -> Optional[models.Hedgehog]:
    return db.query(models.Hedgehog).filter(models.Hedgehog.id == hedgehog_id).first()

def get_hedgehogs_by_location(db: Session, location_id: int) -> List[models.Hedgehog]:
    return db.query(models.Hedgehog).filter(models.Hedgehog.current_location_id == location_id).all()

def create_hedgehog(db: Session, hedgehog: schemas.HedgehogCreate) -> models.Hedgehog:
    db_hedgehog = models.Hedgehog(**hedgehog.model_dump())
    db.add(db_hedgehog)
    db.commit()
    db.refresh(db_hedgehog)
    return db_hedgehog

def update_hedgehog(db: Session, hedgehog_id: int, hedgehog: schemas.HedgehogCreate) -> Optional[models.Hedgehog]:
    db_hedgehog = db.query(models.Hedgehog).filter(models.Hedgehog.id == hedgehog_id).first()
    if db_hedgehog:
        for key, value in hedgehog.model_dump().items():
            setattr(db_hedgehog, key, value)
        db.commit()
        db.refresh(db_hedgehog)
    return db_hedgehog

def delete_hedgehog(db: Session, hedgehog_id: int) -> bool:
    db_hedgehog = db.query(models.Hedgehog).filter(models.Hedgehog.id == hedgehog_id).first()
    if db_hedgehog:
        db.delete(db_hedgehog)
        db.commit()
        return True
    return False

def get_hedgehog_with_details(db: Session, hedgehog_id: int) -> Optional[models.Hedgehog]:
    """Get hedgehog with full details including location information"""
    return db.query(models.Hedgehog)\
        .join(models.Location, models.Hedgehog.current_location_id == models.Location.id)\
        .filter(models.Hedgehog.id == hedgehog_id)\
        .first()

def get_hedgehog_transfer_history(db: Session, hedgehog_id: int) -> List[models.TransferLog]:
    """Get complete transfer history for a specific hedgehog"""
    return db.query(models.TransferLog)\
        .filter((models.TransferLog.hog_id == hedgehog_id) | 
                (models.TransferLog.from_location_id == hedgehog_id))\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_hedgehogs_transferred_out(db: Session, location_id: int) -> List[models.Hedgehog]:
    """Get all hogs that have been transferred out from a specific location"""
    return db.query(models.Hedgehog)\
        .filter(models.Hedgehog.original_location_id == location_id)\
        .filter(models.Hedgehog.status == "transferred_out")\
        .all()

def get_hedgehogs_in_care_at_location(db: Session, location_id: int) -> List[models.Hedgehog]:
    """Get all hogs currently in care at a specific location"""
    return db.query(models.Hedgehog)\
        .filter(models.Hedgehog.current_location_id == location_id)\
        .filter(models.Hedgehog.status != "released")\
        .all()