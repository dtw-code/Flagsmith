"""Management API call for B1 spikes (fallback route). usage: mgmt.py METHOD path '<json>' fixture
Only paths under the throwaway experiment/flag are accepted; refuses Production markers."""
import json, os, sys, urllib.request, urllib.error
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(); KEY = os.environ["FLAGSMITH_API_KEY"]
m, path, body, out = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
assert "PHdJ" not in path and "119157" not in path, "Production refused"
import re; assert re.search(r"/experiments/(469|470|471)/", path) or "/features/303919/" in path, "only throwaway ids"
req = urllib.request.Request("https://api.flagsmith.com" + path, method=m, data=body.encode() if body != "-" else None,
    headers={"Authorization": f"Api-Key {KEY}", "Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=60) as r: code, txt = r.status, r.read().decode()
except urllib.error.HTTPError as e: code, txt = e.code, e.read().decode()
Path("fixtures/real", out + ".json").write_text(json.dumps({"status": code, "body": txt[:6000]}, indent=1), encoding="utf-8")
print(code, txt[:1500])
