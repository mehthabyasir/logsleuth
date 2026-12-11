import random
import requests

for _ in range(20):
    uid = random.choice([1, 2, 3])          # 3 doesn't exist, so it produces a 404
    try:
        r = requests.get(f"http://127.0.0.1:8000/users/{uid}", timeout=5)
        print(uid, r.status_code)
    except requests.RequestException as e:
        print(uid, "ERROR", e)
