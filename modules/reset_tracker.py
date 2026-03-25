"""
Run this once to reset the chapter tracker and start fresh on Solo Leveling Ch.1
Usage: python reset_tracker.py
"""
import json, os

path = os.path.join("config", "chapter_tracker.json")
os.makedirs("config", exist_ok=True)

data = {"manhwa_index": 0, "per_manhwa": {}}
with open(path, "w") as f:
    json.dump(data, f, indent=2)

print("✅ Tracker reset — will start on Solo Leveling Ch.1")
print(f"   Saved to: {path}")
