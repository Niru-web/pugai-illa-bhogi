# 🔥 Pugai Illa Bhogi — புகை இல்லா போகி

**Let go of the old on Bhogi — without setting Chennai's sky on fire.**

## 🎥 Demo video: https://youtu.be/wjLVkPVw1D0

Built for **WeMakeDevs × AWS Winter Hacks 2026** (theme: winter and the festive season).

☁️ Target region: `ap-south-1 (Mumbai)`

## Current status (submission)

| Part | Status |
|---|---|
| App (Scan, Pledge, Smoke map, Tamil/English) | ✅ Working, runs in **local mode** (`python backend/local_server.py`) — shown in the demo video |
| Areas | ✅ 31 Chennai localities (`backend/src/areas.json`) |
| Pledge | ✅ Location-based: the browser picks your nearest area (within 15 km); a dropdown appears if location is off or you are far away. Only the area id (and an optional street) is stored |
| Smoke map | ✅ Replays the **real recorded Bhogi 2026 weather** (14 Jan 2026, Open-Meteo archive) |
| AWS deploy | ⏳ **SAM template is ready** (`backend/template.yaml`: API Gateway, Lambda, DynamoDB, Bedrock). Not deployed yet because my new AWS account's service activation is still pending (CloudFormation returns `OptInRequired`) |
| AI scan | ⏳ Code calls Amazon Bedrock (Nova Lite) for real. Until Bedrock is enabled on the account, **Scan shows an honest "AI scan is not available yet" message** in Tamil and English — no fake items |

No live URL yet; it will be added once the account is active and `sam deploy` + Amplify Hosting run.

---

## Judge this in 90 seconds

1. Run it locally (see *Run locally* below) or watch the demo video → **Scan** tab → upload a photo of an old tyre, plastic chair or clothes.
   Once Bedrock is active you get each item, how dangerous it is to burn, and what to do instead — in **Tamil or English**.
   Until then the page honestly says the AI scan is not available yet.
2. **Pledge** tab → "Take the pledge" → allow location. The page finds your nearest area and pledges for it
   (or shows an area list if location is off or you are far from Chennai).
3. **Smoke map** tab → date `2026-01-14` (Bhogi 2026) → **Calculate**.
   This replays the real recorded wind of Bhogi morning and shows which areas' smoke drifts onto the runway.
   *Count pledges* on/off compares the risk with and without the real pledges made on the site
   (pledges start at zero, so the two match until people in runway areas pledge).

---

## The problem

Every January, on **Bhogi** (the first day of Pongal), Chennai households burn old belongings at dawn
— *"pazhaiyana kazhidhalum, puthiyana puguthalum"*. Today those "old things" are often **tyres, plastic, foam and synthetic cloth**.

- The smoke grounds flights at Chennai airport almost every year. 118 flights were affected in 2018;
  on Bhogi 2026 (14 Jan), 8 flights were cancelled and 10 delayed.
- Visibility in the city dropped to about 300 m at 7 am on Bhogi 2026, mainly from burnt household items including plastic.
- The government already runs a **"Pugai Illa Bhogi"** campaign and asks people to hand old items
  to sanitation workers or book a pickup (1913 / Namma Chennai app). What is missing is help **at the moment of decision**:
  *"Is this thing in my hand safe to burn? If not, where does it go? And does my street's choice actually matter?"*

## What it does

| | Feature | How |
|---|---|---|
| 📷 | **AI item check** | Photo → Amazon Bedrock (vision model) names each item; **our own rule table** (not the model) decides burn risk and action. The model cannot call a tyre "safe". |
| 🗣️ | **Tamil first** | Every answer in Tamil and English. |
| 🤝 | **One-tap pledges** | One pledge per browser = one household. The browser finds the nearest area itself (haversine over `areas.json`, within 15 km); counts are live in DynamoDB and shown against each area's *estimated households*. |
| ✈️ | **Runway areas first** | Uses Bhogi-morning wind (Open-Meteo forecast, or archive for replay) to rank which areas' smoke is carried onto the runway — so pickups and awareness go there first. |
| 🔒 | **Privacy** | Photos are sent to Bedrock and never stored; only an anonymous scan count is kept. For pledges, your location never leaves the browser: only the nearest area (and the street, if you type one) is stored. |

It does **not** replace the Corporation's service — it points people to it (1913 / Namma Chennai).

## Architecture

```
Browser (Amplify Hosting, Tamil/English, Leaflet map)
   │  HTTPS
   ▼
Amazon API Gateway (HTTP API)
   ▼
AWS Lambda (Python 3.12, arm64)
   ├── Amazon Bedrock (Converse API, image + text) ── item recognition
   ├── Amazon DynamoDB ── pledges per area, scan counter
   └── Open-Meteo API ── Bhogi-morning wind and humidity (forecast or archive)
```

AWS services used: **Amplify Hosting, API Gateway, Lambda, Bedrock, DynamoDB, CloudFormation (SAM)** — all in `ap-south-1`.

### Smoke risk index (how it works)

For each area: `contribution = (1 − pledge share) × upwind alignment × calm-wind factor × humidity factor × estimated households ÷ distance to runway`.
*Upwind alignment* is how directly the wind blows from that area to the airport. *Pledge share* = real pledges ÷ estimated households.
The total is mapped to 0–100. It is a **relative awareness index, not an aviation forecast**.

### What is real and what is an estimate

| Real | Estimate / assumption |
|---|---|
| **Weather:** recorded Open-Meteo data for past dates (forecast for upcoming dates), 5–8 am IST at the airport | **Estimated households** per area (`target` in `areas.json`): our rough estimates, **not official counts** |
| **Your location:** read live in your browser to pick the nearest area (never sent or stored) | Area centre points and the runway centre are approximate |
| **Pledges:** every number is a real pledge made on the site; they start at zero, nothing is seeded | The smoke risk index formula and its weights are our own model |
| **Scan:** a real Amazon Bedrock analysis of your photo. If the AI is not available, the page says so and shows no items | Flight and visibility figures above come from news reports |

## Run it yourself

```bash
# 1. Backend (needs AWS SAM CLI + credentials for ap-south-1)
cd backend
sam build
sam deploy --stack-name pugai-illa-bhogi --region ap-south-1 \
  --resolve-s3 --capabilities CAPABILITY_IAM --no-confirm-changeset
# copy the ApiUrl output

# 2. Frontend
# put ApiUrl into frontend/index.html → const API_BASE_DEPLOYED = "..."
# Amplify console → Create app → Deploy without Git → upload a zip of the frontend/ folder
```

### Run locally (no Lambda / DynamoDB needed)

The same `app.handler` runs on your machine behind a tiny standard-library server.
Pledges and the scan counter go to `backend/local_data.json` (git-ignored) instead of DynamoDB;
the weather comes from Open-Meteo and the photo check still calls **Amazon Bedrock for real**
using your AWS CLI credentials (`aws login`, region `ap-south-1`).

```bash
pip install boto3 "botocore[crt]"   # botocore[crt] is needed for `aws login` credentials
python backend/local_server.py      # → http://localhost:8000
```

Open http://localhost:8000: the page detects that `API_BASE` is still `REPLACE_ME` and talks to the local server.
Optional: `MODEL_ID=<bedrock model or inference profile> python backend/local_server.py`, `--port 9000`.
`LOCAL_MODE` is set only by `local_server.py`; the deployed Lambda keeps using DynamoDB.

If Bedrock refuses the call (for example, while a new AWS account is still being activated), **Scan** shows
"AI scan is not available yet (AWS account activation pending). Please try again later." in Tamil and English,
and no items. Nothing is made up.

Bedrock model: set `ModelId` to any model or inference profile in your region that accepts images
(default `apac.amazon.nova-lite-v1:0`). Enable it under **Bedrock → Model access** first.

## Built with AI tools

Planning, research and parts of the code were done with help from **Claude (Anthropic)**. All code was reviewed, deployed and tested by me.

## Limits & next steps

- Area list is 31 localities around Chennai, weighted towards the airport surroundings and south Chennai
  (Pallavaram–Tambaram–Guduvanchery, OMR, Porur–Ambattur); next step is all GCC and Tambaram Corporation wards.
- The smoke index ignores smoke from outside the listed areas and morning fog itself.
- "One pledge per browser" is a soft limit (a `localStorage` flag), not identity checking: clearing site data allows another pledge.
- Next: WhatsApp channel, and sharing the "runway areas" list with ward officers the day before Bhogi.
- Built Chennai-first. The engine is city-agnostic: swap `areas.json` and the `AIRPORT` coordinates in `app.py` to run it for Hyderabad or Vijayawada (Bhogi), or other cities with bonfire festivals.

## Credits

- Weather data: [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0)
- Map: [Leaflet](https://leafletjs.com/) (BSD-2-Clause) and © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors
- Bhogi facts: news reports by DT Next, The Statesman and others

---

*Made in Chennai by Niranjana Rajendiran — Winter Hacks 2026.*
