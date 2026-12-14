from pydantic import BaseModel, ConfigDict, model_validator
from typing import Optional, List, Literal

def _check_schema_version(v):
    if str(v).split(".")[0] != "1":
        raise ValueError("unsupported schema_version " + str(v) + " (this build speaks 1.x)")
    return v

class DeviceStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "1.0"
    device_id: str
    type: Literal["laptop", "phone"]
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
    connection: Literal["connected", "disconnected", "unauthorized", "unknown"]
    transport: Literal["adb", "tethering", "mock", "none"]
    last_seen_unix: int
    warnings: List[str] = []
    gpu_name: Optional[str] = None
    gpu_vram_total_gb: Optional[float] = None
    gpu_vram_free_gb: Optional[float] = None
    gpu_available: bool = False

    @model_validator(mode="after")
    def check_ram_and_sensors(self):
        _check_schema_version(self.schema_version)
        if self.usable_ram_gb > self.free_ram_gb:
            raise ValueError("usable_ram_gb cannot exceed free_ram_gb")
        if self.free_ram_gb > self.total_ram_gb:
            raise ValueError("free_ram_gb cannot exceed total_ram_gb")
        if self.total_ram_gb < 0 or self.free_ram_gb < 0 or self.usable_ram_gb < 0:
            raise ValueError("RAM values cannot be negative")
        if self.temperature_c is not None and not (-20 <= self.temperature_c <= 100):
            raise ValueError("temperature_c out of range -20 to 100")
        if self.battery_pct is not None and not (0 <= self.battery_pct <= 100):
            raise ValueError("battery_pct must be 0-100")
        if self.gpu_vram_free_gb is not None and self.gpu_vram_total_gb is not None and self.gpu_vram_free_gb > self.gpu_vram_total_gb:
            raise ValueError("gpu_vram_free_gb cannot exceed gpu_vram_total_gb")
        return self

class SplitAssignment(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device: Literal["laptop", "phone"]
    device_id: str
    layer_start: int
    layer_end: int
    layer_count: int
    est_ram_gb: float
    compute: Optional[Literal["gpu", "cpu", "phone"]] = None

class SplitPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "1.0"
    model_name: str
    model_path: str
    model_size_gb: float
    total_layers: int
    hidden_size: int
    fit: Literal["fits_laptop", "fits_split", "does_not_fit"]
    assignments: List[SplitAssignment]
    context_gb: float
    total_est_gb: float
    reason: str
    warnings: List[str] = []
    calibration: Optional[dict] = None
    created_at_unix: int

    @model_validator(mode="after")
    def check_layers(self):
        _check_schema_version(self.schema_version)
        if not self.assignments:
            raise ValueError("assignments cannot be empty")
        total = sum(a.layer_count for a in self.assignments)
        if total != self.total_layers:
            raise ValueError(f"assignments sum {total} != total_layers {self.total_layers}")
        expected_start = 0
        for a in self.assignments:
            if a.layer_start != expected_start:
                raise ValueError(f"layer gap/overlap at {a.layer_start}, expected {expected_start}")
            if a.layer_end - a.layer_start + 1 != a.layer_count:
                raise ValueError("layer_end - layer_start + 1 must equal layer_count")
            if a.est_ram_gb < 0:
                raise ValueError("est_ram_gb cannot be negative")
            expected_start = a.layer_end + 1
        est_sum = sum(a.est_ram_gb for a in self.assignments) + self.context_gb
        if abs(est_sum - self.total_est_gb) > 0.6:
            raise ValueError(f"total_est_gb {self.total_est_gb} != assignments + context {est_sum:.2f}")
        return self

class PerDeviceMetric(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device_id: str
    ram_used_gb: float
    ram_peak_gb: float
    temp_c: Optional[float] = None
    layer_count: int

class Metrics(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "1.0"
    run_id: str
    timestamp_unix: int
    model_name: str
    mode: Literal["laptop_only", "split", "mock"]
    tokens_per_sec: float
    time_to_first_token_ms: int
    total_tokens: int
    elapsed_ms: int
    link_latency_ms: Optional[float] = None
    link_type: Literal["adb", "tethering", "none", "mock"]
    per_device: List[PerDeviceMetric]
    status: Literal["running", "done", "failed", "down"]
    error: Optional[str] = None

    @model_validator(mode="after")
    def check_metrics(self):
        _check_schema_version(self.schema_version)
        if self.tokens_per_sec < 0:
            raise ValueError("tokens_per_sec cannot be negative")
        if self.total_tokens < 0 or self.elapsed_ms < 0:
            raise ValueError("total_tokens / elapsed_ms cannot be negative")
        if self.time_to_first_token_ms < -1:
            raise ValueError("time_to_first_token_ms must be -1 or >= 0")
        return self
