"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.patrol_route import PatrolRouteService
from app.services.water_sample import WaterSampleService
from app.services.bankline import BanklineService
from app.services.species import SpeciesService
from app.services.weather import WeatherService
from app.services.photo import PhotoService
from app.services.pollution import PollutionService
from app.services.device import DeviceService
from app.services.offline_sync import OfflineSyncService
from app.services.dispatch import DispatchService
from app.services.report import ReportService
from app.services.rectify import RectifyService
from app.services.season_report import SeasonReportService
from app.services.baseline import BaselineService
from app.services.warning import WarningService
from app.services.vehicle import VehicleService
from app.services.meeting import MeetingService
from app.services.marker import MarkerService
from app.services.sampling_packet import (
    SamplingDeliveryService,
    SamplingNoticeService,
    SamplingPacketService,
)

SERVICES: dict[str, BaseModuleService] = {
    "patrol_route": PatrolRouteService(),
    "water_sample": WaterSampleService(),
    "bankline": BanklineService(),
    "species": SpeciesService(),
    "weather": WeatherService(),
    "photo": PhotoService(),
    "pollution": PollutionService(),
    "device": DeviceService(),
    "offline_sync": OfflineSyncService(),
    "dispatch": DispatchService(),
    "report": ReportService(),
    "rectify": RectifyService(),
    "season_report": SeasonReportService(),
    "baseline": BaselineService(),
    "warning": WarningService(),
    "vehicle": VehicleService(),
    "meeting": MeetingService(),
    "marker": MarkerService(),
    "sampling_packet": SamplingPacketService(),
    "sampling_notice": SamplingNoticeService(),
    "sampling_delivery": SamplingDeliveryService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
