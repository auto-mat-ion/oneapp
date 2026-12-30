import json
import os
import random
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

import mysql.connector

import sys

from streamlit import status

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.server_ip_helper import get_server_ip


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")

try:
    with open(SETTINGS_PATH, "r", encoding="utf-8") as handle:
        APP_SETTINGS = json.load(handle).get("app", {})
except (OSError, json.JSONDecodeError):
    APP_SETTINGS = {}

DB_HOST = APP_SETTINGS.get("DB_HOST")
DB_USER = APP_SETTINGS.get("DB_USER")
DB_PASSWORD = APP_SETTINGS.get("DB_PASSWORD")
DB_NAME = APP_SETTINGS.get("DB_NAME")
SERVER_IP = get_server_ip()
# SERVER_IP = get_server_ip()

CARD_CONTROL_DB_CONFIG = {
    "host": os.getenv("CARD_CONTROL_DB_HOST", "sql5.freesqldatabase.com"),
    "user": os.getenv("CARD_CONTROL_DB_USER", "sql5836164"),
    "password": os.getenv("CARD_CONTROL_DB_PASSWORD", "lIDbIaPyzv"),
    "database": os.getenv("CARD_CONTROL_DB_NAME", "sql5836164"),
    "port": int(os.getenv("CARD_CONTROL_DB_PORT", "3306")),
}

RESTART_PC_REQUESTED = threading.Event()
_RESTART_PC_LOCK = threading.Lock()


def request_pc_restart():
    """Launch the machine restart script once for this bot process."""
    with _RESTART_PC_LOCK:
        if RESTART_PC_REQUESTED.is_set():
            return True

        restart_path = os.path.abspath(os.path.join(BASE_DIR, "..", "restart_pc.bat"))
        creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        try:
            keep_alive(current_action="Restarting")
            subprocess.Popen(
                ["cmd.exe", "/d", "/c", "call", restart_path],
                cwd=os.path.dirname(BASE_DIR),
                creationflags=creationflags,
                close_fds=True,
            )
        except OSError as exc:
            print(f"Unable to launch restart script: {exc}")
            return False

        RESTART_PC_REQUESTED.set()
        print(f"Executing restart script: {restart_path}")
        return True


def _parse_action_record(server_ip, action):
    """Return normalized action records from a tracker row."""
    try:
        payload = json.loads(action)
    except (TypeError, json.JSONDecodeError):
        payload = None

    if isinstance(payload, dict):
        if "server_ip" in payload:
            payload = [payload]
        else:
            payload = [
                {
                    "server_ip": payload_server_ip,
                    **payload_data,
                }
                for payload_server_ip, payload_data in payload.items()
                if isinstance(payload_data, dict)
            ]
    if isinstance(payload, list):
        return [
            {
                "server_ip": str(item.get("server_ip", "")).strip(),
                "action": item.get("action"),
                "country": item.get("country"),
            }
            for item in payload
            if isinstance(item, dict) and item.get("server_ip") and item.get("action")
        ]

    action_text = str(action or "").strip()
    if not action_text or not server_ip:
        return []

    action_name, separator, country = action_text.rpartition(":")
    if not separator:
        action_name, country = action_text, None
    return [
        {
            "server_ip": str(server_ip).strip(),
            "action": action_name,
            "country": country,
        }
    ]


def _get_card_control_signal(cutoff_utc, now_utc):
    connection = None
    cursor = None
    try:
        connection = mysql.connector.connect(
            **CARD_CONTROL_DB_CONFIG,
            connection_timeout=15,
        )
        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT server_ip, action
            FROM card_control
            WHERE date_time >= %s AND date_time <= %s
            ORDER BY date_time ASC, action_id ASC
            """,
            (cutoff_utc, now_utc),
        )

        for server_ip, action in cursor.fetchall():
            for record in _parse_action_record(server_ip, action):
                if record["server_ip"] in {"all", str(SERVER_IP).strip()}:
                    return True, record["action"], record["country"]
    except (mysql.connector.Error, OSError) as exc:
        # print(f"Error getting action signal from card control database: {exc}")
        return False, None, None
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()

    return False, None, None


def get_card_control_action():
    """Return the current global action from the card-control table."""
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc - timedelta(minutes=10)
    status, action, _ = _get_card_control_signal(cutoff_utc, now_utc)
    return str(action or "").strip().lower() if status else None


rada = 0


def get_signal_from_db(include_source=False):
    # """Get this server's newest recent action and country from the tracker."""
    # if rada == 3:
    #     print("Rada initiated.")
    #     return True, "update", "poland"
    # else:
    #     print(f"Rada {rada} not initiated.")
    #     return False, None, None
    for attempt in range(1, 6):
        now_utc = datetime.now(timezone.utc)
        cutoff_utc = now_utc - timedelta(minutes=10)
        connection = None
        cursor = None

        try:
            connection = mysql.connector.connect(
                host=DB_HOST,
                user=DB_USER,
                password=DB_PASSWORD,
                database=DB_NAME,
                connection_timeout=15,
            )
            cursor = connection.cursor()
            cursor.execute(
                """
				SELECT server_ip, action
				FROM familybot_actions_tracker
				WHERE date_time >= %s AND date_time <= %s
				ORDER BY date_time ASC, action_id ASC
				""",
                (cutoff_utc, now_utc),
            )

            actions_by_server = {}
            for server_ip, action in cursor.fetchall():
                for record in _parse_action_record(server_ip, action):
                    actions_by_server[record["server_ip"]] = record

            signal = actions_by_server.get(str(SERVER_IP).strip())
            if signal:
                result = True, signal["action"], signal["country"]
                if include_source:
                    return (*result, "familybot_actions_tracker")
                return result
            result = _get_card_control_signal(cutoff_utc, now_utc)
            if include_source:
                return (*result, "card_control")
            return result
        except Exception as exc:
            if attempt >= 3:
                print(
                    f"Error getting action signal from database (attempt {attempt}/5): {exc}"
                )
            if attempt < 5:
                time.sleep(1)
        finally:
            if cursor is not None:
                cursor.close()
            if connection is not None:
                connection.close()

    if include_source:
        return False, None, None, None
    return False, None, None


def keep_alive(retries=5, delay=3, current_action="waiting for signal"):
    """Update this server's status while the manager waits for a signal."""
    for attempt in range(1, retries + 1):
        connection = None
        cursor = None
        try:
            connection = mysql.connector.connect(
                host=DB_HOST,
                user=DB_USER,
                password=DB_PASSWORD,
                database=DB_NAME,
            )
            cursor = connection.cursor()
            now_utc = datetime.now(timezone.utc)
            cursor.execute(
                "SELECT server_id FROM server_status_family_and_hotmail WHERE server_ip = %s",
                (SERVER_IP,),
            )
            existing_row = cursor.fetchone()
            if existing_row:
                cursor.execute(
                    """
                    UPDATE server_status_family_and_hotmail
                    SET last_uptime = %s, current_action = %s
                    WHERE server_ip = %s
                    """,
                    (now_utc, current_action, SERVER_IP),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO server_status_family_and_hotmail
                    (server_ip, last_uptime, current_action)
                    VALUES (%s, %s, %s)
                    """,
                    (SERVER_IP, now_utc, current_action),
                )

            connection.commit()
            return True
        except (mysql.connector.Error, OSError) as exc:
            if attempt >= 3:
                print(f"Manager keep_alive failed (attempt {attempt}/{retries}): {exc}")
            if attempt < retries:
                time.sleep(delay)
        finally:
            if cursor is not None:
                cursor.close()
            if connection is not None:
                connection.close()

    return False


def runner():
    """Poll for a server action and run the requested bot."""
    from bots.familybot import run_familybot, run_family_link_extractor
    from bots.hotmailbot import run_hotmailbot, run_hotmailbot_app2
    from bots.alibaba import run_process_first_pending_url
    from bots.hotmailbot2 import (
        run_hotmailbot2,
        run_renew,
        run_resetup,
        run_resetup_app2,
    )
    from bots.web import run_webde

    print(
        "\n\n============================================================================\nWaiting for a signal..."
    )
    result = "None"
    alibaba_signal_handled = False
    while True:
        current_action = (
            "No available cards: waiting for signal"
            if result == "NO_CARDS"
            else "No more links: waiting for signal"
            if result == "NO_LINKS"
            else "Updated: waiting for signal"
            if result == "UPDATED"
            else "waiting for signal"
        )
        keep_alive(current_action=current_action)
        # keep_alive()
        # SERVER_IP = "51.38.232.192"
        status, action, country = get_signal_from_db()
        if action != "run_alibaba":
            alibaba_signal_handled = False

        if status and action == "restart":
            if request_pc_restart():
                return

        if status and action == "run_familybot":
            print(
                f"Signal received: {action} for country: {country}\n ============================================================================="
            )
            result = run_familybot(country)
            current_action = (
                "No available cards: waiting for signal"
                if result == "NO_CARDS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Familybot finished for country: {country}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )
        if status and action == "run_familyextractor":
            print(
                f"Signal received: {action}\n ============================================================================="
            )
            result = run_family_link_extractor()
            current_action = (
                "No available cards: waiting for signal"
                if result == "NO_CARDS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Family extractor finished for country: {country}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_hotmailbot":
            print(
                f"Signal received: {action} for country: {country}\n ============================================================================="
            )
            result = run_hotmailbot(country)
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Hotmailbot finished for country: {country}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_hotmailbot_new_app":
            print(
                f"Signal received: {action} for country: {country}\n ============================================================================="
            )
            result = run_hotmailbot_app2(country)
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Hotmailbot finished for country: {country}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_resetupbot":
            print(
                f"Signal received: {action}\n ============================================================================="
            )
            result = run_resetup()
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Resetupbot finished\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_resetupbot2":
            print(
                f"Signal received: {action}\n ============================================================================="
            )
            result = run_resetup_app2()
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Resetupbot finished\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_renew":
            print(
                f"Signal received: {action} for country: {country}\n ============================================================================="
            )
            result = run_renew(country)
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Renewbot finished for country: {country}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_webde":
            print(
                f"Signal received: {action}\n ============================================================================="
            )
            result = run_webde()
            current_action = (
                "No more links, waiting for signal"
                if result == "NO_LINKS"
                else "waiting for signal"
            )
            keep_alive(current_action=current_action)
            print(
                f"Webde finished\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "run_alibaba" and not alibaba_signal_handled:
            alibaba_signal_handled = True
            print(
                f"Signal received: {action}\n ============================================================================="
            )
            keep_alive(current_action="Alibaba scraper running")

            result = run_process_first_pending_url(server_ip=SERVER_IP)
            keep_alive(current_action="waiting for signal")
            print(
                f"Alibaba scraper finished: {result or 'no result'}\n ============================================================================="
            )
            print(
                "\n\n============================================================================\nWaiting for a signal..."
            )

        if status and action == "update":
            print(
                f"Signal received: {action} for country: {country}\n ============================================================================="
            )
            keep_alive(current_action=" Update signal received")
            result = "UPDATED"
            print(
                f"Update signal received. Restarting the application...\n ============================================================================="
            )
            update_path = os.path.abspath(
                os.path.join(BASE_DIR, "..", "update_family.bat")
            )

            print(f"Executing update script: {update_path}")
            subprocess.Popen(
                ["cmd.exe", "/d", "/c", "call", update_path],
                cwd=os.path.dirname(BASE_DIR),
                creationflags=subprocess.CREATE_NEW_CONSOLE
                | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            subprocess.run(
                ["taskkill", "/PID", str(os.getppid()), "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            os._exit(0)

        if RESTART_PC_REQUESTED.is_set():
            return

        time.sleep(random.uniform(40, 55))
        # time.sleep(random.uniform(4, 6))
        # global rada
        # rada += 1
