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
        cpu_cores=8,
        gpu_name="NVIDIA GeForce RTX 4050 Laptop GPU",
        gpu_vram_total_gb=6.0,
        gpu_vram_free_gb=5.78,
        gpu_available=True,
        connection="connected",
        transport="mock",
        last_seen_unix=now,
        warnings=[]
    )
    phone = DeviceStatus(
        device_id="MOCKPHONE01",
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
