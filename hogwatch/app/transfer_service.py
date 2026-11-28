from sqlalchemy.orm import Session
from . import models
from typing import List, Optional
from datetime import datetime

def get_transfers(db: Session, skip: int = 0, limit: int = 100) -> List[models.TransferLog]:
    return db.query(models.TransferLog).offset(skip).limit(limit).all()

def get_transfer(db: Session, transfer_id: int) -> Optional[models.TransferLog]:
    return db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()

def create_transfer(db: Session, transfer_data: dict) -> models.TransferLog:
    db_transfer = models.TransferLog(**transfer_data)
    db.add(db_transfer)
    db.commit()
    db.refresh(db_transfer)
    return db_transfer

def complete_transfer(db: Session, transfer_id: int, hedgehog_id: int) -> bool:
    # This is a simplified implementation - in reality you'd want more complex logic
    try:
        # Find the transfer and update it
        transfer = db.query(models.TransferLog).filter(models.TransferLog.id == transfer_id).first()
        if transfer:
            transfer.status = "completed"
            # Also update the hedgehog's current location
            hedgehog = db.query(models.Hedgehog).filter(models.Hedgehog.id == hedgehog_id).first()
            if hedgehog:
                hedgehog.current_location_id = transfer.to_location_id
            db.commit()
            return True
        return False
    except Exception as e:
        print(f"Error completing transfer: {e}")
        return False

def get_hedgehog_transfers(db: Session, hedgehog_id: int) -> List[models.TransferLog]:
    """Get all transfers for a specific hedgehog"""
    return db.query(models.TransferLog)\
        .filter(models.TransferLog.hog_id == hedgehog_id)\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()

def get_location_transfers(db: Session, location_id: int) -> List[models.TransferLog]:
    """Get all transfers for a specific location (either as from or to)"""
    return db.query(models.TransferLog)\
        .filter((models.TransferLog.from_location_id == location_id) | 
                (models.TransferLog.to_location_id == location_id))\
        .order_by(models.TransferLog.transfer_date.desc())\
        .all()