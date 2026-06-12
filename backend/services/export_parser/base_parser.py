from abc import ABC, abstractmethod
from typing import Any

class BaseExportParser(ABC):
    platform: str = "unknown"

    @abstractmethod
    def detect(self, path: str) -> bool:
        pass

    @abstractmethod
    def parse(self, path: str, user_id: str, emit=None) -> dict[str, Any]:
        pass

    @abstractmethod
    def aggregate(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        pass
