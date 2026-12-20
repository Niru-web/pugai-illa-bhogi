"""
Pugai Illa Bhogi - backend (single AWS Lambda behind an HTTP API).

Routes
  POST /scan     photo of an old item -> what it is, how dangerous it is to burn, what to do instead
  POST /pledge   a household pledges "we will not burn" for an area
                 {"area_id": "...", "street": "optional", "households": optional, default 1}
  GET  /areas    pledge counts per area
  GET  /smoke    Bhogi-morning smoke risk index for Chennai airport + "runway areas" ranking
                 ?date=YYYY-MM-DD  (past date = replay from weather archive, future = forecast)
"""
import base64
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
import uuid
from decimal import Decimal

import boto3
from botocore.exceptions import BotoCoreError, ClientError

REGION = os.environ.get("AWS_REGION", "ap-south-1")
MODEL_ID = os.environ.get("MODEL_ID", "apac.amazon.nova-lite-v1:0")
BEDROCK_REGION = os.environ.get("BEDROCK_REGION", REGION)
TABLE_NAME = os.environ.get("TABLE_NAME", "PugaiIllaBhogi")

# LOCAL_MODE=1: keep pledges and the scan counter in a local JSON file instead of DynamoDB.
# Bedrock is still called for real. Used by local_server.py; the deployed Lambda never sets it.
LOCAL_MODE = os.environ.get("LOCAL_MODE", "").lower() in ("1", "true", "yes", "on")
LOCAL_DATA_FILE = os.environ.get(
    "LOCAL_DATA_FILE",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "local_data.json"),
)
_local_lock = threading.Lock()
# OFF by default. If Bedrock refuses the call, /scan answers 503 "ai_unavailable" and shows no items.
# Only with LOCAL_MODE and DEMO_FALLBACK=1 would it return a fixed, clearly labelled sample instead.
DEMO_FALLBACK = LOCAL_MODE and os.environ.get("DEMO_FALLBACK", "0").lower() in ("1", "true", "yes", "on")

AI_UNAVAILABLE = {
    "en": "AI scan is not available yet (AWS account activation pending). Please try again later.",
    "ta": "AI ஸ்கேன் இன்னும் கிடைக்கவில்லை (AWS கணக்கு செயல்படுத்தல் நிலுவையில் உள்ளது). பிறகு மீண்டும் முயலுங்கள்.",
}

# Chennai International Airport (approx. runway centre)
AIRPORT = (12.9941, 80.1709)

with open(os.path.join(os.path.dirname(__file__), "areas.json"), encoding="utf-8") as f:
    AREAS = json.load(f)
AREA_BY_ID = {a["id"]: a for a in AREAS}

_bedrock = None
_table = None


def bedrock():
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)
    return _bedrock


def table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(TABLE_NAME)
    return _table


# --------------------------------------------------------------------------- local store
def _local_load():
    try:
        with open(LOCAL_DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"scans": 0, "area_pledged": {}, "pledges": []}


def _local_save(data):
    tmp = LOCAL_DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LOCAL_DATA_FILE)


def _local_update(fn):
    with _local_lock:
        data = _local_load()
        result = fn(data)
        _local_save(data)
        return result


# --------------------------------------------------------------------------- helpers
def resp(status, body):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False, default=_json_default),
    }


def _json_default(o):
    if isinstance(o, Decimal):
        return int(o) if o == int(o) else float(o)
    raise TypeError(str(type(o)))


def parse_body(event):
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    return json.loads(raw)


def haversine_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(d))


def bearing_deg(a, b):
    """Compass bearing from point a to point b."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    x = math.sin(lon2 - lon1) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


# --------------------------------------------------------------------------- /scan
CATEGORIES = {
    # category: (burn_risk, default action)
    "tyre_rubber": ("high", "gcc_pickup"),
    "plastic": ("high", "gcc_pickup"),
    "synthetic_cloth": ("high", "donate_or_pickup"),
    "mattress_foam": ("high", "gcc_pickup"),
    "e_waste": ("high", "ewaste_centre"),
    "painted_wood": ("high", "gcc_pickup"),
    "cotton_cloth": ("medium", "donate_or_pickup"),
    "paper_cardboard": ("medium", "recycle"),
    "dry_leaves_wood": ("low", "small_bonfire_ok"),
    "other": ("medium", "gcc_pickup"),
}

ACTION_TEXT = {
    "gcc_pickup": {
        "en": "Do not burn. Hand it to sanitation workers or book a free pickup: call 1913 / Namma Chennai app.",
        "ta": "எரிக்க வேண்டாம். தூய்மைப் பணியாளர்களிடம் கொடுங்கள் அல்லது 1913 / நம்ம சென்னை செயலியில் இலவசமாக எடுத்துச் செல்ல பதிவு செய்யுங்கள்.",
    },
    "donate_or_pickup": {
        "en": "If it is still wearable, donate it. If not, hand it to sanitation workers instead of burning.",
        "ta": "இன்னும் உடுத்தக்கூடியதாக இருந்தால் தானம் செய்யுங்கள். இல்லையெனில் எரிக்காமல் தூய்மைப் பணியாளர்களிடம் கொடுங்கள்.",
    },
    "ewaste_centre": {
        "en": "Never burn electronics. Give it to an e-waste collection point or the GCC pickup.",
        "ta": "மின்னணு பொருட்களை ஒருபோதும் எரிக்காதீர்கள். மின்-கழிவு சேகரிப்பு மையத்தில் கொடுங்கள்.",
    },
    "recycle": {
        "en": "Paper and cardboard can be sold to the scrap dealer or recycled.",
        "ta": "காகிதம், அட்டைப் பெட்டிகளை பழைய பேப்பர் கடையில் விற்கலாம் அல்லது மறுசுழற்சி செய்யலாம்.",
    },
    "small_bonfire_ok": {
        "en": "Dry leaves and untreated wood are the least harmful. Keep the bonfire small and symbolic.",
        "ta": "காய்ந்த இலைகள், சாயம் பூசாத மரக்கட்டைகள் குறைவான தீங்கு. போகி நெருப்பை சிறியதாக, அடையாளமாக மட்டும் வையுங்கள்.",
    },
}

SCAN_PROMPT = """You help Chennai households celebrate a smoke-free Bhogi festival.
Look at the photo of old household items people plan to burn on Bhogi.
Identify each distinct item (max 5). For each, choose ONE category from:
tyre_rubber, plastic, synthetic_cloth, mattress_foam, e_waste, painted_wood,
cotton_cloth, paper_cardboard, dry_leaves_wood, other.

Return ONLY valid JSON, no markdown, in this exact shape:
{"items":[{"name_en":"...","name_ta":"(Tamil script)","category":"...",
"why_en":"one short sentence on what burning it releases",
"why_ta":"same sentence in simple Tamil script"}],
"is_bhogi_item_photo": true}
If the photo does not show household items, return {"items":[],"is_bhogi_item_photo":false}."""


# Fixed sample in the same shape the model returns. Used only if LOCAL_MODE and DEMO_FALLBACK=1 (off by default);
# it goes through the same rule table below, so risk and action are still decided by our rules.
DEMO_SAMPLE = {
    "items": [
        {"name_en": "Old car tyre", "name_ta": "பழைய கார் டயர்", "category": "tyre_rubber",
         "why_en": "Burning rubber gives thick black smoke full of toxic chemicals and soot.",
         "why_ta": "ரப்பரை எரித்தால் நச்சு வேதிப்பொருட்களும் கரியும் நிறைந்த அடர்ந்த கரும்புகை வரும்."},
        {"name_en": "Broken plastic chair", "name_ta": "உடைந்த பிளாஸ்டிக் நாற்காலி", "category": "plastic",
         "why_en": "Burning plastic releases dioxins and fumes that harm lungs.",
         "why_ta": "பிளாஸ்டிக்கை எரித்தால் நுரையீரலைப் பாதிக்கும் டையாக்சின் நச்சுப் புகை வரும்."},
        {"name_en": "Old cotton saree", "name_ta": "பழைய பருத்திப் புடவை", "category": "cotton_cloth",
         "why_en": "Cotton burns with less poison, but still adds smoke on a misty morning.",
         "why_ta": "பருத்தி குறைவான நச்சுடன் எரியும், ஆனாலும் பனி காலையில் புகையைக் கூட்டும்."},
    ],
    "is_bhogi_item_photo": True,
}


def extract_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("model did not return JSON")
    return json.loads(text[start : end + 1])


def scan(body):
    img_b64 = body.get("image_base64", "")
    if "," in img_b64[:100]:  # strip data URL prefix
        img_b64 = img_b64.split(",", 1)[1]
    img_bytes = base64.b64decode(img_b64)
    if len(img_bytes) > 3_500_000:
        return resp(413, {"error": "Image too large, please send a smaller photo."})
    fmt = "png" if img_bytes[:4] == b"\x89PNG" else "jpeg"

    try:
        text = _bedrock_converse(img_bytes, fmt)
    except (ClientError, BotoCoreError) as e:  # Bedrock refused or unreachable (no access, no credentials, ...)
        print("bedrock unavailable:", repr(e))
        if DEMO_FALLBACK:
            return _scan_result(DEMO_SAMPLE, str(e))
        return resp(503, {"error": AI_UNAVAILABLE["en"], "error_code": "ai_unavailable",
                          "message_en": AI_UNAVAILABLE["en"], "message_ta": AI_UNAVAILABLE["ta"]})
    return _scan_result(extract_json(text))


def _bedrock_converse(img_bytes, fmt):
    out = bedrock().converse(
        modelId=MODEL_ID,
        messages=[{
            "role": "user",
            "content": [
                {"image": {"format": fmt, "source": {"bytes": img_bytes}}},
                {"text": SCAN_PROMPT},
            ],
        }],
        inferenceConfig={"maxTokens": 900, "temperature": 0.1},
    )
    return "".join(c.get("text", "") for c in out["output"]["message"]["content"])


def _scan_result(data, demo_reason=None):
    # Guardrail: burn risk and action come from OUR rules, not from the model.
    items = []
    for it in data.get("items", [])[:5]:
        cat = it.get("category") if it.get("category") in CATEGORIES else "other"
        risk, action = CATEGORIES[cat]
        items.append({
            "name_en": it.get("name_en", ""),
            "name_ta": it.get("name_ta", ""),
            "category": cat,
            "burn_risk": risk,
            "why_en": it.get("why_en", ""),
            "why_ta": it.get("why_ta", ""),
            "action": action,
            "action_en": ACTION_TEXT[action]["en"],
            "action_ta": ACTION_TEXT[action]["ta"],
        })

    if demo_reason is not None:  # sample answer: label it, and don't count it as a real scan
        return resp(200, {
            "items": items, "is_bhogi_item_photo": True,
            "demo_sample": True, "demo_reason": demo_reason,
            "note": "Bedrock was not reachable, so this is a fixed demo sample, not an analysis of your photo.",
        })

    # Anonymous count only. The photo itself is never stored.
    try:
        if LOCAL_MODE:
            _local_update(lambda d: d.__setitem__("scans", d.get("scans", 0) + 1))
        else:
            table().update_item(
                Key={"pk": "STATS", "sk": "SCANS"},
                UpdateExpression="ADD scans :one",
                ExpressionAttributeValues={":one": 1},
            )
    except Exception as e:  # stats must never break the scan
        print("stats error", e)

    return resp(200, {"items": items, "is_bhogi_item_photo": data.get("is_bhogi_item_photo", bool(items))})


# --------------------------------------------------------------------------- /pledge, /areas
def pledge(body):
    area_id = body.get("area_id")
    if area_id not in AREA_BY_ID:
        return resp(400, {"error": "unknown area"})
    # Optional; the web page sends none (one pledge = one household). Older clients may still send it.
    try:
        households = int(body.get("households") or 1)
    except (TypeError, ValueError):
        households = 1
    households = max(1, min(households, 200))
    street = str(body.get("street", ""))[:80]
    now = int(time.time())
    if LOCAL_MODE:
        def add(d):
            d.setdefault("pledges", []).append(
                {"area_id": area_id, "street": street, "households": households, "ts": now})
            ap = d.setdefault("area_pledged", {})
            ap[area_id] = ap.get(area_id, 0) + households
            return ap[area_id]
        return resp(200, {"ok": True, "area_id": area_id, "pledged": _local_update(add)})
    t = table()
    t.put_item(Item={
        "pk": f"PLEDGE#{area_id}",
        "sk": f"{now}#{uuid.uuid4().hex[:8]}",
        "street": street,
        "households": households,
        "ts": now,
    })
    r = t.update_item(
        Key={"pk": f"AREA#{area_id}", "sk": "STATS"},
        UpdateExpression="ADD pledged :h",
        ExpressionAttributeValues={":h": households},
        ReturnValues="UPDATED_NEW",
    )
    return resp(200, {"ok": True, "area_id": area_id, "pledged": r["Attributes"]["pledged"]})


def pledge_counts():
    if LOCAL_MODE:
        with _local_lock:
            return {k: int(v) for k, v in _local_load().get("area_pledged", {}).items()}
    keys = [{"pk": f"AREA#{a['id']}", "sk": "STATS"} for a in AREAS]
    got = {}
    res = boto3.resource("dynamodb").batch_get_item(RequestItems={TABLE_NAME: {"Keys": keys}})
    for item in res["Responses"].get(TABLE_NAME, []):
        got[item["pk"].split("#", 1)[1]] = int(item.get("pledged", 0))
    return got


def areas():
    counts = pledge_counts()
    out = []
    for a in AREAS:
        p = counts.get(a["id"], 0)
        out.append({**a, "pledged": p, "pledge_share": round(min(1.0, p / a["target"]), 3)})
    return resp(200, {"areas": out})


# --------------------------------------------------------------------------- /smoke
def fetch_morning_weather(date_str):
    """Average 05:00-08:00 IST wind and humidity at the airport for the given date."""
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 5.5 * 3600))
    base = (
        "https://archive-api.open-meteo.com/v1/archive"
        if date_str < today
        else "https://api.open-meteo.com/v1/forecast"
    )
    q = urllib.parse.urlencode({
        "latitude": AIRPORT[0],
        "longitude": AIRPORT[1],
        "hourly": "wind_speed_10m,wind_direction_10m,relative_humidity_2m",
        "wind_speed_unit": "ms",
        "timezone": "Asia/Kolkata",
        "start_date": date_str,
        "end_date": date_str,
    })
    with urllib.request.urlopen(f"{base}?{q}", timeout=10) as r:
        h = json.loads(r.read())["hourly"]
    idx = [i for i, t in enumerate(h["time"]) if t[11:13] in ("05", "06", "07", "08")]
    speeds = [h["wind_speed_10m"][i] for i in idx if h["wind_speed_10m"][i] is not None]
    rhs = [h["relative_humidity_2m"][i] for i in idx if h["relative_humidity_2m"][i] is not None]
    dirs = [h["wind_direction_10m"][i] for i in idx if h["wind_direction_10m"][i] is not None]
    if not speeds or not dirs:
        raise ValueError("no weather data for that date")
    # circular mean of wind direction
    sx = sum(math.sin(math.radians(d)) for d in dirs)
    cx = sum(math.cos(math.radians(d)) for d in dirs)
    mean_dir = (math.degrees(math.atan2(sx, cx)) + 360) % 360
    return {
        "source": "open-meteo-archive" if "archive" in base else "open-meteo-forecast",
        "wind_speed_ms": round(sum(speeds) / len(speeds), 2),
        "wind_from_deg": round(mean_dir),
        "humidity_pct": round(sum(rhs) / len(rhs)) if rhs else None,
    }


def smoke(params):
    date_str = (params or {}).get("date") or time.strftime("%Y-%m-%d", time.gmtime(time.time() + 5.5 * 3600))
    use_pledges = (params or {}).get("pledges", "on") != "off"
    w = fetch_morning_weather(date_str)
    counts = pledge_counts() if use_pledges else {}

    wind_to = (w["wind_from_deg"] + 180) % 360
    calm = 1.0 / (1.0 + w["wind_speed_ms"])  # weak wind = smoke stays low and lingers
    humid = 1.0 + max(0.0, ((w["humidity_pct"] or 70) - 70) / 30.0)  # humid dawn = smoke + mist

    rows, total = [], 0.0
    for a in AREAS:
        p_share = min(1.0, counts.get(a["id"], 0) / a["target"])
        dist = haversine_km((a["lat"], a["lon"]), AIRPORT)
        to_airport = bearing_deg((a["lat"], a["lon"]), AIRPORT)
        diff = abs((wind_to - to_airport + 180) % 360 - 180)
        alignment = max(0.0, math.cos(math.radians(diff)))  # 1 = wind carries smoke straight to runway
        if dist < 2.5:
            alignment = max(alignment, 0.6)  # right next to the runway, any direction matters
        c = (1.0 - p_share) * alignment * calm * humid * (a["target"] / 500.0) / max(dist, 1.0)
        total += c
        rows.append({
            "id": a["id"], "name_en": a["name_en"], "name_ta": a["name_ta"],
            "lat": a["lat"], "lon": a["lon"],
            "distance_km": round(dist, 1), "upwind_alignment": round(alignment, 2),
            "pledge_share": round(p_share, 2), "contribution": round(c, 4),
        })

    index = round(100 * (1 - math.exp(-2.2 * total)))
    level = "high" if index >= 60 else "moderate" if index >= 30 else "low"
    rows.sort(key=lambda r: r["contribution"], reverse=True)
    for r in rows:
        r["share_of_risk_pct"] = round(100 * r["contribution"] / total) if total else 0

    return resp(200, {
        "date": date_str,
        "weather": w,
        "risk_index": index,
        "level": level,
        "runway_areas": [r for r in rows if r["contribution"] > 0][:5],
        "areas": rows,
        "note": "Relative risk index for awareness, not an aviation forecast.",
    })


# --------------------------------------------------------------------------- router
def handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    try:
        if method == "POST" and path.endswith("/scan"):
            return scan(parse_body(event))
        if method == "POST" and path.endswith("/pledge"):
            return pledge(parse_body(event))
        if method == "GET" and path.endswith("/areas"):
            return areas()
        if method == "GET" and path.endswith("/smoke"):
            return smoke(event.get("queryStringParameters"))
        if method == "GET" and path.endswith("/health"):
            return resp(200, {"ok": True, "model": MODEL_ID, "local_mode": LOCAL_MODE})
        return resp(404, {"error": "not found"})
    except Exception as e:
        print("ERROR", repr(e))
        return resp(500, {"error": str(e)})
