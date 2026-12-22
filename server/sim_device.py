import json
import math
import random
import time
from datetime import datetime, timezone, timedelta
import paho.mqtt.client as mqtt

BROKER = "127.0.0.1"
PORT = 1883
DEVICE_ID = "CT-07"
TOPIC = f"curetrack/{DEVICE_ID}/sat"
SEND_PERIOD_S = 10
T0_C = -10.0
FC_A = -41.7
FC_B = 17.75
FW_VERSION = "0.4.0"

maturity = [0.0, 0.0, 0.0]
seq = 0

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.connect(BROKER, PORT, 60)
client.loop_start()

print(f"Simulacija pokrenuta -> {TOPIC} (svakih {SEND_PERIOD_S}s)")

try:
    while True:
        seq += 1
        now = datetime.now(timezone(timedelta(hours=1)))
        ts = now.strftime("%Y-%m-%dT%H:%M:%S+01:00")

        temps = [round(24.0 + random.uniform(-0.8, 1.2), 2) for _ in range(3)]
        for i in range(3):
            maturity[i] += max(0.0, temps[i] - T0_C) * SEND_PERIOD_S / 3600.0

        m_min = min(maturity)
        fc = max(0.0, FC_A + FC_B * math.log10(m_min)) if m_min > 1.0 else 0.0

        payload = {
            "dev": DEVICE_ID,
            "ts": ts,
            "seq": seq,
            "s1": {"min": temps[0], "max": temps[0], "avg": temps[0], "M": round(maturity[0], 2)},
            "s2": {"min": temps[1], "max": temps[1], "avg": temps[1], "M": round(maturity[1], 2)},
            "s3": {"min": temps[2], "max": temps[2], "avg": temps[2], "M": round(maturity[2], 2)},
            "air": {"t": round(22.0 + random.uniform(-0.5, 0.5), 1), "rh": random.randint(45, 55)},
            "fc": round(fc, 1),
            "alarm": None,
            "rssi": random.randint(-65, -45),
            "fw": FW_VERSION,
        }

        client.publish(TOPIC, json.dumps(payload), qos=1)
        print(f"[{seq}] Poslato: T1={temps[0]}C, M1={maturity[0]:.2f}, fc={fc:.1f}")
        time.sleep(SEND_PERIOD_S)
except KeyboardInterrupt:
    print("\nZaustavljeno.")
finally:
    client.loop_stop()
    client.disconnect()
