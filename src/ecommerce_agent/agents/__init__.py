"""Specialist agents for the e-commerce platform."""
from .analytics import AnalyticsAgent
from .catalog import CatalogAgent
from .customer import CustomerServiceAgent
from .inventory import InventoryAgent
from .marketing import MarketingAgent
from .order import OrderAgent

__all__ = [
    "CatalogAgent",
    "InventoryAgent",
    "OrderAgent",
    "CustomerServiceAgent",
    "MarketingAgent",
    "AnalyticsAgent",
]
