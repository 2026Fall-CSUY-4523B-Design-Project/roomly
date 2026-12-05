"""Services: the control classes of SSDS §9.1. Business rules and transactions go here.

Each method opens one transaction, applies the use-case rule and returns a DTO; failures are
``roomly.service.errors`` exceptions, which the controller layer maps to 4xx responses.
"""

from dataclasses import dataclass

from roomly.db import Database
from roomly.service.account_service import AccountService
from roomly.service.admin_service import AdminService
from roomly.service.comparison_service import ComparisonService
from roomly.service.delivery_worker import DeliveryWorker
from roomly.service.group_service import GroupService
from roomly.service.ingestion_service import IngestionService
from roomly.service.listing_service import ListingService
from roomly.service.mailer import Mailer
from roomly.service.notification_service import NotificationService
from roomly.service.room_service import RoomService
from roomly.service.routing import CommuteEstimator, RoutingClient, RoutingSimulator
from roomly.service.search_service import SearchService
from roomly.service.sources import AdapterRegistry


@dataclass(frozen=True)
class Services:
    account: AccountService
    group: GroupService
    listing: ListingService
    admin: AdminService
    search: SearchService
    comparison: ComparisonService
    room: RoomService
    notification: NotificationService
    ingestion: IngestionService
    delivery: DeliveryWorker

    @classmethod
    def build(cls, db: Database, mailer: Mailer | None = None, routing: RoutingClient | None = None,
              adapters: AdapterRegistry | None = None) -> Services:
        commutes = CommuteEstimator(routing or RoutingSimulator())
        search = SearchService(db, commutes)
        return cls(
            account=AccountService(db, mailer),
            group=GroupService(db),
            listing=ListingService(db),
            admin=AdminService(db),
            search=search,
            comparison=ComparisonService(db, commutes),
            room=RoomService(db),
            notification=NotificationService(db),
            ingestion=IngestionService(db, adapters or AdapterRegistry()),
            delivery=DeliveryWorker(db, search, mailer),
        )
