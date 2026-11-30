from contracts.models import DeviceStatus
import time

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
    cpu_cores=8,
    temperature_c=32.0,
    battery_pct=85,
    charging=True,
    connection="connected",
    transport="mock",
    last_seen_unix=now,
    warnings=[]
)

print("laptop OK:", laptop.device_id, laptop.free_ram_gb, "GB free")
print("phone OK:", phone.device_id, phone.free_ram_gb, "GB free")
print("PASS: DeviceStatus validates")
