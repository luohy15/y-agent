from dataclasses import dataclass
from typing import Optional


@dataclass
class ModelUsageWindow:
    """One window row in the API payload shape (todo 4570, 5146).

    `provider` is the routing provider stored on the row; `model_vendor` is
    derived from `model` at read time. `source` is kept as a transitional
    alias of `provider` for the Bot module published before v68.
    """

    id: Optional[int]
    user_id: str
    usage_date: str
    usage_hour: Optional[int]
    provider: str
    backend: str
    basis: str
    model_vendor: str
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
    source: str

    def to_dict(self):
        return self.__dict__.copy()
