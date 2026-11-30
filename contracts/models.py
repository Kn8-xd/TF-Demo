from pydantic import BaseModel
from typing import Optional, List

class DeviceStatus(BaseModel):
    schema_version: str = "1.0"
    device_id: str
    type: str
    model: str
    os: str
    total_ram_gb: float
    free_ram_gb: float
    usable_ram_gb: float
    cpu: str
    cpu_cores: int
    temperature_c: Optional[float] = None
    battery_pct: Optional[int] = None
    charging: Optional[bool] = None
    connection: str
    transport: str
    last_seen_unix: int
    warnings: List[str] = []

class SplitAssignment(BaseModel):
    device: str
    device_id: str
    layer_start: int
    layer_end: int
    layer_count: int
    est_ram_gb: float

class SplitPlan(BaseModel):
    schema_version: str = "1.0"
    model_name: str
    model_path: str
    model_size_gb: float
    total_layers: int
    hidden_size: int
    fit: str
    assignments: List[SplitAssignment]
    context_gb: float
    total_est_gb: float
    reason: str
    warnings: List[str] = []
    calibration: Optional[dict] = None
    created_at_unix: int

class PerDeviceMetric(BaseModel):
    device_id: str
    ram_used_gb: float
    ram_peak_gb: float
    temp_c: Optional[float] = None
    layer_count: int

class Metrics(BaseModel):
    schema_version: str = "1.0"
    run_id: str
    timestamp_unix: int
    model_name: str
    mode: str
    tokens_per_sec: float
    time_to_first_token_ms: int
    total_tokens: int
    elapsed_ms: int
    link_latency_ms: Optional[float] = None
    link_type: str
    per_device: List[PerDeviceMetric]
    status: str
    error: Optional[str] = None
