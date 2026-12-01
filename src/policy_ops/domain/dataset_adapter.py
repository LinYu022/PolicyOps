from sqlite3 import Connection
from typing import Protocol


class DatasetAdapter(Protocol):
    def initialize(self, db: Connection) -> None:
        """Create dataset tables using execute/executemany in the caller's transaction."""
        ...
