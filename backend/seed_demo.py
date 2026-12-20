"""
Pugai Illa Bhogi - seed DEMO pledges into the local store (backend/local_data.json) for the demo video.

Every record written here has "demo": true and street "DEMO DATA (seeded for video)", so it can never be
mistaken for a real pledge. Real (non-demo) pledges already in the file are kept as they are.
Re-running replaces the earlier demo records instead of adding to them.

    python backend/seed_demo.py           # seed the demo pledges
    python backend/seed_demo.py --clear   # remove all demo pledges again

Local store only: the deployed Lambda (DynamoDB) is never touched.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("LOCAL_MODE", "1")
sys.path.insert(0, os.path.join(HERE, "src"))
import app  # noqa: E402  (needs LOCAL_MODE first)

DEMO_PLEDGES = {  # area_id: households
    "meenambakkam": 300,
    "tirusulam": 200,
    "alandur": 300,
    "nanganallur": 250,
    "pallavaram": 300,
}
DEMO_STREET = "DEMO DATA (seeded for video)"


def seed(clear=False):
    unknown = set(DEMO_PLEDGES) - set(app.AREA_BY_ID)
    if unknown:
        raise SystemExit(f"unknown area ids: {sorted(unknown)}")

    def update(d):
        pledges = d.setdefault("pledges", [])
        totals = d.setdefault("area_pledged", {})
        # Take out earlier demo records and their counts, so re-running never double counts.
        for p in [p for p in pledges if p.get("demo")]:
            totals[p["area_id"]] = max(0, totals.get(p["area_id"], 0) - int(p.get("households", 0)))
        d["pledges"] = [p for p in pledges if not p.get("demo")]
        if not clear:
            now = int(time.time())
            for area_id, households in DEMO_PLEDGES.items():
                d["pledges"].append({"area_id": area_id, "street": DEMO_STREET,
                                     "households": households, "ts": now, "demo": True})
                totals[area_id] = totals.get(area_id, 0) + households
        d["area_pledged"] = {k: v for k, v in totals.items() if v > 0}
        return d["area_pledged"]

    totals = app._local_update(update)
    print(("Removed demo pledges." if clear else f"Seeded {len(DEMO_PLEDGES)} demo pledge records (demo: true).")
          + f"  File: {app.LOCAL_DATA_FILE}")
    for a in app.AREAS:
        if a["id"] in totals:
            print(f"  {a['name_en']:<14} {totals[a['id']]:>4} / {a['target']} households")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Seed labelled demo pledges into the local store")
    ap.add_argument("--clear", action="store_true", help="remove the demo pledges instead")
    seed(ap.parse_args().clear)
