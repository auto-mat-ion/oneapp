import time
import platform
from datetime import timedelta, datetime, timezone
import os
import sys
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.wait import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from utils.server_ip_helper import get_server_ip

from seleniumbase import Driver
from seleniumbase import sb_cdp
import pandas as pd
import requests
from dotenv import load_dotenv
import threading
from concurrent.futures import ThreadPoolExecutor
import re
import json
import subprocess
import mysql.connector
import weakref
from functools import wraps

import random
import msal

from bots.family_and_hotmail_manager import get_signal_from_db, request_pc_restart


lock = threading.Lock()
load_dotenv()

THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_bot_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")

    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("hotmailbot", {})
    except Exception:
        return {}


def load_app_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")
    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("app", {})
    except Exception:
        return {}


FAMILYBOT_SETTINGS = load_bot_settings()
APP_SETTINGS = load_app_settings()

DB_HOST = APP_SETTINGS.get("DB_HOST")
DB_USER = APP_SETTINGS.get("DB_USER")
DB_PASSWORD = APP_SETTINGS.get("DB_PASSWORD")
DB_NAME = APP_SETTINGS.get("DB_NAME")

SERVER_IP = get_server_ip()


def get_setting(key, default=None):
    return FAMILYBOT_SETTINGS.get(key, default)


profile_dir = os.path.abspath(get_setting("PROFILES_DIR") or "")
chrome_location = os.path.normpath(
    os.path.join(THE_BASE_DIR, get_setting("CHROMEDRIVER_LOCATION") or "")
)

# print(chrome_location)

extension_dir = os.path.normpath(
    os.path.join(THE_BASE_DIR, get_setting("EXTENSION_DIR") or "")
)

EXPRESSVPN_CMD = os.path.normpath(
    os.path.join(THE_BASE_DIR, get_setting("EXPRESSVPN_CMD") or "")
)
emails_dir = os.path.normpath(
    os.path.join(THE_BASE_DIR, get_setting("EMAILS_TXT_FILE") or "")
)
PROCESSING_URLS_FILE = os.path.abspath("utils/processing_urls.txt")
MICROSOFT_LOGIN_URL = get_setting("MICROSOFT_LOGIN_URL")
HERO_SMS_API_KEY = get_setting("HERO_SMS_API_KEY")

try:
    TEMPMAIL_URL = get_setting("TEMPMAIL_URL")
    if not TEMPMAIL_URL:
        raise ValueError()
except:
    TEMPMAIL_URL = "https://temp-mail.io/en"

try:
    OUTLOOK_URL = get_setting("OUTLOOK_URL")
    if not OUTLOOK_URL:
        raise ValueError()
except:
    OUTLOOK_URL = "https://outlook.live.com/"
try:
    SAVE_COOKIES = (
        True if str(get_setting("SAVE_COOKIES", "false")).lower() == "true" else False
    )
except:
    SAVE_COOKIES = False

try:
    MAX_SIGNIN_THREADS = int(get_setting("MAX_SIGNIN_THREADS", 5))
except:
    MAX_SIGNIN_THREADS = 5

# Supported countries: netherlands, poland, poland2, sweden, united states, italy, and others from microsoft_country_codes.csv
try:
    PREFERRED_SMS_COUNTRY = str(
        get_setting("PREFERRED_SMS_COUNTRY", "netherlands")
    ).lower()
    if not PREFERRED_SMS_COUNTRY:
        PREFERRED_SMS_COUNTRY = "netherlands"
except:
    PREFERRED_SMS_COUNTRY = "netherlands"

try:
    CHANGE_COUNTRY = str(get_setting("CHANGE_COUNTRY", "sweden")).lower()
    if not CHANGE_COUNTRY:
        CHANGE_COUNTRY = "sweden"
except:
    CHANGE_COUNTRY = "sweden"

try:
    CHANGE_COUNTRY_TEMP = str(get_setting("CHANGE_COUNTRY_TEMP", "australia")).lower()
    if not CHANGE_COUNTRY_TEMP:
        CHANGE_COUNTRY_TEMP = "australia"
except:
    CHANGE_COUNTRY_TEMP = "australia"

try:
    EMAIL_WAIT_TIME = int(get_setting("EMAIL_WAIT_TIME", 120))
except:
    EMAIL_WAIT_TIME = 120

try:
    CATCHA_WAIT_TIME = int(get_setting("CATCHA_WAIT_TIME", 300))
except:
    CATCHA_WAIT_TIME = 300

try:
    CREDIT_CARD_INTERVAL_HRS = int(get_setting("CREDIT_CARD_INTERVAL_HRS", 50))
    if not CREDIT_CARD_INTERVAL_HRS:
        CREDIT_CARD_INTERVAL_HRS = 50
except:
    CREDIT_CARD_INTERVAL_HRS = 50


BOT_TYPE = "smtp2_hotmailbot"
VPN_CONNECTION_STATUS = "none"
VPN_CONNECTION_WATCHDOG = None
VPN_CONNECTION_WATCHDOG_STOP = threading.Event()
SHUTDOWN_REQUESTED = False
PAUSE_REQUESTED = False
SHUTDOWN_WATCHER_STARTED = False
SHUTDOWN_WATCHER_STOP = threading.Event()
SHUTDOWN_WATCHER_THREAD = None
ACTIVE_DRIVERS = weakref.WeakSet()


def _track_driver(driver):
    with lock:
        ACTIVE_DRIVERS.add(driver)
    return driver


def _reset_runtime_state():
    global SHUTDOWN_REQUESTED, PAUSE_REQUESTED
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG
    global SHUTDOWN_WATCHER_STARTED, SHUTDOWN_WATCHER_THREAD
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    VPN_CONNECTION_STATUS = "none"
    VPN_CONNECTION_WATCHDOG_STOP.set()
    SHUTDOWN_WATCHER_STOP.set()
    old_watcher = SHUTDOWN_WATCHER_THREAD
    if old_watcher is not None and old_watcher.is_alive():
        old_watcher.join(timeout=2)
    old_watchdog = VPN_CONNECTION_WATCHDOG
    if old_watchdog is not None and old_watchdog.is_alive():
        old_watchdog.join(timeout=2)
    for driver in list(ACTIVE_DRIVERS):
        try:
            driver.quit()
        except Exception:
            pass
    ACTIVE_DRIVERS.clear()
    VPN_CONNECTION_WATCHDOG = None
    SHUTDOWN_WATCHER_THREAD = None
    SHUTDOWN_WATCHER_STARTED = False
    VPN_CONNECTION_WATCHDOG_STOP.clear()
    SHUTDOWN_WATCHER_STOP.clear()


def _run_lifecycle(run):
    @wraps(run)
    def wrapped(*args, **kwargs):
        _reset_runtime_state()
        try:
            return run(*args, **kwargs)
        finally:
            _reset_runtime_state()

    return wrapped


def _check_shutdown_requested():
    global SHUTDOWN_REQUESTED
    if SHUTDOWN_REQUESTED:
        print("shutdown initiated!")
        raise InterruptedError("shutdown initiated")
    _check_pause_requested()


def _check_pause_requested():
    global SHUTDOWN_REQUESTED
    if not PAUSE_REQUESTED:
        return

    print("pause initiated!")
    while PAUSE_REQUESTED and not SHUTDOWN_REQUESTED:
        SHUTDOWN_WATCHER_STOP.wait(random.uniform(20, 30))
        keep_alive(current_action="paused")
    if SHUTDOWN_REQUESTED:
        print("shutdown initiated!")
        raise InterruptedError("shutdown initiated")
    print("resume initiated!")


def _shutdown_signal_active():
    try:
        status, action, _, source = get_signal_from_db(include_source=True)
        return (
            status
            and source != "card_control"
            and str(action or "").strip().lower() == "shutdown"
        )
    except Exception:
        return False


def _shutdown_watcher():
    global SHUTDOWN_REQUESTED, PAUSE_REQUESTED
    while not SHUTDOWN_REQUESTED:
        if SHUTDOWN_WATCHER_STOP.wait(random.uniform(20, 30)):
            return
        try:
            status, action, _, source = get_signal_from_db(include_source=True)
            if source == "card_control":
                continue
            action = str(action or "").strip().lower()
            if status and action == "restart" and request_pc_restart():
                SHUTDOWN_REQUESTED = True
                print("Hotmailbot restart signal received; launching restart script.")
                return
            if status and action == "pause":
                PAUSE_REQUESTED = True
            elif status and action == "resume":
                PAUSE_REQUESTED = False
            if status and action in {"shutdown", "shutdown_all"}:
                SHUTDOWN_REQUESTED = True
                print("shutdown initiated!")
                return
        except Exception as exc:
            print(f"Signal watcher poll failed: {exc}")


def _start_shutdown_watcher():
    global SHUTDOWN_WATCHER_STARTED, SHUTDOWN_WATCHER_THREAD
    if SHUTDOWN_WATCHER_THREAD is None or not SHUTDOWN_WATCHER_THREAD.is_alive():
        SHUTDOWN_WATCHER_STOP.clear()
        SHUTDOWN_WATCHER_STARTED = True
        SHUTDOWN_WATCHER_THREAD = threading.Thread(
            target=_shutdown_watcher,
            name="hotmailbot-signal-watcher",
            daemon=True,
        )
        SHUTDOWN_WATCHER_THREAD.start()


def _load_telegram_chat_ids():
    """Load chat IDs from a local file, creating it if needed."""
    file_path = os.path.join(os.path.dirname(__file__), "chat_ids.txt")
    chat_ids = set()
    try:
        with open(file_path, "r", encoding="utf-8") as handle:
            for line in handle:
                value = str(line).strip()
                if value:
                    chat_ids.add(value)
    except FileNotFoundError:
        pass
    return file_path, sorted(chat_ids)


def _sync_telegram_chat_ids(bot_token):
    """Fetch new Telegram chat IDs and persist any new values to disk."""
    file_path, existing_ids = _load_telegram_chat_ids()
    existing_set = set(existing_ids)

    try:
        response = requests.get(
            f"https://api.telegram.org/bot{bot_token}/getUpdates",
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json() or {}
        for update in payload.get("result", []):
            chat = (
                (update.get("message") or {}).get("chat")
                or (update.get("edited_message") or {}).get("chat")
                or {}
            )
            chat_id = chat.get("id")
            if chat_id is None:
                continue
            chat_id_str = str(chat_id)
            if chat_id_str not in existing_set:
                existing_set.add(chat_id_str)
    except Exception as exc:
        print(f"Telegram update sync failed: {exc}")

    if existing_set:
        with open(file_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(sorted(existing_set)))
            handle.write("\n")

    return sorted(existing_set)


def _send_telegram_message():
    """Send a Telegram alert to stored chat IDs."""
    bot_token = "8614239465:AAFhSr_pNcfuI0kP4mJxw2SmCCBVDbL6Oh0"
    if not bot_token:
        print("Telegram bot token not configured. Skipping VPN alert.")
        return
    print("Sending VPN alert to Telegram...")

    chat_ids = _sync_telegram_chat_ids(bot_token)
    if not chat_ids:
        return

    message = f"Server {SERVER_IP} has issue with vpn connection."
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    for chat_id in chat_ids:
        try:
            response = requests.post(
                url,
                data={"chat_id": chat_id, "text": message},
                timeout=15,
            )
            response.raise_for_status()
        except Exception as exc:
            print(f"Telegram message failed for chat_id {chat_id}: {exc}")


def _watch_vpn_connection_status():
    """Monitor VPN connection status for up to 2 minutes."""
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG

    deadline = time.time() + (10 * 60)  # 10 minutes
    while time.time() < deadline:
        if VPN_CONNECTION_WATCHDOG_STOP.is_set():
            VPN_CONNECTION_WATCHDOG = None
            return
        if VPN_CONNECTION_STATUS == "connected":
            VPN_CONNECTION_WATCHDOG = None
            return
        time.sleep(1)

    if VPN_CONNECTION_STATUS == "connecting":
        print("VPN connection is still connecting. Sending alert...")
        _send_telegram_message()
        VPN_CONNECTION_STATUS = "none"

    VPN_CONNECTION_WATCHDOG = None
    VPN_CONNECTION_WATCHDOG_STOP.clear()


def get_db_connection():
    try:
        return mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            charset="utf8mb4",
            use_unicode=True,
        )
    except Exception as exc:
        print(f"Unable to connect to database: {exc}")
        return None


def execute_db_action(action, retries=7, delay=10):
    attempt = 1
    while attempt <= retries:
        try:
            _check_shutdown_requested()
            return action()
        except Exception as exc:
            _check_shutdown_requested()
            if attempt == retries:
                raise
            print(
                f"Database action failed (attempt {attempt}/{retries}): {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1


MODE = "APP2"
if MODE == "APP1":
    CLIENT_ID = "e62beeb7-8a9b-4637-b57f-f8601c0d13f5"
else:
    CLIENT_ID = "f3c1e5b1-479a-480d-b45e-636e075bc1d3"


AUTHORITY = "https://login.microsoftonline.com/common"
SCOPES = ["https://graph.microsoft.com/.default"]
CACHE_PATH = os.path.normpath(
    os.path.join(THE_BASE_DIR, os.path.abspath(get_setting("CACHE_PATH") or ""))
)

os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)

THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
utils_dir = os.path.normpath(os.path.join(THE_BASE_DIR, "../utils"))

wait_time = 10

# ── Custom TempMail API ──────────────────────────────────────────────────────
BASE_URL = "https://affworker.com"
TEMPMAIL_API_KEY = "jcfPNcqnl7GZoYYBUp9gTHObSIQaRnwIIBtNRd5J"


def create_email():
    url = f"{BASE_URL}/api/email/create/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email"], data["data"]["email_token"]
        return False, "", ""
    except:
        return False, "", ""


def get_email_token(recovery_email: str):
    try:
        status, temp_email, email_token = create_email()
        username = recovery_email.split("@")[0]
        domain = recovery_email.split("@")[1]
        url = f"{BASE_URL}/api/email/change/{email_token}/{username}/{domain}/{TEMPMAIL_API_KEY}"

        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email_token"]
        return False, ""
    except:
        return False, ""


def fetch_messages(email_token: str):
    url = f"{BASE_URL}/api/messages/{email_token}/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.get(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["messages"]
        return False, []
    except:
        return False, []


def delete_message(message_id: str):
    try:
        url = f"{BASE_URL}/api/message/delete/{message_id}/{TEMPMAIL_API_KEY}"
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True
        return False
    except:
        return False


def wait_for_code(email_token, timeout=120, poll_interval=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            message_id = None
            _check_shutdown_requested()
            ok, messages = fetch_messages(email_token)
            last_message = messages[0]
            message_id = last_message.get("id")

            try:
                plain = re.sub(r"<[^>]+>", " ", last_message.get("content"))
                match = re.search(r"\s*(\d{6})", plain)
                if match:
                    try:
                        if message_id:
                            delete_message(message_id)
                        return True, match.group(1)
                    except:
                        pass
            except:
                pass
            if message_id:
                delete_message(message_id)

            time.sleep(poll_interval)
        except:
            pass
    return False, ""


def fetch_messages_smtp2(recovery_email):
    try:
        resp = requests.post(
            f"{BASE_URL}/api/messages/by-email/{TEMPMAIL_API_KEY}",
            json={"email": recovery_email},
            timeout=15,
        )
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["messages"]
        return False, []
    except:
        return False, []


# def wait_for_code_by_recovery_mail(recovery_email, timeout=120, poll_interval=1):
#     deadline = time.time() + timeout
#     while time.time() < deadline:
#         try:
#             ok, messages = fetch_messages_smtp2(recovery_email)
#             if ok and messages:
#                 for message in messages:
#                     combined = " ".join(
#                         [
#                             message.get("subject", ""),
#                             message.get("from", ""),
#                             message.get("content", ""),
#                         ]
#                     )
#                     if "microsoft account team" in combined.lower():
#                         plain = re.sub(r"<[^>]+>", " ", combined)
#                         match = re.search(r"(?:security code|:)\s*(\d{6})", plain, re.I)
#                         if match:
#                             return True, match.group(1)
#         except:
#             pass
#         time.sleep(poll_interval)
#     return False, ""


def wait_for_code_by_recovery_mail(recovery_email, timeout=120, poll_interval=1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            ok, messages = fetch_messages_smtp2(recovery_email)

            last_message = messages[0]

            current_time = datetime.now(timezone(timedelta(hours=-7)))

            message_send_time = datetime.strptime(
                last_message.get("receivedAt"), "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone(timedelta(hours=-7)))

            if (current_time - message_send_time).total_seconds() < 15:
                plain = re.sub(
                    r"<[^>]+>", " ", last_message.get("content")
                )  # strip HTML
                match = re.search(r"\s*(\d{6})", plain)
                if match:
                    return True, match.group(1)
            time.sleep(poll_interval)
        except:
            pass
    return False, "Message not sent - Timed out"


def sync_pc_time() -> bool:
    """Sync local PC time with the system time service."""
    try:
        system = platform.system().lower()
        if system == "windows":
            subprocess.run(
                ["w32tm", "/resync"],
                check=True,
                capture_output=True,
                text=True,
            )
            return True

        if system in {"linux", "darwin"}:
            subprocess.run(
                ["timedatectl", "set-ntp", "true"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["timedatectl", "timesync-status"],
                check=True,
                capture_output=True,
                text=True,
            )
            return True

        return False
    except (subprocess.CalledProcessError, OSError):
        return False


def keep_alive(retries=5, delay=3, current_action=None):
    """Update the family/hotmail server heartbeat row in the database."""
    sync_pc_time()
    attempt = 1
    while attempt <= retries:
        try:
            global PREFERRED_SMS_COUNTRY
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to the database")

            try:
                server_ip = str(SERVER_IP or "").strip()
                if not server_ip:
                    return False

                now_utc = datetime.now(timezone.utc)
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT server_id FROM server_status_family_and_hotmail WHERE server_ip = %s",
                    (server_ip,),
                )
                existing_row = cursor.fetchone()

                if existing_row:
                    cursor.execute(
                        "UPDATE server_status_family_and_hotmail SET last_uptime = %s, current_action = %s WHERE server_ip = %s",
                        (
                            now_utc,
                            current_action
                            or f"running hotmailbot: {PREFERRED_SMS_COUNTRY}",
                            server_ip,
                        ),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO server_status_family_and_hotmail (server_ip, last_uptime, current_action) VALUES (%s, %s, %s)",
                        (
                            server_ip,
                            now_utc,
                            current_action
                            or f"running hotmailbot: {PREFERRED_SMS_COUNTRY}",
                        ),
                    )

                conn.commit()
                return True
            finally:
                conn.close()
        except Exception as exc:
            if attempt == retries:
                print(f"keep_alive failed for server_status_family_and_hotmail: {exc}")
                return False
            print(
                f"keep_alive retry {attempt}/{retries} failed: {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1

    return False


def connect_new_random(vpn_country=PREFERRED_SMS_COUNTRY):
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG, VPN_CONNECTION_WATCHDOG_STOP

    try:
        # vpn_country = PREFERRED_SMS_COUNTRY.lower()
        # vpn_country = "poland"
        if vpn_country == "poland2":
            vpn_country = "poland"

        VPN_CONNECTION_STATUS = "connecting"
        VPN_CONNECTION_WATCHDOG_STOP.clear()

        if VPN_CONNECTION_WATCHDOG is not None and VPN_CONNECTION_WATCHDOG.is_alive():
            VPN_CONNECTION_WATCHDOG_STOP.set()

        VPN_CONNECTION_WATCHDOG = threading.Thread(
            target=_watch_vpn_connection_status,
            daemon=True,
        )
        VPN_CONNECTION_WATCHDOG.start()

        def run_cmd(args):
            result = subprocess.run(
                [EXPRESSVPN_CMD] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            return result.stdout.strip(), result.stderr.strip()

        def connect(location=None):
            if location:
                out, err = run_cmd(["connect", location])
            else:
                out, err = run_cmd(["connect"])
            print(f"Express vpn: {out or err}")

        def disconnect():
            out, err = run_cmd(["disconnect"])
            print(f"Express vpn: {out or err}")

        def try_int(x):
            try:
                int(x[-1])

                return True
            except:
                return False

        def parse_country(x):
            try:
                d = x.split(" ")
                return x.replace(d[-1], ""), d[-1]
            except:
                return "DADADADAD", "101"

        def get_locations():
            try:
                out, err = run_cmd(["list"])
                [i.strip() for i in out.split("\n") if try_int(i)]

                return pd.DataFrame(
                    [parse_country(i.strip()) for i in out.split("\n") if try_int(i)],
                    columns=["country", "id"],
                )
            except:
                print("Error getting country list")
                return False

        disconnect()
        time.sleep(1)
        try:
            df = pd.read_csv(os.path.join(utils_dir, "express_countries_all.csv"))
            df = get_locations()

            # df[df.country.apply(lambda x: x.lower().startswith('indonesia'))]

            rand_locations = df[
                df.country.apply(
                    lambda x: x.lower().startswith(
                        "usa"
                        if vpn_country.lower() == "united states"
                        else vpn_country.lower()
                    )
                )
            ].id.to_list()

            random_location = str(random.choice(rand_locations))
            print(f"Connecting to : {vpn_country}")

        except:
            try:
                random_location = str(
                    random.choice(
                        pd.read_csv("utils/express_countries.csv").id.to_list()
                    )
                )
                print(
                    f"No {vpn_country} server found. Connecting to Netherlands server"
                )
            except:
                locations = "93,208,156,209,81,162,219,192,193,194,175,238,160,114,63,152,112,80,57,224,223,133,195,174,111,137,196,197,113,198,164,190,107,154,37,58,199,108,101,128,117,88,115,243,232,91,163,45,79,169,181,245,125,131,100,246,240,144,141,247,241,132,20,142,242,244,140,95,271,19,283,288,270,276,265,273,17,302,299,304,292,306,9,294,18,172,278,284,293,275,165,277,286,290,161,272,6,70,74,71,280,291,54,202,305,285,301,26,155,168,281,75,295,289,297,94,282,296,298,204,1,207,2,300,287,166,303,25,279,274,143,126,184,185,21,307,186,85,147,110,118,124,56,78,130,34,150,153,104,8,103,136,7,92,210,102,99,106,33,129,182,157,29,188,122,119,36,12,134,120,187,189,4,16,212,146,96,32,31,86,145,127,121,211,35,22,23,203,11,201,89,53,178,5,15,263,90,87,139,84,239,105,176,248,249,109,264".split(
                    ","
                )
                random_location = str(random.choice(locations))
                print("Connecting to Random server")

        connect(random_location)
        time.sleep(2)
        keep_alive()
        VPN_CONNECTION_STATUS = "connected"
        VPN_CONNECTION_WATCHDOG_STOP.set()
        return True
    except:
        VPN_CONNECTION_STATUS = "none"
        VPN_CONNECTION_WATCHDOG_STOP.set()
        return False


def connect_non_us_random():
    try:

        def run_cmd(args):
            result = subprocess.run(
                [EXPRESSVPN_CMD] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            return result.stdout.strip(), result.stderr.strip()

        def connect(location=None):
            if location:
                out, err = run_cmd(["connect", location])
            else:
                out, err = run_cmd(["connect"])
            print(f"Express vpn: {out or err}")

        def disconnect():
            out, err = run_cmd(["disconnect"])
            print(f"Express vpn: {out or err}")

        disconnect()
        time.sleep(1)
        locations = "93,208,156,209,81,162,219,192,193,194,175,238,160,114,63,152,112,80,57,224,223,133,195,174,111,137,196,197,113,198,164,190,107,154,37,58,199,108,101,128,117,88,115,243,232,91,163,45,79,169,181,245,125,131,100,246,240,144,141,247,241,132,20,142,242,244,140,143,126,184,185,21,307,186,85,147,110,118,124,56,78,130,34,150,153,104,8,103,136,7,92,210,102,99,106,33,129,182,157,29,188,122,119,36,12,134,120,187,189,4,16,212,146,96,32,31,86,145,127,121,211,35,22,23,203,11,201,89,53,178,5,15,263,90,87,139,84,239,105,176,248,249,109,264".split(
            ","
        )
        random_location = str(random.choice(locations))

        connect(random_location)
        time.sleep(2)
        return True
    except:
        return False


def connect_us_random():
    try:

        def run_cmd(args):
            result = subprocess.run(
                [EXPRESSVPN_CMD] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            return result.stdout.strip(), result.stderr.strip()

        def connect(location=None):
            if location:
                out, err = run_cmd(["connect", location])
            else:
                out, err = run_cmd(["connect"])
            print(f"Express vpn: {out or err}")

        def disconnect():
            out, err = run_cmd(["disconnect"])
            print(f"Express vpn: {out or err}")

        disconnect()
        time.sleep(1)
        locations = [
            "95",
            "271",
            "19",
            "283",
            "288",
            "270",
            "276",
            "265",
            "273",
            "17",
            "302",
            "299",
            "304",
            "292",
            "306",
            "9",
            "294",
            "18",
            "172",
            "278",
            "284",
            "293",
            "275",
            "165",
            "277",
            "286",
            "290",
            "161",
            "272",
            "6",
            "70",
            "74",
            "71",
            "280",
            "291",
            "54",
            "202",
            "305",
            "285",
            "301",
            "26",
            "155",
            "168",
            "281",
            "75",
            "295",
            "289",
            "297",
            "94",
            "282",
            "296",
            "298",
            "204",
            "1",
            "207",
            "2",
            "300",
            "287",
            "166",
            "303",
            "25",
            "279",
            "274",
        ]

        random_location = str(random.choice(locations))

        connect(random_location)
        time.sleep(3)
        return True
    except:
        return False


def read_input_emails_data():
    try:
        df = pd.read_csv(emails_dir)
        # df = pd.read_csv(emails_dir, names=["email_address", "password", "x", 'y'])

        return df.to_dict(orient="records")
    except:
        return []


def read_input_emails_txt_data():
    try:
        df = pd.read_csv(emails_dir, sep=":", names=["email", "pass"])

        try:
            signing_emails = pd.read_csv("logs/signin_log.csv").email_acc.to_list()
        except:
            signing_emails = []

        try:
            accounts_emails = pd.read_csv("utils/accounts.csv").email_acc.to_list()
        except:
            accounts_emails = []

        processed_emails = list(set(signing_emails + accounts_emails))
        df = df[~df.email.apply(lambda x: x in processed_emails)]
        return df.to_dict(orient="records")
    except:
        return []


def load_proxies():
    with open("proxies_dir", "r") as f:
        content = f.read().split("\n")

    proxy_data = [
        {"proxy": f"{x[2]}:{x[3]}@{x[0]}:{x[1]}", "used": 0}
        for x in [proxy.split(":") for proxy in content]
    ]

    pd.DataFrame(proxy_data).to_json("utils/proxy.json", orient="records")


# def get_family_link() -> str:
#     try:
#         json_path = r"input_data\family_link.txt"
#         with open(json_path, "r", encoding="utf-8") as f:
#             data = json.load(f)

#         if not data:
#             return False, ""

#         least_used_link = min(data, key=lambda k: data[k])

#         data[least_used_link] += 1

#         with open(json_path, "w", encoding="utf-8") as f:
#             json.dump(data, f, indent=2)

#         return True, least_used_link
#     except:
#         return False, ""


def get_proxy():
    try:
        df = pd.read_json("utils/proxy.json")
        df = df.sort_values("used", ascending=True)

        proxy = df.iat[0, 0]
        df.iat[0, 1] = df.iat[0, 1] + 1
        df.to_json("utils/proxy.json", orient="records")
        return True, proxy
    except:
        return False, False


def rollback_proxy(proxy):
    try:
        _, proxy = get_proxy()
        df = pd.read_json("utils/proxy.json")

        df.iat[df[df.proxy == proxy].index[0], 1] = (
            df.iat[df[df.proxy == proxy].index[0], 1] - 1
        )

        df.to_json("utils/proxy.json", orient="records")

        return True, proxy
    except:
        return False, False


def get_new_profile_path():
    if os.path.exists(profile_dir):
        current_profiles = os.listdir(profile_dir)
        if not current_profiles:
            user_data_dir = os.path.abspath(profile_dir + "/1")
        else:
            user_data_dir = os.path.abspath(
                profile_dir + f"/{str(max([int(i) for i in current_profiles]) + 1)}"
            )

    return user_data_dir


def initialize_new_profile_driver():
    try:
        user_data_dir = ""
        proxy = "NO PROXY USED"
        if SAVE_COOKIES:
            driver = Driver()
        else:
            user_data_dir = "Cookies not saved. SAVE_COOKIES option turned off."
            driver = Driver()
        return (
            True,
            {
                "driver": _track_driver(driver),
                "user_path": user_data_dir,
                "proxy": proxy,
            },
            None,
        )
    except Exception as E:
        try:
            rollback_proxy(proxy)
        except:
            pass
        return False, f"Driver_init_error: {E}", None


def get_existing_profile_path(email):
    """
    Retrieve path for driver from csv
    """
    try:
        df = pd.read_csv("utils/accounts.csv")

        path = df[df["email_acc"] == email].profile_dir.values[0]
        if path:
            return True, path
        else:
            return False, False
    except:
        return False, False


def initialize_existing_profile_driver(email, profile_dir="", proxy=""):
    try:
        driver = Driver(
            uc=True,
            proxy=proxy,
            binary_location=chrome_location,
            user_data_dir=profile_dir,
            extension_dir=extension_dir,
            locale_code="en",
        )

        driver.maximize_window()

        return True, driver
    except Exception as E:
        try:
            driver.quit()
            time.sleep(0.5)
        except:
            pass
        return False, False


def is_captcha_page(driver):
    RECAPTCHA_IFRAME_ELEMENT = (By.CSS_SELECTOR, 'iframe[title="reCAPTCHA"]')

    try:
        WebDriverWait(driver, 3).until(
            EC.presence_of_element_located(RECAPTCHA_IFRAME_ELEMENT)
        )
        return True
    except:
        return False


def enter_email(driver, email_address, timeout=10):
    try:
        """
        Enters the email address in the email input box
        """
        wait_time = timeout
        EMAIL_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="email"]')

        email_input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(EMAIL_INPUT_ELEMENT)
        )

        email_input_element.clear()
        email_input_element.send_keys(email_address)
        time.sleep(0.5)
        return True
    except:
        return False


def click_next_button(driver):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'input[type="submit"]')

        next_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )

        next_button.click()

        return True
    except:
        return False


def click_looks_good_button(driver):
    """
    Clicks the looks good button.
    """
    try:
        button_element = (By.CSS_SELECTOR, 'input[id="iLooksGood"]')
        button = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(button_element)
        )
        button.click()
        return True
    except:
        return False


def click_next_button_rec_email(driver):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'input[type="submit"]')

        next_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});", next_button
        )

        next_button.click()
        return True, ""
    except:
        try:
            time.sleep(1)
            NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'input[type="submit"]')

            next_button = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
            )
            driver.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", next_button
            )

            next_button.click()
            return True, ""

        except Exception as E:
            return False, E


def click_password_next_button(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

        next_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )

        next_button.click()
        return True
    except:
        return False


def is_your_account_has_been_locked_page(driver):
    """
    Checks if the page is YOUR ACCOUNT HAS BEEN LOCKED
    """
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')

        title_element = WebDriverWait(driver, wait_time / 3).until(
            EC.visibility_of_element_located(TITLE_ELEMENT)
        )
        if "your account has been locked" in title_element.text.lower():
            return True
        else:
            return False
    except:
        return False


def funcaptcha_present(driver):
    """
    Checks if captcha is present
    """
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')

        title_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(TITLE_ELEMENT)
        )
        time.sleep(6)
        title_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(TITLE_ELEMENT)
        )
        if "help us beat the robots" in title_element.text.lower():
            return True
        else:
            return False
    except:
        return False


def wait_funcaptcha_bypass(driver):
    """
    Checks if the page is captcha page and waits till bypass
    """
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')
        retries = 0

        while retries < (round(CATCHA_WAIT_TIME / 5)):
            try:
                title_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(TITLE_ELEMENT)
                )
                time.sleep(2)
                if "help us beat the robots" in title_element.text.lower():
                    time.sleep(3)
                else:
                    return True
            except:
                return True
            retries += 1
        return False
    except:
        return False


def click_next_button_locked_page(driver):
    """
    Clicks the next button on your account has been locked page
    """
    try:
        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[id="StartAction"]')

        next_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )

        next_button.click()
        return True
    except:
        return False


def enter_phone_number_and_click_next_microsoft(driver, phone_number):
    """
    Enters phone number and clicks next
    """
    try:
        # COUNTRY_SELECT_ELEMENT = (
        #     By.CSS_SELECTOR,
        #     'select[id="DisplayPhoneCountryISO"]',
        # )
        COUNTRY_SELECT_ELEMENT = (By.CSS_SELECTOR, 'select[id="phoneCountry"]')

        country_select_element = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(COUNTRY_SELECT_ELEMENT)
        )

        # data = []
        # for option in Select(country_select_element).options:
        #     value = option.get_attribute("value")
        #     text = option.text

        #     data.append((text, value))
        #     print(value, text)

        # df = pd.DataFrame(data, columns=["country", "code"])
        # df.country = df.country.str.lower()
        # df.country = df.country.replace(r"\s*\([^)]*\)", "", regex=True)
        # df.to_csv('utils/microsoft_country_codes.csv', index=False)

        df = pd.read_csv("utils/microsoft_country_codes.csv")
        df.set_index("country", inplace=True)

        country_value_dict = df.to_dict()["code"]
        # df.to_dict(orient='records')

        # country_value_dict = {
        #     "columbia": "CO",
        #     "indonesia": "ID",
        #     "spain": "ES",
        #     "portugal": "PT",
        #     "slovenia": "SI",
        #     "netherlands": "NL",
        #     "chile": "CL",
        # }
        c_val = country_value_dict.get(PREFERRED_SMS_COUNTRY.lower())
        # country_value_dict.get('senegal')
        Select(country_select_element).select_by_value(c_val)

        time.sleep(0.5)
        PHONE_NUMBER_ELEMENT = (By.CSS_SELECTOR, 'input[placeholder="Phone number"]')

        phone_number_element = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(PHONE_NUMBER_ELEMENT)
        )

        # time.sleep(0.5)
        # phone_number_element.send_keys(Keys.BACKSPACE * 20)
        time.sleep(1)
        for i in str(phone_number):
            phone_number_element.send_keys(i)
            time.sleep(random.random())

        time.sleep(1)

        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

        next_element = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(NEXT_BUTTON_ELEMENT)
        )

        next_element.click()

        return True
    except:
        return False


def bypassed_funcaptcha_to_code_page(driver):
    """
    CHECKS IF ITS THE CODE INPUT PAGE
    """
    try:
        CODE_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[placeholder="Enter code"]')

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CODE_INPUT_ELEMENT)
        )
        return True
    except:
        return False


def enter_sent_code(driver, code):
    """
    Clicks the next button on your account has been locked page
    """
    try:
        CODE_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[placeholder="Enter code"]')

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CODE_INPUT_ELEMENT)
        )

        input_element.clear()
        input_element.send_keys(str(code))
        time.sleep(0.5)
        NEXT_BTN_ELEMENT = (By.CSS_SELECTOR, 'button[id="nextButton"]')

        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        return True
    except:
        return False


def click_next_if_acc_unblocked(driver):
    """
    Clicks the next button if otp-verification is successfull
    """
    try:
        HEADER_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')

        header_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )
        time.sleep(3)
        header_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )

        if header_element.text.lower().startswith("your account has been unblocked"):
            NEXT_BTN_ELEMENT = (By.CSS_SELECTOR, 'button[id="FinishAction"]')

            next_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(NEXT_BTN_ELEMENT)
            )
            next_btn_element.click()
            return True
        else:
            return False
    except:
        return False


def is_try_another_verification_method(driver):
    """
    Clicks the next button on your account has been locked page
    """
    try:
        HEADER_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')

        header_element = WebDriverWait(driver, 3).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )

        if header_element.text.lower().startswith("try another verification method"):
            return True
        else:
            return False

    except:
        return False


def click_back_to_phone_number_button(driver):
    """
    Clicks the back button after not receiving verification code
    """
    try:
        BACK_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="Back"]')

        back_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BACK_BUTTON_ELEMENT)
        )

        back_button.click()
        return True
    except:
        return False


def is_protect_your_account_page(driver):
    """
    Checks if the page is protect your account
    """
    title_selectors = (
        (By.CSS_SELECTOR, 'div[id="iPageTitle"]'),
        (By.CSS_SELECTOR, 'h1[data-testid="title"]'),
    )

    for _ in range(5):
        for title_selector in title_selectors:
            try:
                title_element = WebDriverWait(driver, 1).until(
                    EC.visibility_of_element_located(title_selector)
                )
            except:
                continue

            title_text = title_element.text.lower()
            if "help protect your account" in title_text:
                click_password_next_button(driver)
                return True
            if "protect your account" in title_text:
                return True
            return False

        time.sleep(2)

    return False


def lets_protect_your_account_banner_page(driver):
    """
    Checks if the page is protect your account without any actions, and clicks next
    """
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[id="iPageTitle"]')

        title_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(TITLE_ELEMENT)
        )
        if "protect your account" in title_element.text.lower():
            PARAGRAPH_ELEMENT = (By.CSS_SELECTOR, 'p[id="idPwdSectioDescrp"]')

            p_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(PARAGRAPH_ELEMENT)
            )

            if "add another way to verify it's you" in p_element.text.lower():
                click_next_button(driver)

            return True
        else:
            return False
    except:
        return False


def invalid_code(driver):
    """
    Checks if the code entered output an error
    """
    try:
        ERROR_ELEMENT = (By.CSS_SELECTOR, 'div[class="alert alert-error ErrMsg"]')

        error_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ERROR_ELEMENT)
        )
        if "code didn't work" in error_element.text.lower():
            return True
        else:
            return False
    except:
        return False


def select_alternate_email_option(driver):
    """
    Selects 'An alternate email address' option
    """
    try:
        PROTECTION_OPTIONS_ELEMENT = (By.CSS_SELECTOR, 'select[id="iProofOptions"]')

        options_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(PROTECTION_OPTIONS_ELEMENT)
        )

        Select(options_element).select_by_value("Email")
        return True
    except:
        try:
            PROTECTION_OPTIONS_ELEMENT = (By.CSS_SELECTOR, 'input[type="email"]')

            options_element = WebDriverWait(driver, wait_time / 2).until(
                EC.visibility_of_element_located(PROTECTION_OPTIONS_ELEMENT)
            )
            return True
        except:
            try:
                PROTECTION_OPTIONS_ELEMENT = (By.CSS_SELECTOR, 'input[type="text"]')

                options_element = WebDriverWait(driver, wait_time / 2).until(
                    EC.visibility_of_element_located(PROTECTION_OPTIONS_ELEMENT)
                )
                return True
            except:
                return False


def accept_tempmail_consent(driver):
    try:
        CONSENT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="Consent"]')

        consent_element = WebDriverWait(driver, 3).until(
            EC.visibility_of_element_located(CONSENT_BUTTON_ELEMENT)
        )

        consent_element.click()
    except:
        pass


def open_new_tempmail_tab(driver):
    try:
        driver.switch_to.new_window("tab")
        # driver.window_handles
        driver.get(TEMPMAIL_URL)

        accept_tempmail_consent(driver)
        return True
    except:
        return False


def fetch_email_from_tempmail_tab(driver):
    try:
        retries = 0
        EMAIL_ELEMENT = (By.CSS_SELECTOR, 'input[id="email"]')
        accept_tempmail_consent(driver)
        while retries < round(EMAIL_WAIT_TIME / 3):
            email_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(EMAIL_ELEMENT)
            )

            email_address = email_element.get_attribute("value")

            if email_address != "":
                return True, email_address

            time.sleep(3)

        return False, "Tempmail-error"

    except:
        return False, False


def get_email_from_tempmail(driver):
    try:
        open_new_tempmail_tab(driver=driver)
        status, email_address = fetch_email_from_tempmail_tab(driver=driver)

        if status:
            return True, email_address
        else:
            return False, f"EE:{email_address}"
    except:
        return False, False
    finally:
        try:
            driver.switch_to.window(driver.window_handles[0])
        except:
            pass


def get_email_code(driver):
    """
    Retrieves code sent to temp-mail next tab
    """
    try:
        driver.switch_to.window(driver.window_handles[1])

        EMAIL_ELEMENT = (
            By.CSS_SELECTOR,
            'ul[class="email-list grow overflow-x-hidden absolute w-full min-h-full"] > li',
        )

        REFRESH_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[data-qa="refresh-button"]',
        )

        retries = 0
        accept_tempmail_consent(driver)
        while retries < round(EMAIL_WAIT_TIME / 3):
            try:
                email_elements = WebDriverWait(driver, 1).until(
                    EC.visibility_of_all_elements_located(EMAIL_ELEMENT)
                )

                code = [
                    re.search(r"Security code:\s*(\d{6})", i.text).group(1)
                    for i in email_elements
                    if "microsoft account team" in i.text.lower()
                ]
                if code:
                    return True, code[0]
            except:
                pass
            time.sleep(3)
            try:
                # click_refresh
                refresh_btn = WebDriverWait(driver, 1).until(
                    EC.presence_of_element_located(REFRESH_BTN_ELEMENT)
                )
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});", refresh_btn
                )

                refresh_btn.click()
            except:
                pass

            retries += 1

        return False, False

    except:
        return False, False
    finally:
        try:
            driver.switch_to.window(driver.window_handles[0])
        except:
            pass


def enter_code(driver, code):
    try:
        """
        Enters the email address in the email input box
        """
        wait_time = 5
        INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[placeholder="Code"]')

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(INPUT_ELEMENT)
        )

        input_element.clear()
        input_element.send_keys(code)
        time.sleep(0.5)
        return True
    except:
        return False


def enter_code_and_click_next_after_pass_change(driver, code):
    try:
        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(
                (By.CSS_SELECTOR, 'input[id="codeEntry-0"]')
            )
        )
        input_element.clear()
        input_element.send_keys(code)
        time.sleep(0.5)
        return True
    except:
        return False


def wait_till_captcha_bypass(driver):
    try:
        retries = 0
        while is_captcha_page(driver) and retries < 40:
            # print("Captcha present, waiting for solution")
            time.sleep(3)
            retries += 1
        if is_captcha_page(driver):
            return False
        else:
            return True
    except:
        return False


def click_stay_signed_in_button(driver):
    """
    Clicks the stay signed in button after login
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[data-testid="primaryButton"]')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
        return True
    except:
        return False


def click_next_if_a_quick_note_page(driver):
    """
    Clicks the stay signed in button after login
    """
    try:
        HEADER_ELEMENT = (By.CSS_SELECTOR, 'span[role="heading"]')

        header_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )
        time.sleep(3)
        header_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )

        if header_element.text.lower().startswith(
            "a quick note about your microsoft account"
        ):
            BUTTON_ELEMENT = (By.CSS_SELECTOR, 'div[id="StickyFooter"]>button')

            button = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(BUTTON_ELEMENT)
            )

            button.click()

            time.sleep(1)
            button = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(BUTTON_ELEMENT)
            )

            button.click()

            return True
        else:
            return False
    except:
        return False


def close_poppup_after_login(driver):
    """
    Clossed popups after login
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="Close"]')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
        return True
    except:
        return False


def successfull_login_page(driver):
    try:
        ELEMENT = (By.CSS_SELECTOR, 'div[id="meInitialsButton"]')

        element = WebDriverWait(driver, 60).until(
            EC.visibility_of_element_located(ELEMENT)
        )

        return True

    except:
        return False


def sync_family_links_to_json():
    # Read links from txt
    txt_path = "input_data/family_link.txt"
    json_path = "utils/family_links.json"
    with open(txt_path, "r", encoding="utf-8") as f:
        links = {line.strip() for line in f if line.strip()}

    # Load existing JSON or initialize
    if os.path.exists(json_path):
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

            data = {i[0]: i[1] for i in data.items() if i[0] in links}

    else:
        data = {}

    # Add only new links
    for link in links:
        if link not in data:
            data[link] = 0

    # Save back to JSON
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    return data


def get_family_link():
    with lock:
        try:

            def fetch_processing_links():
                conn = get_db_connection()
                if conn is None:
                    raise Exception("Unable to connect to database.")
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT link FROM familybot_processing_family_links WHERE server_ip = %s AND LOWER(country) = %s",
                    (SERVER_IP, PREFERRED_SMS_COUNTRY.lower()),
                )
                links = [row[0] for row in cursor.fetchall()]
                cursor.close()
                conn.close()
                return links

            processing_links = execute_db_action(fetch_processing_links)
            if processing_links:
                for processing_link in processing_links:
                    execute_db_action(
                        lambda processing_link=processing_link: (
                            return_link_to_extracted_family_links_table(processing_link)
                        )
                    )

            def fetch_extracted_links():
                conn = get_db_connection()
                if conn is None:
                    raise Exception("Unable to connect to database.")
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT link, country FROM familybot_extracted_family_links WHERE LOWER(country) = %s ORDER BY link_id desc",
                    (PREFERRED_SMS_COUNTRY.lower(),),
                )
                result = cursor.fetchall()
                cursor.close()
                conn.close()
                return result

            links = execute_db_action(fetch_extracted_links)
            if not links:
                return False, "NO_LINK"

            for link, country in links:

                def fetch_times_used():
                    conn = get_db_connection()
                    if conn is None:
                        raise Exception("Unable to connect to database.")
                    cursor = conn.cursor()
                    cursor.execute(
                        "SELECT times_used FROM link_stats WHERE link = %s  LIMIT 1",
                        (link,),
                    )
                    row = cursor.fetchone()
                    cursor.close()
                    conn.close()
                    return row[0] if row else 0

                times_used = execute_db_action(fetch_times_used)
                if times_used >= 5:
                    successfully_worked_links(link)
                else:
                    if move_family_link_to_processing(link, country):
                        return True, link
                    else:
                        continue

            return False, "NO_LINK"
        except Exception as e:
            print(f"Error in get_family_link: {e}")
            return False, ""


def move_family_link_to_processing(link, country):
    def action():
        conn = get_db_connection()
        if conn is None:
            raise Exception("Unable to connect to database.")
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO familybot_processing_family_links (server_ip, bot_type, date_time, link, country) VALUES (%s, %s, %s, %s, %s)",
            (SERVER_IP, BOT_TYPE, datetime.now(), link, country),
        )
        cursor.execute(
            "DELETE FROM familybot_extracted_family_links WHERE link = %s",
            (link,),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True

    try:
        return execute_db_action(action)
    except Exception as e:
        print(f"Error in move_family_link_to_processing: {e}")
        return False


def return_link_to_extracted_family_links_table(link):
    def action():
        conn = get_db_connection()
        if conn is None:
            raise Exception("Unable to connect to database.")
        cursor = conn.cursor()

        cursor.execute(
            "INSERT INTO familybot_extracted_family_links (server_ip, bot_type, date_time, email, `pass`, recovery, link, country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                SERVER_IP,
                BOT_TYPE,
                datetime.now(),
                "processing",
                "processing",
                "processing",
                link,
                PREFERRED_SMS_COUNTRY.lower(),
            ),
        )
        cursor.execute(
            "DELETE FROM familybot_processing_family_links WHERE link = %s",
            (link,),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True

    try:
        return execute_db_action(action)
    except Exception as e:
        print(f"Error in return_link_to_extracted_family_links_table: {e}")
        return False


def get_family_link_old(driver):
    with lock:
        try:
            with open(r"input_data\family_link.txt", "r", encoding="utf-8") as f:
                data = [i for i in f.read().split("\n") if i.strip()]

            if not data:
                return False, "NO_LINK"

            link = data[0]

            try:
                stats = {}
                with open("output_data/link_stats.txt", "r") as f:
                    for line in f:
                        if ":" in line:
                            lnk, count = line.strip().rsplit(":", 1)
                            stats[lnk] = int(count)

                if stats.get(link, 0) >= 5:
                    successfully_worked_links(link)
                    if len(data) > 1:
                        link = data[1]
                    else:
                        return False, "NO_LINK"
            except:
                pass

            return True, link
        except:
            return False, ""


def update_link_usage_times(link):
    try:
        conn = get_db_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        cursor.execute("SELECT times_used FROM link_stats WHERE link = %s", (link,))
        result = cursor.fetchone()
        if result:
            cursor.execute(
                "UPDATE link_stats SET times_used = times_used + 1, server_ip = %s, bot_type = %s, date_time = %s WHERE link = %s",
                (SERVER_IP, BOT_TYPE, datetime.now(), link),
            )
        else:
            cursor.execute(
                "INSERT INTO link_stats (server_ip, bot_type, date_time, link, times_used) VALUES (%s, %s, %s, %s, %s)",
                (SERVER_IP, BOT_TYPE, datetime.now(), link, 1),
            )
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in update_link_usage_times: {e}")


def update_link_mother_details(new_profile_data, invite_url):
    try:

        def action():
            conn = get_db_connection()
            if conn is None:
                raise Exception("Unable to connect to database.")
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT email, `pass`, recovery FROM familybot_extracted_family_links_history WHERE link = %s ORDER BY link_id DESC LIMIT 1",
                (invite_url,),
            )
            result = cursor.fetchone()
            cursor.close()
            conn.close()
            return result

        result = execute_db_action(action)
        if not result:
            return False

        mother_email = result.get("email")
        mother_password = result.get("pass")
        mother_recovery = result.get("recovery")

        account_email = new_profile_data.get("email_acc") or new_profile_data.get(
            "email"
        )
        if not account_email:
            return False

        return update_accounts_data(
            email=account_email,
            premium_mother_email=mother_email,
            premium_mother_password=mother_password,
            premium_mother_recovery=mother_recovery,
        )
    except Exception as e:
        print(f"Error in update_link_mother_details: {e}")
        return False


def not_working_links(link):
    try:
        conn = get_db_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO expired_family_links (server_ip, bot_type, date_time, link) VALUES (%s, %s, %s, %s)",
            (SERVER_IP, BOT_TYPE, datetime.now(), link),
        )
        cursor.execute(
            "DELETE FROM familybot_processing_family_links WHERE link = %s", (link,)
        )
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in not_working_links: {e}")


def successfully_worked_links(link):
    try:
        conn = get_db_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO used_5_times_family_links (server_ip, bot_type, date_time, link) VALUES (%s, %s, %s, %s)",
            (SERVER_IP, BOT_TYPE, datetime.now(), link),
        )
        cursor.execute(
            "DELETE FROM familybot_extracted_family_links WHERE link = %s", (link,)
        )
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in successfully_worked_links: {e}")


# email_data = data[0]
def processed_email_old(email_data):
    try:
        email_str = f"{email_data.get('email')}:{email_data.get('pass')}"

        with open("input_data/processed_emails.txt", "a", encoding="utf-8") as file:
            file.write(email_str + "\n")
        with open("input_data/emails.txt", "r", encoding="utf-8") as file:
            lines = file.readlines()

        cleaned_lines = [line for line in lines if line.strip() != email_str.strip()]

        with open("input_data/emails.txt", "w", encoding="utf-8") as file:
            file.writelines(cleaned_lines)
    except:
        pass


def processed_email2(email_data):
    try:
        import mysql.connector

        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()

        # Insert into processed_emails
        insert_query = """
        INSERT INTO processed_emails2 (server_ip, bot_type,date_time, email, pass, recovery)
        VALUES (%s, %s, %s, %s, %s, %s)
        """
        cursor.execute(
            insert_query,
            (
                SERVER_IP,
                BOT_TYPE,
                datetime.now(),
                email_data.get("email"),
                email_data.get("pass"),
                email_data.get("recovery"),
            ),
        )

        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in processed_email2: {e}")
        pass


def locked_acc_sb(email_data):
    try:
        import mysql.connector

        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()

        # Insert into locked_acc
        insert_query = """
        INSERT INTO locked_acc (server_ip, bot_type,date_time, email, pass, recovery)
        VALUES (%s, %s, %s, %s, %s, %s)
        """
        cursor.execute(
            insert_query,
            (
                SERVER_IP,
                BOT_TYPE,
                datetime.now(timezone.utc),
                email_data.get("email"),
                email_data.get("pass"),
                email_data.get("recovery"),
            ),
        )

        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in locked_acc: {e}")
        pass


def processed_email(email_data):
    try:
        import mysql.connector

        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()

        # Insert into processed_emails
        insert_query = """
        INSERT INTO processed_emails (server_ip, bot_type,date_time, email, pass)
        VALUES (%s, %s, %s, %s, %s)
        """
        cursor.execute(
            insert_query,
            (
                SERVER_IP,
                BOT_TYPE,
                datetime.now(timezone.utc),
                email_data.get("email"),
                email_data.get("pass"),
            ),
        )

        # Delete from processing_emails
        delete_query = """
        DELETE FROM processing_emails
        WHERE server_ip = %s AND bot_type = %s AND email = %s 
        """
        cursor.execute(
            delete_query,
            (SERVER_IP, BOT_TYPE, email_data.get("email")),
        )

        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in processed_email: {e}")
        pass


def click_use_your_password_button(driver):
    """
    Clicks the use your password button
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'span[role="button"]')

        button_elements = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_all_elements_located(BUTTON_ELEMENT)
        )

        button_element = button_elements[
            [
                i.text.lower().startswith("use your password") for i in button_elements
            ].index(True)
        ]

        button_element.click()
        return True
    except:
        return False


def click_join_family_link_btn(driver, new_profile_data):
    try:
        button = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, 'button[aria-label="Join now"]')
            )
        )
        time.sleep(1)
        button.click()
        time.sleep(5)

        return True
    except:
        try:
            button = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, 'button[aria-label="Sign in"]')
                )
            )

            button.click()

            password = new_profile_data.get("pass", "")
            recovery = new_profile_data.get("recovery_email", "")
            email = new_profile_data.get("email", "")
            time.sleep(2)
            while click_looks_good_button(driver):
                time.sleep(3)
                print(f"{email} : Clicked looks good button")
            # time.sleep(3)
            # click_looks_good_button(driver)
            click_existing_account_smtp(driver)
            click_use_your_password_button(driver)
            enter_password(driver, password=password)
            click_password_next_button(driver)
            if password_use_unavailable(driver):
                click_send_code_to_recovery_email_button(driver)
                if enter_recovery_email_2(driver, recovery):
                    click_password_next_button(driver)
                    if email_login_limit_reached(driver):
                        print(f"{email} : Login limit reached. Using password.")
                        click_use_your_password_button(driver)
                        enter_password(driver, password)
                        click_password_next_button(driver)
                    else:
                        status, code = wait_for_code_by_recovery_mail(recovery)
                        if not status:
                            return False
                        enter_code_and_click_next_after_pass_change(driver, code)

            else:
                click_existing_account_smtp(driver)
                enter_password(driver, password=password)
                click_password_next_button(driver)

            click_looks_good_button(driver)
            button = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, 'button[aria-label="Join now"]')
                )
            )
            time.sleep(1)
            button.click()
            time.sleep(5)

            return True

        except:
            return False


def link_is_invalid(driver):
    try:
        INVALID_ELEMENT = (By.TAG_NAME, "h1")

        invalid = WebDriverWait(driver, 1).until(
            EC.visibility_of_element_located(INVALID_ELEMENT)
        )

        if invalid.text.lower() in [
            "try a different url",
            "looks like this invitation is invalid",
            "looks like this invitation link is not working",
        ]:
            return True

        return False
    except:
        return False


def link_is_full(driver):
    try:
        INVALID_ELEMENT = (By.TAG_NAME, "h1")

        invalid = WebDriverWait(driver, 1).until(
            EC.visibility_of_element_located(INVALID_ELEMENT)
        )

        if invalid.text.lower() in [
            "hmm... it looks like the family group is full",
        ]:
            return True

        return False
    except:
        return False


def sucessfully_joined_microsoft_premium(driver):
    try:
        CONGRATULATIONS_ELEMENT = (By.CSS_SELECTOR, "h1")

        label_element = WebDriverWait(driver, 1).until(
            EC.visibility_of_element_located(CONGRATULATIONS_ELEMENT)
        )

        if (
            label_element.text.lower().startswith("you’ve already joined")
            or label_element.text.lower().startswith("congratulations")
            or label_element.text.lower().startswith(
                "looks like you already have a subscription"
            )
            or label_element.text.lower().startswith(
                "hmm... it looks like you're already in a family group"
            )
        ):
            # time.sleep(1)
            if click_join_fahm_2_sb(driver):
                time.sleep(20)
                return False
            return True

        elif label_element.text.lower().startswith(
            "looks like there aren’t any subscriptions available"
        ):
            return False

        return False
    except:
        return False


def looks_like_there_arent_microsoft_premium(driver):
    try:
        CONGRATULATIONS_ELEMENT = (By.CSS_SELECTOR, "h1")

        label_element = WebDriverWait(driver, 1).until(
            EC.visibility_of_element_located(CONGRATULATIONS_ELEMENT)
        )

        if label_element.text.lower().startswith(
            "looks like there aren’t any subscriptions available"
        ):
            return True

        return False
    except:
        return False


def use_link_to_join_family_acc(driver, new_profile_data):
    try:
        status, invite_url = get_family_link()
        email_address = new_profile_data.get("email")

        if status:
            _check_shutdown_requested()
            print("Using family url to join.")
            driver.get(invite_url)

            check_btn_retries = 0
            proceed = False
            while (check_btn_retries < 15) and (not proceed):
                _check_shutdown_requested()
                if click_join_family_link_btn(driver, new_profile_data):
                    # update_link_usage_times(invite_url)
                    print(
                        f"{email_address}: Clicked join now button. Waiting for success message"
                    )
                    proceed = True
                elif sucessfully_joined_microsoft_premium(driver):
                    print(f"{email_address}: Successfully joined Microsoft Premium.")
                    proceed = True
                elif link_is_invalid(driver):
                    print(f"{email_address}: Link is invalid.")
                    not_working_links(invite_url)
                    return False

                time.sleep(1)
                check_btn_retries += 1

            if not proceed:
                print(
                    f"{email_address}: Loading timeout. Join now button not present. Link is invalid label not present"
                )
                # not_working_links(invite_url)
                return False

            success_message_retries = 0
            while success_message_retries < 20:
                _check_shutdown_requested()
                if sucessfully_joined_microsoft_premium(driver):
                    # Update mother details here
                    if update_link_mother_details(new_profile_data, invite_url):
                        print(f"{email_address}: Saved premium mother details")
                    else:
                        print(f"{email_address}: Could not save premium mother details")
                    if return_link_to_extracted_family_links_table(invite_url):
                        print(
                            f"{email_address}: Returned link to extracted_family_links table"
                        )
                    update_link_usage_times(invite_url)
                    print(
                        f"{email_address}: Successfully joined premium using family link"
                    )
                    return True
                elif looks_like_there_arent_microsoft_premium(driver):
                    print(
                        f"{email_address}: 'Looks like there aren’t any subscriptions available' displayed. "
                    )
                    not_working_links(invite_url)

                    return False

                elif link_is_invalid(driver):
                    print(f"{email_address}: Link is invalid.")
                    not_working_links(invite_url)
                    return False
                elif link_is_full(driver):
                    print(f"{email_address}: Family group is full.")
                    successfully_worked_links(invite_url)
                    return False

                success_message_retries += 1
                _check_shutdown_requested()
                time.sleep(1.5)

            print(
                f"{email_address}: Waited for congratulations message and timed out after a minute"
            )
            return False
        else:
            if invite_url == "NO_LINK":
                print(f"NO family urls for preferred country: {PREFERRED_SMS_COUNTRY}")
                try:
                    _check_shutdown_requested()
                    driver.quit()
                except:
                    pass
                # os._exit(1)
                return "NO_LINK"
            else:
                print("Unable to get family url.")
                return False

    except Exception as E:
        _check_shutdown_requested()
        print(f"Exception: {E}")
        return False


def join_family_acc(driver, new_profile_data):
    retries = 0
    while retries < 5:
        _check_shutdown_requested()
        join_status = use_link_to_join_family_acc(driver, new_profile_data)
        if join_status == "NO_LINK" or (
            isinstance(join_status, tuple)
            and len(join_status) > 1
            and join_status[1] == "NO_LINK"
        ):
            return "NO_LINK"
        if join_status is True:
            return True

        retries += 1
        # connect_us_random()
        time.sleep(1)
    return False


def click_existing_account_on_login(driver):
    """
    Selects currently logged in account
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'div[id="newSessionLink"]')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
        return True
    except:
        return False


def close_outlook_poppup(driver):
    """
    closes popup
    """

    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[class="fui-Button r1alrhcs"]')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
    except:
        pass


def go_to_outlook(driver):
    """
    goes to outlook using url
    """
    try:
        driver.get(OUTLOOK_URL)
        # click_inbox_button(driver)
        return True
    except:
        return False


def get_bitly_code_from_email(driver):
    """
    Gets the code from email
    """
    try:
        # click_inbox_button(driver)
        retries = 0
        EMAIL_ELEMENTS = (By.CSS_SELECTOR, 'div[role="option"]')

        while retries < round(EMAIL_WAIT_TIME / 3):
            try:
                email_elements = WebDriverWait(driver, 1).until(
                    EC.presence_of_all_elements_located(EMAIL_ELEMENTS)
                )

                email_text_content = [
                    email_element.get_attribute("aria-label")
                    for email_element in email_elements
                ]

                valid_code = [
                    re.search(r" code:\s*(\d{6})", each_item).group(1)
                    for each_item in email_text_content
                    if "bitly" in each_item.lower()
                ]

                if valid_code:
                    # print(f"Bitly code: {valid_code[0]}")
                    return True, valid_code[0]

                # if retries % 10 == 0:
                #     go_to_outlook(driver)
                #     time.sleep(1)

                # if retries % 2 == 0:
                #     click_outlook_inbox_other(driver)
                # else:
                #     # click_inbox_button(driver)
                #     click_focused_button(driver)
            except:
                pass

            try:
                if retries % 2 == 0:
                    click_outlook_inbox_other(driver)
                else:
                    pass
                    # click_focused_button(driver)

                if retries % 10 == 0:
                    go_to_outlook(driver)
                    time.sleep(1)
            except:
                pass
            time.sleep(3)
            retries += 1

        return False, False
    except:
        return False, False


def enter_bitly_code(driver, code):
    try:
        """
        Enters the verification code sent to email to bitly
        """
        # wait_time = 30
        INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[aria-required="true"]')

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(INPUT_ELEMENT)
        )

        input_element.clear()
        input_element.send_keys(code)
        time.sleep(0.5)
        return True
    except:
        return False


def bitly_click_verify_button(driver):
    try:
        CREATE_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

        create_button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREATE_BUTTON_ELEMENT)
        )

        create_button.click()
        return True
    except:
        return False


def click_outlook_inbox_other(driver):
    try:
        # click_inbox_button(driver)
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[name="Other"]')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
        return True
    except:
        return False


def bitly_remind_me_later_button(driver):
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'div[class="remind-me-later"] > button')

        button = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button.click()
        return True
    except:
        return False


def create_a_link_using_bitly(driver, link):
    """
    Creates a short link using bitly
    """
    try:
        create_link_page = "https://app.bitly.com"
        driver.get(create_link_page)

        URL_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[id="destination-url"]')
        SHORTENED_URL = (By.CSS_SELECTOR, 'a[rel="noreferrer"]')
        CREATE_NEW_BUTTON_LINK = (
            By.CSS_SELECTOR,
            'button[class="orb-button default create-btn"]',
        )
        CREATE_BITLY_LINK = (
            By.CSS_SELECTOR,
            'div[class="quick-create-buttons"] > button',
        )
        create_btn = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREATE_NEW_BUTTON_LINK)
        )
        create_btn.click()
        time.sleep(1)

        new_link_btn = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREATE_BITLY_LINK)
        )

        new_link_btn.click()

        time.sleep(1)

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(URL_INPUT_ELEMENT)
        )

        input_element.clear()
        input_element.send_keys(link)
        bitly_click_verify_button(driver)

        url_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(SHORTENED_URL)
        )

        shortened_url = url_element.get_attribute("href")
        return True, shortened_url

    except:
        return False, False


def sign_up_to_bitly_and_verify_otp(driver, email_address, password):
    """
    Signs in to bitly
    """
    try:
        # open 2 tabs, tab one for outlook, tab two for bitly
        driver.switch_to.window(driver.window_handles[0])
        go_to_outlook(driver)
        close_outlook_poppup(driver)

        driver.switch_to.new_window("tab")
        driver.switch_to.window(driver.window_handles[1])
        # go_to_bitly(driver)

        # signup_status = sign_up_to_bitly(driver, email_address, password)
        signup_status = True
        driver.switch_to.window(driver.window_handles[0])

        if signup_status:
            status, code = get_bitly_code_from_email(driver)

            if status:
                driver.switch_to.window(driver.window_handles[1])
                enter_bitly_code(driver, str(code))
                time.sleep(0.5)
                bitly_click_verify_button(driver)
                time.sleep(0.5)
                bitly_remind_me_later_button(driver)

                return True

        return False
    except:
        return False


def login_to_bitly(driver, bitly_email, bitly_password):
    try:
        bitly_login_url = "https://bitly.com/a/sign_in"
        driver.get(bitly_login_url)

        # Enter Email
        try:
            INPUT_ELEMENT = (By.CSS_SELECTOR, 'label[class="css-dqxkk4"] > input')

            email_input = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(INPUT_ELEMENT)
            )

            email_input.send_keys(bitly_email)
        except:
            pass

        # Enter password
        try:
            time.sleep(1)
            INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="password"]')

            password_input = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(INPUT_ELEMENT)
            )

            password_input.send_keys(bitly_password)
        except:
            pass

        # Click create free account
        try:
            time.sleep(1)
            CREATE_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

            create_button = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(CREATE_BUTTON_ELEMENT)
            )

            create_button.click()
        except:
            pass
        return True
    except:
        return False


def sign_up_bitly_2(driver, email_address, password):
    try:
        password = password + "A1!"  # To meet bitly's password rules

        print(f"{email_address}: Signing up to bitly...")
        signup_status = sign_up_to_bitly_and_verify_otp(driver, email_address, password)
        if signup_status:
            print(f"{email_address}: Successfully signed up to bitly")
            update_accounts_data(
                email=email_address,
                has_bitly_account="YES",
                bitly_acc_password=password,
            )
            return True
        else:
            update_accounts_data(
                email=email_address,
                has_bitly_account="NO",
                bitly_acc_password="",
            )
            return False
    except:
        return False


def sign_up_bitly_thread(profile_data):
    try:
        email_address = profile_data.get("email_acc")
        password = profile_data.get("password")
        password = password + "A1!"  # To meet bitly's password rules
        profile_dir = profile_data.get("profile_dir")
        proxy_used = profile_data.get("proxy_used")

        # GET THE PROFILE WITH THIS EMAIL
        print(f"{email_address}: Initialising existing driver")

        status, driver = initialize_existing_profile_driver(
            email=email_address, profile_dir=profile_dir, proxy=proxy_used
        )
        if status:
            print(f"{email_address}: Successfully initialising driver. Signing up...")
            signup_status = sign_up_to_bitly_and_verify_otp(
                driver, email_address, password
            )
            if signup_status:
                print(f"{email_address}: Successfully signed up to bitly")
                update_accounts_data(
                    email=email_address,
                    has_bitly_account="YES",
                    bitly_acc_password=password,
                )
    except:
        return False
    finally:
        try:
            driver.quit()
        except:
            pass


def enter_password(driver, password):
    try:
        PASSWORD_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="password"]')

        time.sleep(0.5)
        password_input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(PASSWORD_INPUT_ELEMENT)
        )
        password_input_element.clear()
        password_input_element.send_keys(password)

        return True
    except:
        return False


def wrong_password_error_displayed(driver):
    """
    Checks if wrong password label appears.
    """
    try:
        WRONG_PASSWORD_INPUT_ELEMENT = (By.CSS_SELECTOR, 'div[jsname="B34EJ"]')

        incorrect_password_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(WRONG_PASSWORD_INPUT_ELEMENT)
        )

        if incorrect_password_element.text.lower().startswith("wrong"):
            return True
        else:
            return False
    except:
        return False


def password_use_unavailable(driver):
    """
    Checks if the password is unavailable label appears.
    """
    try:
        PASSWORD_UNAVAILABLE_ELEMENT = (By.CSS_SELECTOR, 'div[role="alert"]')

        unavailable_password_element = WebDriverWait(driver, 4).until(
            EC.visibility_of_element_located(PASSWORD_UNAVAILABLE_ELEMENT)
        )

        if unavailable_password_element.text.lower().startswith(
            "password sign-in isn't available"
        ):
            return True
        else:
            return False
    except:
        return False


def invalid_phone_number(driver):
    """
    Checks if 'This phone number can't be used for verification' label appears.
    """
    try:
        WRONG_PASSWORD_INPUT_ELEMENT = (By.CSS_SELECTOR, 'div[jsname="B34EJ"]')

        incorrect_password_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(WRONG_PASSWORD_INPUT_ELEMENT)
        )

        return True
    except:
        return False


def signin_error(driver):
    try:
        COULDNT_SIGN_IN_ELEMENT = (By.CSS_SELECTOR, 'h1[id="headingText"]')
        element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(COULDNT_SIGN_IN_ELEMENT)
        )

        if element.text.lower().startswith("couldn’t sign you in"):
            return True

    except:
        return False


def click_confirm_recovery_email_button(driver):
    """
    Clicks confirm recovery email button
    """
    try:
        try:
            CONFIRM_RECOVERY_EMAIL_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'div[data-challengetype="12"][data-challengeid="6"]',
            )
            confirm_recovery_email_input_element = WebDriverWait(
                driver, wait_time
            ).until(
                EC.visibility_of_element_located(CONFIRM_RECOVERY_EMAIL_BTN_ELEMENT)
            )

            confirm_recovery_email_input_element.click()
            return True
        except:
            CONFIRM_RECOVERY_EMAIL_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'div[data-challengetype="12"]',
            )
            confirm_recovery_email_input_element = WebDriverWait(
                driver, wait_time
            ).until(
                EC.visibility_of_element_located(CONFIRM_RECOVERY_EMAIL_BTN_ELEMENT)
            )

            confirm_recovery_email_input_element.click()
            return True
    except:
        return False


def existing_number_to_confirm_code(driver):
    """
    Checks if there is an existing number to receive code
    """
    try:
        ELEMENT = (
            By.CSS_SELECTOR,
            'div[class="dMNVAe"]',
        )
        element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ELEMENT)
        )

        if "confirm the phone number you added to your account" in element.text.lower():
            return True

        else:
            return False

    except:
        return False


def click_try_another_way_button(driver):
    """
    Clicks try another way button
    """
    try:
        TRY_ANOTHER_WAY = (
            By.CSS_SELECTOR,
            'button[jsname="LgbsSe"]',
        )
        elements = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(TRY_ANOTHER_WAY)
        )

        element = elements[
            [
                True if i.text.lower().startswith("try another way") else False
                for i in elements
            ].index(True)
        ]
        element.click()
        return True
    except:
        return False


def click_cancel_button(driver):
    """
    Clicks cancel button
    """
    try:
        CANCEL = (
            By.CSS_SELECTOR,
            'button[aria-label="Cancel"]',
        )
        element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CANCEL)
        )
        element.click()
        return True
    except:
        return False


def click_skip_button(driver):
    """
    Clicks cancel button
    """
    try:
        SKIP = (
            By.CSS_SELECTOR,
            'button[aria-label="Skip"]',
        )
        element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(SKIP)
        )
        element.click()
        return True
    except:
        return False


def enter_recovery_email(driver, recovery_email):
    try:
        EMAIL_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="email"]')

        recovery_email_input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(EMAIL_INPUT_ELEMENT)
        )

        recovery_email_input_element.clear()
        recovery_email_input_element.send_keys(recovery_email)
        return True
    except:
        return False


def enter_recovery_email_2(driver, recovery_email):
    try:
        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, 'input[type="text"]'))
        )
        input_element.clear()
        input_element.send_keys(recovery_email)
        return True
    except:
        return False


def enter_phone_number(driver, phone_number):
    try:
        PHONE_NUMBER_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="tel"]')

        phone_number_input = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(PHONE_NUMBER_INPUT_ELEMENT)
        )

        phone_number_input.clear()
        phone_number_input.send_keys("+" + phone_number)
        return True
    except:
        return False


def phone_number_error(driver):
    try:
        PHONE_NUMBER_ERROR_ELEMENT = (By.CSS_SELECTOR, 'div[jsname="B34EJ"]')

        WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(PHONE_NUMBER_ERROR_ELEMENT)
        )
        return True

    except:
        return False


def click_next_if_is_updating_terms_page(driver):
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'h1[data-testid="title"]')

        title = WebDriverWait(driver, wait_time / 3).until(
            EC.presence_of_element_located(TITLE_ELEMENT)
        )
        time.sleep(3)
        title = WebDriverWait(driver, 2).until(
            EC.presence_of_element_located(TITLE_ELEMENT)
        )
        if title.text.lower().startswith("we're updating our terms"):
            try:
                NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

                next_button = WebDriverWait(driver, 2).until(
                    EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
                )

                next_button.click()
                return True
            except:
                return False

        return True

    except:
        return False


def enter_verification_code(driver, code):
    try:
        VERIFICATION_CODE_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="tel"]')
        verification_code = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(VERIFICATION_CODE_INPUT_ELEMENT)
        )

        verification_code.clear()
        verification_code.send_keys(code)
        return True
    except:
        return False


def profile_picture_element(driver):
    """
    Checks if login is successfull and profile is displayed
    """
    try:
        ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="change profile picture"]')
        element = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(ELEMENT)
        )

        return True
    except:
        return False


def add_new_number(
    activation_id,
    phone_number,
    used,
    activationCost,
    accounts_used_on,
    activationTime,
    activation_end_time,
):
    try:
        try:
            df = pd.read_json("utils/numbers.json")
        except:
            df = pd.DataFrame(
                columns=[
                    "activation_id",
                    "phone_number",
                    "used",
                    "activationCost",
                    "accounts_used_on",
                    "activationTime",
                    "activation_end_time",
                ]
            )

        df.loc[len(df)] = [
            activation_id,
            phone_number,
            used,
            activationCost,
            accounts_used_on,
            activationTime,
            activation_end_time,
        ]
        df.astype({"activation_id": int, "phone_number": int})

        df.to_json("utils/numbers.json", orient="records")

        return True
    except:
        return False


def update_number_details(activation_id, phone_number, account_used_on):
    """
    Updates the phone status(phone number used by which email) in the numbers json file
    """
    try:
        df = pd.read_json("utils/numbers.json")

        df.astype({"activation_id": int, "phone_number": int})
        num_index = df[
            (df["activation_id"] == int(activation_id))
            & (df["phone_number"] == int(phone_number))
        ].index[0]
        # df.loc[num_index, 'used'] = df.loc[num_index, 'used']+1
        current_acc_used_on = df.loc[num_index, "accounts_used_on"]
        if current_acc_used_on:
            df.loc[num_index, "accounts_used_on"] = (
                f"{current_acc_used_on},{account_used_on}"
            )
        else:
            df.loc[num_index, "accounts_used_on"] = account_used_on

        df.to_json("utils/numbers.json", orient="records")

        return True
    except:
        return False


def get_phone_number_from_api():
    """
    Gets a new phone number from API
    """

    try:
        country_id_dict = {
            "indonesia": 6,
            "columbia": 33,
            "portugal": 117,
            "slovenia": 59,
            "spain": 56,
            "netherlands": 48,
            "chile": 151,
        }
        country_id = country_id_dict.get("netherlands")

        try:
            resp2 = requests.get(
                "https://hero-sms.com/stubs/handler_api.php?action=getCountries",
                params={"api_key": HERO_SMS_API_KEY},
            )
            dta = resp2.json()

            df2 = pd.DataFrame(dta)
            country_id = str(
                df2[
                    df2.eng.apply(lambda x: x.lower().startswith(PREFERRED_SMS_COUNTRY))
                ].id.iloc[0]
            )
        except:
            print(
                f"{PREFERRED_SMS_COUNTRY} number NOT AVAILABLE in herosms. Defaulting to Netherlands"
            )

        service_code = "mm"

        response = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=getNumberV2",
            params={
                "service": service_code,
                "country": country_id,
                "api_key": HERO_SMS_API_KEY,
            },
        )
        response.content

        # get_balance()
        phone_data = response.json()

        # response.text

        activation_id = phone_data.get("activationId")
        # phone_number = phone_data.get("phoneNumber")
        phone_number = str(phone_data.get("phoneNumber")).removeprefix(
            str(phone_data.get("countryPhoneCode"))
        )

        activationCost = phone_data.get("activationCost")
        used = 1
        accounts_used_on = ""
        activationTime = pd.to_datetime(phone_data.get("activationTime"))
        activation_end_time = pd.to_datetime(phone_data.get("activationEndTime"))

        return (
            True,
            activation_id,
            phone_number,
            activationCost,
            used,
            accounts_used_on,
            activationTime,
            activation_end_time,
        )
    except Exception as E:
        return False, f"Exception: {E}", False, False, False, False, False, False


def get_valid_phone_number_from_file():
    """
    Checks if there is a number that's still valid and used less than 2 times from file
    """
    try:
        df = pd.read_json("utils/numbers.json")

        df.astype({"activation_id": int, "phone_number": int})
        # df['activationTime']=df['activationTime'].astype("datetime64[ms]")

        num_index = df[
            (df["used"] < 2)
            & (
                df["activationTime"].astype("datetime64[ms]") + timedelta(minutes=3)
                < (pd.Timestamp.now())
            )
            & (df["activation_end_time"] > (pd.Timestamp.now() + timedelta(minutes=2)))
        ].index[0]
        df.loc[num_index, "used"] = df.loc[num_index, "used"] + 1
        df.to_json("utils/numbers.json", orient="records")
        activation_id = df.loc[num_index, :].activation_id
        phone_number = df.loc[num_index, :].phone_number

        return True, activation_id, phone_number
    except:
        return False, False, False


def get_number_for_verification():
    """
    Checks if there is a valid phone number used less than 2 times from file.
    If no phone number from file, get a new one from API
    """
    try:
        (
            status2,
            activation_id,
            phone_number,
            activationCost,
            used,
            accounts_used_on,
            activationTime,
            activation_end_time,
        ) = get_phone_number_from_api()

        if status2:
            # add_new_number(
            #     activation_id,
            #     phone_number,
            #     used,
            #     activationCost,
            #     accounts_used_on,
            #     activationTime,
            #     activation_end_time,
            # )

            return True, activation_id, phone_number
        else:
            return False, activation_id, False

    except:
        return False, False, False


def get_code(activation_id):
    try:
        retries = 0
        while retries < 30:
            status, code = get_message(activation_id)
            if status:
                return True, code
            else:
                time.sleep(3)
                retries += 1
        return False, False
    except:
        return False, False


def cancel_number(activation_id):
    try:
        response = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=setStatus",
            params={
                "id": str(activation_id),
                "status": "8",
                "api_key": HERO_SMS_API_KEY,
            },
        )

        response.content
        # response.json()
        return True
    except:
        return False


def get_status(activation_id):
    try:
        resp = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=getStatus",
            params={"id": activation_id, "api_key": HERO_SMS_API_KEY},
        )

        resp.text
    except:
        pass


def set_readiness_for_message(activation_id):
    try:
        resp = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=setStatus",
            params={
                "id": str(activation_id),
                "status": "1",
                "api_key": HERO_SMS_API_KEY,
            },
        )

        return True
    except:
        return False


def set_status_3_for_message(activation_id):
    try:
        resp = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=setStatus",
            params={
                "id": str(activation_id),
                "status": "3",
                "api_key": HERO_SMS_API_KEY,
            },
        )

        resp.text

        return True
    except:
        return False


def set_status_6_for_message(activation_id):
    try:
        resp = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=setStatus",
            params={
                "id": str(activation_id),
                "status": "6",
                "api_key": HERO_SMS_API_KEY,
            },
        )

        resp.text

        return True
    except:
        return False


def get_message(activation_id):
    try:
        response = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=getStatusV2",
            params={"id": str(activation_id), "api_key": HERO_SMS_API_KEY},
        )

        data = response.json()
        data
        if data["sms"]:
            code = data["sms"]["code"]
            return True, code
        elif data["call"]:
            code = data["call"]["code"]
            return True, code
        else:
            return False, False

    except:
        return False, False


def get_balance():
    response = requests.get(
        "https://hero-sms.com/stubs/handler_api.php?action=getBalance",
        params={"api_key": HERO_SMS_API_KEY},
    )
    return response.content


def bring_to_front(driver):
    try:
        with lock:
            position = driver.get_window_position()
            driver.minimize_window()
            driver.set_window_position(position["x"], position["y"])
            driver.maximize_window()
            time.sleep(1)
    except:
        pass


def new_profile_logger_old(email, status, error):
    with lock:
        try:
            try:
                df = pd.read_csv("logs/signin_log.csv")
            except:
                df = pd.DataFrame(
                    columns=[
                        "email_acc",
                        "log_time",
                        "status",
                        "error",
                    ]
                )

            df.loc[len(df)] = [
                email,
                datetime.now(),
                status,
                error,
            ]

            df.to_csv("logs/signin_log.csv", index=False)
            return True
        except:
            return False


def new_profile_logger(email, status, error):
    with lock:
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO signin_log (server_ip, bot_type, email_acc, log_time, status, error) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    SERVER_IP,
                    BOT_TYPE,
                    email,
                    datetime.now(tz=timezone.utc),
                    status,
                    error,
                ),
            )
            conn.commit()
            conn.close()
            return True
        except:
            return False


def update_accounts_data_old(
    email,
    password=None,
    profile_dir=None,
    proxy_used=None,
    has_recovery_email=None,
    recovery_email=None,
    has_recovery_phone=None,
    recovery_phone_number=None,
    joined_microsoft_premium=None,
    has_bitly_account=None,
    bitly_acc_password=None,
    save_smtp="NO",
):
    CSV_PATH = "utils/accounts.csv"

    COLUMNS = [
        "email_acc",
        "password",
        "profile_dir",
        "proxy_used",
        "country",
        "has_recovery_email",
        "recovery_email",
        "has_recovery_phone",
        "recovery_phone_number",
        "joined_microsoft_premium",
        "has_bitly_account",
        "bitly_acc_password",
    ]

    if not email:
        return False

    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)

    # Load or create DataFrame
    if os.path.exists(CSV_PATH):
        df = pd.read_csv(CSV_PATH, dtype=str)
    else:
        df = pd.DataFrame(columns=COLUMNS)

    for col in COLUMNS:
        if col not in df.columns:
            df[col] = ""

    # Map args → dict
    values = {
        "email_acc": email,
        "password": password,
        "profile_dir": profile_dir,
        "proxy_used": proxy_used,
        "has_recovery_email": has_recovery_email,
        "recovery_email": recovery_email,
        "country": PREFERRED_SMS_COUNTRY,
        "has_recovery_phone": has_recovery_phone,
        "recovery_phone_number": recovery_phone_number,
        "joined_microsoft_premium": joined_microsoft_premium,
        "has_bitly_account": has_bitly_account,
        "bitly_acc_password": bitly_acc_password,
        "save_smtp": save_smtp,
    }

    if email in df["email_acc"].values:
        idx = df.index[df["email_acc"] == email][0]
        for col, val in values.items():
            if val is not None:
                df.at[idx, col] = str(val)
    else:
        new_row = {col: "" for col in COLUMNS}
        for col, val in values.items():
            if val is not None:
                new_row[col] = str(val)
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)

    df.to_csv(CSV_PATH, index=False)


# def update_accounts_data(
#     email,
#     password=None,
#     date_time=None,
#     profile_dir=None,
#     proxy_used=None,
#     has_recovery_email=None,
#     recovery_email=None,
#     has_recovery_phone=None,
#     recovery_phone_number=None,
#     joined_microsoft_premium=None,
#     join_time_microsoft_premium=None,
#     has_bitly_account=None,
#     bitly_acc_password=None,
#     save_smtp="NO",
# ):
#     if not email:
#         return False

#     try:
#         conn = mysql.connector.connect(
#             host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
#         )
#         cursor = conn.cursor()

#         # Check if email exists
#         cursor.execute(
#             "SELECT account_id FROM accounts_details WHERE email_acc = %s", (email,)
#         )
#         result = cursor.fetchone()

#         if result:
#             # Update existing record
#             update_fields = []
#             update_values = []

#             if password is not None:
#                 update_fields.append("password = %s")
#                 update_values.append(password)
#             if profile_dir is not None:
#                 update_fields.append("profile_dir = %s")
#                 update_values.append(profile_dir)
#             if profile_dir is not None:
#                 update_fields.append("join_time_microsoft_premium = %s")
#                 update_values.append(datetime.now())
#             if profile_dir is not None:
#                 update_fields.append("date_time = %s")
#                 update_values.append(datetime.now())

#             if proxy_used is not None:
#                 update_fields.append("proxy_used = %s")
#                 update_values.append(proxy_used)
#             if has_recovery_email is not None:
#                 update_fields.append("has_recovery_email = %s")
#                 update_values.append(str(has_recovery_email))
#             if recovery_email is not None:
#                 update_fields.append("recovery_email = %s")
#                 update_values.append(recovery_email)
#             if has_recovery_phone is not None:
#                 update_fields.append("has_recovery_phone = %s")
#                 update_values.append(str(has_recovery_phone))
#             if recovery_phone_number is not None:
#                 update_fields.append("recovery_phone_number = %s")
#                 update_values.append(recovery_phone_number)
#             if joined_microsoft_premium is not None:
#                 update_fields.append("joined_microsoft_premium = %s")
#                 update_values.append(str(joined_microsoft_premium))
#             if has_bitly_account is not None:
#                 update_fields.append("has_bitly_account = %s")
#                 update_values.append(str(has_bitly_account))
#             if bitly_acc_password is not None:
#                 update_fields.append("bitly_acc_password = %s")
#                 update_values.append(bitly_acc_password)
#             if save_smtp:
#                 update_fields.append("save_smtp = %s")
#                 update_values.append(save_smtp)

#             if update_fields:
#                 update_values.append(email)
#                 query = f"UPDATE accounts_details SET {', '.join(update_fields)} WHERE email_acc = %s"
#                 cursor.execute(query, tuple(update_values))
#         else:
#             # Insert new record
#             cursor.execute(
#                 "INSERT INTO accounts_details (server_ip, bot_type,date_time, email_acc, password, profile_dir, proxy_used, country, has_recovery_email, recovery_email, has_recovery_phone, recovery_phone_number, joined_microsoft_premium, has_bitly_account, bitly_acc_password, save_smtp) VALUES (%s, %s, %s, %s, %s,%s,%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
#                 (
#                     SERVER_IP,
#                     BOT_TYPE,
#                     datetime.now(),
#                     email,
#                     password,
#                     profile_dir,
#                     proxy_used,
#                     PREFERRED_SMS_COUNTRY,
#                     str(has_recovery_email) if has_recovery_email is not None else None,
#                     recovery_email,
#                     str(has_recovery_phone) if has_recovery_phone is not None else None,
#                     recovery_phone_number,
#                     str(joined_microsoft_premium)
#                     if joined_microsoft_premium is not None
#                     else None,
#                     datetime.now() if join_time_microsoft_premium is not None else None,
#                     str(has_bitly_account) if has_bitly_account is not None else None,
#                     bitly_acc_password,
#                     save_smtp,
#                 ),
#             )


#         conn.commit()
#         conn.close()
#         return True
#     except Exception as e:
#         print(f"Error saving to accounts table: {e}")
#         return False
def enter_email_and_click_next(driver, email_address):
    try:
        """
        Enters the email address in the email input box
        """
        if enter_email(driver, email_address):
            click_next_button(driver)
            return True
        return False
    except:
        return False


def click_send_code_to_recovery_email_button(driver):
    try:
        buttons = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_all_elements_located(
                (By.CSS_SELECTOR, 'span[role="button"]')
            )
        )
        next(
            button
            for button in buttons
            if button.text.lower().startswith("send a code to")
        ).click()
        return True
    except:
        return False


def email_login_limit_reached(driver):
    try:
        title = WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located(
                (By.CSS_SELECTOR, 'h1[data-testid="title"]')
            )
        )
        time.sleep(5)
        return title.text.lower().startswith(
            "you've reached your limit with this sign-in method"
        )
    except:
        try:
            WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(
                    (By.CSS_SELECTOR, 'input[id="codeEntry-0"]')
                )
            )
            return False
        except:
            return True


def re_login_existing_acc(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")
        if click_existing_account_smtp(driver) or enter_email_and_click_next(
            driver, email
        ):
            click_send_code_to_recovery_email_button(driver)
            enter_recovery_email_2(driver, recovery)
            click_password_next_button(driver)
            if email_login_limit_reached(driver):
                print(f"{email} : Login limit reached. Using password.")
                click_use_your_password_button(driver)
                enter_password(driver, password)
                click_password_next_button(driver)
            else:
                status, code = wait_for_code_by_recovery_mail(recovery)
                if not status:
                    return False
                enter_code_and_click_next_after_pass_change(driver, code)
            click_next_if_a_quick_note_page(driver)
            click_stay_signed_in_button(driver)
        return True
    except:
        return False


def country_is_the_desired(driver):
    try:
        element = WebDriverWait(driver, wait_time / 3).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    'div[id="profile.profile-info.country-or-region.listItem"]',
                )
            )
        )
        return CHANGE_COUNTRY.lower() in element.text.lower()
    except:
        return False


def language_lingo_is_the_desired(driver):
    try:
        element = WebDriverWait(driver, wait_time / 3).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    'div[id="profile.langsettings.language-info.edit-msa-language"]',
                )
            )
        )
        return "english" in element.text.lower()
    except:
        return False


def login_on_country_page(driver, new_profile_data):
    try:
        WebDriverWait(driver, wait_time / 2).until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, 'button[data-bi-id="signedout.hero.signIn"]')
            )
        ).click()
        time.sleep(2)
        if re_login_existing_acc(driver, new_profile_data):
            driver.get("https://account.microsoft.com/profile")
            return True
    except:
        pass
    return False


def change_account_language_chinese(driver, new_profile_data):
    retries = 0
    while retries < 5:
        try:
            bring_to_front(driver)
            driver.get("https://account.microsoft.com/profile")
            login_on_country_page(driver, new_profile_data)
            if language_lingo_is_the_desired(driver):
                return True
            WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(
                    (
                        By.CSS_SELECTOR,
                        'div[id="profile.langsettings.language-info.edit-msa-language"]',
                    )
                )
            ).click()
            WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(
                    (
                        By.CSS_SELECTOR,
                        'div[id="profile.landing-page.display-language.edit-msa-display-language"]',
                    )
                )
            ).click()
            search = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(
                    (By.CSS_SELECTOR, 'input[type="search"]')
                )
            )
            search.send_keys(Keys.BACK_SPACE * 50)
            search.send_keys("ENGLISH (UNITED STATES)")
            time.sleep(2.5)
            search.send_keys(Keys.ENTER)
            WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located((By.CSS_SELECTOR, 'div[lang="en-US"]'))
            ).click()
            for selector in (
                'button[data-bi-id*="change-display-language"]',
                'button[data-bi-id*="confirm-dialog.ok"]',
                'button[data-bi-id*="language-changed.ok"]',
            ):
                WebDriverWait(driver, wait_time / 2).until(
                    EC.element_to_be_clickable((By.CSS_SELECTOR, selector))
                ).click()
            if language_lingo_is_the_desired(driver):
                return True
        except Exception as error:
            print(
                f"{new_profile_data.get('email')} : Exception changing language: {error}"
            )
        retries += 1
    return False


def update_accounts_data(
    email,
    password=None,
    date_time=None,
    profile_dir=None,
    proxy_used=None,
    has_recovery_email=None,
    recovery_email=None,
    has_recovery_phone=None,
    recovery_phone_number=None,
    joined_microsoft_premium=None,
    join_time_microsoft_premium=None,
    has_bitly_account=None,
    bitly_acc_password=None,
    save_smtp="NO",
    premium_mother_email=None,
    premium_mother_password=None,
    premium_mother_recovery=None,
    email_token=None,
):
    if not email:
        return False

    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()

        # Check if email exists
        cursor.execute(
            "SELECT account_id FROM accounts_details WHERE email_acc = %s", (email,)
        )
        result = cursor.fetchone()

        if result:
            # Update existing record
            update_fields = []
            update_values = []

            if password is not None:
                update_fields.append("password = %s")
                update_values.append(password)
            if profile_dir is not None:
                update_fields.append("profile_dir = %s")
                update_values.append(profile_dir)
            if join_time_microsoft_premium is not None:
                update_fields.append("join_time_microsoft_premium = %s")
                update_values.append(datetime.now())
            if date_time is not None:
                update_fields.append("date_time = %s")
                update_values.append(datetime.now())

            if proxy_used is not None:
                update_fields.append("proxy_used = %s")
                update_values.append(proxy_used)
            if has_recovery_email is not None:
                update_fields.append("has_recovery_email = %s")
                update_values.append(str(has_recovery_email))
            if recovery_email is not None:
                update_fields.append("recovery_email = %s")
                update_values.append(recovery_email)
            if has_recovery_phone is not None:
                update_fields.append("has_recovery_phone = %s")
                update_values.append(str(has_recovery_phone))
            if recovery_phone_number is not None:
                update_fields.append("recovery_phone_number = %s")
                update_values.append(recovery_phone_number)
            if joined_microsoft_premium is not None:
                update_fields.append("joined_microsoft_premium = %s")
                update_values.append(str(joined_microsoft_premium))
            if has_bitly_account is not None:
                update_fields.append("has_bitly_account = %s")
                update_values.append(str(has_bitly_account))
            if bitly_acc_password is not None:
                update_fields.append("bitly_acc_password = %s")
                update_values.append(bitly_acc_password)
            if premium_mother_email is not None:
                update_fields.append("premium_mother_email = %s")
                update_values.append(premium_mother_email)
            if premium_mother_password is not None:
                update_fields.append("premium_mother_password = %s")
                update_values.append(premium_mother_password)
            if premium_mother_recovery is not None:
                update_fields.append("premium_mother_recovery = %s")
                update_values.append(premium_mother_recovery)
            if email_token is not None:
                update_fields.append("recovery_email_token = %s")
                update_values.append(email_token)
            if save_smtp:
                update_fields.append("save_smtp = %s")
                update_values.append(save_smtp)

            if update_fields:
                update_values.append(email)
                query = f"UPDATE accounts_details SET {', '.join(update_fields)} WHERE email_acc = %s"
                cursor.execute(query, tuple(update_values))
        else:
            insert_fields = [
                "server_ip",
                "bot_type",
                "date_time",
                "email_acc",
                "password",
                "profile_dir",
                "proxy_used",
                "country",
                "has_recovery_email",
                "recovery_email",
                "has_recovery_phone",
                "recovery_phone_number",
                "joined_microsoft_premium",
                "join_time_microsoft_premium",
                "has_bitly_account",
                "bitly_acc_password",
                "save_smtp",
                "recovery_email_token",
            ]
            insert_values = [
                SERVER_IP,
                BOT_TYPE,
                datetime.now(),
                email,
                password,
                profile_dir,
                proxy_used,
                PREFERRED_SMS_COUNTRY,
                str(has_recovery_email) if has_recovery_email is not None else None,
                recovery_email,
                str(has_recovery_phone) if has_recovery_phone is not None else None,
                recovery_phone_number,
                str(joined_microsoft_premium)
                if joined_microsoft_premium is not None
                else None,
                datetime.now() if join_time_microsoft_premium is not None else None,
                str(has_bitly_account) if has_bitly_account is not None else None,
                bitly_acc_password,
                save_smtp,
                email_token,
            ]

            if premium_mother_email is not None:
                insert_fields.append("premium_mother_email")
                insert_values.append(premium_mother_email)
            if premium_mother_password is not None:
                insert_fields.append("premium_mother_password")
                insert_values.append(premium_mother_password)
            if premium_mother_recovery is not None:
                insert_fields.append("premium_mother_recovery")
                insert_values.append(premium_mother_recovery)

            placeholders = ", ".join(["%s"] * len(insert_values))
            query = f"INSERT INTO accounts_details ({', '.join(insert_fields)}) VALUES ({placeholders})"
            cursor.execute(query, tuple(insert_values))

        conn.commit()
        conn.close()
        return True

    try:
        return execute_db_action(db_action, retries=7, delay=10)
    except Exception as e:
        print(f"Error saving to accounts table after retries: {e}")
        return False


def close_other_tabs(driver):
    """
    Closes all other tabs
    """
    try:
        main = driver.window_handles[0]
        for handle in driver.window_handles[1:]:
            driver.switch_to.window(handle)
            driver.close()
        driver.switch_to.window(main)
        return True
    except:
        return False


def premium_logger(email_address, password, temp_email):
    try:
        with open("logs/accounts.txt", "a") as f:
            f.write(f"{email_address},{password},{temp_email},{datetime.now()}\n")
    except:
        pass


def click_continue_if_you_see_this_code_button_smtp(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        retries = 0
        while retries < 5:
            try:
                H1_ELEMENT = (By.TAG_NAME, "h1")

                header_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(H1_ELEMENT)
                )
                if header_element.text.lower().startswith(
                    "continue if you see this code"
                ):
                    CONTINUE_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

                    continue_button = WebDriverWait(driver, wait_time).until(
                        EC.element_to_be_clickable(CONTINUE_BUTTON_ELEMENT)
                    )

                    continue_button.click()

                    return True
            except:
                pass

            retries += 1

            time.sleep(2)

        return False

    except:
        return False


def is_let_this_app_access_your_info_page(driver):
    """
    Clicks the stay signed in button after login
    """
    try:
        HEADER_ELEMENT = (By.CSS_SELECTOR, 'div[data-testid="appConsentTitle"]')

        header_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )

        if header_element.text.lower().startswith("let this app access your info"):
            return True
        else:
            return False
    except:
        return False


def all_done_page(driver):
    """
    Checks if page is all done page
    """
    try:
        SUCCESS_LABEL_ELEMENT = (By.CSS_SELECTOR, 'div[id="idDiv_Finish_ErrTxt"]')

        success_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(SUCCESS_LABEL_ELEMENT)
        )

        time.sleep(3)
        success_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(SUCCESS_LABEL_ELEMENT)
        )
        if success_element.text.lower().startswith("you're now signed in to"):
            return True
        else:
            return False
    except:
        return False


def smtp_accept_access(driver):
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[type="submit"]')

        button_elements = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(BUTTON_ELEMENT)
        )

        button_element = button_elements[
            [i.text.lower() for i in button_elements].index("accept")
        ]

        button_element.click()
        return True
    except:
        return False


def load_cache():
    try:
        cache = msal.SerializableTokenCache()

        def load_action():
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to database")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cache_bin_file FROM cache_bins2 WHERE server_ip = %s AND bot_type = %s ORDER BY date_time DESC LIMIT 1",
                (SERVER_IP, BOT_TYPE),
            )
            result = cursor.fetchone()
            cursor.close()
            conn.close()
            return result

        try:
            result = execute_db_action(load_action, retries=7, delay=10)
        except Exception as e:
            print(f"Error loading cache after retries: {e}")
            return cache

        if result and result[0]:
            cache.deserialize(result[0].decode("utf-8"))
        return cache
    except Exception as e:
        print(f"Error loading cache: {e}")
        return msal.SerializableTokenCache()


def load_cache_resetup():
    try:
        cache = msal.SerializableTokenCache()

        def load_action():
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to database")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cache_bin_file FROM cache_bins WHERE server_ip = %s AND bot_type = %s ORDER BY date_time DESC LIMIT 1",
                (SERVER_IP, BOT_TYPE),
            )
            result = cursor.fetchone()
            cursor.close()
            conn.close()
            return result

        try:
            result = execute_db_action(load_action, retries=7, delay=10)
        except Exception as e:
            print(f"Error loading cache after retries: {e}")
            return cache

        if result and result[0]:
            cache.deserialize(result[0].decode("utf-8"))
        return cache
    except Exception as e:
        print(f"Error loading cache: {e}")
        return msal.SerializableTokenCache()


def save_cache(cache):
    try:
        if not cache.has_state_changed:
            return
        serialized_cache = cache.serialize()

        def save_action():
            _check_shutdown_requested()
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to database")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cache_id FROM cache_bins2 WHERE server_ip = %s AND bot_type = %s",
                (SERVER_IP, BOT_TYPE),
            )
            result = cursor.fetchone()
            if result:
                cursor.execute(
                    "UPDATE cache_bins2 SET date_time = %s, cache_bin_file = %s WHERE server_ip = %s AND bot_type = %s",
                    (
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                        SERVER_IP,
                        BOT_TYPE,
                    ),
                )
            else:
                cursor.execute(
                    "INSERT INTO cache_bins2 (server_ip, bot_type, date_time, cache_bin_file) VALUES (%s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                    ),
                )
            conn.commit()
            cursor.close()
            conn.close()

        try:
            execute_db_action(save_action, retries=10, delay=10)
        except Exception as e:
            _check_shutdown_requested()
            print(f"Error saving cache after retries: {e}")
        file_retries = 3
        for attempt in range(1, file_retries + 1):
            try:
                with open(CACHE_PATH, "w", encoding="utf-8") as f:
                    f.write(serialized_cache)
                break
            except Exception as file_exc:
                if attempt == file_retries:
                    print(f"Error saving cache file after retries: {file_exc}")
                else:
                    time.sleep(1)
    except Exception as e:
        print(f"Error saving cache: {e}")


def save_cache_resetup(cache):
    try:
        if not cache.has_state_changed:
            return
        serialized_cache = cache.serialize()

        def save_action():
            _check_shutdown_requested()
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to database")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cache_id FROM cache_bins WHERE server_ip = %s AND bot_type = %s",
                (SERVER_IP, BOT_TYPE),
            )
            result = cursor.fetchone()
            if result:
                cursor.execute(
                    "UPDATE cache_bins SET date_time = %s, cache_bin_file = %s WHERE server_ip = %s AND bot_type = %s",
                    (
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                        SERVER_IP,
                        BOT_TYPE,
                    ),
                )
            else:
                cursor.execute(
                    "INSERT INTO cache_bins (server_ip, bot_type, date_time, cache_bin_file) VALUES (%s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                    ),
                )
            conn.commit()
            cursor.close()
            conn.close()

        try:
            execute_db_action(save_action, retries=10, delay=10)
        except Exception as e:
            _check_shutdown_requested()
            print(f"Error saving cache after retries: {e}")
        file_retries = 3
        for attempt in range(1, file_retries + 1):
            try:
                with open(CACHE_PATH, "w", encoding="utf-8") as f:
                    f.write(serialized_cache)
                break
            except Exception as file_exc:
                if attempt == file_retries:
                    print(f"Error saving cache file after retries: {file_exc}")
                else:
                    time.sleep(1)
    except Exception as e:
        print(f"Error saving cache: {e}")


def save_cache2(cache):
    try:
        if not cache.has_state_changed:
            return
        serialized_cache = cache.serialize()

        def save_action():
            _check_shutdown_requested()
            conn = get_db_connection()
            if conn is None:
                raise RuntimeError("Unable to connect to database")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cache_id FROM cache_bins2 WHERE server_ip = %s AND bot_type = %s",
                (SERVER_IP, BOT_TYPE),
            )
            result = cursor.fetchone()
            if result:
                cursor.execute(
                    "UPDATE cache_bins2 SET date_time = %s, cache_bin_file = %s WHERE server_ip = %s AND bot_type = %s",
                    (
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                        SERVER_IP,
                        BOT_TYPE,
                    ),
                )
            else:
                cursor.execute(
                    "INSERT INTO cache_bins2 (server_ip, bot_type, date_time, cache_bin_file) VALUES (%s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        serialized_cache.encode("utf-8"),
                    ),
                )
            conn.commit()
            cursor.close()
            conn.close()

        try:
            execute_db_action(save_action, retries=10, delay=10)
        except Exception as e:
            _check_shutdown_requested()
            print(f"Error saving cache after retries: {e}")

        file_retries = 3
        for attempt in range(1, file_retries + 1):
            try:
                with open(CACHE_PATH, "w", encoding="utf-8") as f:
                    f.write(serialized_cache)
                break
            except Exception as file_exc:
                if attempt == file_retries:
                    print(f"Error saving cache file after retries: {file_exc}")
                else:
                    time.sleep(1)
    except Exception as e:
        print(f"Error saving cache: {e}")


def click_existing_account_smtp(driver):
    """
    Clicks the existing account button on login page if exists
    """
    try:
        EXISTING_ACC_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="newSessionLink"]',
        )  # div[aria-describedby="NewSessionTitle"]

        existing_acc_btn_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(EXISTING_ACC_BTN_ELEMENT)
        )

        existing_acc_btn_element.click()
        return True
    except:
        return False


def enter_smtp_code(driver, code):
    """
    Enters code in otp field
    """
    try:
        wait_time = 10
        OTP_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[name="otc"]')

        otp_input_element = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(OTP_INPUT_ELEMENT)
        )

        otp_input_element.clear()
        otp_input_element.send_keys(code)
        time.sleep(0.5)

        NEXT_BTN_ELEMENT = (By.CSS_SELECTOR, 'input[type="submit"]')

        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NEXT_BTN_ELEMENT)
        )

        next_btn_element.click()
        time.sleep(0.5)

        return True
    except:
        return False


def setup_smtp_driver(driver, verification_url, code):
    """
    Lauches chrome driver for login
    """
    try:
        retries = 0
        while retries < 5:
            try:
                driver.maximize_window()
                time.sleep(2)
                driver.get(verification_url)
                if enter_smtp_code(driver, code):
                    return True
            except:
                pass
            retries += 1
        return False
    except:
        return False


def entire_smtp_process(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        email_token = new_profile_data.get("email_token")
        print(f"{email_address} : Creating app. Getting login url and code")
        if MODE == "APP1":
            cache = load_cache_resetup()
        else:
            cache = load_cache()
        app = msal.PublicClientApplication(
            CLIENT_ID, authority=AUTHORITY, token_cache=cache
        )
        print(f"{email_address} : Created app. Getting login url and code")
        flow = app.initiate_device_flow(scopes=SCOPES)
        verification_url = flow["verification_uri"]
        setup_code = flow["message"].split(" ")[
            flow["message"].split(" ").index("code") + 1
        ]
        print(f"{email_address} : Got login url and code")
        status = setup_smtp_driver(
            driver=driver, verification_url=verification_url, code=setup_code
        )
        if not status:
            return False, "Error setting up driver"

        print(f"{email_address} : Successfully set up driver")
        _check_shutdown_requested()
        click_existing_account_smtp(driver)
        if click_continue_if_you_see_this_code_button_smtp(driver):
            print(f"{email_address} : Clicked continue if you see this code button")
        else:
            print(
                f"{email_address} : Continue if you see this code button not found. Continuing without clicking it."
            )
            return (
                False,
                "Error clicking Continue if you see this code button not found",
            )

        _check_shutdown_requested()
        recovery = new_profile_data.get("recovery")
        if enter_password(driver=driver, password=password):
            click_password_next_button(driver=driver)
            if password_use_unavailable(driver):
                click_send_code_to_recovery_email_button(driver)
                if enter_recovery_email_2(driver, recovery):
                    click_password_next_button(driver)
                    if email_login_limit_reached(driver):
                        print(f"{email_address} : Login limit reached. Using password.")
                        click_use_your_password_button(driver)
                        enter_password(driver, password)
                        click_password_next_button(driver)
                    else:
                        status, code = wait_for_code(email_token)
                        if not status:
                            return False, "Recovery code not received"
                        enter_code_and_click_next_after_pass_change(driver, code)
        else:
            recovery = new_profile_data.get("recovery")
            if enter_recovery_email_2(driver, recovery):
                click_password_next_button(driver)
                if email_login_limit_reached(driver):
                    print(f"{email_address} : Login limit reached. Using password.")
                    click_use_your_password_button(driver)
                    enter_password(driver, password)
                    click_password_next_button(driver)
                else:
                    status, code = wait_for_code(email_token)
                    if not status:
                        return False, "Recovery code not received"
                    enter_code_and_click_next_after_pass_change(driver, code)

        time.sleep(1)
        _check_shutdown_requested()
        time.sleep(1)
        if is_let_this_app_access_your_info_page(driver):
            print(f"{email_address} : Accept access page displayed")
            if smtp_accept_access(driver):
                print(f"{email_address} : Clicked access button")
        else:
            print(f"{email_address} : Accept access page NOT displayed")

        click_looks_good_button(driver)

        if all_done_page(driver):
            print(
                f"{email_address} : Manual signing completed successfully. Saving tokens"
            )
            result = app.acquire_token_by_device_flow(flow)
            _check_shutdown_requested()
            if MODE == "APP1":
                save_cache2(cache)
            else:
                save_cache(cache)
            print(f"{email_address} : Successfully saved tokens")

            return True, "SUCCESS"
        else:
            print(f"{email_address} : Authorization UNSUCCESSFULL")

            return False, "PROCESS DONE BUT NO SUCCESS PAGE"
    except Exception as e:
        _check_shutdown_requested()
        return False, f"Undocumented error during SMTP process: {str(e)}"


def failed_smtp(email_address, password, temp_email):
    try:
        conn = get_db_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO failed_smtp (server_ip, bot_type, date_time, email_address, password, temp_email) VALUES (%s, %s, %s, %s, %s, %s)",
            (SERVER_IP, BOT_TYPE, datetime.now(), email_address, password, temp_email),
        )
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error in failed_smtp: {e}")


def smtp_process(driver, new_profile_data):
    retries = 0
    message = "Fail"
    while retries < 3:
        _check_shutdown_requested()
        try:
            status, message = entire_smtp_process(driver, new_profile_data)
            if status:
                return True, message
            else:
                print(
                    f"{new_profile_data.get('email')} : SMTP ERROR -> {message} Retrying..."
                )

        except Exception as e:
            _check_shutdown_requested()
            click_looks_good_button(driver)
            print(
                f"{new_profile_data.get('email')} : Exception during SMTP process: {str(e)}"
            )

        retries += 1
        time.sleep(60)

    print(f"{new_profile_data.get('email')} : Out of retries...")

    return False, message


def change_acc_pass(driver, new_profile_data):
    try:
        password = new_profile_data.get("pass")
        email = new_profile_data.get("email")
        email_token = new_profile_data.get("email_token")
        print(f"{email} : Initializing change password")

        bring_to_front(driver)
        pass_change_url = "https://account.live.com/password/change"

        driver.get(pass_change_url)

        # time.sleep(2)
        click_next_if_a_quick_note_page(driver)
        _check_shutdown_requested()

        new_pass = password + "."

        retries = 0
        while retries < 3:
            try:
                _check_shutdown_requested()
                PASSWORD_ELEMENT = (By.CSS_SELECTOR, 'input[type="password"]')

                password_input_elements = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_all_elements_located(PASSWORD_ELEMENT)
                )

                for password_input_element in password_input_elements:
                    password_input_element.clear()
                    password_input_element.send_keys(new_pass)
                    time.sleep(1)

                print(f"{email} : Entered and confirmed new password")
                retries = 10
                break
            except:
                _check_shutdown_requested()
                print(f"{email} : Error locating password input elements. Retrying...")
                driver.get(pass_change_url)

                click_next_if_a_quick_note_page(driver)
                time.sleep(2)

                retries += 1

        if retries != 10:
            return False, "Error entering new password"

        if not click_next_button_rec_email(driver=driver):
            print(f"{email} : Error clicking next button after changing password")
            return False, "Error locating password input elements"
        time.sleep(1)

        # RELOG IN
        try:
            print(f"{email}: Reloging in with NEW password")
            click_existing_account_smtp(driver)

            if enter_password(driver=driver, password=new_pass):
                click_password_next_button(driver=driver)
            else:
                recovery = new_profile_data.get("recovery_email")
                if enter_recovery_email_2(driver, recovery):
                    click_password_next_button(driver)
                    if email_login_limit_reached(driver):
                        print(f"{email} : Login limit reached. Using password.")
                        click_use_your_password_button(driver)
                        enter_password(driver, password)
                        click_password_next_button(driver)
                    else:
                        status, code = wait_for_code_by_recovery_mail(recovery)
                        if not status:
                            return False, "Recovery code not received"
                        enter_code_and_click_next_after_pass_change(driver, code)
        except:
            pass

        print(f"{email} : Password changed successfully")
        return True, new_pass

    except Exception as e:
        print(f"{email} : Exception error while changing password: {str(e)}")
        return False, f"Exception during changing password: {str(e)}"


def initialize_new_profile(new_profile_data):
    """
    Creating a new chrome profile.

    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")

        new_profile_data_original = new_profile_data.copy()

        retries = 0
        driver_success = False
        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                print(f"{email_address} : Driver status: {status}, error: {error}")
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True

            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1

        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error initializing new browser driver. Network or proxy error",
            )
            return False, "Error initializing new browser driver instance"
        if not enter_email(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"

        time.sleep(1)
        if not click_next_button(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            new_profile_logger(
                email_address, "FAIL", "Error clicking next button after entering email"
            )
            return False, "Error clicking next button after entering email"
        time.sleep(1)

        _check_shutdown_requested()
        if not enter_password(driver=driver, password=password):
            print(f"{email_address}: Error entering password")
            new_profile_logger(email_address, "FAIL", "Error Entering password")
            return False, "Error Entering password"
        time.sleep(0.5)

        if not click_password_next_button(driver=driver):
            print(
                f"{email_address}: Error clicking next button after entering password"
            )
            new_profile_logger(
                email_address,
                "FAIL",
                "Error clicking next button after entering password",
            )
            return False, "Error clicking next button after entering password"
        time.sleep(1)

        # _check_shutdown_requested()
        click_next_if_is_updating_terms_page(driver)

        recovery_email_page_popped_up = "NO"
        temp_email = ""

        has_recovery_phone = "NO"
        recovery_phone_number = ""
        _check_shutdown_requested()
        # if is_your_account_has_been_locked_page(driver):
        #     print(
        #         f"{email_address}: Your account has been locked page displayed. Using phone number from hero-sms-api"
        #     )
        #     time.sleep(1)

        #     click_next_button_locked_page(driver)
        #     time.sleep(1)

        #     phone_retries = 0
        #     phone_status = False
        #     while phone_retries < 5 and not phone_status:
        #         phone_status, activation_id, recovery_phone_number = (
        #             get_number_for_verification()
        #         )
        #         phone_retries += 1

        #     if not phone_status:
        #         print(f"{email_address}: Unable to get phone number from hero-api")
        #         new_profile_logger(
        #             email_address,
        #             "FAIL",
        #             "Unable to get phone number from hero-api",
        #         )
        #         return False, "Unable to get phone number from hero-api"

        #     else:
        #         print(
        #             f"{email_address}: Using phone number from hero-api to unlock: {recovery_phone_number}"
        #         )

        #         has_recovery_phone = "YES"
        #         phone_number = recovery_phone_number
        #         bring_to_front(driver)
        #         enter_phone_number_and_click_next_microsoft(driver, phone_number)
        #         bring_to_front(driver)
        #         if funcaptcha_present(driver):
        #             print(
        #                 f"{email_address}: Captcha detected. {CATCHA_WAIT_TIME} seconds to bypass"
        #             )
        #             wait_funcaptcha_bypass(driver)
        #             time.sleep(1)
        #             if bypassed_funcaptcha_to_code_page(driver):
        #                 print(
        #                     f"{email_address}: Bypassed captcha successfully! Waiting for OTP"
        #                 )
        #             else:
        #                 print(f"{email_address}: Unable to bypass captcha")
        #                 new_profile_logger(
        #                     email_address,
        #                     "FAIL",
        #                     "Unable to bypass captcha or phone verification unavailable",
        #                 )
        #                 return False, "Unable to bypass captcha"
        #         else:
        #             print(f"{email_address}: Captcha not present")
        #             if is_try_another_verification_method(driver):
        #                 print(f"{email_address}: Unable to verify phone number.")
        #                 return (
        #                     False,
        #                     "Unable to verify phone number. Try another method",
        #                 )

        #         print(f"{email_address}: Waiting for sms verification code")

        #         code_status, code = get_code(activation_id=activation_id)
        #         if code_status:
        #             print(f"{email_address}: Code received: {code}. Verifying...")
        #             enter_sent_code(driver, code)
        #             click_next_if_acc_unblocked(driver)
        #             click_next_if_is_updating_terms_page(driver)
        #             update_accounts_data(
        #                 date_time=datetime.now(),
        #                 email=email_address,
        #                 profile_dir="NONE",
        #                 proxy_used="NONE",
        #                 password=password,
        #                 has_recovery_email=recovery_email_page_popped_up,
        #                 recovery_email=temp_email,
        #                 has_recovery_phone=has_recovery_phone,
        #                 recovery_phone_number=recovery_phone_number,
        #                 joined_microsoft_premium="NO",
        #             )
        #             print(f"{email_address}: Successfully verified mobile number")
        #         else:
        #             cancel_number(activation_id=activation_id)
        #             print(
        #                 f"{email_address}: Verification code not sent to number. Waiting timed out"
        #             )
        #             new_profile_logger(
        #                 email_address,
        #                 "FAIL",
        #                 "Verification code not sent to number. Waiting timed out",
        #             )
        #             return (
        #                 False,
        #                 "Verification code not sent to number. Waiting timed out",
        #             )

        # _check_shutdown_requested()
        if is_protect_your_account_page(driver):
            recovery_email_page_popped_up = "YES"

            print(f"{email_address}: Protect your account page")
            if not select_alternate_email_option(driver=driver):
                print(f"{email_address}: Error selecting an alternate email option")
                new_profile_logger(
                    email_address,
                    "FAIL",
                    "Error selecting an alternate email option",
                )
                return False, "Error selecting an alternate email option"

            status, temp_email, email_token = create_email()
            new_profile_data["recovery_email"] = temp_email
            if not status:
                print(
                    f"{email_address}: Error getting a temp mail from temp-mail. Tempmail unresponsive"
                )
                new_profile_logger(
                    email_address,
                    "FAIL",
                    "Error getting email from tempmail",
                )
                return (
                    False,
                    "Error getting a temp mail from temp-mail. Tempmail unresponsive",
                )

            else:
                print(f"{email_address}: got email from temp-mail. Verifying..")
                if enter_email(driver=driver, email_address=temp_email, timeout=3):
                    time.sleep(0.5)
                    bring_to_front(driver)
                    time.sleep(1)
                    sss, er = click_next_button_rec_email(driver)
                    if not sss:
                        os.makedirs("screenshots", exist_ok=True)
                        driver.save_screenshot(f"screenshots/{email_address}_error.png")
                        print(
                            f"{email_address}: Error clicking next after entering recovery email: {er}"
                        )
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Error clicking next after entering recovery email",
                        )
                        return (
                            False,
                            "Error clicking next after entering recovery email",
                        )

                elif enter_recovery_email_2(driver, temp_email):
                    click_password_next_button(driver)
                else:
                    print(f"{email_address}: Error entering recovery email")
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Error entering recovery email",
                    )
                    return False, "Error entering recovery email"

                _check_shutdown_requested()
                status, code = wait_for_code(email_token)
                _check_shutdown_requested()
                # time.sleep(1)
                if not status:
                    print(f"{email_address}: Error getting code from tempmail")
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Error getting code from tempmail. Timed out without receiving code",
                    )
                    return False, "Error getting code from tempmail. Timeout"
                else:
                    print(f"{email_address}: Code received from tempmail: {code}")
                if enter_code(driver, code):
                    if not click_next_button(driver):
                        print(
                            f"{email_address}: Error clicking next after entering otp"
                        )
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Error clicking next after entering otp",
                        )
                        return False, "Error clicking next after entering otp"

                elif not enter_code_and_click_next_after_pass_change(driver, code):
                    print(f"{email_address}: Error entering email verification code")
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Error entering email verification code",
                    )
                    return False, "Error entering email verification code"

                if invalid_code(driver):
                    print(f"{email_address}: OTP ENTERED IS INCORRECT")
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Otp sent is incorrect",
                    )
                    return False, "OTP ENTERED IS INCORRECT"
                else:
                    print(f"{email_address}: OTP verified successfully")
        else:
            pass

        print(f"{email_address}:Finalizing signin")
        _check_shutdown_requested()

        close_other_tabs(driver)
        click_looks_good_button(driver)
        click_next_if_a_quick_note_page(driver)
        click_stay_signed_in_button(driver)
        _check_shutdown_requested()
        # try:
        #     if enter_password(driver=driver, password=password):
        #         print(f"{email_address}: Reloging in with password")
        #         click_password_next_button(driver=driver)
        #         click_stay_signed_in_button(driver)
        # except:
        #     pass

        joined_microsoft_premium = "NO"
        print(f"{email_address}: SUCCESSFULL LOGIN!")
        _check_shutdown_requested()
        update_accounts_data(
            email=email_address,
            profile_dir="NONE",
            proxy_used="NONE",
            password=password,
            has_recovery_email=recovery_email_page_popped_up,
            recovery_email=temp_email,
            has_recovery_phone=has_recovery_phone,
            recovery_phone_number=recovery_phone_number,
            joined_microsoft_premium=joined_microsoft_premium,
        )

        if recovery_email_page_popped_up == "NO":
            driver.get(
                "https://account.live.com/password/Change?mkt=en-US&refd=account.microsoft.com&refp=profile"
            )
            # time.sleep(3)
            _check_shutdown_requested()
            if is_protect_your_account_page(driver):
                recovery_email_page_popped_up = "YES"

                _check_shutdown_requested()
                print(f"{email_address}: Protect your account page")
                if not select_alternate_email_option(driver=driver):
                    print(f"{email_address}: Error selecting an alternate email option")
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Error selecting an alternate email option",
                    )
                    return False, "Error selecting an alternate email option"

                status, temp_email, email_token = create_email()
                new_profile_data["recovery_email"] = temp_email
                if not status:
                    print(
                        f"{email_address}: Error getting a temp mail from temp-mail. Tempmail unresponsive"
                    )
                    new_profile_logger(
                        email_address,
                        "FAIL",
                        "Error getting email from tempmail",
                    )
                    return (
                        False,
                        "Error getting a temp mail from temp-mail. Tempmail unresponsive",
                    )

                else:
                    print(f"{email_address}: got email from temp-mail. Verifying..")
                    if enter_email(driver=driver, email_address=temp_email):
                        time.sleep(0.5)
                        bring_to_front(driver)
                        time.sleep(0.5)
                        sss, er = click_next_button_rec_email(driver)
                        if not sss:
                            os.makedirs("screenshots", exist_ok=True)
                            driver.save_screenshot(
                                f"screenshots/{email_address}_error.png"
                            )
                            print(
                                f"{email_address}: Error clicking next after entering recovery email: {er}"
                            )
                            new_profile_logger(
                                email_address,
                                "FAIL",
                                "Error clicking next after entering recovery email",
                            )
                            return (
                                False,
                                "Error clicking next after entering recovery email",
                            )
                    elif enter_recovery_email_2(driver, temp_email):
                        click_password_next_button(driver)
                    else:
                        print(f"{email_address}: Error entering recovery email")
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Error entering recovery email",
                        )
                        return False, "Error entering recovery email"
                    _check_shutdown_requested()
                    status, code = wait_for_code(email_token)
                    _check_shutdown_requested()
                    # time.sleep(3)
                    if not status:
                        print(f"{email_address}: Error getting code from tempmail")
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Error getting code from tempmail. Timed out without receiving code",
                        )
                        return False, "Error getting code from tempmail. Timeout"
                    else:
                        print(f"{email_address}: Code received from tempmail: {code}")
                    if enter_code(driver, code):
                        if not click_next_button(driver):
                            print(
                                f"{email_address}: Error clicking next after entering otp"
                            )
                            new_profile_logger(
                                email_address,
                                "FAIL",
                                "Error clicking next after entering otp",
                            )
                            return False, "Error clicking next after entering otp"
                    elif not enter_code_and_click_next_after_pass_change(driver, code):
                        print(
                            f"{email_address}: Error entering email verification code"
                        )
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Error entering email verification code",
                        )
                        return False, "Error entering email verification code"

                    if invalid_code(driver):
                        print(f"{email_address}: OTP ENTERED IS INCORRECT")
                        new_profile_logger(
                            email_address,
                            "FAIL",
                            "Otp sent is incorrect",
                        )
                        return False, "OTP ENTERED IS INCORRECT"
                    else:
                        print(f"{email_address}: OTP verified successfully")
            else:
                pass
        _check_shutdown_requested()
        if recovery_email_page_popped_up == "YES":
            update_accounts_data(
                email=email_address,
                has_recovery_email=recovery_email_page_popped_up,
                recovery_email=temp_email,
            )
        else:
            print(f"{email_address}: Protect your account page NOT displayed")
            new_profile_logger(
                email_address,
                "FAIL",
                "Recovery not added. Protect your account page NOT displayed",
            )
            return False, "Recovery not added. Protect your account page NOT displayed"
        _check_shutdown_requested()
        status, error = change_acc_pass(driver, new_profile_data)
        _check_shutdown_requested()
        if status:
            update_accounts_data(email=email_address, password=error)

            new_profile_data["pass"] = error
        else:
            print(f"{email_address}: Error changing password: {error}")
            new_profile_logger(
                email_address,
                "FAIL",
                f"Error changing password: {error}",
            )
            return False, f"Error changing password: {error}"

        print(f"{email_address}: Joining microsoft premium")
        driver.refresh()
        _check_shutdown_requested()
        join_status = join_family_acc(driver, new_profile_data)
        if join_status is True:
            joined_microsoft_premium = "YES"
            premium_logger(email_address, password, temp_email)
            print(f"{email_address}: Successfully joined microsoft premium")
        elif join_status == "NO_LINK":
            print(
                f"{email_address}: No family links available. Returning to signal wait."
            )
            return False, "NO_LINK"
        else:
            print(f"{email_address}: Unable to join microsoft premium after 3 retries.")
            new_profile_logger(
                email_address,
                "FAIL",
                "Unable to join microsoft premium after 3 retries",
            )
            return False, "Unable to join microsoft premium after 3 retries"

        update_accounts_data(
            email=email_address,
            joined_microsoft_premium=joined_microsoft_premium,
            join_time_microsoft_premium=datetime.now(),
        )

        print(f"{email_address}: Setting up SMTP")
        _check_shutdown_requested()
        status, error = smtp_process(driver, new_profile_data)
        if status:
            print(f"{email_address}: Finalising")
            new_profile_logger(
                email_address,
                "SUCCESS",
                "Login successfull",
            )
            update_accounts_data(email=email_address, save_smtp="YES")
            print(f"{email_address}: Successfully set up SMTP")

            return True, "success"
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            new_profile_logger(
                email_address,
                "FAIL",
                f"Error setting up SMTP: {error}",
            )
            failed_smtp(email_address, password, temp_email)
            return False, f"Error setting up SMTP: {error}"

    except Exception as E:
        try:
            new_profile_logger(email_address, "FAIL", f"EXCEPTION_ERROR: {E}")
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            driver.quit()
            processed_email(new_profile_data_original)

            pass
        except:
            pass

        print("\n--------------------------------------\n")


def new_app(new_profile_data):
    """
    Creating a new chrome profile.

    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")

        status, email_token = get_email_token(recovery_email=recovery)
        if not status:
            print(f"{email_address}: Error getting email token for recovery email")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error getting email token for recovery email",
            )
            return False, "Error getting email token for recovery email"

        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        update_accounts_data(email=email_address, email_token=email_token)

        retries = 0
        driver_success = False
        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                print(f"{email_address} : Driver status: {status}, error: {error}")
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True

            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1

        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error initializing new browser driver. Network or proxy error",
            )
            return False, "Error initializing new browser driver instance"

        if not enter_email(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"

        time.sleep(1)
        if not click_next_button(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            new_profile_logger(
                email_address, "FAIL", "Error clicking next button after entering email"
            )
            return False, "Error clicking next button after entering email"
        time.sleep(1)

        # print(f"{email_address}: Reloging in with password or email")

        if enter_password(driver=driver, password=password):
            print(f"{email_address}: Reloging in with password")
            click_password_next_button(driver=driver)
            if password_use_unavailable(driver):
                click_send_code_to_recovery_email_button(driver)
                if enter_recovery_email_2(driver, recovery):
                    click_password_next_button(driver)
                    if email_login_limit_reached(driver):
                        print(f"{email_address} : Login limit reached. Using password.")
                        click_use_your_password_button(driver)
                        enter_password(driver, password)
                        click_password_next_button(driver)
                    else:
                        status, code = wait_for_code(email_token)
                        if not status:
                            return False, "Recovery code not received"
                        enter_code_and_click_next_after_pass_change(driver, code)
        else:
            print(f"{email_address}: Reloging in with recovery email")
            if enter_recovery_email_2(driver, recovery):
                click_password_next_button(driver)
                if email_login_limit_reached(driver):
                    print(f"{email_address} : Login limit reached. Using password.")
                    click_use_your_password_button(driver)
                    enter_password(driver, password)
                    click_password_next_button(driver)
                else:
                    status, code = wait_for_code(email_token)
                    if not status:
                        return False, "Recovery code not received"
                    enter_code_and_click_next_after_pass_change(driver, code)
        print(f"{email_address}: SUCCESSFULL LOGIN!")
        _check_shutdown_requested()
        click_stay_signed_in_button(driver)
        _check_shutdown_requested()
        print(f"{email_address}: Setting up SMTP")
        time.sleep(40)
        status, error = smtp_process(driver, new_profile_data)

        if status:
            print(f"{email_address}: Finalising")
            new_profile_logger(
                email_address,
                "SUCCESS",
                "Login successfull",
            )
            update_accounts_data(email=email_address, save_smtp="YES")
            print(f"{email_address}: Successfully set up SMTP")

            return True, "success"
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            new_profile_logger(
                email_address,
                "FAIL",
                f"Error setting up SMTP: {error}",
            )
            failed_smtp(email_address, password, recovery)
            return False, f"Error setting up SMTP: {error}"

    except Exception as E:
        try:
            new_profile_logger(email_address, "FAIL", f"EXCEPTION_ERROR: {E}")
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            driver.quit()
            processed_email(new_profile_data_original)
            processed_email2(new_profile_data_original)
            pass
        except:
            pass

        print("\n--------------------------------------\n")


def login_test(new_profile_data):
    """
    Creating a new chrome profile.

    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")

        status, email_token = get_email_token(recovery_email=recovery)
        if not status:
            print(f"{email_address}: Error getting email token for recovery email")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error getting email token for recovery email",
            )
            return False, "Error getting email token for recovery email"

        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        # update_accounts_data(email=email_address, email_token=email_token)

        retries = 0
        driver_success = False
        from seleniumbase import sb_cdp

        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                # status, driverdata, error = initialize_new_profile_driver()
                status, driverdata, error = True, "", ""
                print(f"{email_address} : Driver status: {status}, error: {error}")
                if status:
                    driver, user_path, proxy = Driver(), "", ""

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True

            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1

        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error initializing new browser driver. Network or proxy error",
            )
            return False, "Error initializing new browser driver instance"

        if not enter_email(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"

        time.sleep(1)
        if not click_next_button(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            new_profile_logger(
                email_address, "FAIL", "Error clicking next button after entering email"
            )
            return False, "Error clicking next button after entering email"
        time.sleep(1)

        # print(f"{email_address}: Reloging in with password or email")

        if enter_password(driver=driver, password=password):
            print(f"{email_address}: Reloging in with password")
            click_password_next_button(driver=driver)
            if password_use_unavailable(driver):
                click_send_code_to_recovery_email_button(driver)
                if enter_recovery_email_2(driver, recovery):
                    click_password_next_button(driver)
                    if email_login_limit_reached(driver):
                        print(f"{email_address} : Login limit reached. Using password.")
                        click_use_your_password_button(driver)
                        enter_password(driver, password)
                        click_password_next_button(driver)
                    else:
                        status, code = wait_for_code(email_token)
                        if not status:
                            return False, "Recovery code not received"
                        enter_code_and_click_next_after_pass_change(driver, code)
        else:
            print(f"{email_address}: Reloging in with recovery email")
            if enter_recovery_email_2(driver, recovery):
                click_password_next_button(driver)
                if email_login_limit_reached(driver):
                    print(f"{email_address} : Login limit reached. Using password.")
                    click_use_your_password_button(driver)
                    enter_password(driver, password)
                    click_password_next_button(driver)
                else:
                    status, code = wait_for_code(email_token)
                    if not status:
                        return False, "Recovery code not received"
                    enter_code_and_click_next_after_pass_change(driver, code)
        print(f"{email_address}: SUCCESSFULL LOGIN!")
        _check_shutdown_requested()
        click_stay_signed_in_button(driver)
        _check_shutdown_requested()
        # driver.get(OUTLOOK_URL)
        return driver, "success"
    except Exception as E:
        try:
            # new_profile_logger(email_address, "FAIL", f"EXCEPTION_ERROR: {E}")
            pass
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            # driver.quit()
            # processed_email(new_profile_data_original)
            # processed_email2(new_profile_data_original)
            pass
        except:
            pass

        print("\n--------------------------------------\n")


def signin_multithread():
    """
    Creates threads and signs in simultaneously
    """

    data = read_input_emails_txt_data()
    print(f"{len(data)} emails accounts available. Starting...")
    with ThreadPoolExecutor(max_workers=MAX_SIGNIN_THREADS) as executor:
        executor.map(initialize_new_profile, data)


def get_new_profile_data():
    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email, pass, recovery FROM processing_emails "
            "WHERE server_ip = %s AND bot_type = %s LIMIT 1",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row:
            print(f"Found processing email for this server: {row[0]}. Using it.")
            cursor.close()
            conn.close()
            return True, {
                "email": row[0],
                "pass": row[1],
                "recovery": row[2],
                "country": "Poland",
            }
        cursor.execute("SELECT email, pass, recovery FROM input_emails2 LIMIT 1")
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return False, {"email": "", "pass": "", "recovery": "", "country": ""}
        email, password, recovery = row
        cursor.execute(
            "INSERT INTO processing_emails (email, pass, recovery, server_ip, bot_type, date_time) VALUES (%s, %s, %s, %s, %s, %s)",
            (
                email,
                password,
                recovery,
                SERVER_IP,
                BOT_TYPE,
                datetime.now(tz=timezone.utc),
            ),
        )
        cursor.execute(
            "DELETE FROM input_emails2 WHERE email = %s AND pass = %s",
            (email, password),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True, {
            "email": email,
            "pass": password,
            "recovery": recovery,
        }

    try:
        return execute_db_action(db_action, retries=5, delay=10)
    except Exception as e:
        print(f"Error getting email from db after retries: {e}")
        return False, {"email": "", "pass": "", "recovery": "", "country": ""}


def get_new_profile_data3():
    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email, pass, recovery FROM processing_emails "
            "WHERE server_ip = %s AND bot_type = %s LIMIT 1",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row:
            print(f"Found processing email for this server: {row[0]}. Using it.")
            cursor.close()
            conn.close()
            return True, {
                "email": row[0],
                "pass": row[1],
                "recovery": row[2],
                "country": "Poland",
            }
        cursor.execute("SELECT email, pass, recovery FROM input_emails3 LIMIT 1")
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return False, {"email": "", "pass": "", "recovery": "", "country": ""}
        email, password, recovery = row
        cursor.execute(
            "INSERT INTO processing_emails (email, pass, recovery, server_ip, bot_type, date_time) VALUES (%s, %s, %s, %s, %s, %s)",
            (
                email,
                password,
                recovery,
                SERVER_IP,
                BOT_TYPE,
                datetime.now(tz=timezone.utc),
            ),
        )
        cursor.execute(
            "DELETE FROM input_emails3 WHERE email = %s AND pass = %s",
            (email, password),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True, {
            "email": email,
            "pass": password,
            "recovery": recovery,
        }

    try:
        return execute_db_action(db_action, retries=5, delay=10)
    except Exception as e:
        print(f"Error getting email from db after retries: {e}")
        return False, {"email": "", "pass": "", "recovery": "", "country": ""}


def get_new_profile_data4():
    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email, pass, recovery FROM processing_emails "
            "WHERE server_ip = %s AND bot_type = %s LIMIT 1",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row:
            print(f"Found processing email for this server: {row[0]}. Using it.")
            cursor.close()
            conn.close()
            return True, {
                "email": row[0],
                "pass": row[1],
                "recovery": row[2],
                "country": "Poland",
            }
        cursor.execute("SELECT email, pass, recovery FROM input_emails4 LIMIT 1")
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return False, {"email": "", "pass": "", "recovery": "", "country": ""}
        email, password, recovery = row
        cursor.execute(
            "INSERT INTO processing_emails (email, pass, recovery, server_ip, bot_type, date_time) VALUES (%s, %s, %s, %s, %s, %s)",
            (
                email,
                password,
                recovery,
                SERVER_IP,
                BOT_TYPE,
                datetime.now(tz=timezone.utc),
            ),
        )
        cursor.execute(
            "DELETE FROM input_emails4 WHERE email = %s AND pass = %s",
            (email, password),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True, {
            "email": email,
            "pass": password,
            "recovery": recovery,
        }

    try:
        return execute_db_action(db_action, retries=5, delay=10)
    except Exception as e:
        print(f"Error getting email from db after retries: {e}")
        return False, {"email": "", "pass": "", "recovery": "", "country": ""}


@_run_lifecycle
def run_hotmailbot_old(country=None):
    """
    Creates threads and signs in simultaneously
    """
    global PREFERRED_SMS_COUNTRY, SHUTDOWN_REQUESTED, PAUSE_REQUESTED
    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()

    print(
        f"Starting Hotmailbot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        if SHUTDOWN_REQUESTED:
            return True

        status, new_profile_data = get_new_profile_data()
        PREFERRED_SMS_COUNTRY = str(new_profile_data.get("country", "poland")).lower()
        if status:
            if SHUTDOWN_REQUESTED:
                return True
            try:
                _check_shutdown_requested()
                _, initialize_result = new_app(new_profile_data)
                if initialize_result == "NO_LINK":
                    current_action = "No more links, waiting for signal"
                    print(current_action)
                    keep_alive(current_action=current_action)
                    return "NO_LINKS"
            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True


def create_email_sb():
    url = f"{BASE_URL}/api/email/create/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email"], data["data"]["email_token"]
        return False, "", ""
    except:
        return False, "", ""


def get_email_token_sb(recovery_email: str):
    try:
        status, temp_email, email_token = create_email_sb()
        username = recovery_email.split("@")[0]
        domain = recovery_email.split("@")[1]
        url = f"{BASE_URL}/api/email/change/{email_token}/{username}/{domain}/{TEMPMAIL_API_KEY}"
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email_token"]
        return False, ""
    except:
        return False, ""


def fetch_messages_sb(email_token: str):
    url = f"{BASE_URL}/api/messages/{email_token}/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.get(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["messages"]
        return False, []
    except:
        return False, []


def delete_message_sb(message_id: str):
    try:
        url = f"{BASE_URL}/api/message/delete/{message_id}/{TEMPMAIL_API_KEY}"
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True
        return False
    except:
        return False


def clear_inbox_sb(email_token):
    try:
        message_id = None
        ok, messages = fetch_messages_sb(email_token)
        for message in messages:
            message_id = message.get("id")
            delete_message_sb(message_id)
    except:
        pass
    return True, ""


def wait_for_code_sb(email_token, timeout=120, poll_interval=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            _check_shutdown_requested()
            message_id = None
            ok, messages = fetch_messages_sb(email_token)
            last_message = messages[0]
            message_id = last_message.get("id")
            try:
                plain = re.sub(r"<[^>]+>", " ", last_message.get("content"))
                match = re.search(r"\s*(\d{6})", plain)
                if match:
                    try:
                        if message_id:
                            delete_message_sb(message_id)
                        return True, match.group(1)
                    except:
                        pass
            except:
                pass
            if message_id:
                delete_message_sb(message_id)
            time.sleep(poll_interval)
        except:
            try:
                _check_shutdown_requested()
            except:
                return False, ""
    return False, ""


def enter_email_sb(driver, email_address: str, timeout: int = 10):
    try:
        """
        Enters the email address in the email input box
        """
        wait_time = timeout
        EMAIL_INPUT_ELEMENT = 'input[type="email"]'
        driver.wait_for_element_visible(EMAIL_INPUT_ELEMENT, timeout=wait_time)
        driver.type(EMAIL_INPUT_ELEMENT, email_address, timeout=wait_time)
        return True
    except:
        return False


def click_next_button_sb(driver):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = 'input[type="submit"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=wait_time)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except:
        return False


def click_join_fahm_2_sb(driver):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[data-bi-id*="join-family-button"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except:
        return False


def click_send_code_to_recovery_email_button_sb(driver):
    try:
        BUTTONS = 'span[role="button"]'
        driver.wait_for_element_visible(BUTTONS, timeout=wait_time)
        buttons = driver.find_elements(By.CSS_SELECTOR, BUTTONS)
        next(
            button
            for button in buttons
            if button.text.lower().startswith("send a code to")
        ).click()
        return True
    except:
        return False


def click_send_code_button_sb(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[type="submit"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        time.sleep(2)
        print("Code brn visible")
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def enter_code_and_click_next_after_pass_change_sb(driver, code):
    try:
        input_element = 'input[id="codeEntry-0"]'
        driver.wait_for_element_visible(input_element, timeout=wait_time)
        driver.clear_input(input_element)
        driver.type(input_element, code)
        time.sleep(0.5)
        return True
    except:
        return False


def old_mails_hotmail(new_profile_data):
    driver = initialize_new_profile_driver()
    email = new_profile_data.get("email")
    recovery_email = new_profile_data.get("recovery")
    password = new_profile_data.get("pass")

    status, email_token = get_email_token_sb(recovery_email=recovery_email)
    if not status:
        print(f"{email}: Error getting email token for recovery email")
        return False, "Error getting email token for recovery email"
    print(f"{email}: Got email token for recovery email")
    driver.get("https://login.microsoftonline.com/")
    if not enter_email_sb(driver, email):
        print(f"{email}: Failed to enter email")
        return False
    if not click_next_button_sb(driver):
        print(f"{email}: Failed to click next button")
        return False
    time.sleep(2)
    if not enter_recovery_email_2_sb(driver, recovery_email):
        print(f"{email}: Failed to enter recovery email")
        return False
    time.sleep(2)
    if not click_send_code_button_sb(driver):
        print(f"{email}: Failed to click send code button")
        return False
    code_status, code = wait_for_code_sb(email_token=email_token)
    if not code_status:
        print(f"{email}: Failed to get code from recovery email")
        return False
    print(f"{email}: Got code from recovery email: {code}")
    if not enter_code_and_click_next_after_pass_change_sb(driver, code):
        print(f"{email}: Failed to enter code")
        return False
    return True


def create_email_sb():
    url = f"{BASE_URL}/api/email/create/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email"], data["data"]["email_token"]
        return False, "", ""
    except:
        return False, "", ""


def get_email_token_sb(recovery_email: str):
    try:
        status, temp_email, email_token = create_email_sb()
        username = recovery_email.split("@")[0]
        domain = recovery_email.split("@")[1]
        url = f"{BASE_URL}/api/email/change/{email_token}/{username}/{domain}/{TEMPMAIL_API_KEY}"
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["email_token"]
        return False, ""
    except Exception as e:
        return False, e


def fetch_messages_sb(email_token: str):
    url = f"{BASE_URL}/api/messages/{email_token}/{TEMPMAIL_API_KEY}"
    try:
        resp = requests.get(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True, data["data"]["messages"]
        return False, []
    except:
        return False, []


def delete_message_sb(message_id: str):
    try:
        url = f"{BASE_URL}/api/message/delete/{message_id}/{TEMPMAIL_API_KEY}"
        resp = requests.post(url, timeout=15)
        data = resp.json()
        if data.get("status") == "success":
            return True
        return False
    except:
        return False


def wait_for_code_sb(email_token, timeout=120, poll_interval=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            message_id = None
            ok, messages = fetch_messages_sb(email_token)
            last_message = messages[0]
            message_id = last_message.get("id")
            try:
                plain = re.sub(r"<[^>]+>", " ", last_message.get("content"))
                match = re.search(r"\s*(\d{6})", plain)
                if match:
                    try:
                        if message_id:
                            delete_message_sb(message_id)
                        return True, match.group(1)
                    except:
                        pass
            except:
                pass
            if message_id:
                delete_message_sb(message_id)
            time.sleep(poll_interval)
        except:
            pass
    return False, ""


def enter_email_sb(driver: sb_cdp.Chrome, email_address: str, timeout: int = 10):
    try:
        """
        Enters the email address in the email input box
        """
        wait_time = timeout
        EMAIL_INPUT_ELEMENT = 'input[type="email"]'
        driver.wait_for_element_visible(EMAIL_INPUT_ELEMENT, timeout=wait_time)
        driver.type(EMAIL_INPUT_ELEMENT, email_address, timeout=wait_time)
        return True
    except:
        return False


def click_next_button_sb(driver):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = 'input[type="submit"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=wait_time)
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except:
        return False


def is_your_account_has_been_locked_page_sb(driver):
    """
    Checks if the page is YOUR ACCOUNT HAS BEEN LOCKED
    """
    try:
        TITLE_ELEMENT = 'div[role="heading"]'
        title_element = driver.wait_for_element_visible(
            TITLE_ELEMENT, timeout=wait_time / 2
        )
        time.sleep(2)
        if "your account has been locked" in title_element.text.lower():
            return True
        else:
            return False
    except:
        try:
            TITLE_ELEMENT = "h1"
            title_element = driver.wait_for_element_visible(
                TITLE_ELEMENT, timeout=wait_time / 4
            )
            time.sleep(2)
            if "your account has been locked" in title_element.text.lower():
                return True
            else:
                return False
        except:
            return False


def email_login_limit_reached_sb(driver):
    try:
        title = 'h1[data-testid="title"]'
        driver.wait_for_element_visible(title, timeout=15)
        driver.click(title)
        time.sleep(5)
        return (
            driver.get_text(title)
            .lower()
            .startswith("you've reached your limit with this sign-in method")
        )
    except:
        try:
            driver.wait_for_element_visible('input[id="codeEntry-0"]', wait_time)
            return False
        except:
            return True


def click_use_your_password_button_sb(driver):
    """
    Clicks the use your password button
    """
    try:
        BUTTON_ELEMENT = 'span[role="button"]'
        button_elements = driver.find_all(BUTTON_ELEMENT, wait_time)
        button_element = button_elements[
            [
                i.text.lower().startswith("use your password") for i in button_elements
            ].index(True)
        ]
        time.sleep(1)
        button_element.click()
        return True
    except:
        return False


def enter_recovery_email_2_sb(driver, recovery_email):
    try:
        input_element = 'input[type="text"]'
        driver.wait_for_element_visible(input_element, timeout=wait_time)
        time.sleep(3)
        driver.type(input_element, recovery_email)
        return True
    except:
        return False


def click_send_code_to_recovery_email_button_sb(driver):
    try:
        BUTTONS = 'span[role="button"]'
        driver.wait_for_element_visible(BUTTONS, timeout=wait_time)
        buttons = driver.find_elements(By.CSS_SELECTOR, BUTTONS)
        next(
            button
            for button in buttons
            if button.text.lower().startswith("send a code to")
        ).click()
        return True
    except:
        return False


def click_send_code_button_sb(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[type="submit"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def enter_code_and_click_next_after_pass_change_sb(driver, code):
    try:
        input_element = 'input[id="codeEntry-0"]'
        driver.wait_for_element_visible(input_element, timeout=wait_time)
        driver.clear_input(input_element)
        driver.type(input_element, code)
        time.sleep(0.5)
        return True
    except:
        return False


# def _check_shutdown_requested():
#     return True


SAVE_COOKIES = False
import weakref

ACTIVE_DRIVERS = weakref.WeakSet()

lock = threading.Lock()


def _track_driver(driver):
    with lock:
        ACTIVE_DRIVERS.add(driver)
    return driver


def initialize_new_profile_driver_sb():
    try:
        user_data_dir = ""
        proxy = "NO PROXY USED"
        if SAVE_COOKIES:
            driver = sb_cdp.Chrome()
        else:
            user_data_dir = "Cookies not saved. SAVE_COOKIES option turned off."
            driver = sb_cdp.Chrome()
        return (
            True,
            {
                "driver": _track_driver(driver),
                "user_path": user_data_dir,
                "proxy": proxy,
            },
            None,
        )
    except Exception as E:
        try:
            pass
        except:
            pass
        return False, f"Driver_init_error: {E}", None


MICROSOFT_LOGIN_URL = "https://login.microsoftonline.com/"


def click_next_if_is_updating_terms_page_sb(driver):
    try:
        TITLE_ELEMENT = 'h1[data-testid="title"]'
        NEXT_BUTTON_ELEMENT = 'button[type="submit"]'
        driver.wait_for_element_visible(TITLE_ELEMENT, timeout=wait_time / 3)
        time.sleep(1)
        # driver.wait_for_element_visible(TITLE_ELEMENT, timeout=2)
        if (
            driver.get_text(TITLE_ELEMENT)
            .lower()
            .startswith("we're updating our terms")
        ):
            driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=4)
            time.sleep(2)
            driver.click(NEXT_BUTTON_ELEMENT)
            return True
        return True
    except:
        return False


def remove_from_family_page_sb(driver, new_profile_data):
    """
    Removes members from the family page
    """
    try:
        email_address = new_profile_data.get("email")
        print(f"{email_address} : Removing members from family page")
        driver.get("https://account.microsoft.com/family/home")
        OPTION_ELEMET = 'button[data-bi-id="other-member-menu-button"]'
        YOUR_OPTION_ELEMET = 'button[data-bi-id="organizer-self-menu-button"]'
        REMOVE_BTN = 'button[aria-label="Remove from family group"]'
        REMOVE2_BTN = 'button[aria-label="Leave family group"]'
        CONFIM_REMOVE = 'button[data-bi-id="remove-member-submit"]'
        REMOVE_DIALOG = 'div[id*="ModalFocusTrapZone"]'

        try:
            total_start_sharing_buttons = driver.wait_for_element_visible(
                OPTION_ELEMET, timeout=wait_time * 2
            )
            time.sleep(1)
            total_start_sharing_buttons = driver.find_elements(OPTION_ELEMET)

        except:
            try:
                total_start_sharing_buttons = driver.find_elements(OPTION_ELEMET)
            except:
                print(f"{email_address} : No members found that need start sharing")
                return True

        print(
            f"{email_address} : Found {len(total_start_sharing_buttons)} members that need removal"
        )
        time.sleep(1)
        for i in range(len(total_start_sharing_buttons) + 2):
            try:
                print(
                    f"{email_address} : Removing member {i + 1} of {len(total_start_sharing_buttons)}"
                )
                _check_shutdown_requested()

                try:
                    all_options_buttons = driver.wait_for_element_visible(
                        OPTION_ELEMET, timeout=wait_time
                    )

                except:
                    break

                time.sleep(1)
                element = driver.wait_for_element_visible(
                    OPTION_ELEMET, timeout=wait_time
                )

                time.sleep(0.5)
                driver.click(OPTION_ELEMET)
                time.sleep(0.5)
                try:
                    remove_from_family_button = driver.wait_for_element_visible(
                        REMOVE_BTN, timeout=wait_time
                    )
                    time.sleep(1)
                    remove_from_family_button.click()
                    time.sleep(0.5)
                except:
                    pass

                confirm_remove_button = driver.wait_for_element_visible(
                    CONFIM_REMOVE, timeout=wait_time
                )
                time.sleep(0.5)
                confirm_remove_button.click()
                time.sleep(0.5)

                retries = 0
                while retries < 5:
                    try:
                        remove_dialog = driver.wait_for_element_visible(
                            REMOVE_DIALOG, timeout=3
                        )
                        time.sleep(1)
                        if remove_dialog.is_displayed():
                            time.sleep(2)
                        else:
                            break
                    except:
                        break
                    retries += 1
                time.sleep(4)
            except:
                print(
                    f"{email_address} : Error clicking close button, refreshing instead and trying again"
                )
                _check_shutdown_requested()

                driver.refresh()
                time.sleep(10)
                pass

        ###############
        print(f"{email_address} : Removing self from family page")
        for i in range(2):
            _check_shutdown_requested()
            try:
                try:
                    all_options_buttons = driver.wait_for_element_visible(
                        YOUR_OPTION_ELEMET, timeout=wait_time
                    )
                except:
                    pass

                time.sleep(1)
                element = driver.wait_for_element_visible(
                    YOUR_OPTION_ELEMET, timeout=wait_time
                )

                time.sleep(1)
                driver.click(YOUR_OPTION_ELEMET)
                time.sleep(1)
                try:
                    remove_from_family_button = driver.wait_for_element_visible(
                        REMOVE2_BTN, timeout=wait_time
                    )
                    time.sleep(1)
                    remove_from_family_button.click()
                    time.sleep(1)
                except:
                    pass

                confirm_remove_button = driver.wait_for_element_visible(
                    CONFIM_REMOVE, timeout=wait_time
                )
                time.sleep(0.5)
                confirm_remove_button.click()
                time.sleep(0.5)

                retries = 0
                while retries < 5:
                    try:
                        remove_dialog = driver.wait_for_element_visible(
                            REMOVE_DIALOG, timeout=3
                        )
                        time.sleep(1)
                        if remove_dialog.is_displayed():
                            time.sleep(2)
                        else:
                            break
                    except:
                        break
                    retries += 1
                time.sleep(1)
            except:
                pass
        return True
    except:
        _check_shutdown_requested()
        return False


def cancel_subscription_m365(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        print(f"{email_address}: Removing family members")

        remove_from_family_page_sb(driver, new_profile_data)
        _check_shutdown_requested()
        print(f"{email_address}:Removed members!")
        print("Cancelling subscription.")
        driver.get(
            "https://account.microsoft.com/services/microsoft365/cancel?cancelType=CancelImmediately&fref=billing-cancel"
        )
        CANCEL_BUTTON_ELEMENT = 'button[aria-label="Cancel subscription"]'
        time.sleep(8)
        driver.wait_for_element_visible(CANCEL_BUTTON_ELEMENT, timeout=15)
        print(f"{email_address}: Cancel subscription button found")
        time.sleep(7)
        print(f"{email_address}: Clicking cancel subscription button")
        driver.click(CANCEL_BUTTON_ELEMENT)
        print(f"{email_address}: Clicked cancel subscription button")
        time.sleep(3)
        retries = 0
        while retries < 5:
            try:
                _check_shutdown_requested()

                if (
                    "you cancelled your microsoft 365 family subscription"
                    in [i.text.lower() for i in driver.find_elements("h1")]
                ) or (
                    "you've already cancelled your subscription"
                    in [i.text.lower() for i in driver.find_elements("h1")]
                ):
                    print(f"{email_address}: Subscription cancelled successfully")
                    time.sleep(3)
                    return True
            except:
                pass
            retries += 1
            time.sleep(3)

        return False
    except:
        return False


def remove_self_from_family_page_sb(driver, new_profile_data):
    """
    Removes members from the family page
    """
    try:
        email_address = new_profile_data.get("email")
        print(f"{email_address} : Removing members from family page")
        driver.get("https://account.microsoft.com/family/home")
        YOUR_OPTION_ELEMET = 'button[aria-label="Your menu"]'
        REMOVE2_BTN = 'button[aria-label="Leave family group"]'
        CONFIM_REMOVE = 'button[data-bi-id="remove-member-submit"]'
        REMOVE_DIALOG = 'div[id*="ModalFocusTrapZone"]'

        print(f"{email_address} : Removing self from family page")
        for i in range(2):
            _check_shutdown_requested()
            try:
                try:
                    all_options_buttons = driver.wait_for_element_visible(
                        YOUR_OPTION_ELEMET, timeout=wait_time
                    )
                except:
                    pass

                time.sleep(1)
                element = driver.wait_for_element_visible(
                    YOUR_OPTION_ELEMET, timeout=wait_time
                )

                time.sleep(1)
                driver.click(YOUR_OPTION_ELEMET)
                time.sleep(1)
                try:
                    remove_from_family_button = driver.wait_for_element_visible(
                        REMOVE2_BTN, timeout=wait_time
                    )
                    time.sleep(1)
                    remove_from_family_button.click()
                    time.sleep(1)
                except:
                    pass

                confirm_remove_button = driver.wait_for_element_visible(
                    CONFIM_REMOVE, timeout=wait_time
                )
                time.sleep(0.5)
                confirm_remove_button.click()
                time.sleep(0.5)

                retries = 0
                while retries < 5:
                    try:
                        remove_dialog = driver.wait_for_element_visible(
                            REMOVE_DIALOG, timeout=3
                        )
                        time.sleep(1)
                        if remove_dialog.is_displayed():
                            time.sleep(2)
                        else:
                            break
                    except:
                        break
                    retries += 1
                time.sleep(1)
            except:
                pass
        return True
    except:
        _check_shutdown_requested()
        return False


def leave_subscription_hotmail_resetup_family(driver: sb_cdp.Chrome, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        print(f"{email_address}: Leaving subscription")

        remove_self_from_family_page_sb(driver, new_profile_data)
        _check_shutdown_requested()
        print(f"{email_address} : Removed members!")
        print(f"{email_address} : Cancelling subscription.")
        driver.get("https://account.microsoft.com/services/microsoft365")

        BACK_TO_SUBSCRIPTIONS_BUTTON = 'button[aria-label="Back to subscriptions"]'
        driver.wait_for_element_visible(BACK_TO_SUBSCRIPTIONS_BUTTON, timeout=20)
        return True, "None"

        DROPDOWN_BUTTON_ELEMENT = (
            'div[id="microsoft365-guest-sharing-drawer"]   span[role="button"]'
        )
        driver.wait_for_element_visible(DROPDOWN_BUTTON_ELEMENT, timeout=20)
        time.sleep(2)
        if (
            driver.wait_for_element_visible(
                DROPDOWN_BUTTON_ELEMENT, timeout=15
            ).get_attribute("aria-expanded")
            == "false"
        ):
            time.sleep(1)
            print(f"{email_address}:Clicked dropdown btn")
            driver.wait_for_element_visible(DROPDOWN_BUTTON_ELEMENT, timeout=15).click()

        CANCEL_BUTTON_ELEMENT = 'div[data-bi-id="stop-sharing-with-me"]'
        time.sleep(1)
        driver.wait_for_element_visible(CANCEL_BUTTON_ELEMENT, timeout=15).click()
        print(f"{email_address} : Clicked cancel btn")
        LEAVE_BTN = 'button[aria-label="Leave"]'
        driver.wait_for_element_visible(LEAVE_BTN, timeout=15).click()
        print(f"{email_address} : Clicked leave btn")
        time.sleep(3)
        return True, "None"
    except Exception as E:
        return False, f"Exception leaving sub: {E}"


def close_other_tabs(driver):
    """
    Closes all other tabs
    """
    try:
        main = driver.window_handles[0]
        for handle in driver.window_handles[1:]:
            driver.switch_to.window(handle)
            driver.close()
        driver.switch_to.window(main)
        return True
    except:
        return False


def click_looks_good_button_sb(driver):
    try:
        BUTTON_ELEMENT = 'input[id="iLooksGood"]'
        driver.wait_for_element_visible(BUTTON_ELEMENT, timeout=wait_time / 3)
        time.sleep(2)
        driver.click(BUTTON_ELEMENT)
        return True
    except:
        return False


def click_next_if_a_quick_note_page_sb(driver):
    try:
        HEADER_ELEMENT = 'span[role="heading"]'
        driver.wait_for_element_visible(HEADER_ELEMENT, timeout=wait_time / 3)
        time.sleep(2)
        driver.wait_for_element_visible(HEADER_ELEMENT, timeout=wait_time / 5)
        if (
            driver.get_text(HEADER_ELEMENT)
            .lower()
            .startswith("a quick note about your microsoft account")
        ):
            BUTTON_ELEMENT = 'div[id="StickyFooter"]>button'
            driver.wait_for_element_visible(BUTTON_ELEMENT, timeout=wait_time / 5)
            driver.click(BUTTON_ELEMENT)
            time.sleep(1)
            driver.wait_for_element_visible(BUTTON_ELEMENT, timeout=wait_time / 5)
            driver.click(BUTTON_ELEMENT)
            return True
        return False
    except:
        return False


def click_stay_signed_in_button_sb(driver):
    try:
        BUTTON_ELEMENT = 'button[data-testid="primaryButton"]'
        driver.wait_for_element_visible(BUTTON_ELEMENT, timeout=wait_time / 3)
        driver.click(BUTTON_ELEMENT)
        return True
    except:
        return False


def bring_to_front_sb(driver):
    try:
        with lock:
            position = driver.get_window_position()
            driver.minimize()
            driver.set_window_rect(position["x"], position["y"], 10, 10)
            driver.maximize()
            time.sleep(1)
    except:
        pass


def click_existing_account_smtp_sb(driver):
    """
    Clicks the existing account button on login page if exists
    """
    try:
        EXISTING_ACC_BTN_ELEMENT = 'div[id="newSessionLink"]'
        driver.wait_for_element_visible(EXISTING_ACC_BTN_ELEMENT, timeout=wait_time)
        time.sleep(1)
        driver.click(EXISTING_ACC_BTN_ELEMENT)
        return True
    except:
        return False


def enter_password_sb(driver, password):
    try:
        PASSWORD_INPUT_ELEMENT = 'input[type="password"]'
        driver.wait_for_element_visible(PASSWORD_INPUT_ELEMENT, timeout=wait_time)
        driver.send_keys(PASSWORD_INPUT_ELEMENT, password)
        return True
    except:
        return False


def click_password_next_button_sb(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[type="submit"]'
        driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=wait_time)
        time.sleep(1)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except:
        return False


def change_acc_pass_sb(driver, new_profile_data):
    try:
        password = new_profile_data.get("pass")
        email = new_profile_data.get("email")
        recovery = new_profile_data.get("recovery")
        email_token = new_profile_data.get("email_token")
        print(f"{email} : Initializing change password")
        bring_to_front_sb(driver)
        pass_change_url = "https://account.live.com/password/change"
        driver.get(pass_change_url)
        click_next_if_a_quick_note_page_sb(driver)
        _check_shutdown_requested()
        new_pass = password + ".ak"
        retries = 0
        while retries < 3:
            try:
                _check_shutdown_requested()
                PASSWORD_ELEMENT = 'input[type="password"]'
                driver.wait_for_element_visible(PASSWORD_ELEMENT, timeout=wait_time)
                time.sleep(3)
                password_input_elements = driver.find_elements(PASSWORD_ELEMENT)
                for password_input_element in password_input_elements:
                    password_input_element.clear_input()
                    password_input_element.send_keys(new_pass)
                    time.sleep(1)
                print(f"{email} : Entered and confirmed new password")
                retries = 10
                break
            except:
                _check_shutdown_requested()
                print(f"{email} : Error locating password input elements. Retrying...")
                driver.get(pass_change_url)
                click_next_if_a_quick_note_page_sb(driver)
                time.sleep(2)
                retries += 1
        if retries != 10:
            return False, "Error entering new password"
        if not click_next_button_sb(driver):
            print(f"{email} : Error clicking next button after changing password")
            return False, "Error locating password input elements"
        time.sleep(2)
        try:
            print(f"{email}: Reloging in after password change")
            if click_existing_account_smtp_sb(driver):
                print(f"{email}: Clicked existing smtp account button.")
            else:
                print(f"{email}: No existing smtp account button.")
            if enter_recovery_email_2_sb(driver, recovery):
                print(f"{email} : Entered recovery email. Clicking next button.")
                if click_send_code_button_sb(driver):
                    print(
                        f"{email} : Clicked send code button. Waiting for recovery code."
                    )
                else:
                    print(f"{email} : Error clicking send code button.")
                if email_login_limit_reached_sb(driver):
                    print(f"{email} : Login limit reached. Using password.")
                    click_use_your_password_button_sb(driver)
                    print(f"{email} : Clicked use your password button.")
                    enter_password_sb(driver, password)
                    print(f"{email} : Entered password. Clicking next button.")
                    time.sleep(2)
                    click_password_next_button_sb(driver)
                    print(
                        f"{email} : Clicked next button. Password changed successfully."
                    )
                else:
                    print(
                        f"{email} : Recovery email page loaded. Waiting for recovery code."
                    )
                    status, code = wait_for_code_sb(email_token)
                    print(f"{email} : Recovery code received: {code}")
                    if not status:
                        print(
                            f"{email} : Recovery code not received. Cannot change password."
                        )
                        return False, "Recovery code not received"
                    print(f"{email} : Entering recovery code and clicking next button.")
                    enter_code_and_click_next_after_pass_change_sb(driver, code)
                    print(
                        f"{email} : Recovery code entered. Password changed successfully."
                    )
            elif enter_password_sb(driver=driver, password=new_pass):
                print(f"{email}: Entered new password. Clicking next button.")
                time.sleep(2)
                click_password_next_button_sb(driver=driver)
                print(f"{email}: Clicked next button.")
            else:
                print(f"{email}: Error entering new password or recovery.")
        except Exception as e:
            print(f"{email} : Error occurred while changing password: {str(e)}")
        print(f"{email} : Password changed process completed")
        return True, new_pass
    except Exception as e:
        print(f"{email} : Exception error while changing password: {str(e)}")
        return False, f"Exception during changing password: {str(e)}"


def cancel_setup_passkey_sb(driver):
    """
    Cancels passkey setup if poppup pops up
    """
    try:
        retries = 0
        while retries < 2:
            try:
                bring_to_front_sb(driver)
                time.sleep(1)
                driver.gui_press_key("ESC")
                time.sleep(1)
                driver.gui_press_key("ESC")
                time.sleep(2)
                TITLE_ELEMENT = 'div[id="title"]'
                CANCEL_BTN_ELEMENT = 'input[value="Cancel"]'
                title_element = driver.wait_for_element_visible(
                    TITLE_ELEMENT, timeout=wait_time / 3
                )
                if "setting up your passkey" in title_element.text.lower():
                    driver.wait_for_element_visible(
                        CANCEL_BTN_ELEMENT, timeout=wait_time / 5
                    )
                    time.sleep(2)
                    driver.click(CANCEL_BTN_ELEMENT)
                    return True
            except:
                pass
            retries += 1
            time.sleep(1)
        return False
    except:
        return False


def password_use_unavailable_sb(driver):
    """
    Checks if the password is unavailable label appears.
    """
    try:
        PASSWORD_UNAVAILABLE_ELEMENT = 'div[role="alert"]'
        driver.wait_for_element_visible(PASSWORD_UNAVAILABLE_ELEMENT, timeout=wait_time)
        return (
            driver.get_text(PASSWORD_UNAVAILABLE_ELEMENT)
            .lower()
            .startswith("password sign-in isn't available")
        )
    except:
        return False


def click_join_family_link_btn_sb(driver, new_profile_data):
    try:
        wait_time = 5
        button = 'button[aria-label="Join now"]'
        driver.wait_for_element_visible(button, timeout=wait_time)
        time.sleep(2)
        driver.click(button)
        time.sleep(5)
        return True
    except:
        try:
            button = 'button[aria-label="Sign in"]'
            driver.wait_for_element_visible(button, timeout=wait_time)
            time.sleep(3)
            driver.click(button)
            password = new_profile_data.get("pass", "")
            recovery = new_profile_data.get("recovery", "")
            email = new_profile_data.get("email", "")
            time.sleep(2)
            while click_looks_good_button_sb(driver):
                time.sleep(3)
                print(f"{email} : Clicked looks good button")
            time.sleep(1)
            click_existing_account_smtp_sb(driver)
            time.sleep(1)
            click_use_your_password_button_sb(driver)
            time.sleep(2)
            if enter_password_sb(driver, password=password):
                print(f"{email} : Entered password : {password}")
            else:
                print(f"{email} : Error entering password")
            time.sleep(2)
            click_password_next_button_sb(driver)
            cancel_setup_passkey_sb(driver)
            time.sleep(2)
            if password_use_unavailable_sb(driver):
                click_send_code_to_recovery_email_button_sb(driver)
                if enter_recovery_email_2_sb(driver, recovery):
                    click_password_next_button_sb(driver)
                    if email_login_limit_reached_sb(driver):
                        print(f"{email} : Login limit reached. Using password.")
                        click_use_your_password_button_sb(driver)
                        enter_password_sb(driver, password=password)
                        click_password_next_button_sb(driver)
                    else:
                        status, code = wait_for_code_sb(
                            email_token=new_profile_data.get("email_token", "")
                        )
                        if not status:
                            return False
                        enter_code_and_click_next_after_pass_change_sb(driver, code)
            else:
                click_existing_account_smtp_sb(driver)
                enter_password_sb(driver, password=password)
                click_password_next_button_sb(driver)
                cancel_setup_passkey_sb(driver)
            click_looks_good_button_sb(driver)
            button = driver.wait_for_element_visible('button[aria-label="Join now"]', 5)
            time.sleep(1)
            button.click()
            time.sleep(5)
            return True
        except:
            return False


def sucessfully_joined_microsoft_premium_sb(driver):
    try:
        CONGRATULATIONS_ELEMENT = "h1"
        label_element = driver.wait_for_element_visible(
            CONGRATULATIONS_ELEMENT, timeout=1
        )
        if (
            label_element.text.lower().startswith("you've already joined")
            or label_element.text.lower().startswith("congratulations")
            or label_element.text.lower().startswith(
                "looks like you already have a subscription"
            )
            or label_element.text.lower()
            .lower()
            .startswith("hmm... it looks like you're already in a family group")
        ):
            if click_join_fahm_2_sb(driver):
                time.sleep(20)
                return False
            return True
        elif label_element.text.lower().startswith(
            "looks like there aren't any subscriptions available"
        ):
            return False
        return False
    except:
        return False


def link_is_invalid_sb(driver):
    try:
        INVALID_ELEMENT = "h1"
        invalid = driver.wait_for_element_visible(INVALID_ELEMENT, timeout=1)
        if invalid.text.lower() in [
            "try a different url",
            "looks like this invitation is invalid",
            "looks like this invitation link is not working",
        ]:
            return True
        return False
    except:
        return False


def looks_like_there_arent_microsoft_premium_sb(driver):
    try:
        CONGRATULATIONS_ELEMENT = "h1"
        label_element = driver.wait_for_element_visible(
            CONGRATULATIONS_ELEMENT, timeout=1
        )
        if label_element.text.lower().startswith(
            "looks like there aren't any subscriptions available"
        ):
            return True
        return False
    except:
        return False


def link_is_full_sb(driver):
    try:
        INVALID_ELEMENT = "h1"
        invalid = driver.wait_for_element_visible(INVALID_ELEMENT, timeout=1)
        if invalid.text.lower() in [
            "hmm... it looks like the family group is full",
        ]:
            return True
        return False
    except:
        return False


def use_link_to_join_family_acc_sb(driver, new_profile_data):
    try:
        status, invite_url = get_family_link()
        email_address = new_profile_data.get("email")
        if status:
            _check_shutdown_requested()
            print("Using family url to join.")
            driver.get(invite_url)
            check_btn_retries = 0
            proceed = False
            while (check_btn_retries < 15) and (not proceed):
                _check_shutdown_requested()
                if click_join_family_link_btn_sb(driver, new_profile_data):
                    print(
                        f"{email_address}: Clicked join now button. Waiting for success message"
                    )
                    proceed = True
                elif sucessfully_joined_microsoft_premium_sb(driver):
                    print(f"{email_address}: Successfully joined Microsoft Premium.")
                    proceed = True
                elif link_is_invalid_sb(driver):
                    print(f"{email_address}: Link is invalid.")
                    not_working_links(invite_url)
                    return False
                time.sleep(1)
                check_btn_retries += 1
            if not proceed:
                print(
                    f"{email_address}: Loading timeout. Join now button not present. Link is invalid label not present"
                )
                return False
            success_message_retries = 0
            while success_message_retries < 20:
                _check_shutdown_requested()
                if sucessfully_joined_microsoft_premium_sb(driver):
                    # Update mother details here
                    if update_link_mother_details(new_profile_data, invite_url):
                        print(f"{email_address}: Saved premium mother details")
                    else:
                        print(f"{email_address}: Could not save premium mother details")
                    if return_link_to_extracted_family_links_table(invite_url):
                        print(
                            f"{email_address}: Returned link to extracted_family_links table"
                        )
                    update_link_usage_times(invite_url)
                    print(
                        f"{email_address}: Successfully joined premium using family link"
                    )
                    return True

                elif looks_like_there_arent_microsoft_premium_sb(driver):
                    print(
                        f"{email_address}: 'Looks like there aren't any subscriptions available' displayed. "
                    )
                    not_working_links(invite_url)
                    return False
                elif link_is_invalid_sb(driver):
                    print(f"{email_address}: Link is invalid.")
                    not_working_links(invite_url)
                    return False
                elif link_is_full_sb(driver):
                    print(f"{email_address}: Family group is full.")
                    successfully_worked_links(invite_url)
                    return False
                success_message_retries += 1
                _check_shutdown_requested()
                time.sleep(1.5)
            print(
                f"{email_address}: Waited for congratulations message and timed out after a minute"
            )
            return False
        else:
            if invite_url == "NO_LINK":
                print(f"NO family urls for preferred country: {PREFERRED_SMS_COUNTRY}")
                try:
                    _check_shutdown_requested()
                    driver.quit()
                except:
                    pass
                return "NO_LINK"
            else:
                print("Unable to get family url.")
                return False
    except Exception as E:
        _check_shutdown_requested()
        print(f"Exception: {E}")
        return False


def join_family_acc_sb(driver, new_profile_data):
    retries = 0
    while retries < 5:
        _check_shutdown_requested()
        join_status = use_link_to_join_family_acc_sb(driver, new_profile_data)
        if join_status == "NO_LINK" or (
            isinstance(join_status, tuple)
            and len(join_status) > 1
            and join_status[1] == "NO_LINK"
        ):
            return "NO_LINK"
        if join_status is True:
            return True
        retries += 1
        # connect_us_random()
        time.sleep(1)
    return False


def enter_smtp_code_sb(driver, code):
    """
    Enters code in otp field
    """
    try:
        wait_time = 10
        OTP_INPUT_ELEMENT = 'input[name="otc"]'
        otp_input_element = driver.wait_for_element_visible(
            OTP_INPUT_ELEMENT, timeout=wait_time
        )
        time.sleep(2)
        driver.clear_input(OTP_INPUT_ELEMENT)
        driver.send_keys(OTP_INPUT_ELEMENT, code)
        time.sleep(0.5)
        NEXT_BTN_ELEMENT = 'input[type="submit"]'
        next_btn_element = driver.wait_for_element_visible(
            NEXT_BTN_ELEMENT, timeout=wait_time
        )
        time.sleep(0.3)
        next_btn_element.click()
        time.sleep(0.5)
        return True
    except:
        return False


def setup_smtp_driver_sb(driver, verification_url, code):
    """
    Lauches chrome driver for login
    """
    try:
        retries = 0
        while retries < 5:
            try:
                driver.maximize()
                # time.sleep(2)
                driver.get(verification_url)
                if enter_smtp_code_sb(driver, code):
                    return True
            except:
                pass
            retries += 1
        return False
    except:
        return False


def click_continue_if_you_see_this_code_button_smtp_sb(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        retries = 0
        while retries < 5:
            try:
                H1_ELEMENT = "h1"
                header_element = driver.wait_for_element_visible(
                    H1_ELEMENT, timeout=wait_time
                )
                time.sleep(1)
                if header_element.text.lower().startswith(
                    "continue if you see this code"
                ):
                    CONTINUE_BUTTON_ELEMENT = 'button[type="submit"]'
                    continue_button = driver.wait_for_element_visible(
                        CONTINUE_BUTTON_ELEMENT, timeout=wait_time
                    )
                    continue_button.click()
                    return True
            except:
                pass
            retries += 1
            time.sleep(2)
        return False
    except:
        return False


def is_let_this_app_access_your_info_page_sb(driver):
    """
    Clicks the stay signed in button after login
    """
    try:
        HEADER_ELEMENT = 'div[data-testid="appConsentTitle"]'
        header_element = driver.wait_for_element_visible(
            HEADER_ELEMENT, timeout=wait_time
        )
        if header_element.text.lower().startswith("let this app access your info"):
            return True
        else:
            return False
    except:
        return False


def smtp_accept_access_sb(driver):
    try:
        BUTTON_ELEMENT = 'button[type="submit"]'
        button_elements = driver.wait_for_element_visible(
            BUTTON_ELEMENT, timeout=wait_time
        )
        time.sleep(1)
        button_elements = driver.find_all(BUTTON_ELEMENT, wait_time)
        button_element = button_elements[
            [i.text.lower() for i in button_elements].index("accept")
        ]
        button_element.click()
        return True
    except:
        return False


def all_done_page_sb(driver):
    """
    Checks if page is all done page
    """
    try:
        SUCCESS_LABEL_ELEMENT = 'div[id="idDiv_Finish_ErrTxt"]'
        success_element = driver.wait_for_element_visible(
            SUCCESS_LABEL_ELEMENT, timeout=wait_time
        )
        time.sleep(3)
        success_element = driver.wait_for_element_visible(
            SUCCESS_LABEL_ELEMENT, timeout=wait_time
        )
        if success_element.text.lower().startswith("you're now signed in to"):
            return True
        else:
            return False
    except:
        return False


def entire_smtp_process_sb(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        email = email_address
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        email_token = new_profile_data.get("email_token")
        print(f"{email_address} : Creating app. Getting login url and code")
        cache = load_cache()
        CLIENT_ID = "fe61e5b1-479a-480d-b45e-636e075bc1d3"

        app = msal.PublicClientApplication(
            CLIENT_ID, authority=AUTHORITY, token_cache=cache
        )
        print(f"{email_address} : Created app. Getting login url and code")
        flow = app.initiate_device_flow(scopes=SCOPES)
        verification_url = flow["verification_uri"]
        setup_code = flow["message"].split(" ")[
            flow["message"].split(" ").index("code") + 1
        ]
        print(f"{email_address} : Got login url and code")
        status = setup_smtp_driver_sb(
            driver=driver, verification_url=verification_url, code=setup_code
        )
        if not status:
            return False, "Error setting up driver"
        print(f"{email_address} : Successfully set up driver")
        _check_shutdown_requested()
        time.sleep(1)
        click_existing_account_smtp_sb(driver)
        time.sleep(1)
        if click_continue_if_you_see_this_code_button_smtp_sb(driver):
            print(f"{email_address} : Clicked continue if you see this code button")
        else:
            print(
                f"{email_address} : Continue if you see this code button not found. Continuing without clicking it."
            )
            return (
                False,
                "Error clicking Continue if you see this code button not found",
            )
        _check_shutdown_requested()
        if enter_recovery_email_2_sb(driver, recovery):
            print(f"{email} : Entered recovery email. Clicking next button.")
            if click_send_code_button_sb(driver):
                print(f"{email} : Clicked send code button. Waiting for recovery code.")
            else:
                print(f"{email} : Error clicking send code button.")
            if email_login_limit_reached_sb(driver):
                print(f"{email} : Login limit reached. Using password.")
                click_use_your_password_button_sb(driver)
                print(f"{email} : Clicked use your password button.")
                enter_password_sb(driver, password)
                print(f"{email} : Entered password. Clicking next button.")
                time.sleep(2)
                click_password_next_button_sb(driver)
                print(f"{email} : Clicked next button. Password changed successfully.")
            else:
                print(
                    f"{email} : Recovery email page loaded. Waiting for recovery code."
                )
                status, code = wait_for_code_sb(email_token)
                print(f"{email} : Recovery code received: {code}")
                if not status:
                    print(
                        f"{email} : Recovery code not received. Cannot change password."
                    )
                    return False, "Recovery code not received"
                print(f"{email} : Entering recovery code and clicking next button.")
                enter_code_and_click_next_after_pass_change_sb(driver, code)
                print(
                    f"{email} : Recovery code entered. Password changed successfully."
                )
        elif enter_password_sb(driver=driver, password=password):
            print(f"{email}: Entered new password. Clicking next button.")
            time.sleep(2)
            click_password_next_button_sb(driver=driver)
            print(f"{email}: Clicked next button.")
        else:
            print(f"{email}: Error entering new password or recovery.")
        time.sleep(1)
        _check_shutdown_requested()
        time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)

        if is_let_this_app_access_your_info_page_sb(driver):
            print(f"{email_address} : Accept access page displayed")
            if smtp_accept_access_sb(driver):
                print(f"{email_address} : Clicked access button")
        else:
            print(f"{email_address} : Accept access page NOT displayed")
        click_looks_good_button_sb(driver)
        if all_done_page_sb(driver):
            print(
                f"{email_address} : Manual signing completed successfully. Saving tokens"
            )
            result = app.acquire_token_by_device_flow(flow)
            _check_shutdown_requested()
            save_cache(cache)
            print(f"{email_address} : Successfully saved tokens")
            return True, "SUCCESS"
        else:
            print(f"{email_address} : Authorization UNSUCCESSFULL")
            return False, "PROCESS DONE BUT NO SUCCESS PAGE"
    except Exception as e:
        _check_shutdown_requested()
        return False, f"Undocumented error during SMTP process: {str(e)}"


def entire_smtp_process_resetup(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        email = email_address
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        email_token = new_profile_data.get("email_token")
        print(f"{email_address} : Creating app. Getting login url and code")
        cache = load_cache_resetup()
        CLIENT_ID = "e62beeb7-8a9b-4637-b57f-f8601c0d13f5"

        app = msal.PublicClientApplication(
            CLIENT_ID, authority=AUTHORITY, token_cache=cache
        )
        print(f"{email_address} : Created app. Getting login url and code")
        flow = app.initiate_device_flow(scopes=SCOPES)
        verification_url = flow["verification_uri"]
        setup_code = flow["message"].split(" ")[
            flow["message"].split(" ").index("code") + 1
        ]
        print(f"{email_address} : Got login url and code")
        status = setup_smtp_driver_sb(
            driver=driver, verification_url=verification_url, code=setup_code
        )
        if not status:
            return False, "Error setting up driver"
        print(f"{email_address} : Successfully set up driver")
        _check_shutdown_requested()
        time.sleep(1)
        click_existing_account_smtp_sb(driver)
        time.sleep(1)
        if click_continue_if_you_see_this_code_button_smtp_sb(driver):
            print(f"{email_address} : Clicked continue if you see this code button")
        else:
            print(
                f"{email_address} : Continue if you see this code button not found. Continuing without clicking it."
            )
            return (
                False,
                "Error clicking Continue if you see this code button not found",
            )
        _check_shutdown_requested()
        if enter_recovery_email_2_sb(driver, recovery):
            print(f"{email} : Entered recovery email. Clicking next button.")
            if click_send_code_button_sb(driver):
                print(f"{email} : Clicked send code button. Waiting for recovery code.")
            else:
                print(f"{email} : Error clicking send code button.")
            if email_login_limit_reached_sb(driver):
                print(f"{email} : Login limit reached. Using password.")
                click_use_your_password_button_sb(driver)
                print(f"{email} : Clicked use your password button.")
                enter_password_sb(driver, password)
                print(f"{email} : Entered password. Clicking next button.")
                time.sleep(2)
                click_password_next_button_sb(driver)
                print(f"{email} : Clicked next button. Password changed successfully.")
            else:
                print(
                    f"{email} : Recovery email page loaded. Waiting for recovery code."
                )
                status, code = wait_for_code_sb(email_token)
                print(f"{email} : Recovery code received: {code}")
                if not status:
                    print(
                        f"{email} : Recovery code not received. Cannot change password."
                    )
                    return False, "Recovery code not received"
                print(f"{email} : Entering recovery code and clicking next button.")
                enter_code_and_click_next_after_pass_change_sb(driver, code)
                print(
                    f"{email} : Recovery code entered. Password changed successfully."
                )
        elif enter_password_sb(driver=driver, password=password):
            print(f"{email}: Entered new password. Clicking next button.")
            time.sleep(2)
            click_password_next_button_sb(driver=driver)
            print(f"{email}: Clicked next button.")
        else:
            print(f"{email}: Error entering new password or recovery.")
        time.sleep(1)
        _check_shutdown_requested()
        time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)

        if is_let_this_app_access_your_info_page_sb(driver):
            print(f"{email_address} : Accept access page displayed")
            if smtp_accept_access_sb(driver):
                print(f"{email_address} : Clicked access button")
        else:
            print(f"{email_address} : Accept access page NOT displayed")
        click_looks_good_button_sb(driver)
        if all_done_page_sb(driver):
            print(
                f"{email_address} : Manual signing completed successfully. Saving tokens"
            )
            result = app.acquire_token_by_device_flow(flow)
            _check_shutdown_requested()
            save_cache_resetup(cache)
            print(f"{email_address} : Successfully saved tokens")
            return True, "SUCCESS"
        else:
            print(f"{email_address} : Authorization UNSUCCESSFULL")
            return False, "PROCESS DONE BUT NO SUCCESS PAGE"
    except Exception as e:
        _check_shutdown_requested()
        return False, f"Undocumented error during SMTP process: {str(e)}"


def smtp_process_sb(driver, new_profile_data):
    retries = 0
    message = "Fail"
    while retries < 3:
        _check_shutdown_requested()
        try:
            status, message = entire_smtp_process_sb(driver, new_profile_data)
            if status:
                return True, message
            else:
                print(
                    f"{new_profile_data.get('email')} : SMTP ERROR -> {message} Retrying..."
                )
        except Exception as e:
            _check_shutdown_requested()
            click_looks_good_button_sb(driver)
            print(
                f"{new_profile_data.get('email')} : Exception during SMTP process: {str(e)}"
            )
        retries += 1
        time.sleep(3)
    print(f"{new_profile_data.get('email')} : Out of retries...")
    return False, message


def smtp_process_resetup(driver, new_profile_data):
    retries = 0
    message = "Fail"
    while retries < 3:
        _check_shutdown_requested()
        try:
            status, message = entire_smtp_process_resetup(driver, new_profile_data)
            if status:
                return True, message
            else:
                print(
                    f"{new_profile_data.get('email')} : SMTP ERROR -> {message} Retrying..."
                )
        except Exception as e:
            _check_shutdown_requested()
            click_looks_good_button_sb(driver)
            print(
                f"{new_profile_data.get('email')} : Exception during SMTP process: {str(e)}"
            )
        retries += 1
        time.sleep(3)
    print(f"{new_profile_data.get('email')} : Out of retries...")
    return False, message


def smtp_process_resetup_app2(driver, new_profile_data):
    retries = 0
    message = "Fail"
    while retries < 3:
        _check_shutdown_requested()
        try:
            status, message = entire_smtp_process_sb(driver, new_profile_data)
            if status:
                return True, message
            else:
                print(
                    f"{new_profile_data.get('email')} : SMTP ERROR -> {message} Retrying..."
                )
        except Exception as e:
            _check_shutdown_requested()
            click_looks_good_button_sb(driver)
            print(
                f"{new_profile_data.get('email')} : Exception during SMTP process: {str(e)}"
            )
        retries += 1
        time.sleep(3)
    print(f"{new_profile_data.get('email')} : Out of retries...")
    return False, message


def initialize_new_profile_sb(new_profile_data):
    """
    Creating a new chrome profile.
    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        vpn_country = new_profile_data.get("country")

        connect_new_random(vpn_country)
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        recovery_email = recovery
        status, email_token = get_email_token_sb(recovery_email=recovery)
        if not status:
            print(
                f"{email_address}: Error getting email token for recovery email: {email_token}"
            )
            return False, "Error getting email token for recovery email"
        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        retries = 0
        driver_success = False
        print(f"{email_address}: Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver_sb()
                if status:
                    print(f"{email_address}: Driver initialized successfully")
                    driver, user_path, proxy = driverdata.values()
                    time.sleep(0.5)
                    driver.maximize()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True
            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1
        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     "Error initializing new browser driver. Network or proxy error",
            # )
            return False, "Error initializing new browser driver instance"
        _check_shutdown_requested()
        if not enter_email_sb(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            # new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"
        time.sleep(1)
        _check_shutdown_requested()
        if not click_next_button_sb(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error clicking next button after entering email"
            # )
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not enter_recovery_email_2_sb(driver, recovery_email):
            print(f"{email_address}: Failed to enter recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error clicking next button after entering email"
            # )
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not click_send_code_button_sb(driver):
            print(f"{email_address}: Failed to click send code button")
            # new_profile_logger(email_address, "FAIL", "Error clicking send code button")
            return False, "Error clicking send code button"
        _check_shutdown_requested()
        code_status, code = wait_for_code_sb(email_token=email_token)
        _check_shutdown_requested()
        if not code_status:
            print(f"{email_address}: Failed to get code from recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error getting code from recovery email"
            # )
            return False, "Error getting code from recovery email"
        print(f"{email_address}: Got code from recovery email: {code}")
        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change_sb(driver, code):
            print(f"{email_address}: Failed to enter code")
            # new_profile_logger(email_address, "FAIL", "Error entering code")
            return False, "Error entering code"
        _check_shutdown_requested()
        print(f"{email_address}: Checking if updating terms page is present")
        time.sleep(1)
        if click_next_if_is_updating_terms_page_sb(driver):
            print(f"{email_address}: Clicked next on updating terms page")
        else:
            print(f"{email_address}: No updating terms page found")
        _check_shutdown_requested()
        print(f"{email_address}: Checking if account has been locked page is present")
        time.sleep(1)
        if is_your_account_has_been_locked_page_sb(driver):
            print(f"{email_address}: Account has been locked page found")
            # new_profile_logger(
            #     email_address, "FAIL", "Account has been locked page found"
            # )
            return False, "ACCOUNT_LOCKED"
        time.sleep(1)
        print(f"{email_address}: Is your security info")
        if click_looks_good_button_sb(driver):
            print(f"{email_address}: Clicked looks good button")
        print(f"{email_address}: Checking if quick note page is present")
        time.sleep(1)
        if click_next_if_a_quick_note_page_sb(driver):
            print(f"{email_address}: Clicked next on quick note page")
        else:
            print(f"{email_address}: No quick note page found")
        _check_shutdown_requested()
        print(f"{email_address}: Checking if passkey setup page is present")
        time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)
        recovery_email_page_popped_up = "YES"
        temp_email = recovery_email
        has_recovery_phone = "NO"
        recovery_phone_number = ""
        _check_shutdown_requested()
        print(f"{email_address}: Finalizing signin")
        _check_shutdown_requested()
        close_other_tabs(driver)
        _check_shutdown_requested()
        joined_microsoft_premium = "NO"
        print(f"{email_address}: SUCCESSFULL LOGIN!")
        _check_shutdown_requested()
        # update_accounts_data(
        #     email=email_address,
        #     profile_dir="NONE",
        #     proxy_used="NONE",
        #     password=password,
        #     has_recovery_email=recovery_email_page_popped_up,
        #     recovery_email=temp_email,
        #     has_recovery_phone=has_recovery_phone,
        #     recovery_phone_number=recovery_phone_number,
        #     joined_microsoft_premium=joined_microsoft_premium,
        # )
        # _check_shutdown_requested()
        # status, error = change_acc_pass_sb(driver, new_profile_data)
        # _check_shutdown_requested()
        # if status:
        #     print(f"{email_address}: Password changed successfully. New pass: {error}")
        #     update_accounts_data(email=email_address, password=error)
        #     new_profile_data["pass"] = error
        # else:
        #     print(f"{email_address}: Error changing password: {error}")
        #     # new_profile_logger(
        #     email_address,
        #     "FAIL",
        #     f"Error changing password: {error}",
        # )
        # return False, f"Error changing password: {error}"
        # retriess = 0
        # status = False
        # while retriess < 3:
        #     status = cancel_subscription_m365(driver, new_profile_data)
        #     if not status:
        #         print(f"{email_address}: Subscription not cancelled. retrying...")
        #         retriess += 1
        #     else:
        #         break
        # if not status:
        #     print(f"{email_address}: Subscription not cancelled. ")
        #     new_profile_logger(
        #         email_address,
        #         "FAIL",
        #         "Error cancelling subscription",
        #     )
        #     return False, "Error cancelling subscription"
        # # else:
        # #     print(f"{email_address}: Successfully cancelled subscription")
        # print(f"{email_address}: Successfully cancelled subscription")

        # print(f"{email_address}: Joining microsoft premium")
        # driver.refresh()
        # _check_shutdown_requested()
        # join_status = join_family_acc_sb(driver, new_profile_data)
        # if join_status is True:
        #     joined_microsoft_premium = "YES"
        #     premium_logger(email_address, password, temp_email)
        #     print(f"{email_address}: Successfully joined microsoft premium")
        # elif join_status == "NO_LINK":
        #     print(
        #         f"{email_address}: No family links available. Returning to signal wait."
        #     )
        #     return False, "NO_LINK"
        # else:
        #     print(f"{email_address}: Unable to join microsoft premium after 3 retries.")
        #     # new_profile_logger(
        #     email_address,
        #     "FAIL",
        #     "Unable to join microsoft premium after 3 retries",
        # )
        #     return False, "Unable to join microsoft premium after 3 retries"
        # update_accounts_data(
        #     email=email_address,
        #     joined_microsoft_premium=joined_microsoft_premium,
        #     join_time_microsoft_premium=datetime.now(),
        # )
        # print(f"{email_address}: Setting up SMTP")
        _check_shutdown_requested()
        driver.refresh()
        status, error = smtp_process_sb(driver, new_profile_data)
        if status:
            print(f"{email_address}: Finalising")
            # new_profile_logger(
            #     email_address,
            #     "SUCCESS",
            #     "Login successfull",
            # )
            update_accounts_data(email=email_address, save_smtp="YES")
            print(f"{email_address}: Successfully set up SMTP")
            return True, driver
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     f"Error setting up SMTP: {error}",
            # )
            failed_smtp(email_address, password, temp_email)
            return False, f"Error setting up SMTP: {error}"
    except Exception as E:
        try:
            print(f"{email_address}: Exception occurred: {E}")
            return False, f"EXCEPTION_ERROR: {E}"
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            # time.sleep(60)
            driver.quit()
            processed_email(new_profile_data_original)
            pass
        except:
            pass
        print("\n--------------------------------------\n")


def resetup_smtp(new_profile_data):
    """
    Creating a new chrome profile.
    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        recovery_email = recovery
        status, email_token = get_email_token_sb(recovery_email=recovery)
        clear_inbox_sb(email_token)
        if not status:
            print(
                f"{email_address}: Error getting email token for recovery email: {email_token}"
            )
            return False, "Error getting email token for recovery email"
        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        retries = 0
        driver_success = False
        print(f"{email_address}: Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver_sb()
                if status:
                    print(f"{email_address}: Driver initialized successfully")
                    driver, user_path, proxy = driverdata.values()
                    time.sleep(0.5)
                    driver.maximize()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True
            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1
        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            return False, "Error initializing new browser driver instance"
        _check_shutdown_requested()
        if not enter_email_sb(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            return False, "Error loading login page"
        time.sleep(1)
        _check_shutdown_requested()
        if not click_next_button_sb(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not enter_recovery_email_2_sb(driver, recovery_email):
            print(f"{email_address}: Failed to enter recovery email")
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not click_send_code_button_sb(driver):
            print(f"{email_address}: Failed to click send code button")
            return False, "Error clicking send code button"
        _check_shutdown_requested()
        code_status, code = wait_for_code_sb(email_token=email_token)
        _check_shutdown_requested()
        if not code_status:
            print(f"{email_address}: Failed to get code from recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error getting code from recovery email"
            # )
            return False, "Error getting code from recovery email"
        print(f"{email_address}: Got code from recovery email: {code}")
        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change_sb(driver, code):
            print(f"{email_address}: Failed to enter code")
            # new_profile_logger(email_address, "FAIL", "Error entering code")
            return False, "Error entering code"
        _check_shutdown_requested()
        time.sleep(1)

        if is_your_account_has_been_locked_page_sb(driver):
            print(f"{email_address}: Account has been locked page found")
            # new_profile_logger(
            #     email_address, "FAIL", "Account has been locked page found"
            # )
            return False, "ACCOUNT_LOCKED"
        time.sleep(1)
        # print(f"{email_address}: Is your security info")
        # if click_looks_good_button_sb(driver):
        #     print(f"{email_address}: Clicked looks good button")
        # print(f"{email_address}: Checking if quick note page is present")
        # time.sleep(1)
        # if click_next_if_a_quick_note_page_sb(driver):
        #     print(f"{email_address}: Clicked next on quick note page")
        # else:
        #     print(f"{email_address}: No quick note page found")
        # _check_shutdown_requested()
        # print(f"{email_address}: Checking if passkey setup page is present")
        # time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)

        clear_inbox_sb(email_token)
        status, error = smtp_process_resetup(driver, new_profile_data)
        if status:
            print(f"{email_address}: Finalising")
            # new_profile_logger(
            #     email_address,
            #     "SUCCESS",
            #     "Login successfull",
            # )
            update_accounts_data(email=email_address, save_smtp="YES")
            print(f"{email_address}: Successfully set up SMTP")
            return True, driver
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     f"Error setting up SMTP: {error}",
            # )
            failed_smtp(email_address, password, recovery_email)
            return False, f"Error setting up SMTP: {error}"
    except Exception as E:
        try:
            return False, f"EXCEPTION_ERROR: {E}"
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            # time.sleep(60)
            driver.quit()
            processed_email(new_profile_data_original)
            pass
        except:
            pass
        print("\n--------------------------------------\n")


def resetup_smtp_app2(new_profile_data):
    """
    Creating a new chrome profile.
    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        recovery_email = recovery
        status, email_token = get_email_token_sb(recovery_email=recovery)
        if not status:
            print(
                f"{email_address}: Error getting email token for recovery email: {email_token}"
            )
            return False, "Error getting email token for recovery email"
        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        retries = 0
        driver_success = False
        print(f"{email_address}: Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver_sb()
                if status:
                    print(f"{email_address}: Driver initialized successfully")
                    driver, user_path, proxy = driverdata.values()
                    time.sleep(0.5)
                    driver.maximize()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True
            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1
        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            return False, "Error initializing new browser driver instance"
        _check_shutdown_requested()
        if not enter_email_sb(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            return False, "Error loading login page"
        time.sleep(1)
        _check_shutdown_requested()
        if not click_next_button_sb(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not enter_recovery_email_2_sb(driver, recovery_email):
            print(f"{email_address}: Failed to enter recovery email")
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not click_send_code_button_sb(driver):
            print(f"{email_address}: Failed to click send code button")
            return False, "Error clicking send code button"
        _check_shutdown_requested()
        code_status, code = wait_for_code_sb(email_token=email_token)
        _check_shutdown_requested()
        if not code_status:
            print(f"{email_address}: Failed to get code from recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error getting code from recovery email"
            # )
            return False, "Error getting code from recovery email"
        print(f"{email_address}: Got code from recovery email: {code}")
        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change_sb(driver, code):
            print(f"{email_address}: Failed to enter code")
            # new_profile_logger(email_address, "FAIL", "Error entering code")
            return False, "Error entering code"
        _check_shutdown_requested()
        time.sleep(1)

        if is_your_account_has_been_locked_page_sb(driver):
            print(f"{email_address}: Account has been locked page found")
            # new_profile_logger(
            #     email_address, "FAIL", "Account has been locked page found"
            # )
            return False, "ACCOUNT_LOCKED"
        time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)
        clear_inbox_sb(email_token)

        error = smtp_process_resetup_app2(driver, new_profile_data)
        if status:
            print(f"{email_address}: Finalising")
            # new_profile_logger(
            #     email_address,
            #     "SUCCESS",
            #     "Login successfull",
            # )
            update_accounts_data(email=email_address, save_smtp="YES")
            print(f"{email_address}: Successfully set up SMTP")
            return True, driver
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     f"Error setting up SMTP: {error}",
            # )
            failed_smtp(email_address, password, recovery_email)
            return False, f"Error setting up SMTP: {error}"
    except Exception as E:
        try:
            return False, f"EXCEPTION_ERROR: {E}"
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            # time.sleep(60)
            driver.quit()
            processed_email(new_profile_data_original)
            pass
        except:
            pass
        print("\n--------------------------------------\n")


@_run_lifecycle
def run_hotmailbot2(country=None):
    """
    Creates threads and signs in simultaneously
    """
    global PREFERRED_SMS_COUNTRY, SHUTDOWN_REQUESTED, PAUSE_REQUESTED, BOT_TYPE
    BOT_TYPE = "hotmailbot2"
    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()

    print(
        f"Starting Hotmailbot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        if SHUTDOWN_REQUESTED:
            return True

        status, new_profile_data = get_new_profile_data()

        if status:
            if SHUTDOWN_REQUESTED:
                return True
            try:
                _check_shutdown_requested()
                _, initialize_result = initialize_new_profile_sb(new_profile_data)
                if initialize_result == "NO_LINK":
                    current_action = "No more links, waiting for signal"
                    print(current_action)
                    keep_alive(current_action=current_action)
                    return "NO_LINKS"
                elif initialize_result == "ACCOUNT_LOCKED":
                    locked_acc_sb(new_profile_data)

                if _:
                    new_profile_logger(
                        new_profile_data.get("email"),
                        "SUCCESS",
                        "PROCESSED SUCCESSFULLY",
                    )
                else:
                    new_profile_logger(
                        new_profile_data.get("email"), "FAIL", initialize_result
                    )

            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True


@_run_lifecycle
def run_resetup(country=None):
    """
    Creates threads and signs in simultaneously
    """
    global PREFERRED_SMS_COUNTRY, SHUTDOWN_REQUESTED, PAUSE_REQUESTED, BOT_TYPE
    BOT_TYPE = "resetupbot"
    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
    else:
        PREFERRED_SMS_COUNTRY = "poland"
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()

    print(
        f"Starting Resetupbot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        if SHUTDOWN_REQUESTED:
            return True

        status, new_profile_data = get_new_profile_data3()

        if status:
            if SHUTDOWN_REQUESTED:
                return True
            try:
                _check_shutdown_requested()
                _, initialize_result = resetup_smtp(new_profile_data)
                if initialize_result == "NO_LINK":
                    current_action = "No more links, waiting for signal"
                    print(current_action)
                    keep_alive(current_action=current_action)
                    return "NO_LINKS"
                elif initialize_result == "ACCOUNT_LOCKED":
                    locked_acc_sb(new_profile_data)

                if _:
                    new_profile_logger(
                        new_profile_data.get("email"),
                        "SUCCESS",
                        "PROCESSED SUCCESSFULLY",
                    )
                else:
                    new_profile_logger(
                        new_profile_data.get("email"), "FAIL", initialize_result
                    )

            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True


@_run_lifecycle
def run_resetup_app2(country=None):
    """
    Creates threads and signs in simultaneously
    """
    global PREFERRED_SMS_COUNTRY, SHUTDOWN_REQUESTED, PAUSE_REQUESTED, BOT_TYPE
    BOT_TYPE = "resetupbot2"
    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
    else:
        PREFERRED_SMS_COUNTRY = "poland"
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()

    print(
        f"Starting Resetupbot2 for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        if SHUTDOWN_REQUESTED:
            return True

        status, new_profile_data = get_new_profile_data4()

        if status:
            if SHUTDOWN_REQUESTED:
                return True
            try:
                _check_shutdown_requested()
                _, initialize_result = resetup_smtp_app2(new_profile_data)
                if initialize_result == "NO_LINK":
                    current_action = "No more links, waiting for signal"
                    print(current_action)
                    keep_alive(current_action=current_action)
                    return "NO_LINKS"
                elif initialize_result == "ACCOUNT_LOCKED":
                    locked_acc_sb(new_profile_data)

                if _:
                    new_profile_logger(
                        new_profile_data.get("email"),
                        "SUCCESS",
                        "PROCESSED SUCCESSFULLY",
                    )
                else:
                    new_profile_logger(
                        new_profile_data.get("email"), "FAIL", initialize_result
                    )

            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True


def renew_family_hotmail(new_profile_data):
    """
    Creating a new chrome profile.
    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()
        print("\n")
        # vpn_country = new_profile_data.get("country")

        connect_new_random()
        time.sleep(0.5)
        _check_shutdown_requested()
        email_address = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")
        recovery_email = recovery
        status, email_token = get_email_token_sb(recovery_email=recovery)
        if not status:
            print(
                f"{email_address}: Error getting email token for recovery email: {email_token}"
            )
            return False, "Error getting email token for recovery email"
        print(f"{email_address}: Got email token for recovery email")
        new_profile_data["email_token"] = email_token
        new_profile_data_original = new_profile_data.copy()
        retries = 0
        driver_success = False
        print(f"{email_address}: Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver_sb()
                if status:
                    print(f"{email_address}: Driver initialized successfully")
                    driver, user_path, proxy = driverdata.values()
                    time.sleep(0.5)
                    driver.maximize()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(0.5)
                    driver_success = True
            except:
                try:
                    driver.quit()
                except:
                    pass
                retries += 1
        _check_shutdown_requested()
        if not driver_success:
            print(f"{email_address}: Error initializing new browser driver")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     "Error initializing new browser driver. Network or proxy error",
            # )
            return False, "Error initializing new browser driver instance"
        _check_shutdown_requested()
        if not enter_email_sb(driver=driver, email_address=email_address):
            print(f"{email_address}: Error entering email")
            # new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"
        time.sleep(1)
        _check_shutdown_requested()
        if not click_next_button_sb(driver=driver):
            print(f"{email_address}: Error clicking next button after entering email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error clicking next button after entering email"
            # )
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not enter_recovery_email_2_sb(driver, recovery_email):
            print(f"{email_address}: Failed to enter recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error clicking next button after entering email"
            # )
            return False, "Error clicking next button after entering email"
        time.sleep(2)
        _check_shutdown_requested()
        if not click_send_code_button_sb(driver):
            print(f"{email_address}: Failed to click send code button")
            # new_profile_logger(email_address, "FAIL", "Error clicking send code button")
            return False, "Error clicking send code button"
        _check_shutdown_requested()
        code_status, code = wait_for_code_sb(email_token=email_token)
        _check_shutdown_requested()
        if not code_status:
            print(f"{email_address}: Failed to get code from recovery email")
            # new_profile_logger(
            #     email_address, "FAIL", "Error getting code from recovery email"
            # )
            return False, "Error getting code from recovery email"
        print(f"{email_address}: Got code from recovery email: {code}")
        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change_sb(driver, code):
            print(f"{email_address}: Failed to enter code")
            # new_profile_logger(email_address, "FAIL", "Error entering code")
            return False, "Error entering code"
        _check_shutdown_requested()
        # print(f"{email_address}: Checking if updating terms page is present")
        # time.sleep(1)
        # if click_next_if_is_updating_terms_page_sb(driver):
        #     print(f"{email_address}: Clicked next on updating terms page")
        # else:
        #     print(f"{email_address}: No updating terms page found")
        # _check_shutdown_requested()
        print(f"{email_address}: Checking if account has been locked page is present")
        time.sleep(1)
        if is_your_account_has_been_locked_page_sb(driver):
            print(f"{email_address}: Account has been locked page found")
            # new_profile_logger(
            #     email_address, "FAIL", "Account has been locked page found"
            # )
            return False, "ACCOUNT_LOCKED"
        time.sleep(1)
        # print(f"{email_address}: Is your security info")
        # if click_looks_good_button_sb(driver):
        #     print(f"{email_address}: Clicked looks good button")
        # print(f"{email_address}: Checking if quick note page is present")
        # time.sleep(1)
        # if click_next_if_a_quick_note_page_sb(driver):
        #     print(f"{email_address}: Clicked next on quick note page")
        # else:
        #     print(f"{email_address}: No quick note page found")
        # _check_shutdown_requested()
        print(f"{email_address}: Checking if passkey setup page is present")
        time.sleep(1)
        if cancel_setup_passkey_sb(driver):
            print(f"{email_address}: Cancelled passkey setup page")
        else:
            print(f"{email_address}: No passkey setup page found")
        _check_shutdown_requested()
        time.sleep(1)
        print(f"{email_address}: Checking if stay signed in page is present")
        if click_stay_signed_in_button_sb(driver):
            print(f"{email_address}: Clicked stay signed in button")
        else:
            print(f"{email_address}: No stay signed in button/btn found")
        _check_shutdown_requested()
        time.sleep(1)
        recovery_email_page_popped_up = "YES"
        temp_email = recovery_email
        has_recovery_phone = "NO"
        recovery_phone_number = ""
        _check_shutdown_requested()
        print(f"{email_address}: Finalizing signin")
        _check_shutdown_requested()
        close_other_tabs(driver)
        _check_shutdown_requested()
        joined_microsoft_premium = "NO"
        print(f"{email_address}: SUCCESSFULL LOGIN!")
        _check_shutdown_requested()
        # update_accounts_data(
        #     email=email_address,
        #     profile_dir="NONE",
        #     proxy_used="NONE",
        #     password=password,
        #     has_recovery_email=recovery_email_page_popped_up,
        #     recovery_email=temp_email,
        #     has_recovery_phone=has_recovery_phone,
        #     recovery_phone_number=recovery_phone_number,
        #     joined_microsoft_premium=joined_microsoft_premium,
        # )
        # _check_shutdown_requested()
        # status, error = change_acc_pass_sb(driver, new_profile_data)
        # _check_shutdown_requested()
        # if status:
        #     print(f"{email_address}: Password changed successfully. New pass: {error}")
        #     update_accounts_data(email=email_address, password=error)
        #     new_profile_data["pass"] = error
        # else:
        #     print(f"{email_address}: Error changing password: {error}")
        #     # new_profile_logger(
        #     email_address,
        #     "FAIL",
        #     f"Error changing password: {error}",
        # )
        # return False, f"Error changing password: {error}"
        # retriess = 0
        # status = False
        # while retriess < 3:
        #     status = cancel_subscription_m365(driver, new_profile_data)
        #     if not status:
        #         print(f"{email_address}: Subscription not cancelled. retrying...")
        #         retriess += 1
        #     else:
        #         break
        # if not status:
        #     print(f"{email_address}: Subscription not cancelled. ")
        #     new_profile_logger(
        #         email_address,
        #         "FAIL",
        #         "Error cancelling subscription",
        #     )
        #     return False, "Error cancelling subscription"
        # # else:
        # #     print(f"{email_address}: Successfully cancelled subscription")
        # print(f"{email_address}: Successfully cancelled subscription")

        print(
            f"{email_address}: Leaving group and Successfully cancelling subscription"
        )
        status, error = leave_subscription_hotmail_resetup_family(
            driver, new_profile_data=new_profile_data
        )
        if not status:
            print(f"{email_address}: Subscription NOT cancelled. {error}")
            new_profile_logger(
                email_address,
                "FAIL",
                f"Error cancelling subscription: {error}",
            )
            return False, f"Error cancelling subscription: {error}"
        else:
            print(f"{email_address}: Successfully cancelled subscription")

        print(f"{email_address}: Joining microsoft premium")
        driver.refresh()
        _check_shutdown_requested()
        join_status = join_family_acc_sb(driver, new_profile_data)
        if join_status is True:
            joined_microsoft_premium = "YES"
            premium_logger(email_address, password, temp_email)
            update_accounts_data(
                email=email_address,
                joined_microsoft_premium=joined_microsoft_premium,
                join_time_microsoft_premium=datetime.now(),
            )
            print(f"{email_address}: Successfully joined microsoft premium")
            print(f"{email_address}: Finalising")
            new_profile_logger(
                email_address,
                "SUCCESS",
                "Login successfull",
            )
            return True, driver
        elif join_status == "NO_LINK":
            print(
                f"{email_address}: No family links available. Returning to signal wait."
            )
            return False, "NO_LINK"
        else:
            print(f"{email_address}: Unable to join microsoft premium after 3 retries.")
            new_profile_logger(
                email_address,
                "FAIL",
                "Unable to join microsoft premium after 3 retries",
            )
            return False, "Unable to join microsoft premium after 3 retries"

        # print(f"{email_address}: Setting up SMTP")
        # _check_shutdown_requested()
        # driver.refresh()
        # status, error = smtp_process_sb(driver, new_profile_data)
        status, error = True, "NONE"
        if status:
            print(f"{email_address}: Finalising")
            new_profile_logger(
                email_address,
                "SUCCESS",
                "Login successfull",
            )
            # update_accounts_data(email=email_address, save_smtp="YES")
            # print(f"{email_address}: Successfully set up SMTP")
            return True, driver
        else:
            print(f"{email_address}: Error setting up SMTP: {error}")
            # new_profile_logger(
            #     email_address,
            #     "FAIL",
            #     f"Error setting up SMTP: {error}",
            # )
            failed_smtp(email_address, password, temp_email)
            return False, f"Error setting up SMTP: {error}"
    except Exception as E:
        try:
            print(f"{email_address}: Exception occurred: {E}")
            return False, f"EXCEPTION_ERROR: {E}"
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            # time.sleep(60)
            driver.quit()
            processed_email(new_profile_data_original)
            pass
        except:
            pass
        print("\n--------------------------------------\n")


@_run_lifecycle
def run_renew(country="poland"):
    """
    Creates threads and signs in simultaneously
    """
    global PREFERRED_SMS_COUNTRY, SHUTDOWN_REQUESTED, PAUSE_REQUESTED, BOT_TYPE
    BOT_TYPE = "renewbot"
    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
    else:
        PREFERRED_SMS_COUNTRY = "poland"
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()

    print(
        f"Starting Resetupbot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        if SHUTDOWN_REQUESTED:
            return True

        status, new_profile_data = get_new_profile_data3()

        if status:
            if SHUTDOWN_REQUESTED:
                return True
            try:
                _check_shutdown_requested()
                _, initialize_result = renew_family_hotmail(new_profile_data)
                if initialize_result == "NO_LINK":
                    current_action = "No more links, waiting for signal"
                    print(current_action)
                    keep_alive(current_action=current_action)
                    return "NO_LINKS"
                elif initialize_result == "ACCOUNT_LOCKED":
                    locked_acc_sb(new_profile_data)

                # if _:
                #     new_profile_logger(
                #         new_profile_data.get("email"),
                #         "SUCCESS",
                #         "PROCESSED SUCCESSFULLY",
                #     )
                # else:
                #     new_profile_logger(
                #         new_profile_data.get("email"), "FAIL", initialize_result
                #     )

            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True
