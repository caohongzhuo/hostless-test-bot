import time
from datetime import datetime, timezone

print("Moore Hostless test bot started", flush=True)
count = 0
while True:
    count += 1
    print(f"heartbeat {count} {datetime.now(timezone.utc).isoformat()}", flush=True)
    time.sleep(60)
