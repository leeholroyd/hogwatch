from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Boolean, Text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship

# This will be imported from database.py
Base = declarative_base()

# Location Model
class Location(Base):
    __tablename__ = "locations"
    
    id: int = Column(Integer, primary_key=True, index=True)
    name: str = Column(String(100), nullable=False, unique=True)
    address: str = Column(Text)
    contact_person: str = Column(String(100))
    contact_email: str = Column(String(100))
    is_active: bool = Column(Boolean, default=True)
    created_at: datetime = Column(DateTime, default=datetime.utcnow)
    updated_at: datetime = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<Location(id={self.id}, name='{self.name}')>"

# Hedgehog Model
class Hedgehog(Base):
    __tablename__ = "hedgehogs"
    
    id: int = Column(Integer, primary_key=True, index=True)
    name: str = Column(String(100), nullable=False)
    tag: str = Column(String(50), unique=True, index=True)
    current_location_id: int = Column(Integer, ForeignKey("locations.id"), nullable=False)
    original_location_id: int = Column(Integer, ForeignKey("locations.id"))
    status: str = Column(String(20), default="intake")  # intake, in_care, released, transferred_out
    weight: float = Column(Integer)  # in grams
    notes: str = Column(Text)
    created_at: datetime = Column(DateTime, default=datetime.utcnow)
    updated_at: datetime = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    current_location = relationship("Location", foreign_keys=[current_location_id])
    original_location = relationship("Location", foreign_keys=[original_location_id])

    def __repr__(self):
        return f"<Hedgehog(id={self.id}, name='{self.name}', status='{self.status}')>"

# Transfer Log Model
class TransferLog(Base):
    __tablename__ = "transfer_logs"
    
    id: int = Column(Integer, primary_key=True, index=True)
    hog_id: int = Column(Integer, ForeignKey("hedgehogs.id"), nullable=False)
    from_location_id: int = Column(Integer, ForeignKey("locations.id"), nullable=False)
    to_location_id: int = Column(Integer, ForeignKey("locations.id"), nullable=False)
    transfer_date: datetime = Column(DateTime, default=datetime.utcnow)
    reason: str = Column(Text)
    status: str = Column(String(20), default="completed")  # pending, completed, cancelled
    notes: str = Column(Text)
    
    # Relationships
    hog = relationship("Hedgehog")
    from_location = relationship("Location", foreign_keys=[from_location_id])
    to_location = relationship("Location", foreign_keys=[to_location_id])

    def __repr__(self):
        return f"<TransferLog(id={self.id}, hog_id={self.hog_id})>"

# User Model (enhanced for location access)
class User(Base):
    __tablename__ = "users"
    
    id: int = Column(Integer, primary_key=True, index=True)
    username: str = Column(String(50), unique=True, nullable=False)
    email: str = Column(String(100), unique=True)
    location_id: int = Column(Integer, ForeignKey("locations.id"))
    is_active: bool = Column(Boolean, default=True)
    created_at: datetime = Column(DateTime, default=datetime.utcnow)
    
    # Relationships
    location = relationship("Location")

    def __repr__(self):
        return f"<User(id={self.id}, username='{self.username}')>"

# Weight Entry Model (if not already exists)
class WeightEntry(Base):
    __tablename__ = "weight_entries"
    
    id: int = Column(Integer, primary_key=True, index=True)
    hog_id: int = Column(Integer, ForeignKey("hedgehogs.id"), nullable=False)
    weight: float = Column(Integer)  # in grams
    recorded_at: datetime = Column(DateTime, default=datetime.utcnow)
    notes: str = Column(Text)
    
    # Relationship
    hog = relationship("Hedgehog")

    def __repr__(self):
        return f"<WeightEntry(id={self.id}, hog_id={self.hog_id})>"

# Pydantic Models for API responses (these are already defined in your original code)
class LocationBase(BaseModel):
    name: str
    address: Optional[str] = None
    contact_person: Optional[str] = None
    contact_email: Optional[str] = None
    is_active: bool = True

class LocationCreate(LocationBase):
    pass

class Location(LocationBase):
    id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

class HedgehogBase(BaseModel):
    name: str
    tag: str
    current_location_id: int
    original_location_id: Optional[int] = None
    status: str = "intake"
    weight: Optional[float] = None
    notes: Optional[str] = None

class HedgehogCreate(HedgehogBase):
    pass

class Hedgehog(HedgehogBase):
    id: int
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True

class TransferLogBase(BaseModel):
    hog_id: int
    from_location_id: int
    to_location_id: int
    reason: Optional[str] = None
    status: str = "completed"
    notes: Optional[str] = None

class TransferLogCreate(TransferLogBase):
    pass

class TransferLog(TransferLogBase):
    id: int
    transfer_date: datetime
    
    class Config:
        from_attributes = True