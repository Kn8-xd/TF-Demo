from contracts.models import DeviceStatus
import time

def get_mock_devices():
    now = int(time.time())
    laptop = DeviceStatus(
        device_id="laptop",
        type="laptop",
        model="HP Victus",
        os="Windows 11",
        total_ram_gb=15.6,
        free_ram_gb=11.1,
        usable_ram_gb=9.6,
        cpu="i5-13420H",
        cpu_cores=12,
        connection="connected",
        transport="mock",
        last_seen_unix=now,
        warnings=[]
    )
    phone = DeviceStatus(
        device_id="RZ8N92ZKWHV",
        type="phone",
        model="SM-M515F",
        os="Android 12",
        total_ram_gb=8.0,
        free_ram_gb=4.57,
        usable_ram_gb=3.57,
        cpu="Snapdragon 730G",
        cpu_cores=6,
        temperature_c=32.0,
        battery_pct=85,
        charging=True,
        connection="connected",
        transport="mock",
        last_seen_unix=now,
        warnings=[]
    )
    return [laptop, phone]

if __name__ == "__main__":
    for d in get_mock_devices():
        print(d.device_id, d.free_ram_gb, "GB free, usable", d.usable_ram_gb)
    print("PASS: mock devices")

def get_mock_devices_chaos():
    devices = get_mock_devices()
    laptop, phone = devices
    laptop.free_ram_gb = 9.8
    laptop.usable_ram_gb = 8.3
    laptop.warnings = ["Browser using RAM - close tabs for max RAM"]
    phone.free_ram_gb = 3.9
    phone.usable_ram_gb = 2.9
    phone.temperature_c = 48.5
    phone.battery_pct = 72
    phone.warnings = ["Phone hot: 48.5C - throttling likely"]
    return [laptop, phone]

def get_mock_latency_ms():
    import random
    random.seed(42)
    return random.uniform(50, 150)

def get_mock_split_plan():
    from contracts.models import SplitPlan, SplitAssignment
    import time
    return SplitPlan(
        model_name="Qwen2.5-24B-Instruct-Q4_K_M.gguf",
        model_path="models/Qwen2.5-24B-Instruct-Q4_K_M.gguf",
        model_size_gb=14.0,
        total_layers=32,
        hidden_size=5120,
        fit="fits_split",
        assignments=[
            SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=9, layer_count=10, est_ram_gb=4.37, compute="gpu"),
            SplitAssignment(device="laptop", device_id="laptop", layer_start=10, layer_end=19, layer_count=10, est_ram_gb=4.38, compute="cpu"),
            SplitAssignment(device="phone", device_id="RZ8N92ZKWHV", layer_start=20, layer_end=31, layer_count=12, est_ram_gb=5.25, compute="phone"),
        ],
        context_gb=0.5,
        total_est_gb=14.5,
        reason="GPU 10 layers + CPU 10 layers + phone 12 layers, pooled",
        warnings=["Phone will throttle if temp > 45C"],
        created_at_unix=int(time.time()),
    )

def get_mock_metrics():
    from contracts.models import Metrics, PerDeviceMetric
    import time
    now = int(time.time())
    return Metrics(
        run_id="mock-001",
        timestamp_unix=now,
        model_name="Qwen2.5-24B-Instruct-Q4_K_M.gguf",
        mode="mock",
        tokens_per_sec=4.5,
        time_to_first_token_ms=5200,
        total_tokens=42,
        elapsed_ms=9333,
        link_latency_ms=113.9,
        link_type="mock",
        per_device=[
            PerDeviceMetric(device_id="laptop", ram_used_gb=8.75, ram_peak_gb=9.0, temp_c=None, layer_count=20),
            PerDeviceMetric(device_id="RZ8N92ZKWHV", ram_used_gb=5.25, ram_peak_gb=5.4, temp_c=32.0, layer_count=12),
        ],
        status="running",
        error=None,
    )

def mock_unplug():
    devices = get_mock_devices()
    laptop, phone = devices
    phone.connection = "disconnected"
    phone.transport = "none"
    phone.warnings = ["Phone unplugged - USB disconnected"]
    return [laptop, phone]

def mock_kill_phone():
    devices = get_mock_devices()
    laptop, phone = devices
    phone.connection = "disconnected"
    phone.transport = "none"
    phone.warnings = ["rpc-server stopped - heartbeat timeout"]
    return [laptop, phone]

def mock_overheat():
    devices = get_mock_devices_chaos()
    laptop, phone = devices
    phone.temperature_c = 52.0
    phone.warnings = ["Phone hot: 52.0C - over 50C max, stop phone share"]
    return [laptop, phone]
