from dataclasses import dataclass
from typing import Optional


@dataclass
class ModelUsageWindow:
    """One window row in the legacy API payload shape.

    The storage row is provider-neutral; this DTO keeps the exact keys the Bot
    Usage UI already reads (`usage_date`, `usage_hour`, computed `all_tokens`).
    """

    id: Optional[int]
    user_id: str
    usage_date: str
    usage_hour: Optional[int]
    source: str
    basis: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_create_tokens: int
    cache_read_tokens: int
    all_tokens: int
    requests: int
    duration_ms: Optional[float]
    throughput_tps: Optional[float]
    cost: float
    cost_basis: str
    synced_at: str

    def to_dict(self):
        return self.__dict__.copy()
