# -*- coding: utf-8 -*-
"""
vteq_client.py - خادم مصغّر في الذاكرة لحاسوب خط الفحص (VTEQ TestWin 3.40).
- يرد تلقائياً على بث UDP Auto-Discovery من MesuresApp ليعلن عن عنوانه ومنفذه.
- يستقبل بيانات السيارة عبر HTTP POST (/sync) ويحقنها محلياً في database_V15.dat.
"""
from __future__ import annotations

import configparser
import json
import os
import socket
import sqlite3
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CFG_PATH = os.path.join(APP_DIR, "vteq_config.ini")
LOG_PATH = os.path.join(APP_DIR, "vteq_client_log.txt")


def ensure_default_config() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    if not os.path.isfile(CFG_PATH):
        cfg["VTEQ"] = {
            "host": "0.0.0.0",
            "port": "8765",
            "line_id": "01",
            "token": "VTEQ_SYNC_2026",
            "db_path": r"C:\TestWin3.40\Data\database_V15.dat",
        }
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                cfg.write(f)
        except OSError:
            pass
    else:
        cfg.read(CFG_PATH, encoding="utf-8")
    return cfg


CFG = ensure_default_config()
LISTEN_HOST  = CFG.get("VTEQ", "host", fallback="0.0.0.0").strip()
LISTEN_PORT  = CFG.getint("VTEQ", "port", fallback=8765)
LINE_ID      = CFG.get("VTEQ", "line_id", fallback="01").strip()
SECRET_TOKEN = CFG.get("VTEQ", "token", fallback="VTEQ_SYNC_2026").strip()
VTEQ_DB_PATH = CFG.get("VTEQ", "db_path", fallback=r"C:\TestWin3.40\Data\database_V15.dat").strip()

EMPTY_CURVE = ";".join(["-1"] * 400) + ";"
EMPTY_SU    = ";".join(["100"] * 26) + ";"
EMPTY_SU_T  = ";".join(["250"] * 1200) + ";"
AXLES_MASK  = "222000000000000000000100000000000000000000100000000000000000000"
DEFAULT_EQUIP = (
    "VTEQ;3010;18.021.147;3.41F;01/08/2019;13/10/2024;23/10/2030;;"
    "VTEQ;3010;18.031.109;3.41F;01/08/2019;01/01/2025;01/01/2030;;"
    "VTEQ;3010;17.040.127;3.41F;01/08/2019;01/01/2025;01/01/2030;"
    + ";" * 98
)


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _int(d: dict, k: str, default: int = 0) -> int:
    v = (d.get(k) or "").strip().lstrip("+")
    if not v:
        return default
    try:
        return int(round(float(v.replace(",", "."))))
    except ValueError:
        return default


def _flt(d: dict, k: str, default: float = 0.0) -> float:
    v = (d.get(k) or "").strip().lstrip("+")
    if not v:
        return default
    try:
        return float(v.replace(",", "."))
    except ValueError:
        return default


def write_to_local_vteq(plate: str, files_data: dict) -> int:
    if not os.path.isfile(VTEQ_DB_PATH):
        raise FileNotFoundError(f"قاعدة VTEQ غير موجودة في المسار: {VTEQ_DB_PATH}")

    F = files_data.get("F") or {}
    S = files_data.get("S") or {}
    R = files_data.get("R") or {}

    stamp = F.get("0427") or S.get("0416") or R.get("0403") or ""
    dt = datetime.strptime(stamp, "%d%m%Y%H%M%S") if len(stamp) == 14 else datetime.now()
    test_date = dt.strftime("%d/%m/%Y")
    end_time  = dt.strftime("%H:%M:%S")
    dt_sql    = dt.strftime("%Y-%m-%d %H:%M:%S")

    w1_l, w1_r, w1_tot = _int(F, "0420"), _int(F, "0421"), _int(F, "0422")
    w2_l, w2_r, w2_tot = _int(F, "0423"), _int(F, "0424"), _int(F, "0425")
    w_tot = _int(F, "0426", w1_tot + w2_tot)

    b1_l, b1_r = _flt(F, "0430") * 10.0, _flt(F, "0431") * 10.0
    b1_diff = _int(F, "0434")
    b1_eff = int(round((b1_l + b1_r) / (w1_tot * 10.0) * 100)) if w1_tot else 0

    b2_l, b2_r = _flt(F, "0438") * 10.0, _flt(F, "0439") * 10.0
    b2_diff = _int(F, "0442")
    b2_eff = int(round((b2_l + b2_r) / (w2_tot * 10.0) * 100)) if w2_tot else 0

    bp_l, bp_r = _flt(F, "0460") * 10.0, _flt(F, "0461") * 10.0
    bp_diff = int(round(abs(bp_l - bp_r) / max(bp_l, bp_r) * 100)) if max(bp_l, bp_r) > 0 else 0

    eff_sb = _int(F, "0446")
    eff_pb = _int(F, "0465")
    tot_sb_f = b1_l + b1_r + b2_l + b2_r
    tot_pb_f = bp_l + bp_r

    conn = sqlite3.connect(VTEQ_DB_PATH, timeout=30.0)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT INDEXCODE FROM SMTBLMAIN WHERE LICENSE_P = ? AND TEST_DATE = ? ORDER BY INDEXCODE DESC LIMIT 1",
            (plate, test_date),
        )
        row = cur.fetchone()
        if row:
            idx = row[0]
            cur.execute(
                "UPDATE SMTBLMAIN SET MEASURES=817, END_TIME=?, AXLES=?, SPLITMODE='XXXX', EQUIPMENT_DATA=?, STATION_SEQUENCE='1' WHERE INDEXCODE=?",
                (end_time, AXLES_MASK, DEFAULT_EQUIP, idx),
            )
            for tbl in ("SMTBLBRAKE", "SMTBLCAR", "SMTBLSEUSA", "SMTBLSLIP"):
                cur.execute(f"DELETE FROM {tbl} WHERE INDEXCODE = ?", (idx,))
        else:
            cur.execute("SELECT COALESCE(MAX(INDEXCODE), 0) + 1 FROM SMTBLMAIN")
            idx = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO SMTBLMAIN (
                    INDEXCODE, LICENSE_P, LICENSE_P_LPR, VEHICLE, MEASURES,
                    TEST_DATE, START_TIME, END_TIME, MAX_AXLE, AXLES,
                    CATEGORIA, SISTEMAABS, FRENOSOC, REMOLQUE, COMANDOFS,
                    FILENAME, VEHICLE4X4, SERVBRTYPE, PARKBRTYPE, EMERBRTYPE,
                    PREPRIOR, VOSATYPE, VTYPEVOS, SPLITMODE, EQUIPMENT_DATA, STATION_SEQUENCE
                ) VALUES (?, ?, ?, 2, 817, ?, ?, ?, 2, ?, -1, -1, -1, -1, -1, ?, -1, -1, -1, -1, -1, -1, -1, 'XXXX', ?, '1')
                """,
                (idx, plate, plate, test_date, end_time, end_time, AXLES_MASK, plate, DEFAULT_EQUIP),
            )

        cur.execute(
            """
            INSERT INTO SMTBLBRAKE (
                INDEXCODE, TRU_SB_F, TRU_PB_F, TRU_EB_F, TRU_SB_E, TRU_PB_E, TRU_EB_E, TRU_ST_W,
                TRA_SB_F, TRA_PB_F, TRA_EB_F, TRA_SB_E, TRA_PB_E, TRA_EB_E, TRA_ST_W,
                VEH_SB_OFF, VEH_SB_F, VEH_PB_F, VEH_EB_F, VEH_RW_E, VEH_SB_E, VEH_PB_E, VEH_EB_E, VEH_ST_W,
                TRU_PRO_F, TRU_PRO_E, TRA_PRO_F, TRA_PRO_E, VEH_PRO_F, VEH_PRO_E,
                FABRIC_P, ENABLE_P, MINIM_P, FABRIC_P1, ENABLE_P1, MINIM_P1, FABRIC_P2, ENABLE_P2, MINIM_P2,
                FABRIC_P3, ENABLE_P3, MINIM_P3, FABRIC_P4, ENABLE_P4, MINIM_P4, FABRIC_P5, ENABLE_P5, MINIM_P5,
                FABRIC_P6, ENABLE_P6, MINIM_P6, FABRIC_P7, ENABLE_P7, MINIM_P7, FABRIC_P8, ENABLE_P8, MINIM_P8,
                FABRIC_P9, ENABLE_P9, MINIM_P9, TRU_DEFECT, TRA_DEFECT, VEH_DEFECT,
                TRU_DYN_W, TRA_DYN_W, VEH_DYN_W, EFF_UNIT, OVAL_UNIT, FORCE_UNIT, W_UNIT, PEDAL_UNIT,
                TRUTRA_PBE, VEH_EB1_E, VEH_EB2_E, EB_M_D_F, W_ST_DYN, PRES_UNIT,
                TRU_NOMINAL_W, TRA_NOMINAL_W, VEH_NOMINAL_W, DATETIME
            ) VALUES (
                ?, -1,-1,-1,-1,-1,-1,-1, -1,-1,-1,-1,-1,-1,-1,
                0, ?, ?, -1, -1, ?, ?, -1, ?, -1,-1,-1,-1,-1,-1,
                -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
                0,0,0, -1,-1,0, 0,2,2,1,2, -1,-1,-1,-1,0,0, -1,-1,-1, ?
            )
            """,
            (idx, tot_sb_f, tot_pb_f, eff_sb, eff_pb, w_tot, dt_sql),
        )

        for ax, rf, lf, rw, lw, mdf, aeff, abf, stw in [
            (0, b1_r, b1_l, w1_r, w1_l, b1_diff, b1_eff, b1_l + b1_r, w1_tot),
            (1, bp_r, bp_l, -1, -1, bp_diff, -1, bp_l + bp_r, -1),
            (2, b2_r, b2_l, w2_r, w2_l, b2_diff, b2_eff, b2_l + b2_r, w2_tot),
        ]:
            cur.execute(
                """
                INSERT INTO SMTBLCAR (
                    INDEXCODE, INDEXAXLE, RI_F, LE_F, RI_PE_F, LE_PE_F,
                    RI_ST_W, LE_ST_W, RI_DYN_W, LE_DYN_W, RI_OVAL, LE_OVAL,
                    M_D_F, S_D_F, AXLE_EFF, RI_BF, LE_BF, RI_PF, LE_PF, RI_WEIGHT, LE_WEIGHT,
                    TIME, DEFECTS, AXLE_BF, ST_WEIGHT, DYN_WEIGHT, RI_R_RES, LE_R_RES,
                    DEF_RUEDAS, RI_F_MD, LE_F_MD, DATETIME, RI_F_POL, LE_F_POL, AXLE_EFF_POL
                ) VALUES (
                    ?, ?, ?, ?, -1, -1, ?, ?, -1, -1, -1, -1,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    2.0, 0, ?, ?, -1, 0, 0, 0, 0, 0, ?, 0, 0, 0
                )
                """,
                (
                    idx, ax, rf, lf, rw, lw, mdf, mdf, aeff,
                    EMPTY_CURVE, EMPTY_CURVE, EMPTY_CURVE, EMPTY_CURVE, EMPTY_CURVE, EMPTY_CURVE,
                    abf, stw, dt_sql,
                ),
            )

        for ax, reff, leff, edif, rw, lw, aw in [
            (0, _int(S, "0411"), _int(S, "0410"), _int(S, "0412"), w1_r, w1_l, w1_tot),
            (1, _int(S, "0414"), _int(S, "0413"), _int(S, "0415"), w2_r, w2_l, w2_tot),
        ]:
            cur.execute(
                """
                INSERT INTO SMTBLSEUSA (
                    INDEXCODE, INDEXAXLE, RI_EFF, LE_EFF, EFF_DIF,
                    RI_WEIGHT, LE_WEIGHT, AXLE_W, RI_SU, LE_SU,
                    TIME, DEFECTS, RI_SU_T, LE_SU_T, DATETIME
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, -1.0, 0, ?, ?, ?)
                """,
                (idx, ax, reff, leff, edif, rw, lw, aw, EMPTY_SU, EMPTY_SU, EMPTY_SU_T, EMPTY_SU_T, dt_sql),
            )

        rip1 = _flt(R, "0401", 0.0)
        rip2 = _flt(R, "0402", -99.0) if (R.get("0402") or "").strip() else -99.0
        cur.execute(
            """
            INSERT INTO SMTBLSLIP (
                INDEXCODE, AXLE_0, AXLE_1, AXLE_2, AXLE_3, AXLE_4, AXLE_5, AXLE_6, AXLE_7,
                AXLE_8, AXLE_9, AXLE_10, AXLE_11, AXLE_12, AXLE_13, AXLE_14, AXLE_15,
                AXLE_16, AXLE_17, AXLE_18, AXLE_19, AXLE_20, DATETIME
            ) VALUES (
                ?, ?, ?, -99.0,-99.0,-99.0,-99.0,-99.0,-99.0,
                -99.0,-99.0,-99.0,-99.0,-99.0,-99.0,-99.0,-99.0,
                -99.0,-99.0,-99.0,-99.0,-99.0, ?
            )
            """,
            (idx, rip1, rip2, dt_sql),
        )

        conn.commit()
        return idx
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def udp_discovery_responder() -> None:
    """يرد في الخلفية على رسائل الاكتشاف من MesuresApp ليخبره بعنوان IP والمنفذ."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", LISTEN_PORT + 1))
    log(f"خدمة الاكتشاف التلقائي UDP نشطة على المنفذ {LISTEN_PORT + 1} (الخط {LINE_ID})")
    while True:
        try:
            data, addr = sock.recvfrom(1024)
            msg = data.decode("utf-8", errors="ignore").strip()
            if msg in (f"DISCOVER_VTEQ:{LINE_ID}", "DISCOVER_VTEQ:ANY"):
                reply = json.dumps({"port": LISTEN_PORT, "line_id": LINE_ID}).encode("utf-8")
                sock.sendto(reply, addr)
        except Exception:  # noqa: BLE001
            pass


class SyncHandler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"ok": True, "line_id": LINE_ID, "db_exists": os.path.isfile(VTEQ_DB_PATH)})
        else:
            self._send_json(404, {"ok": False})

    def do_POST(self) -> None:
        if self.path != "/sync":
            self._send_json(404, {"ok": False, "error": "Not found"})
            return

        if self.headers.get("X-Token") != SECRET_TOKEN:
            self._send_json(401, {"ok": False, "error": "Unauthorized"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw)
            plate = (payload.get("plate") or "").replace(" ", "").strip()
            files_data = payload.get("files") or {}

            if not plate:
                self._send_json(400, {"ok": False, "error": "Missing plate"})
                return

            idx = write_to_local_vteq(plate, files_data)
            log(f"[OK] تم استلام وحفظ السيارة {plate} في VTEQ (INDEXCODE={idx})")
            self._send_json(200, {"ok": True, "indexcode": idx})
        except Exception as exc:  # noqa: BLE001
            log(f"[ERREUR] فشل الحفظ: {exc}")
            self._send_json(500, {"ok": False, "error": str(exc)})

    def log_message(self, format, *args):
        pass


def main() -> None:
    threading.Thread(target=udp_discovery_responder, daemon=True).start()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), SyncHandler)
    log(f"عميل VTEQ جاهز ويستمع في الذاكرة على {LISTEN_HOST}:{LISTEN_PORT} | DB={VTEQ_DB_PATH}")
    server.serve_forever()


if __name__ == "__main__":
    main()