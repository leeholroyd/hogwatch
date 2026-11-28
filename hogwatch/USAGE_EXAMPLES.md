# Hogwatch Multi-Location Usage Examples

This document provides examples of how to use the enhanced multi-location features in hogwatch.

## 1. Setting up Locations

### Create a new location:
```http
POST /locations/
Content-Type: application/json

{
    "name": "Rescue Center A",
    "address": "123 Main Street, City, State",
    "contact_person": "John Doe",
    "contact_email": "john@rescuecenter-a.org"
}
```

### Get all locations:
```http
GET /locations/
```

## 2. Managing Hedgehogs Across Locations

### Create a hedgehog at a specific location:
```http
POST /hedgehogs/
Content-Type: application/json

{
    "name": "Benny",
    "tag": "BH-001",
    "current_location_id": 1,
    "original_location_id": 1,
    "status": "intake"
}
```

### Get hedgehogs at a specific location:
```http
GET /locations/1/hedgehogs/
```

### Get hogs currently in care at a location:
```http
GET /locations/1/hedgehogs/in-care/
```

## 3. Transferring Hogs Between Locations

### Initiate a transfer:
```http
POST /transfers/
Content-Type: application/json

{
    "hog_id": 1,
    "from_location_id": 1,
    "to_location_id": 2,
    "reason": "Hog needs specialized care"
}
```

### Complete the transfer:
```http
POST /transfers/1/complete/?hedgehog_id=1
```

## 4. Viewing Transfer History

### Get transfer history for a location (what hogs were transferred out):
```http
GET /locations/1/transfer-history/
```

### Get incoming transfers to a location:
```http
GET /locations/2/incoming-transfers/
```

### Get complete transfer history for a hog:
```http
GET /hedgehogs/1/transfers/
```

## 5. Dashboard Views

### Get dashboard summary for a location:
```http
GET /dashboard/summary/?location_id=1
```

This will return:
```json
{
    "location_id": 1,
    "in_care_count": 15,
    "transferred_out_count": 3,
    "incoming_transfers_count": 2,
    "total_hedgehogs": 18
}
```

## 6. Access Control Examples

The system enforces that only the current location can modify a hedgehog's details:

```python
# In your application logic:
def can_modify_hog(current_location_id, hog):
    return current_location_id == hog.current_location_id

# This prevents a user from one location modifying a hog at another location
```

## 7. API Endpoints Summary

### Location Endpoints:
- `GET /locations/` - List all locations
- `POST /locations/` - Create new location
- `GET /locations/{location_id}/hedgehogs/` - Hogs at this location
- `GET /locations/{location_id}/transfer-history/` - Transfers from this location
- `GET /locations/{location_id}/incoming-transfers/` - Transfers to this location

### Hedgehog Endpoints:
- `GET /hedgehogs/` - List all hedgehogs
- `POST /hedgehogs/` - Create new hedgehog
- `GET /hedgehogs/{id}` - Get specific hedgehog
- `PUT /hedgehogs/{id}` - Update hedgehog details
- `GET /locations/{location_id}/hedgehogs/in-care/` - Hogs in care at location

### Transfer Endpoints:
- `GET /transfers/` - List all transfers
- `POST /transfers/` - Create new transfer
- `POST /transfers/{id}/complete/?hedgehog_id={id}` - Complete a transfer
- `GET /hedgehogs/{id}/transfers/` - Transfer history for a hedgehog

## 8. Database Schema Changes

The new schema includes:

1. **Location table** - Stores location information
2. **Hedgehog table** - Enhanced with `current_location_id` and `original_location_id`
3. **TransferLog table** - Tracks all transfers between locations
4. **User table** - Can be extended to support location-based access control

These changes provide the foundation for a robust multi-location rescue management system while maintaining backward compatibility with existing functionality.