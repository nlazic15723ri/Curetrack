import json
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI, Query
import paho.mqtt.client as mqtt
import psycopg2
from psycopg2.extras import RealDictCursor

MQTT_BROKER = "127.0.0.1"
MQTT_PORT = 1883
MQTT_TOPIC = "curetrack/+/sat"

DB_CONFIG = {
    "host": "127.0.0.1",
    "port": 5433,
    "dbname": "curetrack",
    "user": "ct_user",
    "password": "ct_password",
}

def get_db():
    return psycopg2.connect(**DB_CONFIG)

def on_connect(client, userdata, flags, reason_code, properties):
    print(f"MQTT povezan (kod={reason_code}), slušam: {MQTT_TOPIC}")
    client.subscribe(MQTT_TOPIC)

def on_message(client, userdata, msg):
    try:
        data = json.loads(msg.payload.decode("utf-8"))
        air = data.get("air") or {}
        s1 = data.get("s1") or {}
        s2 = data.get("s2") or {}
        s3 = data.get("s3") or {}

        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO measurements (
                        time, device_id, seq,
                        s1_avg, s1_maturity,
                        s2_avg, s2_maturity,
                        s3_avg, s3_maturity,
                        air_t, air_rh, fc, alarm, rssi, fw_version
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        data.get("ts"),
                        data.get("dev"),
                        data.get("seq"),
                        s1.get("avg"), s1.get("M"),
                        s2.get("avg"), s2.get("M"),
                        s3.get("avg"), s3.get("M"),
                        air.get("t"), air.get("rh"),
                        data.get("fc"),
                        data.get("alarm"),
                        data.get("rssi"),
                        data.get("fw"),
                    ),
                )
        print(f"Upisano u bazu: dev={data.get('dev')} seq={data.get('seq')} T1={s1.get('avg')}C")
    except Exception as e:
        print(f"Greška pri obradi poruke: {e}")

mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
mqtt_client.on_connect = on_connect
mqtt_client.on_message = on_message

@asynccontextmanager
async def lifespan(app: FastAPI):
    mqtt_client.connect(MQTT_BROKER, MQTT_PORT, 60)
    thread = threading.Thread(target=mqtt_client.loop_forever, daemon=True)
    thread.start()
    yield
    mqtt_client.disconnect()

app = FastAPI(title="CureTrack API", lifespan=lifespan)

@app.get("/api/latest")
def get_latest(device_id: str = "CT-07"):
    with get_db() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM measurements WHERE device_id = %s ORDER BY time DESC LIMIT 1",
                (device_id,),
            )
            row = cur.fetchone()
    return row or {"message": "Nema podataka za ovaj uređaj"}

@app.get("/api/history")
def get_history(device_id: str = "CT-07", limit: int = Query(50, ge=1, le=1000)):
    with get_db() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM measurements WHERE device_id = %s ORDER BY time DESC LIMIT %s",
                (device_id, limit),
            )
            rows = cur.fetchall()
    return rows

from fastapi.responses import FileResponse

@app.get("/")
def serve_dashboard():
    return FileResponse("index.html")

import csv
import io
from datetime import datetime
from fastapi.responses import StreamingResponse, HTMLResponse

@app.get("/api/export/csv")
def export_csv(device_id: str = "CT-07", limit: int = Query(500, ge=1, le=10000)):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT time, device_id, seq, s1_avg, s1_maturity,
                       s2_avg, s2_maturity, s3_avg, s3_maturity,
                       air_t, air_rh, fc, alarm, rssi, fw_version
                FROM measurements
                WHERE device_id = %s
                ORDER BY time ASC
                LIMIT %s
                """,
                (device_id, limit),
            )
            rows = cur.fetchall()
            cols = [desc[0] for desc in cur.description]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(cols)
    writer.writerows(rows)
    output.seek(0)

    filename = f"curetrack_{device_id}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )

@app.get("/report", response_class=HTMLResponse)
def generate_report(device_id: str = "CT-07", limit: int = Query(50, ge=1, le=500)):
    with get_db() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM measurements
                WHERE device_id = %s
                ORDER BY time DESC
                LIMIT %s
                """,
                (device_id, limit),
            )
            rows = cur.fetchall()

    if not rows:
        return HTMLResponse("<h2>Nema podataka za izveštaj.</h2>", status_code=404)

    latest = rows[0]
    target_fc = 17.5
    cur_fc = float(latest["fc"] or 0.0)
    pct = min(100, round((cur_fc / target_fc) * 100)) if target_fc > 0 else 0

    if pct >= 100:
        status_label, status_color = "Spreman", "#2E8A4E"
        ready_count = 1
        rec_text = f"Ploča P1: oplata sme da se skine, uređaj {device_id} prebaciti na sledeće betoniranje."
    elif pct >= 50:
        status_label, status_color = "Očvršćava", "#D9A300"
        ready_count = 0
        rec_text = f"Ploča P1: pratiti napredak očvršćavanja; trenutno {cur_fc:.1f} MPa ({pct}% cilja)."
    else:
        status_label, status_color = "Mlad beton", "#D46F17"
        ready_count = 0
        rec_text = f"Ploča P1: zaštititi površinu (folija, termo prekrivač) dok čvrstoća ne pređe 50% cilja."

    air_t = latest["air_t"]
    now_str = datetime.now().strftime("%d. %m. %Y. %H:%M")

    # Provera alarma iz poslednjih merenja
    alarm_rows = []
    for r in rows[:20]:
        if (r["s3_avg"] is not None and r["s3_avg"] < 5.0 and (r["fc"] or 0) < 5.0):
            alarm_rows.append((
                r["time"].strftime("%d.%m. u %H:%M"),
                "Ploča P1, 2. sprat",
                f"Rizik od smrzavanja: sonda {r['s3_avg']:.1f} °C, beton ispod 5 MPa",
                "nije potvrđen"
            ))
            break
    alarm_count = len(alarm_rows)
    if alarm_rows:
        alarms_html = "".join(
            f"<tr><td>{t}</td><td>{el}</td><td>{desc}</td><td style='color:#C2272D;font-weight:600;'>{st}</td></tr>"
            for t, el, desc, st in alarm_rows
        )
    else:
        alarms_html = "<tr><td colspan='4' style='color:#64707D;text-align:center;'>Nema alarma u poslednja 24 h.</td></tr>"

    air_note = f"Trenutna temperatura vazduha: {air_t} °C." if air_t is not None else ""

    html = f"""<!DOCTYPE html>
<html lang="sr">
<head>
  <meta charset="UTF-8">
  <title>CureTrack Dnevni izveštaj — {device_id}</title>
  <link href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600;700&family=Barlow+Semi+Condensed:wght@600;700&display=swap" rel="stylesheet">
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      font-family: 'Barlow', Arial, sans-serif;
      color: #1F2933;
      background: #F3F4F6;
      margin: 0;
      padding: 24px;
    }}
    .page {{
      background: #FFFFFF;
      max-width: 820px;
      margin: 0 auto;
      padding: 36px 40px;
      border-radius: 6px;
      box-shadow: 0 2px 10px rgba(0,0,0,0.06);
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      border-bottom: 1px solid #E2E6EA;
      padding-bottom: 16px;
      margin-bottom: 22px;
    }}
    .brand {{
      display: flex; align-items: center; gap: 8px;
      font-family: 'Barlow Semi Condensed', sans-serif;
      font-weight: 700; font-size: 1.15rem; margin-bottom: 6px;
    }}
    .brand-icon {{
      width: 20px; height: 20px; border-radius: 4px;
      border: 2px solid #D9A300;
      background: linear-gradient(to top, #D9A300 45%, transparent 45%);
    }}
    h1 {{
      font-family: 'Barlow Semi Condensed', sans-serif;
      font-size: 1.75rem; margin: 0 0 2px;
    }}
    .sub {{ color: #64707D; font-size: 0.9rem; }}
    .meta-right {{ text-align: right; font-size: 0.85rem; color: #64707D; line-height: 1.5; }}
    .meta-right strong {{ color: #1F2933; }}
    .kpis {{
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 26px;
    }}
    .kpi {{
      border: 1px solid #E2E6EA; border-radius: 8px; padding: 14px;
    }}
    .kpi .num {{
      font-family: 'Barlow Semi Condensed', sans-serif;
      font-size: 1.9rem; font-weight: 700; line-height: 1.1; margin-bottom: 4px;
    }}
    .kpi .lbl {{ font-size: 0.82rem; color: #64707D; }}
    h2 {{
      font-family: 'Barlow Semi Condensed', sans-serif;
      font-size: 1.15rem; margin: 22px 0 10px;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; margin-bottom: 20px; }}
    th {{
      text-align: left; padding: 9px 10px; border-bottom: 2px solid #1F2933;
      font-size: 0.8rem; color: #475569;
    }}
    td {{ padding: 11px 10px; border-bottom: 1px solid #E2E6EA; vertical-align: middle; }}
    .dot {{
      display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 6px;
    }}
    .bar {{
      background: #E5E7EB; height: 6px; border-radius: 99px; width: 90px; overflow: hidden; margin: 4px 0;
    }}
    .bar > div {{ height: 100%; background: {status_color}; width: {pct}%; }}
    ul {{ padding-left: 18px; font-size: 0.9rem; line-height: 1.6; }}
    .footer {{
      margin-top: 30px; padding-top: 12px; border-top: 1px solid #E2E6EA;
      display: flex; justify-content: space-between; font-size: 0.78rem; color: #64707D;
    }}
    .actions {{ max-width: 820px; margin: 0 auto 14px; display: flex; justify-content: space-between; }}
    .btn {{
      background: #1B2A3D; color: #fff; border: none; padding: 9px 16px;
      border-radius: 6px; cursor: pointer; text-decoration: none; font-size: 0.9rem;
    }}
    .btn-light {{ background: #fff; color: #1F2933; border: 1px solid #CBD5E1; }}
    @media print {{
      body {{ background: #fff; padding: 0; }}
      .page {{ box-shadow: none; padding: 0; max-width: 100%; }}
      .no-print {{ display: none; }}
    }}
  </style>
</head>
<body>
  <div class="actions no-print">
    <a class="btn btn-light" href="/prediction">← Nazad na Predikciju</a>
    <button class="btn" onclick="window.print()">Sačuvaj kao PDF / Štampaj</button>
  </div>

  <div class="page">
    <div class="header">
      <div>
        <div class="brand"><div class="brand-icon"></div>CureTrack</div>
        <h1>Dnevni izveštaj</h1>
        <div class="sub">Stambeni objekat, Blok 23, Novi Beograd</div>
      </div>
      <div class="meta-right">
        <strong>{now_str}</strong><br>
        uređaj: {device_id} (FW {latest['fw_version']})<br>
        poslato: Inženjeri Blok 23
      </div>
    </div>

    <div class="kpis">
      <div class="kpi"><div class="num">1</div><div class="lbl">aktivnih elemenata</div></div>
      <div class="kpi"><div class="num">{ready_count}</div><div class="lbl">spreman za skidanje oplate</div></div>
      <div class="kpi"><div class="num" style="color:#C2272D;">{alarm_count}</div><div class="lbl">alarm u poslednja 24 h</div></div>
      <div class="kpi"><div class="num">0</div><div class="lbl">uređaja bez veze</div></div>
    </div>

    <h2>Elementi</h2>
    <table>
      <thead>
        <tr>
          <th>Element</th>
          <th>Uređaj</th>
          <th>Status</th>
          <th>Čvrstoća (% cilja)</th>
          <th>Zrelost (M1)</th>
          <th>Alarmi 24 h</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td><strong>Ploča P1, 2. sprat</strong></td>
          <td>{device_id}</td>
          <td><span class="dot" style="background:{status_color};"></span>{status_label}</td>
          <td>
            <strong>{pct} %</strong>
            <div class="bar"><div></div></div>
            <span style="font-size:0.78rem;color:#64707D;">{cur_fc:.1f} MPa od {target_fc} MPa</span>
          </td>
          <td>{latest['s1_maturity']:.1f} °C·h</td>
          <td>{alarm_count if alarm_count else "—"}</td>
        </tr>
      </tbody>
    </table>

    <h2>Alarmi u poslednja 24 h</h2>
    <table>
      <thead>
        <tr><th>Vreme</th><th>Element</th><th>Opis</th><th>Status</th></tr>
      </thead>
      <tbody>{alarms_html}</tbody>
    </table>

    <h2>Preporuke za danas</h2>
    <ul>
      <li>{rec_text}</li>
      <li>{air_note} Proveriti najhladniju sondu (merodavnu) pre donošenja odluke o skidanju oplate.</li>
    </ul>

    <div class="footer">
      <div>Procene čvrstoće zasnovane su na metodi zrelosti (ASTM C1074) i krivoj za mešavinu C25/30.</div>
      <div>strana 1 od 1</div>
    </div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html)

import math
from datetime import timedelta

@app.get("/api/prediction")
def get_prediction(
    device_id: str = "CT-07",
    target_fc: float = Query(17.5, ge=5.0, le=80.0),
    t0: float = -10.0,
    fc_a: float = -41.7,
    fc_b: float = 17.75,
):
    with get_db() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT time, s1_avg, s2_avg, s3_avg, s1_maturity, s2_maturity, s3_maturity, fc
                FROM measurements
                WHERE device_id = %s
                ORDER BY time DESC
                LIMIT 60
                """,
                (device_id,),
            )
            rows = cur.fetchall()

    if not rows:
        return {"error": "Nema dovoljno podataka u bazi za predikciju."}

    latest = rows[0]
    current_m = min(
        latest["s1_maturity"] or 0.0,
        latest["s2_maturity"] or 0.0,
        latest["s3_maturity"] or 0.0,
    )
    current_fc = float(latest["fc"] or 0.0)

    temps = [r["s1_avg"] for r in rows if r["s1_avg"] is not None]
    avg_temp = sum(temps) / len(temps) if temps else 20.0
    rate_m_per_h = max(0.5, avg_temp - t0)

    target_m = 10 ** ((target_fc - fc_a) / fc_b)
    remaining_m = max(0.0, target_m - current_m)
    hours_left = remaining_m / rate_m_per_h
    eta = latest["time"] + timedelta(hours=hours_left)

    points = []
    steps = 8
    total_h = max(hours_left, 1.0)
    for i in range(steps + 1):
        dt_h = (total_h * i) / steps
        m_proj = current_m + rate_m_per_h * dt_h
        fc_proj = max(0.0, fc_a + fc_b * math.log10(m_proj)) if m_proj > 1.0 else 0.0
        points.append({
            "time": (latest["time"] + timedelta(hours=dt_h)).strftime("%d.%m %H:%M"),
            "m": round(m_proj, 1),
            "fc": round(min(fc_proj, target_fc * 1.05), 1),
        })

    progress = min(100.0, (current_fc / target_fc) * 100.0) if target_fc > 0 else 0.0

    return {
        "device_id": device_id,
        "current_fc": round(current_fc, 1),
        "target_fc": target_fc,
        "current_m": round(current_m, 1),
        "target_m": round(target_m, 1),
        "avg_temp": round(avg_temp, 2),
        "rate_m_per_h": round(rate_m_per_h, 2),
        "hours_left": round(hours_left, 1),
        "eta": eta.strftime("%d.%m.%Y. %H:%M"),
        "progress": round(progress, 1),
        "done": hours_left == 0,
        "projection": points,
    }

@app.get("/prediction")
def serve_prediction():
    return FileResponse("prediction.html")

@app.get("/reports")
def serve_reports():
    return FileResponse("reports.html")
