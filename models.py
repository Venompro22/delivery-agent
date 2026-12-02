"""Data models for the delivery agent."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional


class OrderStatus(str, Enum):
    """Lifecycle states of an order."""
    REQUESTED = "requested"   # placed by a customer, waiting for the shop to confirm
    PENDING = "pending"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


@dataclass
class Order:
    """A single delivery order."""
    customer_name: str
    lat: float
    lng: float
    phone: str = ""
    note: str = ""  # address details / instructions for the driver
    delivered_at: Optional[float] = None
    # Minutes spent at the customer (hand-off, payment)
    service_minutes: float = 5.0
    # Deliver-by promise as epoch seconds; None means no promise
    promised_by: Optional[float] = None
    status: OrderStatus = OrderStatus.PENDING
    driver_id: Optional[str] = None   # 👤 the driver account it's assigned to (None = nobody yet)
    rating: Optional[int] = None      # ⭐ customer rating 1-5 after delivery (None = not rated)
    proof: Optional[str] = None       # 📷 filename of the delivery photo (None = no photo)
    price: Optional[float] = None     # order total in yuan (None = not set)
    pay_method: str = ""              # "cash" / "wechat" / "alipay" once paid
    paid_at: Optional[float] = None   # when the money was received (None = unpaid)
    items: str = ""                   # JSON list of {id, name, unit, price, qty} (customer orders)
    trail: str = ""                   # JSON [[lat, lng], ...]: the driver's path for THIS order, saved on delivery
    route_rank: Optional[int] = None  # stop order the owner confirmed (GPS agent reroute); None = optimizer decides
    tickets: int = 0                  # 🎫 water tickets used for this order (tickets.py); its price is the rest
    tickets_ok: int = 0               # 1 = may use tickets on delivery: owner-made, or a guest request accepted "Yes"
    cancelled_at: Optional[float] = None  # when it became cancelled (store.save sets it); the daily report
    assigned_at: Optional[float] = None  # when driver_id last changed (store.save sets it); the "new" badge
    slot_day: str = ""                # delivery slot chosen by the customer: "2026-12-03" ("" = ASAP)
    slot_start: str = ""              # "14:00"
    slot_end: str = ""                # "17:00"
    created_at: float = field(default_factory=lambda: time.time())   # looked up per call, so tests can move the clock
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    # Filled in by the optimizer
    sequence: Optional[int] = None          # 1 = first stop
    eta_epoch: Optional[float] = None        # predicted delivery time
    leg_distance_km: Optional[float] = None  # distance from previous stop

    @property
    def is_open(self) -> bool:
        """True if the order still needs delivering."""
        return self.status == OrderStatus.PENDING

    def to_dict(self) -> dict:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Order":
        data = dict(data)
        data["status"] = OrderStatus(data.get("status", "pending"))
        # Drop computed fields; they are recalculated each run
        for key in ("sequence", "eta_epoch", "leg_distance_km"):
            data.pop(key, None)
        return cls(**data)


@dataclass
class Driver:
    """A driver and their starting location (shop / restaurant / current spot)."""
    name: str
    lat: float
    lng: float
    avg_speed_kmh: float = 22.0
