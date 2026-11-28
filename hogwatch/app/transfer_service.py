from sqlalchemy.orm import Session
from . import models, schemas
from typing import List, Optional
from datetime import datetime

def get_transfers(db: Session, skip: int = 0, limit: int = 100) -> List[models.TransferLog]:
    return db.query(models.TransferLog).offset(skip).limit(limit).all()

def get_transfer(db: Session, transfer_id: int) -> Optional[models.TransferLog]:
    return db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()

def create_transfer(db: Session, transfer: schemas.TransferLogCreate) -> models.TransferLog:
    db_transfer = models.TransferLog(**transfer.model_dump())
    db.add(db_transfer)
    db.commit()
    db.refresh(db_transfer)
    return db_transfer

def update_transfer(db: Session, transfer_id: int, transfer: schemas.TransferLogCreate) -> Optional[models.TransferLog]:
    db_transfer = db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()
    if db_transfer:
        for key, value in transfer.model_dump().items():
            setattr(db_transfer, key, value)
        db.commit()
        db.refresh(db_transfer)
    return db_transfer

def complete_transfer(db: Session, transfer_id: int, hedgehog_id: int) -> bool:
    """Complete a transfer by updating hedgehog status and creating the transfer record"""
    try:
        # Get the transfer record
        db_transfer = db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()
        if not db_transfer:
            return False
            
        # Update hedgehog's current location
        db_hedgehog = db.query(models.Hedgehog).filter(models.Hedgehog.id == hedgehog_id).first()
        if not db_hedgehog:
            return False
            
        # Update hedgehog status and location
        db_hedgehog.current_location_id = db_transfer.to_location_id
        db_hedgehog.status = "in_care"
        db_hedgehog.updated_at = datetime.utcnow()
        
        # Update transfer status
        db_transfer.status = "completed"
        db_transfer.transfer_date = datetime.utcnow()
        
        db.commit()
        return True
    except Exception as e:
        db.rollback()
        print(f"Error completing transfer: {e}")
        return False

def cancel_transfer(db: Session, transfer_id: int) -> bool:
    """Cancel a transfer"""
    try:
        db_transfer = db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()
        if db_transfer:
            db_transfer.status = "cancelled"
            db.commit()
            return True
        return False
    except Exception as e:
        db.rollback()
        print(f"Error cancelling transfer: {e}")
        return False

def get_hedgehog_transfers(db: Session, hedgehog_id: int) -> List[models.TransferLog]:
    """Get all transfers for a specific hedgehog"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.hog_id == hedgehog_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_location_transfers(db: Session, location_id: int) -> List[models.TransferLog]:
    """Get all transfers involving a specific location (either as from or to)"""
    return db.query(models.TransferLog)\
        .filter((models.TransferLog.from_location_id == location_id) | 
                (models.TransferLog.to_location_id == location_id))\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_transfers_from_location(db: Session, from_location_id: int) -> List[models.TransferLog]:
    """Get all transfers initiated from a specific location"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.from_location_id == from_location_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_transfers_to_location(db: Session, to_location_id: int) -> List[models.TransferLog]:
    """Get all transfers received by a specific location"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.to_location_id == to_location_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()