import time
import platform
from datetime import timedelta, datetime, timezone
import os
import sys
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.wait import WebDriverWait
from selenium.webdriver.common.action_chains import ActionChains

from selenium.webdriver.support import expected_conditions as EC

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from utils.server_ip_helper import get_server_ip

from seleniumbase import Driver, sb_cdp
import pandas as pd
import requests
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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
# Number of parallel threads participating in barriers (must match ThreadPoolExecutor max_workers)
CONCURRENT_WINDOWS = 1
# Barrier for waiting after initialize across the parallel threads
initialize_barrier = threading.Barrier(CONCURRENT_WINDOWS)
# Barrier used inside get__premium at the 'clicking save button' point
save_click_barrier = threading.Barrier(CONCURRENT_WINDOWS)
# Optional barrier if threads should synchronize at start of get__premium
get_premium_start_barrier = threading.Barrier(CONCURRENT_WINDOWS)

THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def get_db_connection():
    retries = 0
    while retries <= 5:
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
            print(
                f"Database connection failed (attempt {retries + 1}/5): {exc}. Retrying connection in 5 seconds..."
            )
            time.sleep(5)
        retries += 1

    print(f"Unable to connect to database after {retries} attempts.")
    return None


def execute_db_action(action, retries=5, delay=5):
    attempt = 1
    while attempt <= retries:
        try:
            return action()
        except Exception as exc:
            if attempt == retries:
                raise
            print(
                f"Database action failed (attempt {attempt}/{retries}): {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1


def get_new_profile_data_from_history(retries=3, delay=5):
    """Fetch a new profile from history and claim it for the current server IP.

    If a record is already processing for this IP, refresh its processing timestamp
    and return it. Otherwise claim a new record whose state is not processing or
    processed.
    """
    attempt = 1
    while attempt <= retries:
        try:
            conn = None
            try:
                conn = get_db_connection()
                if conn is None:
                    raise Exception("Unable to connect to the database.")

                cursor = conn.cursor(dictionary=True)
                now = datetime.now()

                cursor.execute(
                    "SELECT link_id, email, pass, recovery, link "
                    "FROM familybot_extracted_family_links_history "
                    "WHERE processing_server_ip = %s AND status = 'processing' AND LOWER(country) = %s "
                    "AND link IN (SELECT link FROM link_stats WHERE times_used >= 5) "
                    "ORDER BY processing_date_time DESC LIMIT 1",
                    (SERVER_IP, PREFERRED_SMS_COUNTRY.lower()),
                )
                row = cursor.fetchone()

                if row:
                    cursor.execute(
                        "UPDATE familybot_extracted_family_links_history "
                        "SET processing_date_time = %s, processing_server_ip = %s "
                        "WHERE link_id = %s",
                        (now, SERVER_IP, row["link_id"]),
                    )
                    conn.commit()
                    return True, {
                        "email": row["email"],
                        "pass": row["pass"],
                        "recovery": row["recovery"],
                        "link": row["link"],
                    }

                cursor.execute(
                    "SELECT link_id FROM familybot_extracted_family_links_history "
                    "WHERE status IS NULL AND LOWER(country) = %s "
                    "AND link IN (SELECT link FROM link_stats WHERE times_used >= 5) "
                    "ORDER BY date_time ASC LIMIT 1",
                    (PREFERRED_SMS_COUNTRY.lower(),),
                )
                row = cursor.fetchone()
                if not row:
                    return False, None

                link_id = row["link_id"]
                cursor.execute(
                    "UPDATE familybot_extracted_family_links_history "
                    "SET status = 'processing', processing_server_ip = %s, processing_date_time = %s "
                    "WHERE link_id = %s",
                    (SERVER_IP, now, link_id),
                )
                conn.commit()

                cursor.execute(
                    "SELECT email, pass, recovery, link "
                    "FROM familybot_extracted_family_links_history "
                    "WHERE link_id = %s",
                    (link_id,),
                )
                row = cursor.fetchone()
                if not row:
                    return False, None

                return True, {
                    "email": row["email"],
                    "pass": row["pass"],
                    "recovery": row["recovery"],
                    "link": row["link"],
                }
            finally:
                if conn is not None:
                    conn.close()
        except Exception as exc:
            if attempt == retries:
                return False, None
            print(
                f"Error reading new profile from history (attempt {attempt}/{retries}): {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1


def load_familybot_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")

    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("familybot", {})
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


FAMILYBOT_SETTINGS = load_familybot_settings()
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
    CHANGE_COUNTRY = PREFERRED_SMS_COUNTRY.lower()
    if not CHANGE_COUNTRY:
        CHANGE_COUNTRY = "sweden"

    if CHANGE_COUNTRY == "poland2":
        CHANGE_COUNTRY = "poland"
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


CREDIT_CARD_INTERVAL_HRS = 24

# PROXY_LIST = [f"{i.strip().split(':')[2]}:{i.strip().split(':')[3]}@{i.strip().split(':')[0]}:{i.strip().split(':')[1]}" for i in open(os.path.join(THE_BASE_DIR, "../utils/proxy_list.txt"), "r", encoding="utf-8").read().splitlines() if i.strip()]

BOT_TYPE = "familybot"
VPN_CONNECTION_STATUS = "none"
# CONCURRENT_WINDOWS = 2
VPN_CONNECTION_WATCHDOG = None
VPN_CONNECTION_WATCHDOG_STOP = threading.Event()
SHUTDOWN_REQUESTED = False
PAUSE_REQUESTED = False
SHUTDOWN_WATCHER_STARTED = False
SHUTDOWN_WATCHER_STOP = threading.Event()
SHUTDOWN_WATCHER_THREAD = None
AUTO_PAUSE_INTERVAL_SECONDS = 60 * 60
AUTO_PAUSE_STOP = threading.Event()
AUTO_PAUSE_THREAD = None
ACTIVE_DRIVERS = weakref.WeakSet()
VALID_EMAILS = []


def _track_driver(driver):
    with lock:
        ACTIVE_DRIVERS.add(driver)
    return driver


def _reset_runtime_state():
    global SHUTDOWN_REQUESTED, PAUSE_REQUESTED
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG
    global SHUTDOWN_WATCHER_STARTED, SHUTDOWN_WATCHER_THREAD
    global AUTO_PAUSE_THREAD

    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    VPN_CONNECTION_STATUS = "none"
    VPN_CONNECTION_WATCHDOG_STOP.set()
    SHUTDOWN_WATCHER_STOP.set()
    AUTO_PAUSE_STOP.set()

    old_watcher = SHUTDOWN_WATCHER_THREAD
    if old_watcher is not None and old_watcher.is_alive():
        old_watcher.join(timeout=2)
    old_auto_pause = AUTO_PAUSE_THREAD
    if old_auto_pause is not None and old_auto_pause.is_alive():
        old_auto_pause.join(timeout=2)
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
    AUTO_PAUSE_THREAD = None
    SHUTDOWN_WATCHER_STARTED = False
    VPN_CONNECTION_WATCHDOG_STOP.clear()
    SHUTDOWN_WATCHER_STOP.clear()
    AUTO_PAUSE_STOP.clear()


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
    paused_at = datetime.now().astimezone().strftime("%H:%M:%S")
    while PAUSE_REQUESTED and not SHUTDOWN_REQUESTED:
        SHUTDOWN_WATCHER_STOP.wait(random.uniform(20, 30))
        keep_alive(current_action=f"paused {paused_at}")
    if SHUTDOWN_REQUESTED:
        print("shutdown initiated!")
        raise InterruptedError("shutdown initiated")
    print("resume initiated!")


def _signal_applies_to_country(action, country, source):
    if source != "card_control" or action not in {"pause", "shutdown", "shutdown_all"}:
        return True
    return str(country or "").strip().lower() == PREFERRED_SMS_COUNTRY.lower()


def _shutdown_signal_active():
    try:
        status, action, country, source = get_signal_from_db(include_source=True)
        action = str(action or "").strip().lower()
        return (
            status
            and _signal_applies_to_country(action, country, source)
            and action
            in {
                "shutdown",
                "shutdown_all",
            }
        )
    except Exception:
        return False


def _shutdown_watcher():
    global SHUTDOWN_REQUESTED, PAUSE_REQUESTED
    while not SHUTDOWN_REQUESTED:
        if SHUTDOWN_WATCHER_STOP.wait(random.uniform(20, 30)):
            return
        try:
            status, action, country, source = get_signal_from_db(include_source=True)
            action = str(action or "").strip().lower()
            if not status or not _signal_applies_to_country(action, country, source):
                continue
            if action == "restart" and request_pc_restart():
                SHUTDOWN_REQUESTED = True
                print("Familybot restart signal received; launching restart script.")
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

        if SHUTDOWN_REQUESTED:
            SHUTDOWN_REQUESTED = True
            print("shutdown initiated!")
            return


def _start_shutdown_watcher():
    global SHUTDOWN_WATCHER_STARTED, SHUTDOWN_WATCHER_THREAD
    if SHUTDOWN_WATCHER_THREAD is None or not SHUTDOWN_WATCHER_THREAD.is_alive():
        SHUTDOWN_WATCHER_STOP.clear()
        SHUTDOWN_WATCHER_STARTED = True
        SHUTDOWN_WATCHER_THREAD = threading.Thread(
            target=_shutdown_watcher,
            name="familybot-signal-watcher",
            daemon=True,
        )
        SHUTDOWN_WATCHER_THREAD.start()


def _auto_pause_timer():
    global PAUSE_REQUESTED
    while not AUTO_PAUSE_STOP.is_set() and not SHUTDOWN_REQUESTED:
        countdown_started = time.monotonic()
        while not PAUSE_REQUESTED and not SHUTDOWN_REQUESTED:
            remaining = AUTO_PAUSE_INTERVAL_SECONDS - (
                time.monotonic() - countdown_started
            )
            if remaining <= 0:
                PAUSE_REQUESTED = True
                break
            if AUTO_PAUSE_STOP.wait(min(remaining, 1)):
                return

        while PAUSE_REQUESTED and not SHUTDOWN_REQUESTED:
            if AUTO_PAUSE_STOP.wait(1):
                return


def _start_auto_pause_timer():
    global AUTO_PAUSE_THREAD
    if AUTO_PAUSE_THREAD is None or not AUTO_PAUSE_THREAD.is_alive():
        AUTO_PAUSE_STOP.clear()
        AUTO_PAUSE_THREAD = threading.Thread(
            target=_auto_pause_timer,
            name="familybot-auto-pause-timer",
            daemon=True,
        )
        AUTO_PAUSE_THREAD.start()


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

    deadline = time.time() + (10 * 60)
    while time.time() < deadline:
        if VPN_CONNECTION_WATCHDOG_STOP.is_set():
            VPN_CONNECTION_WATCHDOG = None
            return
        if VPN_CONNECTION_STATUS == "connected":
            VPN_CONNECTION_WATCHDOG = None
            return
        time.sleep(1)

    if VPN_CONNECTION_STATUS == "connecting":
        _send_telegram_message()
        VPN_CONNECTION_STATUS = "none"

    VPN_CONNECTION_WATCHDOG = None
    VPN_CONNECTION_WATCHDOG_STOP.clear()


CLIENT_ID = get_setting("CLIENT_ID")
AUTHORITY = "https://login.microsoftonline.com/common"
SCOPES = ["https://graph.microsoft.com/.default"]
CACHE_PATH = os.path.abspath(get_setting("CACHE_PATH") or "")
os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)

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


def clear_inbox(email_token):
    try:
        ok, messages = fetch_messages(email_token)
        for message in messages:
            message_id = message.get("id")
            delete_message(message_id)
    except:
        return False


def wait_for_code(email_token, timeout=360, poll_interval=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            message_id = None
            _check_shutdown_requested()
            ok, messages = fetch_messages(email_token)
            last_message = messages[-1]
            message_id = last_message.get("id")

            try:
                plain = re.sub(r"<[^>]+>", " ", last_message.get("content"))
                match = re.search(r"\s*(\d{6})", plain)
                if match:
                    try:
                        # if message_id:
                        #     delete_message(message_id)
                        return True, match.group(1)
                    except:
                        pass
            except:
                pass
            if message_id:
                delete_message(message_id)

            time.sleep(poll_interval)
        except:
            try:
                _check_shutdown_requested()
            except:
                return False, ""
            pass
    return False, ""


THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
utils_dir = os.path.normpath(os.path.join(THE_BASE_DIR, "../utils"))


def keep_alive(retries=5, delay=3, current_action=None):
    """Update the family/hotmail server heartbeat row in the database."""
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
                if not current_action:
                    current_action = (
                        "Running family extractor"
                        if BOT_TYPE == "family_link_extractor"
                        else f"running familybot: {PREFERRED_SMS_COUNTRY}"
                    )

                if existing_row:
                    cursor.execute(
                        "UPDATE server_status_family_and_hotmail SET last_uptime = %s, current_action = %s WHERE server_ip = %s",
                        (
                            now_utc,
                            current_action
                            or f"running familybot: {PREFERRED_SMS_COUNTRY}",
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
                            or f"running familybot: {PREFERRED_SMS_COUNTRY}",
                        ),
                    )

                conn.commit()
                # print(
                #     f"keep_alive updated for server_status_family_and_hotmail at {now_utc}"
                # )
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


def connect_new_random():
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG, VPN_CONNECTION_WATCHDOG_STOP

    try:
        vpn_country = PREFERRED_SMS_COUNTRY.lower()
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
        time.sleep(5)
        keep_alive()
        VPN_CONNECTION_STATUS = "connected"
        VPN_CONNECTION_WATCHDOG_STOP.set()
        return True
    except:
        VPN_CONNECTION_STATUS = "none"
        VPN_CONNECTION_WATCHDOG_STOP.set()
        return False


def connect_specific(vpn_country):
    global VPN_CONNECTION_STATUS, VPN_CONNECTION_WATCHDOG, VPN_CONNECTION_WATCHDOG_STOP

    try:
        if vpn_country == "poland2" or vpn_country == "":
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
        time.sleep(5)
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


def get_proxy():
    connection = get_db_connection()
    if connection is None:
        return None

    cursor = None
    try:
        connection.start_transaction()
        cursor = connection.cursor()
        cursor.execute(
            "SELECT proxy_str FROM familybot_proxy_processing_proxy "
            "WHERE server_ip = %s AND bot_type = %s "
            "ORDER BY proxy_ip ASC LIMIT 1 FOR UPDATE",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row is not None:
            connection.commit()
            return row[0]

        cursor.execute(
            "SELECT proxy_ip, proxy_str FROM familybot_proxy_available_proxy "
            "WHERE proxy_str IS NOT NULL ORDER BY proxy_ip ASC LIMIT 1 "
            "FOR UPDATE SKIP LOCKED"
        )
        row = cursor.fetchone()
        if row is None:
            connection.commit()
            return None

        proxy_ip, proxy_str = row
        cursor.execute(
            "INSERT INTO familybot_proxy_processing_proxy (bot_type, date_time, server_ip, proxy_str) "
            "VALUES (%s, %s, %s, %s)",
            (BOT_TYPE, datetime.now(timezone.utc), SERVER_IP, proxy_str),
        )
        cursor.execute(
            "DELETE FROM familybot_proxy_available_proxy WHERE proxy_ip = %s",
            (proxy_ip,),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Failed to claim proxy row {proxy_ip}")

        connection.commit()
        return proxy_str
    except Exception:
        connection.rollback()
        raise
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def mark_proxy_as_used():
    connection = get_db_connection()
    if connection is None:
        return False

    cursor = None
    try:
        connection.start_transaction()
        cursor = connection.cursor()
        cursor.execute(
            "SELECT proxy_ip, proxy_str FROM familybot_proxy_processing_proxy "
            "WHERE server_ip = %s AND bot_type = %s "
            "ORDER BY proxy_ip ASC LIMIT 1 FOR UPDATE",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row is None:
            connection.commit()
            return False

        proxy_ip, proxy_str = row
        cursor.execute(
            "INSERT INTO familybot_proxy_used_proxy (bot_type, date_time, server_ip, proxy_str) "
            "VALUES (%s, %s, %s, %s)",
            (BOT_TYPE, datetime.now(timezone.utc), SERVER_IP, proxy_str),
        )
        cursor.execute(
            "DELETE FROM familybot_proxy_processing_proxy "
            "WHERE proxy_ip = %s AND server_ip = %s AND bot_type = %s",
            (proxy_ip, SERVER_IP, BOT_TYPE),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Failed to finish processing proxy row {proxy_ip}")

        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def initialize_new_profile_driver():
    try:
        # Driver startup can be slow; only protect the shared registry update.
        # proxy = get_proxy()

        user_data_dir = "NONE"
        proxy = "NONE"

        if SAVE_COOKIES:
            driver = Driver(
                uc=True,
                # browser="firefox",
                # proxy=proxy,
                binary_location=chrome_location,
                extension_dir=extension_dir,
                locale_code="en",
            )
        else:
            driver = Driver(
                uc=True,
                # browser="firefox",
                # proxy=proxy,
                binary_location=chrome_location,
                extension_dir=extension_dir,
                locale_code="en",
            )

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
        return False, f"Driver_init_error: {E}", None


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


def click_looks_good_button(driver, wait_time=5):
    """
    Clicks the next button
    """
    try:
        NEXT_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'input[id="iLooksGood"]')

        next_button = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )

        next_button.click()
        return True
    except:
        return False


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


def click_password_next_button(driver):
    """
            sync_pc_time()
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


def click_share_dropdown_button(driver):
    """
    Clicks the dropdown button on share
    """
    try:
        NEXT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id$="sharing-drawer"] span[role="button"]',
        )

        next_button = WebDriverWait(driver, wait_time * 2).until(
            EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
        )
        # print("Share dropdown button found")

        # scroll to view
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});", next_button
        )

        if next_button.get_attribute("aria-expanded") != "true":
            # print("Clicking share dropdown button")
            next_button.click()

        return True
    except:
        try:
            NEXT_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'div[id="microsoft365-sharing-drawer"] span[class="ChevronDownMed"]',
            )

            next_button = WebDriverWait(driver, wait_time / 2).until(
                EC.visibility_of_element_located(NEXT_BUTTON_ELEMENT)
            )

            # scroll to view
            driver.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", next_button
            )

            if next_button.get_attribute("aria-expanded") != "true":
                # print("Clicking share dropdown button")
                next_button.click()

            return True
        except Exception as E:
            return False


def click_start_sharing_button(driver):
    """
    Clicks the start sharing button
    """
    try:
        print("Clicking start sharing button for all members")
        START_SHARING_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Start sharing Microsoft 365 Family"]',
        )

        GOT_IT_BTN = (By.CSS_SELECTOR, 'button[aria-label="Got it"]')
        CANCEL_BTN = (By.CSS_SELECTOR, 'button[data-bi-id*="error"]')
        try:
            total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
            )

        except:
            try:
                START_SHARING_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[aria-label="Start sharing Microsoft 365 Premium"]',
                )

                total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                )

            except:
                print("No members found that need start sharing")
                return True
        total_start_sharing_buttons = (
            [i for i in total_start_sharing_buttons[:5]]
            if len(total_start_sharing_buttons) > 5
            else total_start_sharing_buttons
        )
        print(
            f"Found {len(total_start_sharing_buttons)} members that need start sharing"
        )
        for i in range(len(total_start_sharing_buttons)):
            try:
                start_sharing_buttons = WebDriverWait(driver, wait_time * 2).until(
                    EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                )
                time.sleep(1)
                element = start_sharing_buttons[0]

                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});", element
                )

                time.sleep(1.5)

                element.click()
                time.sleep(1)
                try:
                    got_it_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(GOT_IT_BTN)
                    )
                    time.sleep(2)
                    got_it_button.click()
                    time.sleep(3)
                except:
                    cancel_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(CANCEL_BTN)
                    )
                    time.sleep(2)
                    cancel_button.click()
                    time.sleep(2)
                    # driver.refresh()
                    click_share_dropdown_button(driver)
                    time.sleep(2)

                    start_sharing_buttons = WebDriverWait(driver, wait_time * 2).until(
                        EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                    )
                    time.sleep(1)
                    element = start_sharing_buttons[0]

                    driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'});", element
                    )

                    time.sleep(1.5)

                    element.click()
                    time.sleep(1)

                    got_it_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(GOT_IT_BTN)
                    )
                    time.sleep(2)
                    got_it_button.click()
                    time.sleep(3)

            except:
                print(
                    "Error clicking close button, refreshing instead and trying again"
                )
                driver.refresh()
                time.sleep(3)
                click_share_dropdown_button(driver)
                pass

        return True
    except:
        return False


def click_stop_sharing_button(driver, new_profile_data):
    """
    Clicks the stop sharing button
    """
    try:
        email_address = new_profile_data.get("email_address")
        print(f"{email_address} : Clicking stop sharing button for all members")
        START_SHARING_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[data-bi-id="family-stop-sharing"]',
        )

        GOT_IT_BTN = (By.CSS_SELECTOR, 'button[aria-label="Got it"]')
        STOP_SHARING_2 = (By.CSS_SELECTOR, 'button[data-bi-id="stop-sharing"]')
        CANCEL_BTN = (By.CSS_SELECTOR, 'button[data-bi-id*="error"]')
        try:
            total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
            )

        except:
            try:
                START_SHARING_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[aria-label="Start sharing Microsoft 365 Premium"]',
                )

                total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                )

            except:
                print("No members found that need start sharing")
                return True
        total_start_sharing_buttons = (
            [i for i in total_start_sharing_buttons[:5]]
            if len(total_start_sharing_buttons) > 5
            else total_start_sharing_buttons
        )
        print(
            f"Found {len(total_start_sharing_buttons)} members that need start sharing"
        )
        for i in range(len(total_start_sharing_buttons)):
            try:
                start_sharing_buttons = WebDriverWait(driver, wait_time * 2).until(
                    EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                )
                time.sleep(1)
                element = start_sharing_buttons[0]

                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});", element
                )

                time.sleep(1.5)

                element.click()
                time.sleep(1)
                try:
                    got_it_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(STOP_SHARING_2)
                    )
                    time.sleep(2)
                    got_it_button.click()
                    time.sleep(3)
                except:
                    cancel_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(CANCEL_BTN)
                    )
                    time.sleep(2)
                    cancel_button.click()
                    time.sleep(2)
                    # driver.refresh()
                    click_share_dropdown_button(driver)
                    time.sleep(2)

                    start_sharing_buttons = WebDriverWait(driver, wait_time * 2).until(
                        EC.visibility_of_all_elements_located(START_SHARING_BTN_ELEMENT)
                    )
                    time.sleep(1)
                    element = start_sharing_buttons[0]

                    driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'});", element
                    )

                    time.sleep(1.5)

                    element.click()
                    time.sleep(1)

                    got_it_button = WebDriverWait(driver, wait_time * 2).until(
                        EC.element_to_be_clickable(GOT_IT_BTN)
                    )
                    time.sleep(2)
                    got_it_button.click()
                    time.sleep(3)

            except:
                print(
                    f"{email_address} : Error clicking close button, refreshing instead and trying again"
                )
                driver.refresh()
                time.sleep(3)
                click_share_dropdown_button(driver)
                pass

        return True
    except:
        return False


def get_email_name_pair(driver):
    """
    Clicks the start sharing button
    """
    try:
        SHARED_DIV = (By.CSS_SELECTOR, 'div[tabindex="-1"]')
        ROWS_DIV = (
            By.CSS_SELECTOR,
            'div[data-automationid="ListCell"][class="ms-List-cell"][role="presentation"]',
        )
        total_shared_div_elements = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(SHARED_DIV)
        )

        subscription_management_element_sibling = total_shared_div_elements[
            [
                "manage microsoft family members and safety" in i.text.lower()
                for i in total_shared_div_elements
            ].index(True)
        ]
        subscription_management_element = (
            subscription_management_element_sibling.find_element(
                By.XPATH, "following-sibling::div[1]"
            )
        )

        names = [
            {"name": i.text.split("\n")[1], "email": i.text.split("\n")[2]}
            for i in subscription_management_element.find_elements(*ROWS_DIV)
        ]

        return names
    except:
        return []


def emails_in_family_sub(driver):
    """
    Removes members from the family page
    """
    try:
        driver.get("https://account.microsoft.com/family/home/settings")

        OPTION_ELEMET = By.CSS_SELECTOR, 'div[data-bi-id="family-group-list-item"]'

        try:
            total_start_sharing_buttons = WebDriverWait(driver, wait_time * 3).until(
                EC.visibility_of_all_elements_located(OPTION_ELEMET)
            )
            time.sleep(2)

            emails = [i.text.split("\n")[3] for i in total_start_sharing_buttons]

            return True, "Members found that need start sharing", emails

        except Exception as e:
            return False, f"Exception1 occurred: {str(e)}", []
    except Exception as e:
        return False, f"Exception occurred: {str(e)}", []


def remove_from_family_page_pro(driver, remove_email):
    """
    Removes members from the family page
    """
    try:
        driver.get("https://account.microsoft.com/family/home/settings")

        OPTION_ELEMET = By.CSS_SELECTOR, 'div[data-bi-id="family-group-list-item"]'
        REMOVE_BTN = (
            By.CSS_SELECTOR,
            'button[data-bi-id="member-remove"]',
        )
        CONFIM_REMOVE = By.CSS_SELECTOR, 'button[data-bi-id="remove-member-submit"]'
        REMOVE_DIALOG = By.CSS_SELECTOR, 'div[id*="ModalFocusTrapZone"]'

        try:
            total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(OPTION_ELEMET)
            )

            btn_element = total_start_sharing_buttons[
                [
                    i.text.split("\n")[3].lower() == remove_email.lower()
                    for i in total_start_sharing_buttons
                ].index(True)
            ]

            btn_element.click()

        except Exception as e:
            return False, f"Error clicking member section element: {str(e)}"

        try:
            remove_from_family_button = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(REMOVE_BTN)
            )
            time.sleep(1)
            remove_from_family_button.click()
            time.sleep(2)

            confirm_remove_button = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CONFIM_REMOVE)
            )
            time.sleep(1.5)
            confirm_remove_button.click()
            time.sleep(1.5)

            retries = 0
            while retries < 5:
                try:
                    remove_dialog = WebDriverWait(driver, 3).until(
                        EC.visibility_of_element_located(REMOVE_DIALOG)
                    )
                    time.sleep(1)
                    if remove_dialog.is_displayed():
                        time.sleep(2)

                    else:
                        break
                except:
                    break
                retries += 1

        except Exception as e:
            return False, f"Error clicking remove button for email: {str(e)}"

        return True, "Member removed successfully"
    except Exception as e:
        return False, f"Exception occurred: {str(e)}"


def handle_remove(driver, new_profile_data):
    try:
        global VALID_EMAILS
        retries = 0
        while retries < 5:
            _check_shutdown_requested()
            status, err, emails = emails_in_family_sub(driver)
            if status:
                print(
                    f"{new_profile_data.get('email')} : Found {len(emails)} emails in family sub"
                )

                break
            else:
                print(
                    f"{new_profile_data.get('email')} : Error getting emails in family sub: {err}. Retrying..."
                )
            retries += 1

        emails_to_remove = [
            email
            for email in emails
            if email.lower()
            not in VALID_EMAILS + [new_profile_data.get("email").lower()]
        ]

        print(
            f"Found {len(emails_to_remove)} unsuccessfull family members that can be removed. Removing..."
        )

        successfully_removed_emails = []
        for email_to_remove in emails_to_remove:
            retries = 0
            while retries < 3:
                _check_shutdown_requested()
                status, error = remove_from_family_page_pro(driver, email_to_remove)
                if status:
                    print(
                        f"{new_profile_data.get('email')} : Successfully removed {email_to_remove} from family page"
                    )
                    successfully_removed_emails.append(email_to_remove)
                    break
                else:
                    print(
                        f"{new_profile_data.get('email')} : Error removing {email_to_remove} from family page: {error}. Retrying..."
                    )
        return True, successfully_removed_emails

    except Exception as e:
        print(
            f"{new_profile_data.get('email')} : Exception occurred while removing members: {str(e)}"
        )
        return False, 0


def remove_from_family_page(driver, new_profile_data):
    """
    Removes members from the family page
    """
    try:
        email_address = new_profile_data.get("email")
        print(f"{email_address} : Removing members from family page")
        driver.get("https://account.microsoft.com/family/home")
        OPTION_ELEMET = By.CSS_SELECTOR, 'button[data-bi-id="other-member-menu-button"]'
        REMOVE_BTN = (
            By.CSS_SELECTOR,
            'button[aria-label="Remove from family group"]',
        )
        CONFIM_REMOVE = By.CSS_SELECTOR, 'button[data-bi-id="remove-member-submit"]'
        REMOVE_DIALOG = By.CSS_SELECTOR, 'div[id*="ModalFocusTrapZone"]'

        try:
            total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(OPTION_ELEMET)
            )

        except:
            try:
                total_start_sharing_buttons = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_all_elements_located(OPTION_ELEMET)
                )

            except:
                print(f"{email_address} : No members found that need start sharing")
                return True
        total_members_buttons = (
            [i for i in total_start_sharing_buttons[:5]]
            if len(total_start_sharing_buttons) > 5
            else total_start_sharing_buttons
        )
        print(f"{email_address} : Found members that need removal")
        time.sleep(13)
        for i in range(len(total_members_buttons) + 3):
            try:
                try:
                    all_options_buttons = WebDriverWait(driver, wait_time).until(
                        EC.visibility_of_all_elements_located(OPTION_ELEMET)
                    )

                except:
                    break

                time.sleep(1)
                element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(OPTION_ELEMET)
                )

                time.sleep(1)
                element.click()
                time.sleep(2)
                try:
                    remove_from_family_button = WebDriverWait(driver, wait_time).until(
                        EC.element_to_be_clickable(REMOVE_BTN)
                    )
                    time.sleep(1)
                    remove_from_family_button.click()
                    time.sleep(2)
                except:
                    pass

                confirm_remove_button = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(CONFIM_REMOVE)
                )
                time.sleep(1.5)
                confirm_remove_button.click()
                time.sleep(1.5)

                retries = 0
                while retries < 5:
                    try:
                        remove_dialog = WebDriverWait(driver, 3).until(
                            EC.visibility_of_element_located(REMOVE_DIALOG)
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
                driver.refresh()
                time.sleep(15)
                pass

        return True
    except:
        return False


def is_your_account_has_been_locked_page(driver):
    """
    Checks if the page is YOUR ACCOUNT HAS BEEN LOCKED
    """
    try:
        TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[role="heading"]')

        title_element = WebDriverWait(driver, wait_time).until(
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
        country_ = PREFERRED_SMS_COUNTRY.lower()
        if country_ == "poland2":
            country_ = "poland"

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
        c_val = country_value_dict.get(vpn_country.lower())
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

        error_element = WebDriverWait(driver, wait_time / 2).until(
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
    selectors = (
        (By.CSS_SELECTOR, 'select[id="iProofOptions"]'),
        (By.CSS_SELECTOR, 'input[type="email"]'),
        (By.CSS_SELECTOR, 'input[type="text"]'),
    )

    for _ in range(5):
        for index, selector in enumerate(selectors):
            try:
                options_element = WebDriverWait(driver, 1).until(
                    EC.visibility_of_element_located(selector)
                )
            except:
                continue

            if index == 0:
                Select(options_element).select_by_value("Email")
            return True

        time.sleep(2)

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
        wait_time = 10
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
        """
        Enters the code
        """
        INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[id="codeEntry-0"]')

        input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(INPUT_ELEMENT)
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


def cancel_setup_passkey(driver):
    """
    Cancels passkey setup if poppup pops up
    """
    try:
        retries = 0
        while retries < 5:
            try:
                TITLE_ELEMENT = (By.CSS_SELECTOR, 'div[id="title"]')
                CANCEL_BTN_ELEMENT = (By.CSS_SELECTOR, 'input[value="Cancel"]')

                title_element = WebDriverWait(driver, 0.1).until(
                    EC.visibility_of_element_located(TITLE_ELEMENT)
                )
                if "setting up your passkey" in title_element.text.lower():
                    cancel_btn_element = WebDriverWait(driver, 0.2).until(
                        EC.visibility_of_element_located(CANCEL_BTN_ELEMENT)
                    )

                    try:
                        WebDriverWait(driver, wait_time / 2).until(
                            EC.alert_is_present()
                        )
                        print("Cancelled alert")
                        # cancel_btn_element.click()
                    except:
                        # cancel_btn_element.click()
                        pass
                    try:
                        cancel_btn_element.click()
                        print("Cancelled alert")

                    except:
                        pass

                    CANCEL_BTN_ELEMENT = (
                        By.CSS_SELECTOR,
                        'button[data-testid="secondaryButton"]',
                    )
                    time.sleep(3)
                    cancel_btn_element = WebDriverWait(driver, 0.2).until(
                        EC.visibility_of_element_located(CANCEL_BTN_ELEMENT)
                    )
                    cancel_btn_element.click()

                    return True
            except:
                pass
            retries += 1
            time.sleep(1)

        return False
    except:
        return False


def click_next_if_a_quick_note_page(driver):
    """
    Clicks the stay signed in button after login
    """
    try:
        HEADER_ELEMENT = (By.CSS_SELECTOR, 'span[role="heading"]')

        header_element = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(HEADER_ELEMENT)
        )
        time.sleep(2)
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


def get_family_link(driver):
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
    stats = {}
    file_path = "output_data/link_stats.txt"

    # Read existing data
    try:
        with open(file_path, "r") as f:
            for line in f:
                if ":" in line:
                    lnk, count = line.strip().rsplit(":", 1)
                    stats[lnk] = int(count)
    except FileNotFoundError:
        pass  # file will be created if it doesn't exist

    # Update count
    if link in stats:
        stats[link] += 1
    else:
        stats[link] = 1

    # Write back
    with open(file_path, "w") as f:
        for lnk, count in stats.items():
            f.write(f"{lnk}:{count}\n")


def not_working_links(link):
    try:
        with open("input_data/expired_family_links.txt", "a", encoding="utf-8") as file:
            file.write(link + "\n")
        with open("input_data/family_link.txt", "r", encoding="utf-8") as file:
            lines = file.readlines()

        cleaned_lines = [line for line in lines if line.strip() != link.strip()]

        with open("input_data/family_link.txt", "w", encoding="utf-8") as file:
            file.writelines(cleaned_lines)

    except:
        pass


def successfully_worked_links(link):
    try:
        with open(
            "input_data/used_5_times_family_links.txt", "a", encoding="utf-8"
        ) as file:
            file.write(link + "\n")
        with open("input_data/family_link.txt", "r", encoding="utf-8") as file:
            lines = file.readlines()

        cleaned_lines = [line for line in lines if line.strip() != link.strip()]

        with open("input_data/family_link.txt", "w", encoding="utf-8") as file:
            file.writelines(cleaned_lines)

    except:
        pass


def processed_email(email_data):
    def db_action():
        import mysql.connector

        conn = None
        try:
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
                    datetime.now(tz=timezone.utc),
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
        finally:
            if conn is not None:
                conn.close()

    try:
        execute_db_action(db_action)
    except Exception as e:
        print(f"Error in processed_email: {e}")
        pass


def processed_extractor_email(email_data):
    def db_action():
        import mysql.connector

        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            # Insert into processed_emails
            insert_query = """
            INSERT INTO processed_emails(server_ip, bot_type,date_time,email, pass)
            VALUES (%s, %s, %s, %s, %s)
            """
            cursor.execute(
                insert_query,
                (
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(tz=timezone.utc),
                    email_data.get("email"),
                    email_data.get("pass"),
                ),
            )
            # Delete from processing_family_extractor
            delete_query = """
            DELETE FROM processing_family_extractor
            WHERE server_ip = %s AND bot_type = %s AND email = %s 
            """
            cursor.execute(
                delete_query,
                (SERVER_IP, BOT_TYPE, email_data.get("email")),
            )
            conn.commit()
            cursor.close()
            print(
                f"{email_data.get('email')} : Updated database status as successfully processed."
            )
        finally:
            if conn is not None:
                conn.close()

    try:
        execute_db_action(db_action)
    except Exception as e:
        print(f"Error in processed_email: {e}")
        pass


def mark_share_as_done(email_address):
    """Mark the given email's share record as processed."""

    def db_action():
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE familybot_extracted_family_links_history "
                "SET status = %s, processing_server_ip = %s, processing_date_time = %s "
                "WHERE email = %s ",
                ("processed", SERVER_IP, datetime.now(tz=timezone.utc), email_address),
            )
            conn.commit()
            cursor.close()
            return cursor.rowcount
        finally:
            if conn is not None:
                conn.close()

    try:
        updated = execute_db_action(db_action)
        print(f"{email_address} : Updated database status as successfully processed.")

        return bool(updated)
    except Exception as e:
        print(f"{email_address} : Error updating share status in database: {e}")
        return False


def mark_removal_as_done(email_address, link):
    """Mark the given email's share record as processed."""
    # return True

    def db_action():
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE familybot_extracted_family_links_history "
                "SET status = %s, processing_server_ip = %s, processing_date_time = %s "
                "WHERE email = %s ",
                ("processed", SERVER_IP, datetime.now(tz=timezone.utc), email_address),
            )
            conn.commit()
            cursor.close()
            return cursor.rowcount
        finally:
            if conn is not None:
                conn.close()

    try:
        updated = execute_db_action(db_action)
        print(f"{email_address} : Updated database status as successfully processed.")

        return bool(updated)
    except Exception as e:
        print(f"{email_address} : Error updating share status in database: {e}")
        return False


def click_join_family_link_btn(driver):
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


def use_link_to_join_family_acc(driver):
    try:
        status, invite_url = get_family_link(driver)
        if status:
            print("Using family url to join.")
            driver.get(invite_url)
            check_btn_retries = 0
            proceed = False
            while (check_btn_retries < 15) and (not proceed):
                if click_join_family_link_btn(driver):
                    # update_link_usage_times(invite_url)
                    print("Clicked join now button. Waiting for success message")
                    proceed = True
                elif sucessfully_joined_microsoft_premium(driver):
                    print("Successfully joined Microsoft Premium.")
                    proceed = True
                elif link_is_invalid(driver):
                    print("Link is invalid.")
                    not_working_links(invite_url)
                    return False

                time.sleep(1)
                check_btn_retries += 1

            if not proceed:
                print(
                    "Loading timeout. Join now button not present. Link is invalid label not present"
                )
                # not_working_links(invite_url)
                return False

            success_message_retries = 0
            while success_message_retries < 10:
                if sucessfully_joined_microsoft_premium(driver):
                    update_link_usage_times(invite_url)
                    print("Successfully joined premium using family link")
                    return True
                elif looks_like_there_arent_microsoft_premium(driver):
                    print(
                        "'Looks like there aren’t any subscriptions available' displayed. "
                    )
                    not_working_links(invite_url)

                    return False

                elif link_is_invalid(driver):
                    print("Link is invalid.")
                    not_working_links(invite_url)
                    return False

                success_message_retries += 1
                time.sleep(1.5)

            print("Waited for congratulations message and timed out after a minute")
            return False
        else:
            if invite_url == "NO_LINK":
                print("NO family urls.")
                try:
                    driver.quit()
                except:
                    pass
                os._exit(1)
                return False
            else:
                print("Unable to get family url.")
                return False

    except Exception as E:
        print(f"Exception: {E}")
        return False


def join_family_acc(driver):
    retries = 0
    while retries < 5:
        if use_link_to_join_family_acc(driver):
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
        click_inbox_button(driver)
        return True
    except:
        return False


def get_bitly_code_from_email(driver):
    """
    Gets the code from email
    """
    try:
        click_inbox_button(driver)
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
                    click_focused_button(driver)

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
        click_inbox_button(driver)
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
        go_to_bitly(driver)

        signup_status = sign_up_to_bitly(driver, email_address, password)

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


def enter_password(driver, password, wait_time=wait_time):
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
        EMAIL_INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[type="text"]')

        recovery_email_input_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(EMAIL_INPUT_ELEMENT)
        )

        recovery_email_input_element.clear()
        recovery_email_input_element.send_keys(recovery_email)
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
            # time.sleep(1)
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

        def db_action():
            conn = None
            try:
                conn = mysql.connector.connect(
                    host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
                )
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO signin_log (server_ip, bot_type, email_acc, log_time, status, error) VALUES (%s, %s, %s, %s, %s, %s)",
                    (SERVER_IP, BOT_TYPE, email, datetime.now(), status, error),
                )
                conn.commit()
                cursor.close()
            finally:
                if conn is not None:
                    conn.close()

        try:
            execute_db_action(db_action)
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


def update_accounts_data(
    email,
    password=None,
    date_time=None,
    profile_dir=None,
    proxy_used=None,
    email_token=None,
    has_recovery_email=None,
    recovery_email=None,
    has_recovery_phone=None,
    recovery_phone_number=None,
    joined_microsoft_premium=None,
    join_time_microsoft_premium=None,
    has_bitly_account=None,
    bitly_acc_password=None,
    save_smtp="NO",
):
    if not email:
        return False

    def db_action():
        conn = None
        try:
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
                # Insert new record
                cursor.execute(
                    "INSERT INTO accounts_details (server_ip, bot_type, date_time, email_acc, password, profile_dir, proxy_used, country, has_recovery_email, recovery_email, has_recovery_phone, recovery_phone_number, joined_microsoft_premium,join_time_microsoft_premium, has_bitly_account, bitly_acc_password, recovery_email_token, save_smtp) VALUES (%s, %s, %s, %s, %s,%s,%s, %s, %s, %s, %s, %s, %s,%s, %s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        email,
                        password,
                        profile_dir,
                        proxy_used,
                        PREFERRED_SMS_COUNTRY,
                        str(has_recovery_email)
                        if has_recovery_email is not None
                        else None,
                        recovery_email,
                        str(has_recovery_phone)
                        if has_recovery_phone is not None
                        else None,
                        recovery_phone_number,
                        str(joined_microsoft_premium)
                        if joined_microsoft_premium is not None
                        else None,
                        datetime.now()
                        if join_time_microsoft_premium is not None
                        else None,
                        str(has_bitly_account)
                        if has_bitly_account is not None
                        else None,
                        bitly_acc_password,
                        email_token,
                        save_smtp,
                    ),
                )

            conn.commit()
            return True
        finally:
            if conn is not None:
                conn.close()

    try:
        execute_db_action(db_action)
        return True
    except Exception as e:
        print(f"Error saving to accounts table: {e}")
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
        if success_element.text.lower().startswith(
            "you're now signed in to outlook oauth app"
        ):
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
    cache = msal.SerializableTokenCache()
    if os.path.exists(CACHE_PATH):
        cache.deserialize(open(CACHE_PATH, "r").read())
    return cache


def save_cache(cache):
    if cache.has_state_changed:
        # os.makedirs(CACHE_PATH, exist_ok=True)
        with open(CACHE_PATH, "w") as f:
            f.write(cache.serialize())


def click_existing_account_smtp(driver, wait_time=wait_time):
    """
    Clicks the existing account button on login page if exists
    """
    try:
        EXISTING_ACC_BTN_ELEMENT = (By.CSS_SELECTOR, 'div[id="newSessionLink"]')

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
        print(f"{email_address} : Creating app. Getting login url and code")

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

        if not enter_password(driver=driver, password=password):
            print(f"{email_address}: Error entering password")
            return False, "Error Entering password"
        time.sleep(1)

        if not click_password_next_button(driver=driver):
            print(
                f"{email_address}: Error clicking next button after entering password"
            )
            return False, "Error clicking next button after entering password"
        time.sleep(1)

        time.sleep(1)
        if is_let_this_app_access_your_info_page(driver):
            print(f"{email_address} : Accept access page displayed")
            if smtp_accept_access(driver):
                print(f"{email_address} : Clicked access button")
        else:
            print(f"{email_address} : Accept access page NOT displayed")

        if all_done_page(driver):
            print(
                f"{email_address} : Manual signing completed successfully. Saving tokens"
            )
            result = app.acquire_token_by_device_flow(flow)
            save_cache(cache)
            print(f"{email_address} : Successfully saved tokens")

            return True, "SUCCESS"
        else:
            print(f"{email_address} : Authorization UNSUCCESSFULL")

            return False, "PROCESS DONE BUT NO SUCCESS PAGE"
    except Exception as e:
        return False, f"Undocumented error during SMTP process: {str(e)}"


def failed_smtp(email_address, password, temp_email):
    try:
        with open("output_data/failed_smtp.txt", "a", encoding="utf-8") as file:
            file.write(",".join([email_address, password, temp_email]) + "\n")
    except:
        pass


def smtp_process(driver, new_profile_data):
    retries = 0
    message = "Fail"
    while retries < 3:
        try:
            status, message = entire_smtp_process(driver, new_profile_data)
            if status:
                return True, message
            else:
                print(
                    f"{new_profile_data.get('email')} : SMTP ERROR -> {message} Retrying..."
                )

        except Exception as e:
            print(
                f"{new_profile_data.get('email')} : Exception during SMTP process: {str(e)}"
            )

        retries += 1

    print(f"{new_profile_data.get('email')} : Out of retries...")

    return False, message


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


def click_send_code_to_recovery_email_button(driver):
    """
    Clicks the send a code to recovery email button
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'span[role="button"]')

        button_elements = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_all_elements_located(BUTTON_ELEMENT)
        )

        button_element = button_elements[
            [
                i.text.lower().startswith("send a code to") for i in button_elements
            ].index(True)
        ]

        button_element.click()
        return True
    except:
        return False


def click_personal_account_button(driver):
    """
    Clicks the personal account button
    """
    try:
        BUTTON_ELEMENT = (By.CSS_SELECTOR, 'div[id="msaTileTitle"]')

        button_elements = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        # button_element = button_elements[
        #     [
        #         i.text.lower().startswith("send a code to") for i in button_elements
        #     ].index(True)
        # ]
        time.sleep(2)
        button_elements = WebDriverWait(driver, wait_time / 2).until(
            EC.visibility_of_element_located(BUTTON_ELEMENT)
        )

        button_elements.click()
        return True
    except:
        return False


def change_acc_pass(driver, new_profile_data):
    try:
        password = new_profile_data.get("pass")
        email = new_profile_data.get("email")
        recovery = new_profile_data.get("recovery_email")
        email_token = new_profile_data.get("email_token")

        print(f"{email} : Initializing change password")

        bring_to_front(driver)
        pass_change_url = "https://account.live.com/password/change"

        driver.get(pass_change_url)

        time.sleep(2)
        click_next_if_a_quick_note_page(driver)

        new_pass = password + ".!Ze8"

        retries = 0
        _check_shutdown_requested()
        while retries < 3:
            try:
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
                print(f"{email} : Error locating password input elements. Retrying...")
                driver.get(pass_change_url)
                time.sleep(2)

                retries += 1

        if retries != 10:
            return False, "Error entering new password"

        time.sleep(2)
        if not click_next_button_rec_email(driver=driver):
            print(f"{email} : Error clicking next button after changing password")
            return False, "Error locating password input elements"
        time.sleep(1)

        # RELOG IN
        _check_shutdown_requested()
        try:
            print(f"{email}: Reloging in with NEW password")
            click_existing_account_smtp(driver)

            click_send_code_to_recovery_email_button(driver)
            _check_shutdown_requested()
            clear_inbox(email_token)
            enter_recovery_email_2(driver, recovery)
            # _check_shutdown_requested()
            click_password_next_button(driver)
            status, code = wait_for_code(email_token)
            _check_shutdown_requested()
            if not status:
                print(f"{email} : Code not sent to recovery email!")
                return False, new_pass
            enter_code_and_click_next_after_pass_change(driver, code)
            print(f"{email} : Password changed successfully")
            return True, new_pass

        except:
            _check_shutdown_requested()
            pass

        return False, "Error clicking reloging in after password change"

    except Exception as e:
        _check_shutdown_requested()
        print(f"{email} : Exception error while changing password: {str(e)}")
        return False, f"Exception during changing password: {str(e)}"


def email_login_limit_reached(driver):
    try:
        LIMIT_ELEMENT = (By.CSS_SELECTOR, 'h1[data-testid="title"]')

        password_input_elements = WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located(LIMIT_ELEMENT)
        )

        time.sleep(5)
        password_input_elements = WebDriverWait(driver, 5).until(
            EC.visibility_of_element_located(LIMIT_ELEMENT)
        )

        if password_input_elements.text.lower().startswith(
            "you've reached your limit with this sign-in method"
        ):
            return True
        else:
            return False

    except:
        try:
            INPUT_ELEMENT = (By.CSS_SELECTOR, 'input[id="codeEntry-0"]')

            input_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(INPUT_ELEMENT)
            )

            return False
        except:
            return True


def re_login_existing_acc(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")
        email_token = new_profile_data.get("email_token")

        if click_existing_account_smtp(
            driver, wait_time=2
        ) or enter_email_and_click_next(driver, email):
            click_personal_account_button(driver)
            click_send_code_to_recovery_email_button(driver)
            clear_inbox(email_token)
            enter_recovery_email_2(driver, recovery)
            click_password_next_button(driver)
            if email_login_limit_reached(driver):
                print(f"{email} : Login limit reached. Using password.")
                time.sleep(3)
                click_use_your_password_button(driver)
                enter_password(driver=driver, password=password)
                click_password_next_button(driver=driver)
            else:
                status, code = wait_for_code(email_token)
                if not status:
                    print("Code not sent to recovery email!")
                    return False
                enter_code_and_click_next_after_pass_change(driver, code)
            click_looks_good_button(driver, wait_time=5)
            time.sleep(1)
            click_looks_good_button(driver, wait_time=3)

            click_next_if_a_quick_note_page(driver)
            click_stay_signed_in_button(driver)
        return True
    except:
        return False


def re_login_existing_acc_use_password(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")

        if click_existing_account_smtp(
            driver, wait_time=2
        ) or enter_email_and_click_next(driver, email):
            enter_password(driver=driver, password=password)
            click_password_next_button(driver=driver)
            click_stay_signed_in_button(driver)
        return False
    except:
        return False


def re_login_existing_acc_mod(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")
        email_token = new_profile_data.get("email_token")

        if click_existing_account_smtp(
            driver, wait_time=2
        ) or enter_email_and_click_next(driver, email):
            # if click_send_code_to_recovery_email_button(driver):
            #     enter_recovery_email_2(driver, recovery)
            #     click_password_next_button(driver)
            #     status, code = wait_for_code_by_recovery_mail(recovery)
            #     if not status:
            #         print(f"{email} : Code not sent to recovery email!")
            #         return False
            #     enter_code_and_click_next_after_pass_change(driver, code)
            #     click_stay_signed_in_button(driver)
            #     print(f"{email} : Password changed successfully")
            #     return True
            # else:
            #     enter_password(driver=driver, password=password)
            #     click_password_next_button(driver=driver)
            #     click_stay_signed_in_button(driver)
            #     print(f"{email} : Password changed successfully")
            #     return True

            click_send_code_to_recovery_email_button(driver)
            clear_inbox(email_token)
            enter_recovery_email_2(driver, recovery)
            click_password_next_button(driver)
            status, code = wait_for_code(email_token)
            if not status:
                print("Code not sent to recovery email!")
                return False
            enter_code_and_click_next_after_pass_change(driver, code)

        return False
    except:
        return False


def logout_then_re_login_existing_acc(driver, new_profile_data):
    try:
        _check_shutdown_requested()
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")
        email_token = new_profile_data.get("email_token")

        print(f"{email} : Logging out then in again")

        driver.get("https://login.live.com/logout.srf")
        bring_to_front(driver)
        time.sleep(1)

        driver.get(MICROSOFT_LOGIN_URL)

        enter_email(driver, email)
        click_next_button(driver)

        click_send_code_to_recovery_email_button(driver)
        clear_inbox(email_token)
        enter_recovery_email_2(driver, recovery)
        click_password_next_button(driver)
        status, code = wait_for_code(email_token)
        if not status:
            print(f"{email} : Code not sent to recovery email!")
            return False
        enter_code_and_click_next_after_pass_change(driver, code)

        click_stay_signed_in_button(driver)
        driver.get("https://account.microsoft.com/profile")
        login_on_country_page(driver, new_profile_data)
        print(f"{email} : Re-logged in successfully")
        return True

    except:
        return False


def loginn_test(new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery")

        status, driverdata, error = initialize_new_profile_driver()
        if status:
            driver, user_path, proxy = driverdata.values()

            time.sleep(0.5)
            driver.maximize_window()
            time.sleep(0.5)
            driver.get(MICROSOFT_LOGIN_URL)
            time.sleep(1)
            driver_success = True

        print(f"{email} : Logging out then in again")

        enter_email(driver, email)
        click_next_button(driver)
        click_use_your_password_button(driver)
        time.sleep(2)
        if enter_password(driver=driver, password=password):
            time.sleep(2)
            click_password_next_button(driver=driver)
            click_stay_signed_in_button(driver)
            driver.get("https://outlook.live.com")

            print(f"{email} : Re-logged in successfully")
            return driver

    except:
        print("Exception")
        pass


def logout_then_re_login_existing_acc___(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")
        recovery = new_profile_data.get("recovery_email")
        email_token = new_profile_data.get("email_token")

        print(f"{email} : Logging out then in again")

        driver.get("https://login.live.com/logout.srf")
        bring_to_front(driver)
        time.sleep(3)

        driver.get(MICROSOFT_LOGIN_URL)

        enter_email(driver, email)
        click_next_button(driver)
        click_use_your_password_button(driver)
        time.sleep(2)
        if enter_password(driver=driver, password=password):
            time.sleep(2)
            click_password_next_button(driver=driver)
            click_stay_signed_in_button(driver)
            driver.get("https://account.microsoft.com/profile")

            print(f"{email} : Re-logged in successfully")
            return True

        return False
    except:
        driver.get(MICROSOFT_LOGIN_URL)

        enter_email(driver, email)
        click_next_button(driver)
        click_send_code_to_recovery_email_button(driver)
        clear_inbox(email_token)
        enter_recovery_email_2(driver, recovery)
        click_next_button(driver)
        click_password_next_button(driver)
        status, code = wait_for_code(email_token)
        enter_code_and_click_next_after_pass_change(driver, code)
        click_stay_signed_in_button(driver)
        return True


def country_is_the_desired(driver):
    try:
        COUNTRY_EDIT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="profile.profile-info.country-or-region.listItem"]',
        )

        country_edit_button = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
        )

        # scroll to view first
        driver.execute_script(
            "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
            country_edit_button,
        )
        time.sleep(1)

        if CHANGE_COUNTRY.lower() in country_edit_button.text.lower():
            return True
        else:
            return False

    except:
        return False


def language_lingo_is_the_desired(driver):
    try:
        COUNTRY_EDIT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="profile.langsettings.language-info.edit-msa-language"]',
        )

        country_edit_button = WebDriverWait(driver, wait_time / 3).until(
            EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
        )

        # scroll to view first
        driver.execute_script(
            "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
            country_edit_button,
        )
        time.sleep(1)

        if "english" in country_edit_button.text.lower():
            return True
        else:
            return False

    except:
        return False


def language_is_the_desired(driver):
    try:
        LANGUAGE_EDIT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id="cultureSelectId"]',
        )

        language_edit_button = WebDriverWait(driver, wait_time * 2).until(
            EC.element_to_be_clickable(LANGUAGE_EDIT_BUTTON_ELEMENT)
        )

        # scroll to view first
        driver.execute_script(
            "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
            language_edit_button,
        )
        time.sleep(1)

        if language_edit_button.text.lower().startswith("english (united states)"):
            return True
        else:
            return False

    except:
        return False


def select_english_language(driver):
    try:
        LANGUAGE_EDIT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id="cultureSelectId"]',
        )

        ENGLISH_OPTION_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id*="fluent-option"][role="option"]',
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[class="Xut6I"]>button',
        )

        language_edit_button = WebDriverWait(driver, wait_time / 3).until(
            EC.element_to_be_clickable(LANGUAGE_EDIT_BUTTON_ELEMENT)
        )

        # CLICK AND CLICK ENGLISH OPTION
        language_edit_button.click()

        time.sleep(1)

        language_options = WebDriverWait(driver, wait_time / 3).until(
            EC.visibility_of_all_elements_located(ENGLISH_OPTION_ELEMENT)
        )

        english_option = [
            option
            for option in language_options
            if option.text.lower().startswith("english (united states)")
        ][0]

        driver.execute_script(
            "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
            english_option,
        )
        time.sleep(1)
        english_option.click()
        time.sleep(1)

        save_button_element = WebDriverWait(driver, wait_time / 3).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )
        save_button_element.click()

        return True

    except:
        return False


def change_timezone(driver):
    try:
        timezone_url = "https://outlook.live.com/mail/options/calendar/view/timezones"
        driver.get(timezone_url)

        card_details_dict = get_processing_card()

        TZ_EDIT_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'input[placeholder="Search for a city"]',
        )

        UPDATE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[class*="fui-MessageBarActions "] > button',
        )

        OPTIONS_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            "button[role='option']",
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[class="Xut6I"]>button',
        )

        tz_edit_button = WebDriverWait(driver, wait_time * 5).until(
            EC.element_to_be_clickable(TZ_EDIT_BUTTON_ELEMENT)
        )

        tz_edit_button.clear()

        try:
            city_state = (
                card_details_dict.get("city") + " " + card_details_dict.get("state")
            )
        except:
            city_state = "Washington, District of Columbia"

        tz_edit_button.send_keys(city_state)
        time.sleep(3)
        tz_options = WebDriverWait(driver, wait_time / 2).until(
            EC.presence_of_all_elements_located(OPTIONS_BUTTON_ELEMENT)
        )

        if len(tz_options) > 0:
            tz_edit_button.send_keys(Keys.ENTER)
        else:
            city_state = "Washington, District of Columbia"

            tz_edit_button.send_keys(Keys.BACK_SPACE * 50)
            tz_edit_button.send_keys(city_state)
            time.sleep(3)
            tz_edit_button.send_keys(Keys.ENTER)

        time.sleep(1)

        try:
            save_button = WebDriverWait(driver, wait_time / 2).until(
                EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
            )

            # scroll to view first
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                save_button,
            )
            time.sleep(1)
            save_button.click()
        except:
            pass

        time.sleep(1)

        try:
            update_button = WebDriverWait(driver, wait_time / 2).until(
                EC.element_to_be_clickable(UPDATE_BUTTON_ELEMENT)
            )

            # scroll to view first
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                update_button,
            )
            time.sleep(1)
            update_button.click()
        except:
            pass

        return True

    except:
        return False


def click_accept_preferences_button(driver):
    try:
        retries = 0
        while retries < 10:
            try:
                LANGUAGE_EDIT_BUTTON_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[class="X6UT9"] > button:nth-child(3)',
                )

                NO_THANKS_BUTTON_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[class="fui-Button r1f29ykk"]',
                )

                try:
                    language_edit_button = WebDriverWait(driver, 1).until(
                        EC.element_to_be_clickable(LANGUAGE_EDIT_BUTTON_ELEMENT)
                    )
                except:
                    language_edit_button = WebDriverWait(driver, 1).until(
                        EC.element_to_be_clickable(NO_THANKS_BUTTON_ELEMENT)
                    )

                # scroll to view first
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    language_edit_button,
                )
                time.sleep(1)

                language_edit_button.click()

                return True

            except:
                pass

            time.sleep(1)
            retries += 1

        return False
    except:
        return False


def login_on_country_page(driver, new_profile_data):
    try:
        email = new_profile_data.get("email")
        password = new_profile_data.get("pass")

        SIGN_IN_BTN = (
            By.CSS_SELECTOR,
            'button[data-bi-id="signedout.hero.signIn"]',
        )

        sign_in_btn = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable(SIGN_IN_BTN)
        )
        sign_in_btn.click()
        time.sleep(1)
        click_looks_good_button(driver, wait_time=3)
        time.sleep(1)
        click_looks_good_button(driver, wait_time=3)

        # new_pass = password + ".!Ze8"
        print(f"{email} : Sign in button found on profile page.")
        print(f"{email} : Reloging in with NEW password")
        if re_login_existing_acc(driver, new_profile_data):
            driver.get("https://account.microsoft.com/profile")
            return True
    except:
        return False


def send_code_to_the_recovery_country(driver):
    try:
        BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'div[aria-label*="Send a code to"]  span[role="button"]',
        )
        send_code_button = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable(BUTTON_ELEMENT)
        )
        send_code_button.click()
        return True
    except:
        return False


def change_account_country(driver, new_profile_data):
    try:
        driver__retries = 0
        retries = 0
        num_of_retries = 7
        try:
            driver.quit()
        except:
            pass
        driver_success = False
        while (driver__retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get("https://account.microsoft.com/profile")
                    # time.sleep(1)
                    driver_success = True
            except:
                driver.quit()
                driver__retries += 1
        driver__retries = 0

        _check_shutdown_requested()

        while retries < num_of_retries:
            try:
                _check_shutdown_requested()
                email = new_profile_data.get("email")
                password = new_profile_data.get("pass")
                recovery = new_profile_data.get("recovery_email")
                bring_to_front(driver)

                # driver.get("https://account.microsoft.com/profile")

                login_on_country_page(driver, new_profile_data)
                _check_shutdown_requested()

                if country_is_the_desired(driver):
                    return True, driver

                COUNTRY_EDIT_BUTTON_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[id="profile.profile-info.country-or-region.listItem"]',
                )

                country_edit_button = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
                )

                # scroll to view first
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    country_edit_button,
                )
                time.sleep(1)
                country_edit_button.click()
                time.sleep(1)

                COUNTRY_INPUT_ELEMENT = (
                    By.CSS_SELECTOR,
                    'input[id*="profile.edit-profile-info.region"]',
                )

                country_input_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                )
                # if send_code_to_the_recovery_country(driver):
                #     re_login_existing_acc(driver, new_profile_data)
                #     COUNTRY_EDIT_BUTTON_ELEMENT = (
                #         By.CSS_SELECTOR,
                #         'div[id="profile.profile-info.country-or-region.listItem"]',
                #     )

                #     country_edit_button = WebDriverWait(driver, wait_time).until(
                #         EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
                #     )

                #     # scroll to view first
                #     driver.execute_script(
                #         "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                #         country_edit_button,
                #     )
                #     time.sleep(1)
                #     country_edit_button.click()
                #     time.sleep(1)

                #     COUNTRY_INPUT_ELEMENT = (
                #         By.CSS_SELECTOR,
                #         'input[id*="profile.edit-profile-info.region"]',
                #     )

                #     country_input_element = WebDriverWait(driver, wait_time).until(
                #         EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                #     )

                # # data[0]
                country_input_element.click()
                # re_login_existing_acc(driver, new_profile_data=new_profile_data)
                time.sleep(0.5)
                country_input_element.send_keys(Keys.BACK_SPACE * 50)
                time.sleep(0.5)
                for letter in CHANGE_COUNTRY:
                    country_input_element.send_keys(letter)
                    time.sleep(0.4)
                # country_input_element.send_keys(CHANGE_COUNTRY)
                time.sleep(1)
                country_input_element.send_keys(Keys.ENTER)
                time.sleep(1)

                try:
                    SAVE_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="Save"]')

                    save_button_element = WebDriverWait(driver, 3).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )

                    save_button_element.click()
                    # time.sleep(2)
                except:
                    logout_then_re_login_existing_acc(driver, new_profile_data)
                    _check_shutdown_requested()

                if country_is_the_desired(driver):
                    return True, driver
                else:
                    print(
                        f"{email} : Country not changed. Retrying... ({retries}/{num_of_retries})"
                    )
                    # _check_shutdown_requested()
                    retries += 1

            except Exception as E:
                _check_shutdown_requested()
                retries += 1
                try:
                    driver.quit()
                except:
                    pass
                driver_success = False
                driver__retries = 0
                while (driver__retries < 3) and (not driver_success):
                    try:
                        status, driverdata, error = initialize_new_profile_driver()
                        if status:
                            driver, user_path, proxy = driverdata.values()

                            time.sleep(0.5)
                            driver.maximize_window()
                            time.sleep(0.5)
                            driver.get("https://account.microsoft.com/profile")
                            time.sleep(1)
                            driver_success = True
                    except:
                        driver.quit()
                        driver__retries += 1
                driver__retries = 0

                print(
                    f"{email} : Attempting retry {retries}/{num_of_retries} for changing country"
                )

        return False, driver
    except:
        return False, driver


def change_account_language_chinese(driver, new_profile_data):
    try:
        print(f"{new_profile_data.get('email')} : Initializing change language")
        retries = 0
        num_of_retries = 5
        while retries < num_of_retries:
            try:
                email = new_profile_data.get("email")
                password = new_profile_data.get("pass")
                recovery = new_profile_data.get("recovery_email")
                bring_to_front(driver)

                driver.get("https://account.microsoft.com/profile")

                login_on_country_page(driver, new_profile_data)

                if language_lingo_is_the_desired(driver):
                    return True

                COUNTRY_EDIT_BUTTON_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[id="profile.langsettings.language-info.edit-msa-language"]',
                )

                country_edit_button = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
                )

                # scroll to view first
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    country_edit_button,
                )
                time.sleep(1)
                country_edit_button.click()
                time.sleep(1)

                ###

                COUNTRY_INPUT_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[id="profile.landing-page.display-language.edit-msa-display-language"]',
                )

                country_input_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                )

                # data[0]
                country_input_element.click()
                time.sleep(1.5)

                COUNTRY_INPUT_ELEMENT = (
                    By.CSS_SELECTOR,
                    'input[type="search"]',
                )

                country_input_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                )

                # data[0]
                country_input_element.click()

                # re_login_existing_acc(driver, new_profile_data)
                # time.sleep(0.5)
                country_input_element.send_keys(Keys.BACK_SPACE * 50)
                time.sleep(0.5)
                country_input_element.send_keys("ENGLISH (UNITED STATES)")
                time.sleep(2.5)
                country_input_element.send_keys(Keys.ENTER)
                time.sleep(1)

                COUNTRY_INPUT_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[lang="en-US"]',
                )

                country_input_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                )

                # data[0]
                country_input_element.click()

                try:
                    SAVE_BUTTON_ELEMENT = (
                        By.CSS_SELECTOR,
                        'button[data-bi-id*="change-display-language"]',
                    )

                    save_button_element = WebDriverWait(driver, wait_time / 2).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )

                    save_button_element.click()
                    time.sleep(2)
                    SAVE_BUTTON_ELEMENT = (
                        By.CSS_SELECTOR,
                        'button[data-bi-id*="confirm-dialog.ok"]',
                    )

                    save_button_element = WebDriverWait(driver, wait_time / 2).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )

                    save_button_element.click()
                    time.sleep(2)
                    SAVE_BUTTON_ELEMENT = (
                        By.CSS_SELECTOR,
                        'button[data-bi-id*="language-changed.ok"]',
                    )

                    save_button_element = WebDriverWait(driver, wait_time / 2).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )

                    save_button_element.click()
                    print(
                        f"{new_profile_data.get('email')} : Successfully changed language"
                    )
                    return True
                except:
                    logout_then_re_login_existing_acc(driver, new_profile_data)
                    print(
                        f"{email} : Language not changed. Retrying... ({retries}/{num_of_retries})"
                    )

                # if country_is_the_desired(driver):
                #     return True
                # else:
                #     print(
                #         f"{email} : Language not changed. Retrying... ({retries}/{num_of_retries})"
                #     )
                retries += 1

            except Exception as E:
                retries += 1
                print(
                    f"{email} : Exception error changing Language. Retrying... ({retries}/{num_of_retries})"
                )

        return False
    except:
        return False


def change_account_language_lingo(driver, new_profile_data):
    try:
        retries = 0
        num_of_retries = 5
        while retries < num_of_retries:
            try:
                email = new_profile_data.get("email")
                password = new_profile_data.get("pass")
                recovery = new_profile_data.get("recovery_email")
                bring_to_front(driver)

                driver.get("https://account.microsoft.com/profile")

                login_on_country_page(driver, new_profile_data)

                if language_lingo_is_the_desired(driver):
                    return True

                COUNTRY_EDIT_BUTTON_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[id="profile.langsettings.language-info.edit-msa-language"]',
                )

                country_edit_button = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(COUNTRY_EDIT_BUTTON_ELEMENT)
                )

                # scroll to view first
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    country_edit_button,
                )
                time.sleep(1)
                country_edit_button.click()
                time.sleep(1)

                COUNTRY_INPUT_ELEMENT = (
                    By.CSS_SELECTOR,
                    'input[id="profile.edit-profile-info.region-input"]',
                )

                country_input_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(COUNTRY_INPUT_ELEMENT)
                )

                # data[0]
                country_input_element.click()
                re_login_existing_acc(driver, new_profile_data)
                time.sleep(0.5)
                country_input_element.send_keys(Keys.BACK_SPACE * 50)
                time.sleep(0.5)
                country_input_element.send_keys(CHANGE_COUNTRY)
                time.sleep(2.5)
                country_input_element.send_keys(Keys.ENTER)
                time.sleep(1)

                try:
                    SAVE_BUTTON_ELEMENT = (By.CSS_SELECTOR, 'button[aria-label="Save"]')

                    save_button_element = WebDriverWait(driver, wait_time).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )

                    save_button_element.click()
                    time.sleep(2)
                except:
                    logout_then_re_login_existing_acc(driver, new_profile_data)

                if country_is_the_desired(driver):
                    return True
                else:
                    print(
                        f"{email} : Country not changed. Retrying... ({retries}/{num_of_retries})"
                    )
                    retries += 1

            except Exception as E:
                retries += 1
                print(
                    f"{email} : Exception error changing country. Retrying... ({retries}/{num_of_retries})"
                )

        return False
    except:
        return False


def change_account_language(driver, new_profile_data):
    try:
        retries = 0
        num_of_retries = 5
        while retries < num_of_retries:
            _check_shutdown_requested()
            try:
                email = new_profile_data.get("email")
                password = new_profile_data.get("pass")
                bring_to_front(driver)
                language_url = (
                    "https://outlook.live.com/mail/options/general/timeAndLanguage"
                )

                driver.get(language_url)
                time.sleep(2)
                driver.get(language_url)

                # login_on_country_page(driver, new_profile_data)

                click_accept_preferences_button(driver)

                if language_is_the_desired(driver):
                    change_timezone(driver)
                    return True

                select_english_language(driver)
                change_timezone(driver)
                driver.get(language_url)

                if language_is_the_desired(driver):
                    return True

            except Exception as E:
                retries += 1
                _check_shutdown_requested()
                print(
                    f"{email} : Exception error changing language: {E}. Retrying... ({retries}/{num_of_retries})"
                )

        return False
    except:
        return False


def get_fakey_data(driver, country="united states"):
    try:
        import pyautogui

        countries = {
            "united states": "https://www.fakexy.com/fake-address-generator-us",
            "sweden": "https://www.fakexy.com/fake-address-generator-se",
            "poland": "https://www.fakexy.com/fake-address-generator-pl",
            "norway": "https://www.fakexy.com/fake-address-generator-no",
        }

        # url = "https://www.fakexy.com/fake-address-generator-se"
        # url = "https://www.fakexy.com"
        url = countries.get(country.lower())
        # driver.execute_script(f"window.open('{url}', '_blank');")
        driver.get(url)
        # driver.switch_to.window(driver.window_handles[1])
        wait = WebDriverWait(driver, 5)

        retries = 0
        while retries < 3:
            try:
                LOGO_ELEMENT = (By.CSS_SELECTOR, 'h2[class="logoh"]')
                logo = wait.until(EC.visibility_of_element_located(LOGO_ELEMENT))
                if logo.text.lower().startswith("fake address generator"):
                    retries = 5
                    # print("Fakey tab loaded successfully")
                    break
                else:
                    print("Logo displayed differently!!")
                    driver.refresh()
                    retries += 1
            except:
                try:
                    # time.sleep(10)
                    driver.uc_gui_click_captcha()
                    time.sleep(5)

                    pyautogui.click()
                    time.sleep(5)

                    logo = wait.until(EC.visibility_of_element_located(LOGO_ELEMENT))
                    if logo.text.lower().startswith("fake address generator"):
                        retries = 5
                        # print("Fakey tab loaded successfully")
                        break
                    else:
                        driver.refresh()
                        retries += 1
                except:
                    driver.refresh()
                    retries += 1
            # except:
            #     driver.refresh()
            #     retries += 1

        wait = WebDriverWait(driver, 10)
        if retries != 5:
            print("Error loading fakey tab")
            return False, "Error loading fakey tab"

        # Wait for at least one section to load
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div.box")))

        section_data = {}

        boxes = driver.find_elements("css selector", "div.box")

        for box in boxes:
            try:
                title = box.find_element(By.CSS_SELECTOR, "h1.titleh").text.strip()
            except:
                continue

            # Skip hidden sections
            if "display: none" in (box.get_attribute("style") or ""):
                continue

            # Wait for rows inside this box (if table exists)
            try:
                WebDriverWait(driver, 1).until(
                    lambda d: (
                        len(box.find_elements(By.CSS_SELECTOR, "table tbody tr")) > 0
                    )
                )
            except:
                pass

            rows = box.find_elements(By.CSS_SELECTOR, "table tbody tr")

            for row in rows:
                cols = row.find_elements(By.CSS_SELECTOR, "td")
                if len(cols) == 2:
                    key = cols[0].text.strip()
                    value = cols[1].text.strip()
                    if key == "Expire":
                        # section_data["expiry_month"] = value.split("/")[1].strip()
                        # section_data["expiry_year"] = value.split("/")[0].strip()
                        pass
                    elif key == "City/Town":
                        section_data["city"] = value
                    elif key == "Zip/Postal Code":
                        section_data["postal_code"] = value
                    elif key == "Street":
                        section_data["address_line1"] = value
                    elif key == "Credit card number":
                        # section_data["card_number"] = value
                        pass
                    elif key == "Full Name":
                        # section_data["name_on_card"] = value
                        pass
                    elif key == "CVV":
                        # section_data["cvv"] = value
                        pass
                    elif key == "State/Province/Region":
                        section_data["state"] = value
                        pass
                    else:
                        pass
                        # section_data[key] = value

        return True, section_data

    except:
        return False, {}
    finally:
        driver.switch_to.window(driver.window_handles[0])
        close_other_tabs(driver)


def get_fake_details():
    try:
        # countries = ["sweden", "united states", "poland", "norway"]
        countries = ["sweden"]
        num_records = 500

        driver = Driver(
            uc=True,
            binary_location=chrome_location,
            extension_dir=extension_dir,
            locale_code="en",
        )

        driver.maximize_window()

        # for each country, get num_records fake details and save as a ductionary, key = country, value = list of dictionaries with details.
        # Ensure previous one is not same as old one
        all_details = {}
        # country = countries[0]
        for country in countries:
            connect_us_random()
            time.sleep(1)
            country_data = []
            for i in range(num_records):
                try:
                    data = get_fakey_data(driver, country=country)
                    if data[0]:
                        country_data.append(data[1])
                        print(f"Got fake details for {country} ({i + 1}/{num_records})")
                except:
                    print(
                        f"Error getting fake details for {country} ({i + 1}/{num_records})"
                    )
                time.sleep(1)
            all_details[country] = country_data
            print(f"Completed getting fake details for {country}")

        with open("utils/fake_details.json", "w") as f:
            json.dump(all_details, f)

    except:
        pass


def get_creditcard_details_old():
    with open("input_data/card_details.txt", "r", encoding="utf-8") as f:
        lines = [i.split(",") for i in f.read().split("\n") if i]
        cards_data = []
        # line = lines[0]
        for line in lines:
            random_location = random.choice(
                json.load(open("utils/fake_details.json", "r"))[PREFERRED_SMS_COUNTRY]
            )

            random_name = (
                random.choice(
                    open("input_data/names.txt", "r", encoding="utf-8")
                    .read()
                    .split("\n")
                )
                + " "
                + random.choice(
                    open("input_data/surnames.txt", "r", encoding="utf-8")
                    .read()
                    .split("\n")
                )
            )

            # (
            #     random.choice(open("input_data/names.txt", "r").read().split("\n"))
            #     + " "
            #     + random.choice(open("input_data/surnames.txt", "r").read().split("\n"))
            # )
            cards_data.append(
                {
                    "name_on_card": random_name,
                    "card_number": line[0].strip().replace(" ", ""),
                    "expiry_month": line[1].strip().split("/")[0].strip(),
                    "expiry_year": "20" + line[1].strip().split("/")[1].strip(),
                    "cvv": line[2].strip(),
                    "address_line1": random_location.get("address_line1", ""),
                    "city": random_location.get("city", ""),
                    "postal_code": random_location.get("postal_code", ""),
                }
            )
        return cards_data


def get_creditcard_details():
    conn = mysql.connector.connect(
        host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    cursor = conn.cursor(dictionary=True)

    # Get all card details for preferred country
    cursor.execute(
        "SELECT * FROM familybot_card_details WHERE LOWER(country) = %s",
        (PREFERRED_SMS_COUNTRY.lower(),),
    )
    cards = cursor.fetchall()

    conn.close()

    cards_data = []
    for card in cards:
        # random_location = random.choice(locations) if locations else {}
        # random_name = random.choice(first_names) + " " + random.choice(surnames)

        cards_data.append(
            {
                "name_on_card": card["name_on_card"].strip(),
                "card_number": str(card["card_number"]).replace(" ", ""),
                "expiry_month": card["expiry_month_year"].strip().split("/")[0].strip(),
                "expiry_year": "20"
                + card["expiry_month_year"].strip().split("/")[1].strip(),
                "cvv": card["cvv"],
                "address_line1": card["address_line1"].strip(),
                "city": card["city"].strip(),
                "country": card["country"].strip(),
                "state": card["state"].strip(),
                "postal_code": card["postal_code"].strip(),
            }
        )
    return cards_data


def log_card_usage(card_details):
    def db_action():
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            timestamp = datetime.now()
            card_number = card_details.get("card_number")
            expiry = f"{card_details.get('expiry_month')}/{card_details.get('expiry_year')[2:]}"  # MM/YY
            cvv = card_details.get("cvv")
            cursor.execute(
                "INSERT INTO familybot_card_usage_log (server_ip, bot_type, use_datetime, card_num, `exp_month/year`, cvv, country) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    SERVER_IP,
                    BOT_TYPE,
                    timestamp,
                    card_number,
                    expiry,
                    cvv,
                    PREFERRED_SMS_COUNTRY,
                ),
            )
            conn.commit()
        finally:
            if conn is not None:
                conn.close()

    execute_db_action(db_action)


def mark_card_failed_old(card_details):
    # Save to output_data/failed_cards.txt
    # card_details = all_cards[0]
    os.makedirs("output_data", exist_ok=True)

    failure_reason = "failed"
    try:
        log_file = "logs/card_usage.log"
        timestamps = []
        if os.path.exists(log_file):
            with open(log_file, "r") as lf:
                for line in lf:
                    parts = line.strip().split(",")
                    if len(parts) == 4:
                        timestamp_str, card_num, expiry, cvv = parts
                        if (
                            card_num == card_details.get("card_number")
                            and expiry
                            == f"{card_details.get('expiry_month')}/{card_details.get('expiry_year')}"
                            and cvv == card_details.get("cvv")
                        ):
                            try:
                                timestamps.append(datetime.fromisoformat(timestamp_str))
                            except:
                                pass
        uses = len(timestamps)
        if uses == 0:
            failure_reason = "failed on first attempt"
        elif uses == 1:
            failure_reason = "failed on second attempt"
        elif uses == 2:
            if timestamps:
                elapsed_hrs = (
                    datetime.now() - max(timestamps)
                ).total_seconds() / 3600.0
                failure_reason = (
                    f"failed on third attempt after waiting {elapsed_hrs:.1f} hrs"
                )
            else:
                failure_reason = "failed on third attempt"
        elif uses == 3:
            failure_reason = "failed on fourth attempt"
        elif uses == 4:
            if timestamps:
                elapsed_hrs = (
                    datetime.now() - max(timestamps)
                ).total_seconds() / 3600.0
                failure_reason = (
                    f"failed on fifth attempt after waiting {elapsed_hrs:.1f} hrs"
                )
            else:
                failure_reason = "failed on fifth attempt"
        else:
            failure_reason = f"failed on {uses + 1} attempts"
    except:
        failure_reason = "failed"

    with open("output_data/failed_cards.txt", "a") as f:
        card_number = card_details.get("card_number")
        expiry = (
            f"{card_details.get('expiry_month')}/{card_details.get('expiry_year')[-2:]}"
        )
        cvv = card_details.get("cvv")
        f.write(f"{card_number},{expiry},{cvv},{failure_reason}\n")

    # Remove from input_data/card_details.txt
    with open("input_data/card_details.txt", "r") as f:
        lines = f.readlines()
        # line= lines[0]

    with open("input_data/card_details.txt", "w") as f:
        for line in lines:
            parts = [p.strip() for p in line.strip().split(",")]
            if len(parts) >= 3:
                if (
                    parts[0].replace(" ", "") == card_details.get("card_number")
                    and parts[1].split("/")[0].strip()
                    == card_details.get("expiry_month")
                    and "20" + parts[1].split("/")[1].strip()
                    == card_details.get("expiry_year")
                    and parts[2] == card_details.get("cvv")
                ):
                    continue  # skip this line
            f.write(line)


def mark_card_failed(card_details):
    def db_action():
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor(dictionary=True)

            failure_reason = "failed"
            try:
                card_number = card_details.get("card_number")
                expiry = f"{card_details.get('expiry_month')}/{card_details.get('expiry_year')[2:]}"
                cvv = card_details.get("cvv")

                # Get logs from DB
                cursor.execute(
                    "SELECT use_datetime FROM familybot_card_usage_log WHERE LOWER(country) = %s AND card_num = %s AND `exp_month/year` = %s AND cvv = %s ORDER BY use_datetime",
                    (PREFERRED_SMS_COUNTRY, card_number, expiry, cvv),
                )
                logs = cursor.fetchall()
                timestamps = [row["use_datetime"] for row in logs]

                uses = len(timestamps)
                if uses == 0:
                    failure_reason = "failed on first attempt"
                elif uses == 1:
                    failure_reason = "failed on second attempt"
                elif uses == 2:
                    if timestamps:
                        elapsed_hrs = (
                            datetime.now() - max(timestamps)
                        ).total_seconds() / 3600.0
                        failure_reason = f"failed on third attempt after waiting {elapsed_hrs:.1f} hrs"
                    else:
                        failure_reason = "failed on third attempt"
                elif uses == 3:
                    failure_reason = "failed on fourth attempt"
                elif uses == 4:
                    if timestamps:
                        elapsed_hrs = (
                            datetime.now() - max(timestamps)
                        ).total_seconds() / 3600.0
                        failure_reason = f"failed on fifth attempt after waiting {elapsed_hrs:.1f} hrs"
                    else:
                        failure_reason = "failed on fifth attempt"
                else:
                    failure_reason = f"failed after {uses + 1} attempts"
            except:
                failure_reason = "failed"

            # Insert into familybot_failed_cards
            card_number = card_details.get("card_number")
            expiry = f"{card_details.get('expiry_month')}/{card_details.get('expiry_year')[2:]}"
            cvv = card_details.get("cvv")
            cursor.execute(
                "INSERT INTO familybot_failed_cards (server_ip, bot_type,date_time, card_number, expiry_month_year, cvv, country, reason_for_fail) VALUES (%s, %s,%s, %s, %s, %s, %s, %s)",
                (
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(),
                    card_number,
                    expiry,
                    cvv,
                    PREFERRED_SMS_COUNTRY,
                    failure_reason,
                ),
            )

            # Remove from processing_card_details
            cursor.execute(
                "DELETE FROM processing_card_details WHERE card_number = %s AND expiry_month_year = %s AND cvv = %s",
                (card_number, expiry, cvv),
            )

            conn.commit()
        finally:
            if conn is not None:
                conn.close()

    execute_db_action(db_action)


def get_next_card_old():
    all_cards = get_creditcard_details()
    # Load usage log
    usage = {}
    log_file = "logs/card_usage.log"
    if os.path.exists(log_file):
        with open(log_file, "r") as f:
            for line in f:
                parts = line.strip().split(",")
                if len(parts) == 4:
                    timestamp_str, card_num, expiry, cvv = parts
                    key = (card_num, expiry, cvv)
                    if key not in usage:
                        usage[key] = []
                    try:
                        usage[key].append(datetime.fromisoformat(timestamp_str))
                    except:
                        pass  # invalid timestamp

    # Now, for each card, check if can use
    available_cards = []
    fully_used = []

    # card = all_cards[0]
    for card in all_cards:
        card_num = card["card_number"]
        expiry = f"{card['expiry_month']}/{card['expiry_year']}"
        cvv = card["cvv"]
        key = (card_num, expiry, cvv)
        timestamps = sorted(usage.get(key, []))
        uses = len(timestamps)
        now = datetime.now()
        can_use = False
        if uses >= 5:
            fully_used.append(card)
            continue
        elif uses in [0, 1, 3]:
            can_use = True
        elif uses == 2:
            if timestamps and now > timestamps[-1] + timedelta(
                hours=CREDIT_CARD_INTERVAL_HRS
            ):
                can_use = True
        elif uses == 4:
            if timestamps and now > timestamps[-1] + timedelta(
                hours=CREDIT_CARD_INTERVAL_HRS
            ):
                can_use = True
        if can_use:
            available_cards.append(card)

    # If there are fully used, save them and remove from input
    if fully_used:
        os.makedirs("output_data", exist_ok=True)
        with open("output_data/fully_used_cards.txt", "a") as f:
            for card in fully_used:
                card_num = card["card_number"]
                expiry = f"{card['expiry_month']}/{card['expiry_year']}"
                cvv = card["cvv"]
                f.write(f"{card_num},{expiry},{cvv}\n")

        # Remove from input_data/card_details.txt
        with open("input_data/card_details.txt", "r") as f:
            lines = f.readlines()

        with open("input_data/card_details.txt", "w") as f:
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    card_num = parts[0].replace(" ", "")
                    exp_month = parts[1].split("/")[0].strip()
                    exp_year = "20" + parts[1].split("/")[1].strip()
                    cvv = parts[2]
                    expiry = f"{exp_month}/{exp_year}"
                    if any(
                        f"{c['card_number']},{c['expiry_month']}/{c['expiry_year']},{c['cvv']}"
                        == f"{card_num},{expiry},{cvv}"
                        for c in fully_used
                    ):
                        continue
                f.write(line + "\n")

    # Return the first available card
    if available_cards:
        return available_cards[0]
    else:
        return None


def get_next_card():
    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        try:
            cursor = conn.cursor(dictionary=True)

            all_cards = get_creditcard_details()

            # Load usage log from DB for preferred country only
            cursor.execute(
                "SELECT card_num, `exp_month/year`, cvv, use_datetime FROM familybot_card_usage_log WHERE LOWER(country) = %s",
                (PREFERRED_SMS_COUNTRY.lower(),),
            )
            usage_rows = cursor.fetchall()
            usage = {}
            for row in usage_rows:
                key = (str(row["card_num"]), row["exp_month/year"], str(row["cvv"]))
                if key not in usage:
                    usage[key] = []
                usage[key].append(row["use_datetime"])

            # Now, for each card, check if can use
            available_cards = []
            fully_used = []

            for card in all_cards:
                card_num = card["card_number"]
                expiry = f"{card['expiry_month']}/{card['expiry_year'][2:]}"  # MM/YY
                cvv = card["cvv"]
                key = (card_num, expiry, cvv)
                timestamps = sorted(usage.get(key, []))
                uses = len(timestamps)
                now = datetime.now()
                can_use = False
                if uses >= 5:
                    fully_used.append(card)
                    continue
                elif uses in [0, 1, 3]:
                    can_use = True
                elif uses == 2:
                    if timestamps and now > timestamps[-1] + timedelta(
                        hours=CREDIT_CARD_INTERVAL_HRS
                    ):
                        can_use = True
                elif uses == 4:
                    if timestamps and now > timestamps[-1] + timedelta(
                        hours=CREDIT_CARD_INTERVAL_HRS
                    ):
                        can_use = True
                if can_use:
                    available_cards.append(card)

            # For fully used, insert into familybot_fully_used_cards and delete from familybot_card_details
            for card in fully_used:
                expiry = f"{card['expiry_month']}/{card['expiry_year'][2:]}"
                cursor.execute(
                    "INSERT INTO familybot_fully_used_cards (server_ip, bot_type,date_time, card_number, expiry_month_year, cvv, country, name_on_card, address_line1, city, postal_code, state) VALUES (%s, %s,%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        card["card_number"],
                        expiry,
                        card["cvv"],
                        card.get("country", PREFERRED_SMS_COUNTRY),
                        card["name_on_card"],
                        card["address_line1"],
                        card["city"],
                        card["postal_code"],
                        card["state"],
                    ),
                )
                cursor.execute(
                    "DELETE FROM familybot_card_details WHERE card_number = %s AND expiry_month_year = %s AND cvv = %s",
                    (card["card_number"], expiry, card["cvv"]),
                )

            # Return the first available card, move to processing_card_details
            if available_cards:
                card = available_cards[0]
                expiry = f"{card['expiry_month']}/{card['expiry_year'][2:]}"
                cursor.execute(
                    "INSERT INTO processing_card_details (server_ip, bot_type,date_time,name_on_card, card_number, expiry_month_year, cvv,country, address_line1, city, state, postal_code) VALUES (%s, %s, %s,%s, %s,%s,%s, %s, %s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        card["name_on_card"],
                        card["card_number"],
                        expiry,
                        card["cvv"],
                        card.get("country", PREFERRED_SMS_COUNTRY),
                        card["address_line1"],
                        card["city"],
                        card["state"],
                        card["postal_code"],
                    ),
                )
                cursor.execute(
                    "DELETE FROM familybot_card_details WHERE card_number = %s AND expiry_month_year = %s AND cvv = %s",
                    (card["card_number"], expiry, card["cvv"]),
                )
                conn.commit()
                return card
            else:
                raise Exception("No available cards. retrying...")
        finally:
            conn.close()

    try:
        return execute_db_action(db_action)
    except Exception as e:
        print(f"Error in get_next_card: {e}")
        return None


def num_available_cards():
    conn = mysql.connector.connect(
        host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    try:
        cursor = conn.cursor(dictionary=True)

        all_cards = get_creditcard_details()

        # Load usage log from DB for preferred country only
        cursor.execute(
            "SELECT card_num, `exp_month/year`, cvv, use_datetime FROM familybot_card_usage_log WHERE LOWER(country) = %s",
            (PREFERRED_SMS_COUNTRY,),
        )
        usage_rows = cursor.fetchall()
        usage = {}
        for row in usage_rows:
            key = (str(row["card_num"]), row["exp_month/year"], str(row["cvv"]))
            if key not in usage:
                usage[key] = []
            usage[key].append(row["use_datetime"])

        # Now, for each card, check if can use
        available_cards = []
        fully_used = []

        for card in all_cards:
            card_num = card["card_number"]
            expiry = f"{card['expiry_month']}/{card['expiry_year'][2:]}"  # MM/YY
            cvv = card["cvv"]
            key = (card_num, expiry, cvv)
            timestamps = sorted(usage.get(key, []))
            uses = len(timestamps)
            now = datetime.now()
            can_use = False
            if uses >= 5:
                fully_used.append(card)
                continue
            elif uses in [0, 1, 3]:
                can_use = True
            elif uses == 2:
                if timestamps and now > timestamps[-1] + timedelta(
                    hours=CREDIT_CARD_INTERVAL_HRS
                ):
                    can_use = True
            elif uses == 4:
                if timestamps and now > timestamps[-1] + timedelta(
                    hours=CREDIT_CARD_INTERVAL_HRS
                ):
                    can_use = True
            if can_use:
                available_cards.append(card)

        return len(available_cards), available_cards

    finally:
        conn.close()


def click_signin_on_adding_card(driver):
    try:
        SIGNIN_ELEMENT = (
            By.TAG_NAME,
            "h2",
        )

        signin_elements = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(SIGNIN_ELEMENT)
        )

        if "for added security, please sign in to continue with your purchase." in [
            i.text.lower() for i in signin_elements
        ]:
            time.sleep(1)
            SIGNIN_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[type="button"]',
            )

            signin_btn_elements = WebDriverWait(driver, wait_time).until(
                EC.presence_of_all_elements_located(SIGNIN_BTN_ELEMENT)
            )

            for btn in signin_btn_elements:
                if btn.text.lower().strip() == "sign in":
                    btn.click()
                    time.sleep(1)

                    return True
        return False
    except:
        return False


def credit_card_is_declined(driver):
    try:
        SIGNIN_ELEMENT = (
            By.CSS_SELECTOR,
            'span[data-automation-id="error-message"]',
        )

        error_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(SIGNIN_ELEMENT)
        )

        return True if [i for i in error_element if i.text != ""] else False
    except:
        try:
            EXPIRY_ELEMENT = (
                By.CSS_SELECTOR,
                'div[id*="error-expiryGroup"][aria-hidden="false"]',
            )

            error_element = WebDriverWait(driver, wait_time / 2).until(
                EC.visibility_of_all_elements_located(EXPIRY_ELEMENT)
            )

            return True if [i for i in error_element] else False

        except:
            # return False
            try:
                ERROR_ELEMENT = (
                    By.CSS_SELECTOR,
                    'span[class*="ms-MessageBar-innerText"]',
                )

                error_element = WebDriverWait(driver, 1).until(
                    EC.visibility_of_element_located(ERROR_ELEMENT)
                )
                if "sorry, something went wrong" in error_element.text.lower():
                    return True
                else:
                    return False

                # return True if [i for i in error_element] else False

            except:
                return False


def affirm_card_is_added(driver, cardholder_name):
    try:
        retries = 0
        while retries < 10:
            try:
                AFFIRM_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[id="input_id"]',
                )

                affirm_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(AFFIRM_ELEMENT)
                )

                if cardholder_name.lower() in affirm_element.text.lower():
                    return True

                else:
                    ERROR_ELEMENT = (
                        By.CSS_SELECTOR,
                        'span[class*="ms-MessageBar-innerText"]',
                    )

                    error_element = WebDriverWait(driver, wait_time).until(
                        EC.visibility_of_element_located(ERROR_ELEMENT)
                    )
                    if "sorry, something went wrong" in error_element.text.lower():
                        return False

            except:
                try:
                    SAVE_BUTTON_ELEMENT = (
                        By.CSS_SELECTOR,
                        'button[aria-label="Save"]',
                    )
                    save_button_element = WebDriverWait(driver, 1).until(
                        EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
                    )
                    save_button_element.click()
                except:
                    try:
                        ERROR_ELEMENT = (
                            By.CSS_SELECTOR,
                            'span[class*="ms-MessageBar-innerText"]',
                        )

                        error_element = WebDriverWait(driver, 1).until(
                            EC.visibility_of_element_located(ERROR_ELEMENT)
                        )
                        if "sorry, something went wrong" in error_element.text.lower():
                            return False

                    except:
                        pass

            retries += 1
        return False

    except:
        return False


def affirm_congrats_card_added(driver):
    try:
        time_in_sec = 200
        while time_in_sec > 0:
            try:
                AFFIRM_CONGRATS_ELEMENT = (
                    By.CSS_SELECTOR,
                    'h1[class^="postTransactionTitle"]',
                )

                affirm_congrats_element = WebDriverWait(driver, 1).until(
                    EC.visibility_of_element_located(AFFIRM_CONGRATS_ELEMENT)
                )

                if "welcome to microsoft 365" in affirm_congrats_element.text.lower():
                    time.sleep(2)
                    return True

            except:
                try:
                    AFFIRM_CONGRATS_ELEMENT = (
                        By.CSS_SELECTOR,
                        'span[class*="errorText"]',
                    )

                    affirm_congrats_element = WebDriverWait(driver, 1).until(
                        EC.visibility_of_element_located(AFFIRM_CONGRATS_ELEMENT)
                    )

                    if (
                        "there is an issue with your payment method"
                        in affirm_congrats_element.text.lower()
                    ):
                        time.sleep(2)
                        return False

                except:
                    pass

            time.sleep(1)
            time_in_sec -= 1

        return False

    except:
        return False


def affirm_congrats_card_added_italy(driver):
    try:
        time_in_sec = 200
        while time_in_sec > 0:
            try:
                _check_shutdown_requested()
                AFFIRM_CONGRATS_ELEMENT = (
                    By.CSS_SELECTOR,
                    'h2[role="presentation"]',
                )

                AFFIRM_CONGRATS_ELEMENT1 = (By.CSS_SELECTOR, 'h1[id*="title"]')

                START_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[id*="primaryButton"]',
                )

                CONTINUE_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'div[data-testid="ModalContent"] >div button',
                )
                try:
                    affirm_congrats_element = WebDriverWait(driver, 1).until(
                        EC.visibility_of_element_located(AFFIRM_CONGRATS_ELEMENT)
                    )
                except:
                    affirm_congrats_element = WebDriverWait(driver, 1).until(
                        EC.visibility_of_element_located(AFFIRM_CONGRATS_ELEMENT1)
                    )

                if (
                    (
                        "grazie per esserti abbonato a microsoft 365"
                        in affirm_congrats_element.text.lower()
                    )
                    or (
                        "thank you for subscribing to microsoft 365"
                        in affirm_congrats_element.text.lower()
                    )
                    or ("microsoft 365" in affirm_congrats_element.text.lower())
                ):
                    time.sleep(2)
                    try:
                        start_btn_element = WebDriverWait(driver, 1).until(
                            EC.visibility_of_element_located(START_BTN_ELEMENT)
                        )

                        start_btn_element.click()
                    except:
                        pass
                    try:
                        continue_btn_element = WebDriverWait(driver, 1).until(
                            EC.visibility_of_element_located(CONTINUE_BTN_ELEMENT)
                        )

                        continue_btn_element.click()
                    except:
                        pass

                    return True

            except:
                _check_shutdown_requested()
                try:
                    AFFIRM_CONGRATS_ELEMENT = (
                        By.CSS_SELECTOR,
                        'span[class*="errorText"]',
                    )

                    affirm_congrats_element = WebDriverWait(driver, 1).until(
                        EC.visibility_of_element_located(AFFIRM_CONGRATS_ELEMENT)
                    )

                    if (
                        "there is an issue with your payment method"
                        in affirm_congrats_element.text.lower()
                    ):
                        time.sleep(2)
                        return False

                except:
                    pass

            time.sleep(1)
            time_in_sec -= 1

        return False

    except:
        return False


def store_extracted_link(new_profile_data, link, card_details_dict):
    try:
        email = new_profile_data.get("email")
        recovery_email = new_profile_data.get("recovery_email")
        password = new_profile_data.get("pass")
        # with open("output_data/extracted_family_links_with_email.txt", "a") as f:
        #     f.write(f"{email}:{password}:{recovery_email}:{link}\n")

        # with open("output_data/extracted_family_links_pure.txt", "a") as f:
        #     f.write(f"{link}\n")

        def db_action():
            conn = None
            try:
                conn = mysql.connector.connect(
                    host=DB_HOST,
                    user=DB_USER,
                    password=DB_PASSWORD,
                    database=DB_NAME,
                )
                cursor = conn.cursor()
                insert_values = (
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(),
                    email,
                    password,
                    recovery_email,
                    link,
                    PREFERRED_SMS_COUNTRY,
                )

                insert_values_history = (
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(),
                    email,
                    password,
                    recovery_email,
                    link,
                    PREFERRED_SMS_COUNTRY,
                    card_details_dict.get("card_number", ""),
                )

                cursor.execute(
                    "INSERT INTO familybot_extracted_family_links (server_ip, bot_type, date_time, email, pass, recovery, link, country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    insert_values,
                )
                cursor.execute(
                    "INSERT INTO familybot_extracted_family_links_history (server_ip, bot_type, date_time, email, pass, recovery, link, country, card_number) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    insert_values_history,
                )
                conn.commit()
            finally:
                if conn is not None:
                    conn.close()

        try:
            execute_db_action(db_action)
        except Exception as db_e:
            print(
                f"Error inserting extracted link into DB for {email}. Link: {link}\nDB Error: {db_e}"
            )
    except Exception as E:
        print(f"Error storing extracted link for {email}. Link: {link}\nError: {E}")


def store_re_extracted_link(new_profile_data, link, removed_emails):
    def db_action():
        email = new_profile_data.get("email")
        recovery_email = new_profile_data.get("recovery")
        password = new_profile_data.get("pass")

        times_used = 5 - len(removed_emails)

        conn = mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
        )
        cursor = conn.cursor()

        insert_values = (
            SERVER_IP,
            BOT_TYPE,
            datetime.now(tz=timezone.utc),
            email,
            password,
            recovery_email,
            link,
            PREFERRED_SMS_COUNTRY,
        )

        insert_values_history = (
            SERVER_IP,
            BOT_TYPE,
            datetime.now(tz=timezone.utc),
            email,
            password,
            recovery_email,
            link,
            PREFERRED_SMS_COUNTRY,
            "re_extracted",
        )

        insert_removed_members_values = [
            (SERVER_IP, BOT_TYPE, datetime.now(tz=timezone.utc), i)
            for i in removed_emails
        ]

        # DELETE RECORDS OF THIS LINK IF EXISTS IN familybot_extracted_family_links AND LINK_STATS TABLES
        cursor.execute(
            "DELETE FROM familybot_extracted_family_links WHERE link = %s",
            (link,),
        )

        # print(f"Deleted records for link: {link} from familybot_extracted_family_links")
        # cursor.execute(
        #     "DELETE FROM familybot_extracted_family_links_history WHERE link = %s",
        #     (link,),
        # )

        # print(
        #     f"Deleted records for link: {link} from familybot_extracted_family_links_history"
        # )
        cursor.execute("DELETE FROM link_stats WHERE link = %s", (link,))
        # print(f"Deleted record for link_stats table: {link}")

        cursor.execute(
            "INSERT INTO link_stats(server_ip, bot_type, date_time, link, times_used) VALUES(%s,%s,%s,%s,%s)",
            (SERVER_IP, BOT_TYPE, datetime.now(tz=timezone.utc), link, times_used),
        )

        # print(f"Inserted records into link-stats: {link} - times-used:{times_used}")
        cursor.execute(
            "INSERT INTO familybot_extracted_family_links (server_ip, bot_type, date_time, email, pass, recovery, link, country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            insert_values,
        )

        # print(f"Inserted record for link: {link} into familybot_extracted_family_links")
        cursor.execute(
            "INSERT INTO familybot_extracted_family_links_history (server_ip, bot_type, date_time, email, pass, recovery, link, country, card_number) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            insert_values_history,
        )
        # print(
        #     f"Inserted record for link: {link} into familybot_extracted_family_links_history"
        # )

        # for i in insert_removed_members_values:
        #     cursor.execute(
        #         "INSERT INTO familybot_removed_family_members (server_ip, bot_type, date_time, email) VALUES (%s, %s, %s, %s)",
        #         i,
        #     )
        # print(f"Inserted record for insert_removed_members_values: {i[-1]}")
        conn.commit()
        print(f"{email} : Committed changes for link: {link} into DB")

        if conn is not None:
            conn.close()

        return True

    try:
        email = "unidentified"
        email = new_profile_data.get("email")

        return execute_db_action(db_action)
    except Exception as db_e:
        print(
            f"Error inserting extracted link into DB for {email}. Link: {link}\nDB Error: {db_e}"
        )


# def store_re_extracted_link_sb(new_profile_data, link, removed_emails):
#     def db_action():
#         email = new_profile_data.get("email")
#         recovery_email = new_profile_data.get("recovery")
#         password = new_profile_data.get("pass")
#         times_used = 0
#         conn = mysql.connector.connect(
#             host=DB_HOST,
#             user=DB_USER,
#             password=DB_PASSWORD,
#             database=DB_NAME,
#         )
#         cursor = conn.cursor()
#         insert_values = (
#             SERVER_IP,
#             BOT_TYPE,
#             datetime.now(tz=timezone.utc),
#             email,
#             password,
#             recovery_email,
#             link,
#             PREFERRED_SMS_COUNTRY,
#         )
#         insert_values_history = (
#             SERVER_IP,
#             BOT_TYPE,
#             datetime.now(tz=timezone.utc),
#             email,
#             password,
#             recovery_email,
#             link,
#             PREFERRED_SMS_COUNTRY,
#             "re_extracted",
#         )
#         insert_removed_members_values = [
#             (SERVER_IP, BOT_TYPE, datetime.now(tz=timezone.utc), i)
#             for i in removed_emails
#         ]
#         cursor.execute(
#             "DELETE FROM familybot_extracted_family_links WHERE link = %s",
#             (link,),
#         )
#         cursor.execute("DELETE FROM link_stats WHERE link = %s", (link,))
#         cursor.execute(
#             "INSERT INTO link_stats(server_ip, bot_type, date_time, link, times_used) VALUES(%s,%s,%s,%s,%s)",
#             (SERVER_IP, BOT_TYPE, datetime.now(tz=timezone.utc), link, times_used),
#         )
#         cursor.execute(
#             "INSERT INTO familybot_extracted_family_links (server_ip, bot_type, date_time, email, pass, recovery, link, country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
#             insert_values,
#         )
#         cursor.execute(
#             "INSERT INTO familybot_extracted_family_links_history (server_ip, bot_type, date_time, email, pass, recovery, link, country, card_number) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
#             insert_values_history,
#         )
#         conn.commit()
#         print(f"{email} : Committed changes for link: {link} into DB")
#         if conn is not None:
#             conn.close()
#         return True

#     try:
#         email = "unidentified"
#         email = new_profile_data.get("email")
#         return execute_db_action(db_action)
#     except Exception as db_e:
#         print(
#             f"Error inserting extracted link into DB for {email}. Link: {link}\nDB Error: {db_e}"
#         )


def add_billing(driver, new_profile_data, card_details_dict):
    try:
        ADDRESS_LINE1_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="address_line1"]',
        )
        CITY_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="city"]',
        )
        STATE_CLICK_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="input_region"]',
        )

        STATE_OPTIONS_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id*="input_region-list"]',
        )

        POSTAL_CODE_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="postal_code"]',
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Save"]',
        )

        ADD_BILLING_ADDRESS_BTN = (
            By.CSS_SELECTOR,
            'button[aria-label="Add billing address"]',
        )

        billing_address = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADD_BILLING_ADDRESS_BTN)
        )

        if "add billing address" in billing_address.text.lower():
            print("Billing address Required. Filling details...")
            billing_address.click()
            time.sleep(1)
        else:
            return True

        email_address = new_profile_data.get("email")

        current_status = "entering address line 1"

        address_line1_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADDRESS_LINE1_ELEMENT)
        )
        address_line1_element.clear()
        time.sleep(0.5)
        address_line1_element.send_keys(card_details_dict.get("address_line1"))
        print(
            f"{email_address} : Entered address line 1: {card_details_dict.get('address_line1')}"
        )
        time.sleep(0.5)
        current_status = "entering city"

        city_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CITY_ELEMENT)
        )
        city_element.clear()
        time.sleep(0.5)
        city_element.send_keys(card_details_dict.get("city"))
        print(f"{email_address} : Entered city: {card_details_dict.get('city')}")
        time.sleep(0.5)

        if PREFERRED_SMS_COUNTRY.lower() in ["united states", "italy"]:
            current_status = "entering state"

            state_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(STATE_CLICK_ELEMENT)
            )

            time.sleep(3)
            state_element.click()
            time.sleep(0.5)

            state_options_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(STATE_OPTIONS_ELEMENT)
            )

            city_element = [
                i
                for i in state_options_element
                if i.text.lower() == card_details_dict.get("state", "").lower()
            ][0]

            # scroll into view
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                city_element,
            )
            time.sleep(1)
            city_element.click()

            print(f"{email_address} : Entered state: {card_details_dict.get('state')}")
            time.sleep(0.5)

        current_status = "entering postal code"
        postal_code_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(POSTAL_CODE_ELEMENT)
        )
        postal_code_element.clear()
        time.sleep(0.5)
        postal_code_element.send_keys(card_details_dict.get("postal_code"))
        print(
            f"{email_address} : Entered postal code: {card_details_dict.get('postal_code')}"
        )
        time.sleep(0.5)
        current_status = "clicking save button"
        save_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )

        save_button_element.click()
        print(f"{email_address} : Clicked save button")
        return True
    except:
        return True


def get__premium(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        # password = new_profile_data.get("pass")
        # recovery_email = new_profile_data.get("recovery_email")

        current_status = "getting card details"
        try:
            card_details_dict = get_processing_card()
            # get_next_card()
            if not card_details_dict:
                print(
                    f"{email_address} : No available cards to use. Check logs/card_usage.log and output_data/fully_used_cards.txt for more info."
                )
                return False, "No available cards to use"
        except Exception as E:
            print(f"{email_address} : Error getting next card: {E}")
            return False, current_status

        print(f"{email_address} : Using card: {card_details_dict.get('card_number')}")

        if PREFERRED_SMS_COUNTRY.lower() == "poland2":
            country_ = "poland"

        driver.get("https://account.microsoft.com/services/")
        time.sleep(1)

        current_status = "clicking premium element"
        PREMIUM_ELEMENT = (
            By.CSS_SELECTOR,
            'button[data-bi-id="Office_Upsells_Try"]',
        )

        premium_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(PREMIUM_ELEMENT)
        )
        premium_element.click()

        time.sleep(1)
        current_status = "selecting premium subscription"
        PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS = (
            By.CSS_SELECTOR,
            'div[class^="buttonsWrapper"] > button',
        )
        premium_subscriptions_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS)
        )[1]
        premium_subscriptions_element.click()
        current_status = "clicking signin on adding card"
        click_signin_on_adding_card(driver)

        # click checkbox
        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() != "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                try:
                    current_status = "clicking checkbox"
                    time.sleep(1)
                    CHECKBOX_ELEMENT = (
                        By.CSS_SELECTOR,
                        'i[data-icon-name="CheckMark"]',
                    )
                    checkbox_element = WebDriverWait(driver, wait_time).until(
                        EC.presence_of_element_located(CHECKBOX_ELEMENT)
                    )
                    driver.execute_script(
                        "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                        checkbox_element,
                    )
                    time.sleep(1)
                    checkbox_element.click()
                except:
                    pass

        time.sleep(1)
        # click next btn
        current_status = "clicking next button after checkbox"
        NEXT_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Next"]',
        )
        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        time.sleep(1)

        # click card btn
        current_status = "clicking card button"

        CARD_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Debit card or credit card"]',
        )
        try:
            card_btn_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )
        except:
            CARD_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Credit card or debit card"]',
            )
            card_btn_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )

        card_btn_element.click()
        time.sleep(1)

        # INPUT ELEMENTS FOR CARD DETAILS
        current_status = "entering card details"
        CREDIT_CARD_NUMBER_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountToken"]',
        )
        NAME_ON_CARD_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountHolderName"]',
        )

        EXPIRY_MONTH_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryMonth-option"]',
        )

        EXPIRY_YEAR_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryYear-option"]',
        )
        CVV_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="cvvToken"]',
        )

        ADDRESS_LINE1_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="address_line1"]',
        )
        CITY_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="city"]',
        )
        STATE_CLICK_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="input_region"]',
        )

        STATE_OPTIONS_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id*="input_region-list"]',
        )

        POSTAL_CODE_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="postal_code"]',
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Save"]',
        )

        SCROLL_DOWN_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Scroll Down"]',
        )

        START_TRIAL_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Start trial, pay later"]',
        )

        START_TRIAL2_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Subscribe"]',
        )
        # ENTERING CARD DETAILS
        current_status = "entering card number"
        card_number_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREDIT_CARD_NUMBER_ELEMENT)
        )
        card_number_element.clear()
        time.sleep(0.5)
        card_number_element.send_keys(
            card_details_dict.get("card_number").replace(" ", "")
        )
        print(
            f"{email_address} : Entered card number: {card_details_dict.get('card_number')}"
        )

        time.sleep(0.5)
        current_status = "entering name on card"
        name_on_card_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NAME_ON_CARD_ELEMENT)
        )
        name_on_card_element.clear()
        time.sleep(1)
        name_on_card_element.send_keys(card_details_dict.get("name_on_card"))
        print(
            f"{email_address} : Entered name on card: {card_details_dict.get('name_on_card')}"
        )

        time.sleep(1)

        # use keyboard to press tab and enter

        print(
            f"{email_address} : Selecting expiry month: {card_details_dict.get('expiry_month')}"
        )

        # expiry_month_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_MONTH_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_month_element,
        # )
        # time.sleep(0.5)
        # expiry_month_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1.3)

        # button[data-index=f"{int(card_details_dict.get('expiry_month'))-1}"] element
        current_status = "selecting expiry month"
        print(f"{email_address} : Selecting expiry month option")
        expiry_month_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_month")) - 1}"]""",
                )
            )
        )
        expiry_month_option_element.click()
        print(
            f"{email_address} : Selected expiry month: {card_details_dict.get('expiry_month')}"
        )

        time.sleep(1)
        current_status = "selecting expiry year"
        # expiry_year_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_YEAR_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_year_element,
        # )
        # time.sleep(0.5)
        # expiry_year_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1)
        expiry_year_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_year")) - 2026}"]""",
                )
            )
        )
        expiry_year_option_element.click()
        print(
            f"{email_address} : Selected expiry year: {card_details_dict.get('expiry_year')}"
        )
        time.sleep(0.5)
        current_status = "entering cvv"
        cvv_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CVV_ELEMENT)
        )
        cvv_element.clear()
        time.sleep(0.5)
        cvv_element.send_keys(card_details_dict.get("cvv"))
        print(f"{email_address} : Entered CVV: {card_details_dict.get('cvv')}")
        time.sleep(1)

        current_status = "entering address line 1"
        address_line1_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADDRESS_LINE1_ELEMENT)
        )
        address_line1_element.clear()
        time.sleep(0.5)
        address_line1_element.send_keys(card_details_dict.get("address_line1"))
        print(
            f"{email_address} : Entered address line 1: {card_details_dict.get('address_line1')}"
        )
        time.sleep(0.5)
        current_status = "entering city"

        city_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CITY_ELEMENT)
        )
        city_element.clear()
        time.sleep(0.5)
        city_element.send_keys(card_details_dict.get("city"))
        print(f"{email_address} : Entered city: {card_details_dict.get('city')}")
        time.sleep(0.5)
        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() in ["united states", "italy"]:
            current_status = "entering state"

            state_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(STATE_CLICK_ELEMENT)
            )

            time.sleep(3)
            state_element.click()
            time.sleep(0.5)

            state_options_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(STATE_OPTIONS_ELEMENT)
            )

            city_element = [
                i
                for i in state_options_element
                if i.text.lower() == card_details_dict.get("state", "").lower()
            ][0]

            # scroll into view
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                city_element,
            )
            time.sleep(1)
            city_element.click()

            print(f"{email_address} : Entered state: {card_details_dict.get('state')}")
            time.sleep(0.5)

        current_status = "entering postal code"
        postal_code_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(POSTAL_CODE_ELEMENT)
        )
        postal_code_element.clear()
        time.sleep(0.5)
        postal_code_element.send_keys(card_details_dict.get("postal_code"))
        print(
            f"{email_address} : Entered postal code: {card_details_dict.get('postal_code')}"
        )
        time.sleep(0.5)

        current_status = "clicking save button"
        save_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )
        save_button_element.click()
        print(f"{email_address} : Clicked save button")

        current_status = "checking if card is declined"
        _check_shutdown_requested()
        if credit_card_is_declined(driver):
            print(f"{email_address} : Card was declined")
            # log_card_usage(card_details_dict)
            mark_card_failed(card_details_dict)

            return False, "Card was declined"
        else:
            print(f"{email_address} : Card not declined.")

        current_status = "checking if card is added to payments"
        if affirm_card_is_added(driver, card_details_dict.get("name_on_card")):
            print(f"{email_address} : Affirm Card added to payments successfully.")
        else:
            print(f"{email_address} : Card not added to payments.")
            return False, "Card not added to payments"

        current_status = "Add billing address if prompted"
        _check_shutdown_requested()
        add_billing(driver, new_profile_data, card_details_dict)

        time.sleep(2)
        try:
            current_status = "clicking scroll down button"
            scroll_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(SCROLL_DOWN_BUTTON_ELEMENT)
            )

            scroll_button_element.click()
            print(f"{email_address} : Clicked scroll down button")
        except:
            pass

        # click checkbox
        if PREFERRED_SMS_COUNTRY.lower() == "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                pass

        current_status = "clicking start trial button"
        _check_shutdown_requested()
        try:
            time.sleep(4)
            print(f"{email_address} : Clicking start trial button")

            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            time.sleep(0.5)
            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            start_trial_button_element.click()
            print(f"{email_address} : Clicked start trial button")
        except:
            try:
                time.sleep(4)
                print(f"{email_address} : Clicking start trial button")

                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL2_BUTTON_ELEMENT)
                )
                time.sleep(0.5)
                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL2_BUTTON_ELEMENT)
                )
                start_trial_button_element.click()
                print(f"{email_address} : Clicked start trial button")
            except:
                pass

        current_status = "checking if card is authorized"
        _check_shutdown_requested()
        print(f"{email_address} : Waiting 5 minutes for card authorization...")
        if not affirm_congrats_card_added(driver):
            print(
                f"{email_address} : Card not authorized or payment method issue error"
            )
            return False, "card not authorized"
        else:
            log_card_usage(card_details_dict)

        time.sleep(2)

        try:
            current_status = "clicking start sharing button"
            START_SHARING_ELEMENT = (
                By.CSS_SELECTOR,
                'button[type="button"]',
            )
            name_on_card_elements = WebDriverWait(driver, wait_time).until(
                EC.presence_of_all_elements_located(START_SHARING_ELEMENT)
            )

            [i for i in name_on_card_elements if i.text.lower() == "start sharing"][
                0
            ].click()
            print(f"{email_address} : Clicked start sharing button")
        except:
            print(f"{email_address} : Start sharing button not found")
            return False, "error clicking start sharing button"

        time.sleep(2)
        try:
            current_status = "clicking share button"
            SHARE_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Share subscription"]',
            )

            COPY_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Copy link"]',
            )

            LINK_INPUT_ELEMENT = (
                By.CSS_SELECTOR,
                'input[aria-label="Sharing link"]',
            )

            share_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(SHARE_ELEMENT)
            )
            # scroll into center view
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", share_btn_element
            )
            time.sleep(1)

            share_btn_element.click()
            print(f"{email_address} : Clicked share button")
            time.sleep(2)
            current_status = "clicking copy link button"
            copy_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(COPY_BUTTON_ELEMENT)
            )
            copy_btn_element.click()
            print(f"{email_address} : Clicked copy link button")

            time.sleep(5)
            current_status = "retrieving sharing link"
            link_input_element = WebDriverWait(driver, wait_time + 40).until(
                EC.visibility_of_element_located(LINK_INPUT_ELEMENT)
            )
            link = link_input_element.get_attribute("value")
            print(f"{email_address} : Retrieved sharing link: {link}")
            store_extracted_link(new_profile_data, link, card_details_dict)
            time.sleep(4)

            print(f"{email_address} : Stored extracted link successfully")
            return True, "Success"
        except Exception as E:
            print(f"{email_address} : Error copying sharing link: {E}")
            return False, "Error copying sharing link"

    except Exception as E:
        print(
            f"{email_address} : Exception error occurred at step: {current_status}:\nError: {E} "
        )
        # create screenshot directory if not exists
        try:
            os.makedirs("../utils/screenshots", exist_ok=True)
            driver.save_screenshot(
                f"../utils/screenshots/{email_address.split('@')[0]}_{current_status}_error.png".replace(
                    " ", "_"
                )
                .replace(":", "")
                .replace("@", "")
            )
        except:
            pass
        return False, f"Error occurred: {E} at step: {current_status}"
    finally:
        try:
            if current_status != "checking if card is declined":
                return_card_to_familybot_card_details(card_details_dict)
        except Exception as E:
            print(f"Error returning card to familybot_card_details: {E}")


def get__premium_italy_1(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        # password = new_profile_data.get("pass")
        # recovery_email = new_profile_data.get("recovery_email")

        current_status = "getting card details"
        try:
            card_details_dict = get_processing_card()
            # get_next_card()
            if not card_details_dict:
                print(
                    f"{email_address} : No available cards to use. Check logs/card_usage.log and output_data/fully_used_cards.txt for more info."
                )
                return False, "No available cards to use"
        except Exception as E:
            print(f"{email_address} : Error getting next card: {E}")
            return False, current_status

        print(f"{email_address} : Using card: {card_details_dict.get('card_number')}")

        if PREFERRED_SMS_COUNTRY.lower() == "poland2":
            country_ = "poland"

        driver.get("https://www.microsoft.com/it-it/microsoft-365/try")
        time.sleep(3)
        driver.refresh()
        time.sleep(3)

        current_status = "clicking premium element"
        PREMIUM_ELEMENT = (
            By.CSS_SELECTOR,
            'a[aria-label*="Microsoft 365 Family."]',
        )

        premium_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(PREMIUM_ELEMENT)
        )
        premium_element.click()

        time.sleep(1)
        # current_status = "selecting premium subscription"
        # PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS = (
        #     By.CSS_SELECTOR,
        #     'div[class^="buttonsWrapper"] > button',
        # )
        # premium_subscriptions_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_all_elements_located(PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS)
        # )[1]
        # premium_subscriptions_element.click()
        # current_status = "clicking signin on adding card"
        # click_signin_on_adding_card(driver)

        # click checkbox
        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() != "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                try:
                    current_status = "clicking checkbox"
                    time.sleep(1)
                    CHECKBOX_ELEMENT = (
                        By.CSS_SELECTOR,
                        'i[data-icon-name="CheckMark"]',
                    )
                    checkbox_element = WebDriverWait(driver, wait_time).until(
                        EC.presence_of_element_located(CHECKBOX_ELEMENT)
                    )
                    driver.execute_script(
                        "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                        checkbox_element,
                    )
                    time.sleep(1)
                    checkbox_element.click()
                except:
                    pass

        time.sleep(1)
        # click next btn
        current_status = "clicking next button after checkbox"
        NEXT_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Avanti"]',
        )
        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        time.sleep(1)

        # click card btn
        current_status = "clicking card button"

        CARD_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Carta di credito o di debito"]',
        )
        try:
            card_btn_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )
        except:
            try:
                CARD_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[aria-label="Credit card or debit card"]',
                )
                card_btn_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(CARD_BTN_ELEMENT)
                )
            except:
                pass

        card_btn_element.click()
        time.sleep(1)

        # INPUT ELEMENTS FOR CARD DETAILS
        current_status = "entering card details"
        CREDIT_CARD_NUMBER_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountToken"]',
        )
        NAME_ON_CARD_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountHolderName"]',
        )

        EXPIRY_MONTH_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryMonth-option"]',
        )

        EXPIRY_YEAR_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryYear-option"]',
        )
        CVV_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="cvvToken"]',
        )

        ADDRESS_LINE1_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="address_line1"]',
        )
        CITY_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="city"]',
        )
        STATE_CLICK_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="input_region"]',
        )

        STATE_OPTIONS_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id*="input_region-list"]',
        )

        POSTAL_CODE_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="postal_code"]',
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Salva"]',
        )

        SCROLL_DOWN_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Scroll Down"]',
        )

        START_TRIAL_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label*="Avvia la versione di prova, paga in seguito"]',
        )

        START_TRIAL2_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Subscribe"]',
        )

        # ENTERING CARD DETAILS
        current_status = "entering card number"
        card_number_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREDIT_CARD_NUMBER_ELEMENT)
        )
        card_number_element.clear()
        time.sleep(0.5)
        card_number_element.send_keys(
            card_details_dict.get("card_number").replace(" ", "")
        )
        print(
            f"{email_address} : Entered card number: {card_details_dict.get('card_number')}"
        )

        time.sleep(0.5)
        current_status = "entering name on card"
        name_on_card_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NAME_ON_CARD_ELEMENT)
        )
        name_on_card_element.clear()
        time.sleep(1)
        name_on_card_element.send_keys(card_details_dict.get("name_on_card"))
        print(
            f"{email_address} : Entered name on card: {card_details_dict.get('name_on_card')}"
        )

        time.sleep(1)

        # use keyboard to press tab and enter

        print(
            f"{email_address} : Selecting expiry month: {card_details_dict.get('expiry_month')}"
        )

        # expiry_month_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_MONTH_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_month_element,
        # )
        # time.sleep(0.5)
        # expiry_month_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1.3)

        # button[data-index=f"{int(card_details_dict.get('expiry_month'))-1}"] element
        current_status = "selecting expiry month"
        print(f"{email_address} : Selecting expiry month option")
        expiry_month_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_month")) - 1}"]""",
                )
            )
        )
        expiry_month_option_element.click()
        print(
            f"{email_address} : Selected expiry month: {card_details_dict.get('expiry_month')}"
        )

        time.sleep(1)
        current_status = "selecting expiry year"
        # expiry_year_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_YEAR_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_year_element,
        # )
        # time.sleep(0.5)
        # expiry_year_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1)
        expiry_year_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_year")) - 2026}"]""",
                )
            )
        )
        expiry_year_option_element.click()
        print(
            f"{email_address} : Selected expiry year: {card_details_dict.get('expiry_year')}"
        )
        time.sleep(0.5)
        current_status = "entering cvv"
        cvv_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CVV_ELEMENT)
        )
        cvv_element.clear()
        time.sleep(0.5)
        cvv_element.send_keys(card_details_dict.get("cvv"))
        print(f"{email_address} : Entered CVV: {card_details_dict.get('cvv')}")
        time.sleep(1)

        current_status = "entering address line 1"
        address_line1_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADDRESS_LINE1_ELEMENT)
        )
        address_line1_element.clear()
        time.sleep(0.5)
        address_line1_element.send_keys(card_details_dict.get("address_line1"))
        print(
            f"{email_address} : Entered address line 1: {card_details_dict.get('address_line1')}"
        )
        time.sleep(0.5)
        current_status = "entering city"

        city_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CITY_ELEMENT)
        )
        city_element.clear()
        time.sleep(0.5)
        city_element.send_keys(card_details_dict.get("city"))
        print(f"{email_address} : Entered city: {card_details_dict.get('city')}")
        time.sleep(0.5)
        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() in ["united states", "italy"]:
            current_status = "entering state"

            state_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(STATE_CLICK_ELEMENT)
            )

            time.sleep(3)
            state_element.click()
            time.sleep(0.5)

            state_options_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(STATE_OPTIONS_ELEMENT)
            )

            city_element = [
                i
                for i in state_options_element
                if i.text.lower() == card_details_dict.get("state", "").lower()
            ][0]

            # scroll into view
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                city_element,
            )
            time.sleep(1)
            city_element.click()

            print(f"{email_address} : Entered state: {card_details_dict.get('state')}")
            time.sleep(0.5)

        current_status = "entering postal code"
        postal_code_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(POSTAL_CODE_ELEMENT)
        )
        postal_code_element.clear()
        time.sleep(0.5)
        postal_code_element.send_keys(card_details_dict.get("postal_code"))
        print(
            f"{email_address} : Entered postal code: {card_details_dict.get('postal_code')}"
        )
        time.sleep(0.5)

        current_status = "clicking save button"
        save_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )
        save_button_element.click()
        print(f"{email_address} : Clicked save button")

        current_status = "checking if card is declined"
        _check_shutdown_requested()
        if credit_card_is_declined(driver):
            print(f"{email_address} : Card was declined")
            # log_card_usage(card_details_dict)
            mark_card_failed(card_details_dict)

            return False, "Card was declined"
        else:
            print(f"{email_address} : Card not declined.")

        current_status = "checking if card is added to payments"
        if affirm_card_is_added(driver, card_details_dict.get("name_on_card")):
            print(f"{email_address} : Affirm Card added to payments successfully.")
        else:
            print(f"{email_address} : Card not added to payments.")
            return False, "Card not added to payments"

        current_status = "Add billing address if prompted"
        _check_shutdown_requested()
        add_billing(driver, new_profile_data, card_details_dict)

        time.sleep(2)
        try:
            current_status = "clicking scroll down button"
            scroll_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(SCROLL_DOWN_BUTTON_ELEMENT)
            )

            scroll_button_element.click()
            print(f"{email_address} : Clicked scroll down button")
        except:
            pass

        # click checkbox
        if PREFERRED_SMS_COUNTRY.lower() == "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                pass

        current_status = "clicking start trial button"
        _check_shutdown_requested()
        try:
            time.sleep(4)
            print(f"{email_address} : Clicking start trial button")

            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            time.sleep(0.5)
            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            start_trial_button_element.click()
            print(f"{email_address} : Clicked start trial button")
        except:
            try:
                time.sleep(4)
                print(f"{email_address} : Clicking start trial button")

                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL2_BUTTON_ELEMENT)
                )
                time.sleep(0.5)
                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL2_BUTTON_ELEMENT)
                )
                start_trial_button_element.click()
                print(f"{email_address} : Clicked start trial button")
            except:
                pass

        current_status = "checking if card is authorized"
        _check_shutdown_requested()
        print(f"{email_address} : Waiting 5 minutes for card authorization...")
        if not affirm_congrats_card_added_italy(driver):
            print(
                f"{email_address} : Card not authorized or payment method issue error"
            )
            return False, "card not authorized"
        else:
            log_card_usage(card_details_dict)

        time.sleep(2)
        driver.get("https://account.microsoft.com/services/microsoft365/details")

        # try:
        #     current_status = "clicking start sharing button"
        #     START_SHARING_ELEMENT = (
        #         By.CSS_SELECTOR,
        #         'button[type="button"]',
        #     )
        #     name_on_card_elements = WebDriverWait(driver, wait_time).until(
        #         EC.presence_of_all_elements_located(START_SHARING_ELEMENT)
        #     )

        #     [i for i in name_on_card_elements if i.text.lower() == "start sharing"][
        #         0
        #     ].click()
        #     print(f"{email_address} : Clicked start sharing button")
        # except:
        #     pass
        #     print(f"{email_address} : Start sharing button not found")
        # return False, "error clicking start sharing button"?

        time.sleep(2)
        try:
            current_status = "clicking share button"
            SHARE_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Share subscription"]',
            )

            COPY_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Copy link"]',
            )

            LINK_INPUT_ELEMENT = (
                By.CSS_SELECTOR,
                'input[aria-label="Sharing link"]',
            )

            share_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(SHARE_ELEMENT)
            )
            # scroll into center view
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", share_btn_element
            )
            time.sleep(1)

            share_btn_element.click()
            print(f"{email_address} : Clicked share button")

            time.sleep(2)
            current_status = "clicking copy link button"
            copy_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(COPY_BUTTON_ELEMENT)
            )
            copy_btn_element.click()
            print(f"{email_address} : Clicked copy link button")

            time.sleep(5)
            current_status = "retrieving sharing link"
            link_input_element = WebDriverWait(driver, wait_time + 40).until(
                EC.visibility_of_element_located(LINK_INPUT_ELEMENT)
            )
            link = link_input_element.get_attribute("value")
            print(f"{email_address} : Retrieved sharing link: {link}")
            store_extracted_link(new_profile_data, link, card_details_dict)
            time.sleep(4)

            print(f"{email_address} : Stored extracted link successfully")
            return True, "Success"
        except Exception as E:
            print(f"{email_address} : Error copying sharing link: {E}")
            return False, "Error copying sharing link"

    except Exception as E:
        print(
            f"{email_address} : Exception error occurred at step: {current_status}:\nError: {E} "
        )
        # create screenshot directory if not exists
        try:
            os.makedirs("../utils/screenshots", exist_ok=True)
            driver.save_screenshot(
                f"../utils/screenshots/{email_address.split('@')[0]}_{current_status}_error.png".replace(
                    " ", "_"
                )
                .replace(":", "")
                .replace("@", "")
            )
        except:
            pass
        return False, f"Error occurred: {E} at step: {current_status}"


def relogin_and_signin_premium(driver, new_profile_data):
    try:
        driver.quit()
        driver_success = False
        retries = 0
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get("https://account.microsoft.com/profile")
                    time.sleep(1)
                    driver_success = True
            except:
                driver.quit()
                retries += 1

        _check_shutdown_requested()

        try:
            _check_shutdown_requested()
            email = new_profile_data.get("email")
            password = new_profile_data.get("pass")
            recovery = new_profile_data.get("recovery_email")
            bring_to_front(driver)

            # driver.get("https://account.microsoft.com/profile")

            login_on_country_page(driver, new_profile_data)

            return driver
        except:
            return driver
    except:
        return driver


def regroup_for_reauthentication(driver, new_profile_data):
    try:
        element_retries = 5
        while element_retries > 0:
            try:
                driver.refresh()
            except:
                pass
        _check_shutdown_requested()
    except:
        pass


def regroup_for_reauthentication_old(driver, new_profile_data):
    try:
        element_retries = 5
        while element_retries > 0:
            try:
                if PREFERRED_SMS_COUNTRY.lower() == "italy":
                    driver.get("https://www.microsoft.com/it-it/microsoft-365/try")
                    time.sleep(3)
                    # driver.refresh()
                elif PREFERRED_SMS_COUNTRY.lower() in ["poland2", "poland"]:
                    driver.get("https://www.microsoft.com/pl-pl/microsoft-365/try")

                time.sleep(3)

                current_status = "clicking premium element"
                PREMIUM_ELEMENT = (
                    By.CSS_SELECTOR,
                    'a[aria-label*="Microsoft 365 Family."]',
                )

                premium_element = WebDriverWait(driver, wait_time).until(
                    EC.visibility_of_element_located(PREMIUM_ELEMENT)
                )
                premium_element.click()

                time.sleep(1)

                break
            except:
                if element_retries <= 2:
                    try:
                        driver.quit()
                    except:
                        pass
                    driver = relogin_and_signin_premium(driver, new_profile_data)
                else:
                    driver.get("https://account.microsoft.com/profile")
                time.sleep(10)
                element_retries -= 1

        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() != "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                try:
                    current_status = "clicking checkbox"
                    time.sleep(1)
                    CHECKBOX_ELEMENT = (
                        By.CSS_SELECTOR,
                        'i[data-icon-name="CheckMark"]',
                    )
                    checkbox_element = WebDriverWait(driver, wait_time).until(
                        EC.presence_of_element_located(CHECKBOX_ELEMENT)
                    )
                    driver.execute_script(
                        "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                        checkbox_element,
                    )
                    time.sleep(1)
                    checkbox_element.click()
                except:
                    pass

        time.sleep(1)
        # click next btn
        current_status = "clicking next button after checkbox"
        if PREFERRED_SMS_COUNTRY.lower() == "italy":
            NEXT_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Avanti"]',
            )
        elif PREFERRED_SMS_COUNTRY.lower() in ["poland2", "poland"]:
            NEXT_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Next"]',
            )

        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        time.sleep(1)
    except:
        pass


def get__premium_italy(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")
        current_status = "getting card details"
        try:
            card_details_dict = get_processing_card()
            # get_next_card()
            if not card_details_dict:
                print(
                    f"{email_address} : No available cards to use. Check logs/card_usage.log and output_data/fully_used_cards.txt for more info."
                )
                return False, "No available cards to use"
        except Exception as E:
            print(f"{email_address} : Error getting next card: {E}")
            return False, current_status

        print(f"{email_address} : Using card: {card_details_dict.get('card_number')}")

        if PREFERRED_SMS_COUNTRY.lower() == "poland2":
            country_ = "poland"
        _check_shutdown_requested()
        element_retries = 5
        while element_retries > 0:
            try:
                if PREFERRED_SMS_COUNTRY.lower() == "italy":
                    driver.get("https://www.microsoft.com/it-it/microsoft-365/try")
                    # time.sleep(1)
                    # driver.refresh()
                elif PREFERRED_SMS_COUNTRY.lower() in ["poland2", "poland"]:
                    driver.get("https://www.microsoft.com/pl-pl/microsoft-365/try")
                else:
                    driver.get("https://www.microsoft.com/en-us/microsoft-365/try")
                time.sleep(1)

                current_status = "clicking premium element"
                PREMIUM_ELEMENT = (
                    By.CSS_SELECTOR,
                    'a[aria-label*="Microsoft 365 Family."]',
                )

                premium_element = WebDriverWait(driver, wait_time / 2).until(
                    EC.visibility_of_element_located(PREMIUM_ELEMENT)
                )
                premium_element.click()

                time.sleep(0.5)
                break
            except:
                if element_retries <= 2:
                    driver = relogin_and_signin_premium(driver, new_profile_data)
                else:
                    driver.get("https://account.microsoft.com/profile")
                time.sleep(6)
                element_retries -= 1

        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() == "cyprus":
            driver.get(
                "https://checkout.microsoft365.com/acquire/purchase?language=en&market=CY&requestedDuration=Year&scenario=microsoft-365-family-trial&country=CY"
            )

        if PREFERRED_SMS_COUNTRY.lower() != "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                try:
                    current_status = "clicking checkbox"
                    time.sleep(1)
                    CHECKBOX_ELEMENT = (
                        By.CSS_SELECTOR,
                        'i[data-icon-name="CheckMark"]',
                    )
                    checkbox_element = WebDriverWait(driver, wait_time).until(
                        EC.presence_of_element_located(CHECKBOX_ELEMENT)
                    )
                    driver.execute_script(
                        "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                        checkbox_element,
                    )
                    time.sleep(1)
                    checkbox_element.click()
                except:
                    pass

        time.sleep(1)
        # click next btn
        current_status = "clicking next button after checkbox"
        if PREFERRED_SMS_COUNTRY.lower() == "italy":
            NEXT_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Avanti"]',
            )
        else:
            NEXT_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Next"]',
            )

        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        time.sleep(0.5)

        # click card btn
        current_status = "clicking card button"
        if PREFERRED_SMS_COUNTRY.lower() == "italy":
            CARD_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Carta di credito o di debito"]',
            )
        elif PREFERRED_SMS_COUNTRY.lower() in ["poland2", "poland"]:
            CARD_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Credit card or debit card"]',
            )
        try:
            card_btn_element = WebDriverWait(driver, wait_time / 2).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )
        except:
            try:
                CARD_BTN_ELEMENT = (
                    By.CSS_SELECTOR,
                    'button[aria-label="Credit card or debit card"]',
                )
                card_btn_element = WebDriverWait(driver, wait_time / 2).until(
                    EC.element_to_be_clickable(CARD_BTN_ELEMENT)
                )
            except:
                pass

        card_btn_element.click()
        time.sleep(1)
        _check_shutdown_requested()

        # INPUT ELEMENTS FOR CARD DETAILS
        current_status = "entering card details"
        CREDIT_CARD_NUMBER_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountToken"]',
        )
        NAME_ON_CARD_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountHolderName"]',
        )

        EXPIRY_MONTH_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryMonth-option"]',
        )

        EXPIRY_YEAR_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryYear-option"]',
        )
        CVV_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="cvvToken"]',
        )

        ADDRESS_LINE1_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="address_line1"]',
        )
        CITY_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="city"]',
        )
        STATE_CLICK_ELEMENT = (
            By.CSS_SELECTOR,
            'div[id="input_region"]',
        )

        STATE_OPTIONS_ELEMENT = (
            By.CSS_SELECTOR,
            'button[id*="input_region-list"]',
        )

        POSTAL_CODE_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="postal_code"]',
        )

        if PREFERRED_SMS_COUNTRY.lower() == "italy":
            SAVE_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Salva"]',
            )
        else:
            SAVE_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Save"]',
            )

        SCROLL_DOWN_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Scroll Down"]',
        )

        if PREFERRED_SMS_COUNTRY.lower() == "italy":
            START_TRIAL_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label*="Avvia la versione di prova, paga in seguito"]',
            )
        else:
            START_TRIAL_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label*="Start trial, pay later"]',
            )

        START_TRIAL2_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Subscribe"]',
        )

        # print(
        #     f"{email_address} : Waiting each other to enter card details at the same time..."
        # )
        # save_click_barrier.wait(timeout=10 * 60)
        # ENTERING CARD DETAILS
        current_status = "entering card number"
        card_number_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREDIT_CARD_NUMBER_ELEMENT)
        )
        card_number_element.clear()
        time.sleep(0.5)
        card_number_element.send_keys(
            card_details_dict.get("card_number").replace(" ", "")
        )
        print(
            f"{email_address} : Entered card number: {card_details_dict.get('card_number')}"
        )

        time.sleep(0.5)
        current_status = "entering name on card"
        name_on_card_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NAME_ON_CARD_ELEMENT)
        )
        name_on_card_element.clear()
        time.sleep(1)
        name_on_card_element.send_keys(card_details_dict.get("name_on_card"))
        print(
            f"{email_address} : Entered name on card: {card_details_dict.get('name_on_card')}"
        )

        time.sleep(1)

        print(
            f"{email_address} : Selecting expiry month: {card_details_dict.get('expiry_month')}"
        )

        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1.3)
        current_status = "selecting expiry month"
        print(f"{email_address} : Selecting expiry month option")
        expiry_month_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_month")) - 1}"]""",
                )
            )
        )
        expiry_month_option_element.click()
        print(
            f"{email_address} : Selected expiry month: {card_details_dict.get('expiry_month')}"
        )

        time.sleep(1)
        current_status = "selecting expiry year"

        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1)
        expiry_year_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_year")) - 2026}"]""",
                )
            )
        )
        expiry_year_option_element.click()
        print(
            f"{email_address} : Selected expiry year: {card_details_dict.get('expiry_year')}"
        )
        time.sleep(0.5)
        current_status = "entering cvv"
        cvv_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CVV_ELEMENT)
        )
        cvv_element.clear()
        time.sleep(0.5)
        cvv_element.send_keys(card_details_dict.get("cvv"))
        print(f"{email_address} : Entered CVV: {card_details_dict.get('cvv')}")
        time.sleep(1)

        current_status = "entering address line 1"
        address_line1_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADDRESS_LINE1_ELEMENT)
        )
        address_line1_element.clear()
        time.sleep(0.5)
        address_line1_element.send_keys(card_details_dict.get("address_line1"))
        print(
            f"{email_address} : Entered address line 1: {card_details_dict.get('address_line1')}"
        )
        time.sleep(0.5)
        current_status = "entering city"

        city_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CITY_ELEMENT)
        )
        city_element.clear()
        time.sleep(0.5)
        city_element.send_keys(card_details_dict.get("city"))
        print(f"{email_address} : Entered city: {card_details_dict.get('city')}")
        time.sleep(0.5)
        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY.lower() in ["united states", "italy"]:
            current_status = "entering state"

            state_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(STATE_CLICK_ELEMENT)
            )

            time.sleep(3)
            state_element.click()
            time.sleep(0.5)

            state_options_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_all_elements_located(STATE_OPTIONS_ELEMENT)
            )

            city_element = [
                i
                for i in state_options_element
                if i.text.lower() == card_details_dict.get("state", "").lower()
            ][0]

            # scroll into view
            driver.execute_script(
                "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                city_element,
            )
            time.sleep(1)
            city_element.click()

            print(f"{email_address} : Entered state: {card_details_dict.get('state')}")
            time.sleep(0.5)

        current_status = "entering postal code"
        postal_code_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(POSTAL_CODE_ELEMENT)
        )
        postal_code_element.clear()
        time.sleep(0.5)
        postal_code_element.send_keys(card_details_dict.get("postal_code"))
        print(
            f"{email_address} : Entered postal code: {card_details_dict.get('postal_code')}"
        )
        time.sleep(0.5)

        current_status = "clicking save button"
        save_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )
        # wait for other threads to reach this save point and click together

        # print(f"{email_address} : Waiting at save barrier before clicking Save...")
        # save_click_barrier.wait(timeout=10 * 60)

        save_button_element.click()
        print(f"{email_address} : Clicked save button")

        current_status = "checking if card is declined"
        _check_shutdown_requested()

        current_status = "checking if card is added to payments"
        if affirm_card_is_added(driver, card_details_dict.get("name_on_card")):
            print(
                f"{email_address} : Affirmed Card was added to payments successfully."
            )
        else:
            if credit_card_is_declined(driver):
                print(f"{email_address} : Card was declined")
                # log_card_usage(card_details_dict)
                mark_card_failed(card_details_dict)

                return False, "Card was declined"
            else:
                # time.sleep(200)
                if affirm_card_is_added(driver, card_details_dict.get("name_on_card")):
                    print(
                        f"{email_address} : Affirmed Card was added to payments successfully."
                    )
                else:
                    print(f"{email_address} : Card not declined.")

                    print(f"{email_address} : Card not added to payments.")
                    return False, "Card not added to payments"

        current_status = "Add billing address if prompted"
        # add_billing(driver, new_profile_data, card_details_dict)

        # time.sleep(1)
        # print(
        #     f"{email_address} : Waiting 100 seconds before clicking scroll down button..."
        # )
        # time.sleep(200)
        _check_shutdown_requested()
        try:
            current_status = "clicking scroll down button"
            scroll_button_element = WebDriverWait(driver, wait_time / 4).until(
                EC.element_to_be_clickable(SCROLL_DOWN_BUTTON_ELEMENT)
            )

            scroll_button_element.click()
            print(f"{email_address} : Clicked scroll down button")
        except:
            pass

        # click checkbox

        if PREFERRED_SMS_COUNTRY.lower() == "united states":
            try:
                current_status = "clicking checkbox"
                time.sleep(1)
                CHECKBOX_ELEMENT = (
                    By.CSS_SELECTOR,
                    'i[data-icon-name="CheckMark"]',
                )
                checkbox_element = WebDriverWait(driver, wait_time).until(
                    EC.presence_of_element_located(CHECKBOX_ELEMENT)
                )
                # scroll_into_view(driver, checkbox_element)
                driver.execute_script(
                    "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
                    checkbox_element,
                )
                time.sleep(1)
                checkbox_element.click()

            except:
                pass

        ##################
        _check_shutdown_requested()
        retries = 5
        card_success = False

        while retries > 0:
            try:
                current_status = "clicking start trial button"
                _check_shutdown_requested()
                time.sleep(4)
                print(f"{email_address} : Clicking start trial button")

                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
                )
                time.sleep(0.5)
                start_trial_button_element = WebDriverWait(driver, wait_time).until(
                    EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
                )
                start_trial_button_element.click()
                print(f"{email_address} : Clicked start trial button")
                current_status = "checking if card is authorized"

                print(f"{email_address} : Waiting 5 minutes for card authorization...")
                if not affirm_congrats_card_added_italy(driver):
                    print(
                        f"{email_address} : Card not authorised. Retrying card auth. retries left: {retries}"
                    )
                    retries -= 1
                    driver.refresh()
                    # regroup_for_reauthentication(driver, new_profile_data)
                else:
                    card_success = True
                    log_card_usage(card_details_dict)
                    retries = 0
                    break

            except:
                _check_shutdown_requested()
                print(
                    f"{email_address} : Card not authorised.Retrying card auth. retries left: {retries}"
                )
                # regroup_for_reauthentication(driver, new_profile_data)
                driver.refresh()
                retries -= 1

        if not card_success:
            return False, "card not authorized"
        else:
            print(f"{email_address} : Card authorized successfully.")

        # time.sleep(2)
        driver.get("https://account.microsoft.com/services/microsoft365/details")

        # _check_shutdown_requested()
        time.sleep(0.5)
        try:
            current_status = "clicking share button"
            SHARE_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Share subscription"]',
            )

            COPY_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Copy link"]',
            )

            LINK_INPUT_ELEMENT = (
                By.CSS_SELECTOR,
                'input[aria-label="Sharing link"]',
            )

            share_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(SHARE_ELEMENT)
            )
            # scroll into center view
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", share_btn_element
            )
            time.sleep(1)

            share_btn_element.click()
            print(f"{email_address} : Clicked share button")

            # time.sleep(2)
            current_status = "clicking copy link button"
            copy_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(COPY_BUTTON_ELEMENT)
            )
            copy_btn_element.click()
            print(f"{email_address} : Clicked copy link button")

            time.sleep(5)
            current_status = "retrieving sharing link"
            link_input_element = WebDriverWait(driver, wait_time + 40).until(
                EC.visibility_of_element_located(LINK_INPUT_ELEMENT)
            )
            link = link_input_element.get_attribute("value")
            print(f"{email_address} : Retrieved sharing link: {link}")
            store_extracted_link(new_profile_data, link, card_details_dict)
            time.sleep(4)

            print(f"{email_address} : Stored extracted link successfully")
            return True, "Success"
        except Exception as E:
            print(
                f"{email_address} : Error copying sharing link or card not authorised: {E}"
            )
            return False, "Error copying sharing link"

    except Exception as E:
        print(
            f"{email_address} : Exception error occurred at step: {current_status}:\nError: {E} "
        )
        # create screenshot directory if not exists
        try:
            os.makedirs("../utils/screenshots", exist_ok=True)
            driver.save_screenshot(
                f"../utils/screenshots/{email_address.split('@')[0]}_{current_status}_error.png".replace(
                    " ", "_"
                )
                .replace(":", "")
                .replace("@", "")
            )
        except:
            pass
        return False, f"Error occurred: {E} at step: {current_status}"


def get_microsoft_premium_old_(driver, new_profile_data):
    try:
        email_address = new_profile_data.get("email")

        current_status = "getting card details"
        try:
            card_details_dict = get_processing_card()
            # get_next_card()
            if not card_details_dict:
                print(
                    f"{email_address} : No available cards to use. Check logs/card_usage.log and output_data/fully_used_cards.txt for more info."
                )
                return False, "No available cards to use"
        except Exception as E:
            print(f"{email_address} : Error getting next card: {E}")
            return False, current_status

        driver.get("https://account.microsoft.com/services/")
        time.sleep(1)

        current_status = "clicking premium element"
        PREMIUM_ELEMENT = (
            By.CSS_SELECTOR,
            'button[data-bi-id="Office_Upsells_Try"]',
        )

        premium_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(PREMIUM_ELEMENT)
        )
        premium_element.click()

        time.sleep(1)
        current_status = "selecting premium subscription"
        PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS = (
            By.CSS_SELECTOR,
            'div[class^="buttonsWrapper"] > button',
        )
        premium_subscriptions_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_all_elements_located(PREMIUM_SUBSCRIPTIONS_TYPES_ELEMENTS)
        )[1]
        premium_subscriptions_element.click()
        current_status = "clicking signin on adding card"
        click_signin_on_adding_card(driver)

        # click checkbox
        current_status = "clicking checkbox"
        time.sleep(1)
        CHECKBOX_ELEMENT = (
            By.CSS_SELECTOR,
            'i[data-icon-name="CheckMark"]',
        )
        checkbox_element = WebDriverWait(driver, wait_time).until(
            EC.presence_of_element_located(CHECKBOX_ELEMENT)
        )
        time.sleep(2)
        checkbox_element.click()

        time.sleep(1)
        # click next btn
        current_status = "clicking next button after checkbox"
        NEXT_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Next"]',
        )
        next_btn_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(NEXT_BTN_ELEMENT)
        )
        next_btn_element.click()
        time.sleep(1)

        # click card btn
        current_status = "clicking card button"

        CARD_BTN_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Debit card or credit card"]',
        )
        try:
            card_btn_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )
        except:
            CARD_BTN_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Credit card or debit card"]',
            )
            card_btn_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(CARD_BTN_ELEMENT)
            )

        card_btn_element.click()
        time.sleep(1)

        # INPUT ELEMENTS FOR CARD DETAILS
        current_status = "entering card details"
        CREDIT_CARD_NUMBER_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountToken"]',
        )
        NAME_ON_CARD_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="accountHolderName"]',
        )

        EXPIRY_MONTH_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryMonth-option"]',
        )

        EXPIRY_YEAR_ELEMENT = (
            By.CSS_SELECTOR,
            'span[id="input_expiryYear-option"]',
        )
        CVV_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="cvvToken"]',
        )

        ADDRESS_LINE1_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="address_line1"]',
        )
        CITY_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="city"]',
        )
        POSTAL_CODE_ELEMENT = (
            By.CSS_SELECTOR,
            'input[id="postal_code"]',
        )

        SAVE_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Save"]',
        )

        SCROLL_DOWN_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Scroll Down"]',
        )

        START_TRIAL_BUTTON_ELEMENT = (
            By.CSS_SELECTOR,
            'button[aria-label="Start trial, pay later"]',
        )
        # ENTERING CARD DETAILS
        current_status = "entering card number"
        card_number_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CREDIT_CARD_NUMBER_ELEMENT)
        )
        card_number_element.clear()
        time.sleep(0.5)
        card_number_element.send_keys(
            card_details_dict.get("card_number").replace(" ", "")
        )
        print(
            f"{email_address} : Entered card number: {card_details_dict.get('card_number')}"
        )

        time.sleep(0.5)
        current_status = "entering name on card"
        name_on_card_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(NAME_ON_CARD_ELEMENT)
        )
        name_on_card_element.clear()
        time.sleep(1)
        name_on_card_element.send_keys(card_details_dict.get("name_on_card"))
        print(
            f"{email_address} : Entered name on card: {card_details_dict.get('name_on_card')}"
        )

        time.sleep(1)

        # use keyboard to press tab and enter

        print(
            f"{email_address} : Selecting expiry month: {card_details_dict.get('expiry_month')}"
        )

        # expiry_month_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_MONTH_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_month_element,
        # )
        # time.sleep(0.5)
        # expiry_month_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1.3)

        # button[data-index=f"{int(card_details_dict.get('expiry_month'))-1}"] element
        current_status = "selecting expiry month"
        print(f"{email_address} : Selecting expiry month option")
        expiry_month_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_month")) - 1}"]""",
                )
            )
        )
        expiry_month_option_element.click()
        print(
            f"{email_address} : Selected expiry month: {card_details_dict.get('expiry_month')}"
        )

        time.sleep(1)
        current_status = "selecting expiry year"
        # expiry_year_element = WebDriverWait(driver, wait_time).until(
        #     EC.visibility_of_element_located(EXPIRY_YEAR_ELEMENT)
        # )
        # # scroll into view
        # driver.execute_script(
        #     "arguments[0].scrollIntoView({ behavior: 'smooth', block: 'center' });",
        #     expiry_year_element,
        # )
        # time.sleep(0.5)
        # expiry_year_element.click()
        action = ActionChains(driver)
        action.send_keys(Keys.TAB).perform()
        action.send_keys(Keys.ENTER).perform()
        time.sleep(1)
        expiry_year_option_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    f"""button[data-index="{int(card_details_dict.get("expiry_year")) - 2026}"]""",
                )
            )
        )
        expiry_year_option_element.click()
        print(
            f"{email_address} : Selected expiry year: {card_details_dict.get('expiry_year')}"
        )
        time.sleep(0.5)
        current_status = "entering cvv"
        cvv_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CVV_ELEMENT)
        )
        cvv_element.clear()
        time.sleep(0.5)
        cvv_element.send_keys(card_details_dict.get("cvv"))
        print(f"{email_address} : Entered CVV: {card_details_dict.get('cvv')}")
        time.sleep(1)

        current_status = "entering address line 1"
        address_line1_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(ADDRESS_LINE1_ELEMENT)
        )
        address_line1_element.clear()
        time.sleep(0.5)
        address_line1_element.send_keys(card_details_dict.get("address_line1"))
        print(
            f"{email_address} : Entered address line 1: {card_details_dict.get('address_line1')}"
        )
        time.sleep(0.5)
        current_status = "entering city"

        city_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(CITY_ELEMENT)
        )
        city_element.clear()
        time.sleep(0.5)
        city_element.send_keys(card_details_dict.get("city"))
        print(f"{email_address} : Entered city: {card_details_dict.get('city')}")
        time.sleep(0.5)
        current_status = "entering postal code"
        postal_code_element = WebDriverWait(driver, wait_time).until(
            EC.visibility_of_element_located(POSTAL_CODE_ELEMENT)
        )
        postal_code_element.clear()
        time.sleep(0.5)
        postal_code_element.send_keys(card_details_dict.get("postal_code"))
        print(
            f"{email_address} : Entered postal code: {card_details_dict.get('postal_code')}"
        )
        time.sleep(0.5)
        current_status = "clicking save button"
        save_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SAVE_BUTTON_ELEMENT)
        )
        # wait for other threads to reach this save point and click together
        save_button_element.click()
        print(f"{email_address} : Clicked save button")

        current_status = "checking if card is declined"
        if credit_card_is_declined(driver):
            print(f"{email_address} : Card was declined")
            # log_card_usage(card_details_dict)
            mark_card_failed(card_details_dict)

            return False, "Card was declined"
        else:
            print(f"{email_address} : Card accepted.")

        current_status = "checking if card is added to payments"
        if affirm_card_is_added(driver, card_details_dict.get("name_on_card")):
            print(f"{email_address} : Affirm Card added to payments successfully.")
        else:
            print(f"{email_address} : Card not added to payments.")
            return False, "Card not added to payments"

        time.sleep(2)
        current_status = "clicking scroll down button"
        scroll_button_element = WebDriverWait(driver, wait_time).until(
            EC.element_to_be_clickable(SCROLL_DOWN_BUTTON_ELEMENT)
        )
        scroll_button_element.click()
        print(f"{email_address} : Clicked scroll down button")

        current_status = "clicking start trial button"
        try:
            time.sleep(4)
            print(f"{email_address} : Clicking start trial button")

            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            time.sleep(0.5)
            start_trial_button_element = WebDriverWait(driver, wait_time).until(
                EC.element_to_be_clickable(START_TRIAL_BUTTON_ELEMENT)
            )
            start_trial_button_element.click()
            print(f"{email_address} : Clicked start trial button")
        except:
            pass

        current_status = "checking if card is authorized"
        print(f"{email_address} : Waiting 5 minutes for card authorization...")
        if not affirm_congrats_card_added(driver):
            print(f"{email_address} : Card not authorized")
            return False, "card not authorized"
        else:
            log_card_usage(card_details_dict)

        time.sleep(2)

        try:
            current_status = "clicking start sharing button"
            START_SHARING_ELEMENT = (
                By.CSS_SELECTOR,
                'button[type="button"]',
            )
            name_on_card_elements = WebDriverWait(driver, wait_time).until(
                EC.presence_of_all_elements_located(START_SHARING_ELEMENT)
            )

            [i for i in name_on_card_elements if i.text.lower() == "start sharing"][
                0
            ].click()
            print(f"{email_address} : Clicked start sharing button")
        except:
            print(f"{email_address} : Start sharing button not found")
            return False, "error clicking start sharing button"

        time.sleep(2)
        try:
            current_status = "clicking share button"
            SHARE_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Share subscription"]',
            )

            COPY_BUTTON_ELEMENT = (
                By.CSS_SELECTOR,
                'button[aria-label="Copy link"]',
            )

            LINK_INPUT_ELEMENT = (
                By.CSS_SELECTOR,
                'input[aria-label="Sharing link"]',
            )

            share_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(SHARE_ELEMENT)
            )
            # scroll into center view
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", share_btn_element
            )
            time.sleep(1)

            share_btn_element.click()
            print(f"{email_address} : Clicked share button")
            time.sleep(2)
            current_status = "clicking copy link button"
            copy_btn_element = WebDriverWait(driver, wait_time).until(
                EC.visibility_of_element_located(COPY_BUTTON_ELEMENT)
            )
            copy_btn_element.click()
            print(f"{email_address} : Clicked copy link button")

            time.sleep(5)
            current_status = "retrieving sharing link"
            link_input_element = WebDriverWait(driver, wait_time + 40).until(
                EC.visibility_of_element_located(LINK_INPUT_ELEMENT)
            )
            link = link_input_element.get_attribute("value")
            print(f"{email_address} : Retrieved sharing link: {link}")
            store_extracted_link(new_profile_data, link)
            time.sleep(4)

            print(f"{email_address} : Stored extracted link successfully")
            return True, "Success"
        except Exception as E:
            print(f"{email_address} : Error copying sharing link: {E}")
            return False, "Error copying sharing link"

    except Exception as E:
        print(
            f"{email_address} : Exception error occurred at step: {current_status}:\nError: {E} "
        )
        # create screenshot directory if not exists
        try:
            os.makedirs("utils/screenshots", exist_ok=True)
            driver.save_screenshot(
                f"utils/screenshots/{email_address.split('@')[0]}_{current_status}_error.png".replace(
                    " ", "_"
                )
                .replace(":", "")
                .replace("@", "")
            )
        except:
            pass
        return False, f"Error occurred: {E} at step: {current_status}"
    finally:
        try:
            return_card_to_familybot_card_details(card_details_dict)
        except Exception as E:
            print(f"Error returning card to familybot_card_details: {E}")


########### ENTURUUUUUURU ############
def get_rec_from_db(number_records=3):
    retries = 0
    while retries < 3:
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()

            # Resume records already claimed by this server before claiming new work.
            cursor.execute(
                "SELECT email, pass FROM processing_emails "
                "WHERE server_ip = %s AND bot_type = %s LIMIT %s",
                (SERVER_IP, BOT_TYPE, number_records),
            )
            rows = cursor.fetchall()
            records = [{"email": email, "pass": password} for email, password in rows]
            if records:
                print(f"Found {len(records)} existing processing email(s)")

            # If no existing records (or skipped), claim the requested number of new records.
            remaining_records = number_records - len(records)
            if remaining_records <= 0 and records:
                conn.close()
                return True, records

            cursor.execute(
                "SELECT email, pass FROM input_emails LIMIT %s", (remaining_records,)
            )
            rows = cursor.fetchall()
            if not rows:
                conn.close()
                return (True, records) if records else (False, [])

            for email, password in rows:
                cursor.execute(
                    "INSERT INTO processing_emails (email, pass, server_ip, bot_type, date_time) VALUES (%s, %s,%s, %s, %s)",
                    (email, password, SERVER_IP, BOT_TYPE, datetime.now()),
                )
                cursor.execute(
                    "DELETE FROM input_emails WHERE email = %s AND pass = %s",
                    (email, password),
                )
                records.append({"email": email, "pass": password})

            conn.commit()
            conn.close()
            return True, records
        except Exception as e:
            if conn is not None:
                conn.close()
            print(f"Error getting email from db: {e}. retrying...")
            retries += 1
            time.sleep(5)

    print("Unable to get input email after 3 retries. Most likely no emails")
    return False, []


def get_processing_card():
    conn = mysql.connector.connect(
        host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        "SELECT * FROM processing_card_details "
        "WHERE server_ip = %s AND bot_type = %s LIMIT 1",
        (SERVER_IP, BOT_TYPE),
    )
    row = cursor.fetchone()
    conn.close()
    if row:
        expiry = row["expiry_month_year"]
        expiry_month = expiry.split("/")[0]
        expiry_year = "20" + expiry.split("/")[1]

        return {
            "name_on_card": row.get("name_on_card"),
            "card_number": str(row["card_number"]),
            "expiry_month": str(expiry_month),
            "expiry_year": expiry_year,
            "cvv": str(row["cvv"]),
            "address_line1": row.get("address_line1"),
            "city": row.get("city"),
            "state": row.get("state"),
            "postal_code": row.get("postal_code"),
            "country": row.get("country", PREFERRED_SMS_COUNTRY),
        }
    return None


def get_all_processing_cards(country=None):
    conn = mysql.connector.connect(
        host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        "SELECT * FROM processing_card_details WHERE LOWER(country) = %s",
        (country.lower() if country else None,),
    )
    rows = cursor.fetchall()
    conn.close()
    cards = []

    for row in rows:
        expiry = row["expiry_month_year"]
        expiry_month = expiry.split("/")[0]
        expiry_year = "20" + expiry.split("/")[1]

        cards.append(
            {
                "name_on_card": row.get("name_on_card"),
                "card_number": str(row["card_number"]),
                "expiry_month": str(expiry_month),
                "expiry_year": expiry_year,
                "cvv": str(row["cvv"]),
                "address_line1": row.get("address_line1"),
                "city": row.get("city"),
                "state": row.get("state"),
                "postal_code": row.get("postal_code"),
                "country": row.get("country", PREFERRED_SMS_COUNTRY),
            }
        )

    return cards


def return_card_to_familybot_card_details(card_details):
    def db_action():
        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            expiry = f"{card_details['expiry_month']}/{card_details['expiry_year'][2:]}"
            cursor.execute(
                "INSERT INTO familybot_card_details (card_number, expiry_month_year, cvv, country, name_on_card, address_line1, city, postal_code, state) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    card_details["card_number"],
                    expiry,
                    card_details["cvv"],
                    card_details.get("country", PREFERRED_SMS_COUNTRY),
                    card_details.get("name_on_card"),
                    card_details.get("address_line1"),
                    card_details.get("city"),
                    card_details.get("postal_code"),
                    card_details.get("state"),
                ),
            )
            cursor.execute(
                "DELETE FROM processing_card_details WHERE card_number = %s AND expiry_month_year = %s AND cvv = %s",
                (card_details["card_number"], expiry, card_details["cvv"]),
            )
            conn.commit()
        finally:
            if conn is not None:
                conn.close()

    execute_db_action(db_action)


def share_premium(new_profile_data):
    """ """
    try:
        print("\n--------------------------------------\n")

        connect_new_random()

        # sql = 'SELECT email_acc, password, recovery_email, date_time FROM oneapp.accounts_details where bot_type ="familybot" AND date_time > NOW() - INTERVAL 2 DAY AND country = "united states";'

        email_address = new_profile_data.get("email").strip()
        password = new_profile_data.get("pass").strip()
        recovery = new_profile_data.get("recovery").strip()

        MICROSOFT_PREMIUM_URL = (
            "https://account.microsoft.com/services/microsoft365/details"
        )

        retries = 0
        driver_success = False
        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(1)
                    driver_success = True
            except:
                driver.quit()
                retries += 1

        if not driver_success:
            print(f"{email_address} : Error initializing new browser driver")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error initializing new browser driver. Network or proxy error",
            )
            return False, "Error initializing new browser driver instance"
        if not enter_email(driver=driver, email_address=email_address):
            print(f"{email_address} : Error entering email")
            new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"

        time.sleep(1)
        if not click_next_button(driver=driver):
            print(f"{email_address} : Error clicking next button after entering email")
            new_profile_logger(
                email_address, "FAIL", "Error clicking next button after entering email"
            )
            return False, "Error clicking next button after entering email"
        time.sleep(1)

        if not enter_recovery_email_2(driver=driver, recovery_email=recovery):
            print(f"{email_address} : Error entering recovery email")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error entering recovery email",
            )
            return False, "Error entering recovery email"
        time.sleep(0.5)
        bring_to_front(driver)
        time.sleep(1)

        sss = click_password_next_button(driver)
        if not sss:
            os.makedirs("screenshots", exist_ok=True)
            driver.save_screenshot(f"screenshots/{email_address}_error.png")
            print(
                f"{email_address} : Error clicking next after entering recovery email"
            )
            new_profile_logger(
                email_address,
                "FAIL",
                "Error clicking next after entering recovery email",
            )
            return False, "Error clicking next after entering recovery email"

        status, code = wait_for_code_by_recovery_mail(recovery)
        time.sleep(3)
        if not status:
            print(f"{email_address} : Error getting code from tempmail")
            new_profile_logger(
                email_address,
                "FAIL",
                "Sharing-premium Error. Error getting code from tempmail. Timed out without receiving code",
            )
            return False, "Error getting code from tempmail. Timeout"
        else:
            print(f"{email_address} : Code received from tempmail: {code}")

        if not enter_code_and_click_next_after_pass_change(driver, code):
            print(f"{email_address} : Error entering email verification code")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error entering email verification code",
            )
            return False, "Error entering email verification code"

        print(f"{email_address} : Finalizing signin")
        close_other_tabs(driver)
        click_stay_signed_in_button(driver)

        driver.get(MICROSOFT_PREMIUM_URL)
        time.sleep(1)
        # return driver
        if click_share_dropdown_button(driver):
            print(f"{email_address} : Clicked share dropdown button")

        if not click_start_sharing_button(driver):
            return False, "Error clicking start sharing button", driver

        print(f"{email_address} : Clicked start sharing button for all members")

        if not mark_share_as_done(email_address):
            return False, "Error updating share status in database", driver

        return True
    except Exception as E:
        print(f"{email_address} : Exception error occurred: {E}")
        return False, f"Error occurred: {E}", driver
    finally:
        try:
            driver.quit()
            pass
            processed_email(new_profile_data)
        except:
            pass


# def get_share_link(driver, new_profile_data):

#     try:
#         driver.get("https://account.microsoft.com/services/microsoft365/details")
#         time.sleep(2)
#         email_address = new_profile_data.get("email").strip()
#         current_status = "clicking share button"
#         SHARE_ELEMENT = (
#             By.CSS_SELECTOR,
#             'button[aria-label="Share subscription"]',
#         )

#         COPY_BUTTON_ELEMENT = (
#             By.CSS_SELECTOR,
#             'button[aria-label="Copy link"]',
#         )

#         LINK_INPUT_ELEMENT = (
#             By.CSS_SELECTOR,
#             'input[aria-label="Sharing link"]',
#         )

#         share_btn_element = WebDriverWait(driver, wait_time).until(
#             EC.visibility_of_element_located(SHARE_ELEMENT)
#         )
#         # scroll into center view
#         driver.execute_script(
#             "arguments[0].scrollIntoView({block: 'center'});", share_btn_element
#         )
#         time.sleep(1)

#         share_btn_element.click()
#         print(f"{email_address} : Clicked share button")
#         time.sleep(2)
#         current_status = "clicking copy link button"
#         copy_btn_element = WebDriverWait(driver, wait_time).until(
#             EC.visibility_of_element_located(COPY_BUTTON_ELEMENT)
#         )
#         copy_btn_element.click()
#         print(f"{email_address} : Clicked copy link button")

#         time.sleep(5)
#         current_status = "retrieving sharing link"
#         link_input_element = WebDriverWait(driver, wait_time + 40).until(
#             EC.visibility_of_element_located(LINK_INPUT_ELEMENT)
#         )
#         link = link_input_element.get_attribute("value")
#         print(f"{email_address} : Retrieved sharing link: {link}")
#         # store_extracted_link(new_profile_data, link, card_details_dict)
#         time.sleep(4)

#         print(f"{email_address} : Stored extracted link successfully")
#         return True, link
#     except Exception as E:
#         print(f"{email_address} : Error copying sharing link: {E}")
#         return False, "Error copying sharing link"


def remove_family(new_profile_data):
    """ """
    try:
        print(
            "\n====================================================================\n"
        )
        global PREFERRED_SMS_COUNTRY
        PREFERRED_SMS_COUNTRY = new_profile_data.get("country").strip()
        _check_shutdown_requested()
        connect_new_random()

        email_address = new_profile_data.get("email").strip()
        password = new_profile_data.get("pass").strip()
        recovery = new_profile_data.get("recovery").strip()

        _check_shutdown_requested()
        MICROSOFT_PREMIUM_URL = (
            "https://account.microsoft.com/services/microsoft365/details"
        )

        _check_shutdown_requested()
        retries = 0
        driver_success = False
        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                _check_shutdown_requested()
                # https://outlook.live.com/
                status, driverdata, error = initialize_new_profile_driver()
                if status:
                    driver, user_path, proxy = driverdata.values()

                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(1)
                    driver_success = True

                    # driver.get('https://outlook.live.com')
            except:
                driver.quit()
                retries += 1

        if not driver_success:
            _check_shutdown_requested()
            print(f"{email_address} : Error initializing new browser driver")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error initializing new browser driver. Network or proxy error",
            )
            return False, "Error initializing new browser driver instance"
        if not enter_email(driver=driver, email_address=email_address):
            _check_shutdown_requested()
            print(f"{email_address} : Error entering email")
            new_profile_logger(email_address, "FAIL", "Error loading login page")
            return False, "Error loading login page"

        time.sleep(1)
        if not click_next_button(driver=driver):
            _check_shutdown_requested()
            print(f"{email_address} : Error clicking next button after entering email")
            new_profile_logger(
                email_address, "FAIL", "Error clicking next button after entering email"
            )
            return False, "Error clicking next button after entering email"
        time.sleep(1)

        if not enter_recovery_email_2(driver=driver, recovery_email=recovery):
            _check_shutdown_requested()
            print(f"{email_address} : Error entering recovery email")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error entering recovery email",
            )
            return False, "Error entering recovery email"
        time.sleep(0.5)
        bring_to_front(driver)
        time.sleep(1)

        _check_shutdown_requested()
        sss = click_password_next_button(driver)
        if not sss:
            os.makedirs("screenshots", exist_ok=True)
            driver.save_screenshot(f"screenshots/{email_address}_error.png")
            print(
                f"{email_address} : Error clicking next after entering recovery email"
            )
            new_profile_logger(
                email_address,
                "FAIL",
                "Error clicking next after entering recovery email",
            )
            return False, "Error clicking next after entering recovery email"

        _check_shutdown_requested()
        # recovery = "kgyjqvb976@affworker.com"
        status, code = wait_for_code_by_recovery_mail(recovery)
        time.sleep(3)
        _check_shutdown_requested()
        if not status:
            print(f"{email_address} : Error getting code from tempmail")
            new_profile_logger(
                email_address,
                "FAIL",
                "Remove_family_error: Error getting code from tempmail. Timed out without receiving code",
            )
            return False, "Error getting code from tempmail. Timeout"
        else:
            print(f"{email_address} : Code received from tempmail: {code}")

        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change(driver, code):
            print(f"{email_address} : Error entering email verification code")
            new_profile_logger(
                email_address,
                "FAIL",
                "Error entering email verification code",
            )
            return False, "Error entering email verification code"

        _check_shutdown_requested()
        print(f"{email_address} : Finalizing signin")
        close_other_tabs(driver)
        _check_shutdown_requested()
        click_next_if_is_updating_terms_page(driver)
        click_stay_signed_in_button(driver)

        _check_shutdown_requested()
        driver.get(MICROSOFT_PREMIUM_URL)
        time.sleep(1)
        # return driver
        # if click_share_dropdown_button(driver):
        #     print(f"{email_address} : Clicked share dropdown button")

        _check_shutdown_requested()
        status, removed_emails = handle_remove(driver, new_profile_data)

        if not status:
            print(f"{email_address} : Unable to remove family members")
            return False, "Error clicking remove from family button", driver

        if len(removed_emails) == 0:
            print(f"{email_address} : No family members to remove")
            return False, "No family members to remove", driver

        else:
            print(f"{email_address} : Removed {len(removed_emails)} emails from family")

        _check_shutdown_requested()
        status, link = get_share_link(driver, new_profile_data)
        _check_shutdown_requested()
        if status:
            print(f"{email_address} : Share link retrieved successfully: {link}")
        else:
            print(f"{email_address} : Error retrieving share link: {link}")
            return False, "Error retrieving share link", driver

        _check_shutdown_requested()
        if not store_re_extracted_link(new_profile_data, link, removed_emails):
            print(f"{email_address} : Error updating removal status in database")
            return False, "Error updating removal status in database", driver
        else:
            print(f"{email_address} : Updated removal status in database successfully")

        return True
    except Exception as E:
        print(f"{email_address} : Exception error occurred: {E}")
        return False, f"Error occurred: {E}", driver
    finally:
        try:
            driver.quit()
            processed_extractor_email(new_profile_data)
            pass
        except:
            pass


def get_new_family_extractor_data():
    def extract_email_from_db():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()

        row = False
        is_existing = False

        cursor.execute(
            "SELECT email, pass,recovery, country FROM processing_family_extractor WHERE server_ip = %s AND bot_type = %s LIMIT 1",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row:
            is_existing = True

        if not row:
            cursor.execute(
                "SELECT email, pass,recovery, country FROM family_extractor_accounts LIMIT 1"
            )
            row = cursor.fetchone()
        if not row:
            conn.close()
            return False, {}
        email, password, recovery, country = row
        if not is_existing:
            cursor.execute(
                "INSERT INTO processing_family_extractor (email, pass, recovery, country, server_ip, bot_type, date_time) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    email,
                    password,
                    recovery,
                    country,
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(tz=timezone.utc),
                ),
            )
            cursor.execute(
                "DELETE FROM family_extractor_accounts WHERE email = %s AND pass = %s",
                (email, password),
            )
        conn.commit()
        conn.close()
        return True, {
            "email": email,
            "pass": password,
            "recovery": recovery,
            "country": country,
        }

    return execute_db_action(
        action=extract_email_from_db,
        retries=5,
        delay=5,
    )


def load_valid_senders_list():
    def extract_email_from_db():
        global VALID_EMAILS
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email FROM oneapp.valid_senders;",
        )
        row = cursor.fetchall()

        VALID_EMAILS = [i[0].lower() for i in row]
        conn.close()
        return True

    return execute_db_action(
        action=extract_email_from_db,
        retries=5,
        delay=5,
    )


def card_management():
    try:
        while True:
            card_details_dict = get_processing_card()
            if card_details_dict:
                return_card_to_familybot_card_details(card_details_dict)
            else:
                break
        if not get_next_card():
            print(
                "No available cards to use for Microsoft Premium. Check logs/card_usage.log and output_data/fully_used_cards.txt for more info."
            )
            return False
        else:
            print("Card found for Microsoft Premium.")
            return True

    except Exception as E:
        print(f"Error checking available cards: {E}")
        return False


def initialize(new_profile_data):
    """
    Creating a new chrome profile.

    A dictionary with email_address, and password
    """
    try:
        _check_shutdown_requested()

        email_address = new_profile_data.get("email").strip()
        password = new_profile_data.get("pass").strip()
        new_profile_data_original = new_profile_data.copy()
        email_token = ""
        retries = 0
        driver_success = False
        print(f"{email_address} : Initializing browser driver")
        while (retries < 3) and (not driver_success):
            try:
                status, driverdata, error = initialize_new_profile_driver()
                if status:
                    driver, user_path, proxy = driverdata.values()
                    print(f"{email_address} : Using proxy: {proxy}")
                    time.sleep(0.5)
                    driver.maximize_window()
                    time.sleep(0.5)
                    driver.get(MICROSOFT_LOGIN_URL)
                    time.sleep(1)
                    driver_success = True
            except:
                driver.quit()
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

        _check_shutdown_requested()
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
        click_personal_account_button(driver)

        if not enter_password(driver=driver, password=password):
            print(f"{email_address}: Error entering password")
            new_profile_logger(email_address, "FAIL", "Error Entering password")
            return False, "Error Entering password"
        time.sleep(1)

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

        _check_shutdown_requested()
        click_next_if_is_updating_terms_page(driver)

        recovery_email_page_popped_up = "NO"
        temp_email = ""

        has_recovery_phone = "NO"
        recovery_phone_number = ""
        _check_shutdown_requested()

        if is_protect_your_account_page(driver):
            recovery_email_page_popped_up = "YES"

            # lets_protect_your_account_banner_page(driver)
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
            new_profile_data["email_token"] = email_token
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
                clear_inbox(email_token)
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

        _check_shutdown_requested()
        print(f"{email_address}:Finalizing signin")
        close_other_tabs(driver)
        # click_next_if_is_updating_terms_page(driver)
        time.sleep(1)
        click_looks_good_button(driver)
        # cancel_setup_passkey(driver)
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

        # return driver

        update_accounts_data(
            email=email_address,
            profile_dir=user_path,
            proxy_used=proxy,
            password=password,
            has_recovery_email=recovery_email_page_popped_up,
            recovery_email=temp_email,
            has_recovery_phone=has_recovery_phone,
            recovery_phone_number=recovery_phone_number,
            joined_microsoft_premium=joined_microsoft_premium,
            email_token=email_token,
        )

        _check_shutdown_requested()
        if recovery_email_page_popped_up == "NO":
            driver.get(
                "https://account.live.com/password/Change?mkt=en-US&refd=account.microsoft.com&refp=profile"
            )
            time.sleep(3)
            if is_protect_your_account_page(driver):
                recovery_email_page_popped_up = "YES"

                # lets_protect_your_account_banner_page(driver)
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
                new_profile_data["email_token"] = email_token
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
                    clear_inbox(email_token)
                    if enter_email(driver=driver, email_address=temp_email):
                        time.sleep(0.5)
                        bring_to_front(driver)
                        time.sleep(1)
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

        if recovery_email_page_popped_up == "YES":
            new_profile_data["recovery_email"] = temp_email

            update_accounts_data(
                email=email_address,
                has_recovery_email=recovery_email_page_popped_up,
                recovery_email=temp_email,
                email_token=email_token,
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
            password = error
            update_accounts_data(email=email_address, password=error)
            new_profile_data["pass"] = error

        # return driver

        _check_shutdown_requested()
        change_account_language_chinese(driver, new_profile_data)
        _check_shutdown_requested()

        status, driver = change_account_country(driver, new_profile_data)
        _check_shutdown_requested()

        # return driver
        if not status:
            new_profile_logger(
                email_address,
                "FAIL",
                "Error to change country",
            )
            return False, "Error to change country", driver

        else:
            print(f"{email_address}: Country changed successfully")

        if PREFERRED_SMS_COUNTRY in ["United States", "united states"]:
            print(f"{email_address}: Changing account language to english")
            _check_shutdown_requested()
            status = change_account_language(driver, new_profile_data)
            if not status:
                print(f"{email_address}: Error changing account language to english")
            else:
                print(
                    f"{email_address}: Account language changed to english successfully"
                )

        # return driver
        # print(f"{email_address}: Waiting at initialize barrier for other threads...")
        # initialize_barrier.wait(timeout=15 * 60)

        _check_shutdown_requested()
        if PREFERRED_SMS_COUNTRY in [
            "italy",
            "Italy",
            "poland",
            "Poland",
            "poland2",
            "Poland2",
            "cyprus",
            "Cyprus",
        ]:
            status, error = get__premium_italy(driver, new_profile_data)
        else:
            status, error = get__premium(driver, new_profile_data)
        _check_shutdown_requested()

        if not status:
            new_profile_logger(
                email_address,
                "FAIL",
                f"Error getting microsoft premium: {error}",
            )
            return True, f"Error getting microsoft premium: {error}"

        else:
            new_profile_logger(
                email_address, "SUCCESS", f"SUCESSFULLY GOT MICROSOFT PREMIUM"
            )

        return True, "Success"

    except Exception as E:
        try:
            print(f"{email_address}: Exception error occurred: {E}")
            time.sleep(100)
            new_profile_logger(email_address, "FAIL", f"EXCEPTION_ERROR: {E}")
        except:
            pass
        return False, f"Undocumented_error: {E}"
    finally:
        try:
            driver.quit()
            mark_proxy_as_used()
            processed_email(new_profile_data_original)
        except:
            pass


@_run_lifecycle
def run_familybot(country=None, concurrent=1):
    """
    Creates threads and signs in simultaneously
    """
    global \
        PREFERRED_SMS_COUNTRY, \
        SHUTDOWN_REQUESTED, \
        PAUSE_REQUESTED, \
        CHANGE_COUNTRY, \
        CONCURRENT_WINDOWS, \
        initialize_barrier, \
        save_click_barrier, \
        get_premium_start_barrier, \
        BOT_TYPE

    BOT_TYPE = "familybot"

    if country:
        PREFERRED_SMS_COUNTRY = str(country).lower()
        CHANGE_COUNTRY = (
            "poland" if str(country).lower() == "poland2" else str(country).lower()
        )

    CONCURRENT_WINDOWS = concurrent
    initialize_barrier = threading.Barrier(CONCURRENT_WINDOWS)
    # Barrier used inside get__premium at the 'clicking save button' point
    save_click_barrier = threading.Barrier(CONCURRENT_WINDOWS)
    # Optional barrier if threads should synchronize at start of get__premium
    get_premium_start_barrier = threading.Barrier(CONCURRENT_WINDOWS)
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()
    _start_auto_pause_timer()

    print(
        f"Starting Familybot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}"
    )
    while True:
        print(
            "\n=============================================================================\n"
        )
        if SHUTDOWN_REQUESTED:
            return True

        status, profiles = get_rec_from_db(CONCURRENT_WINDOWS)
        if status:
            if SHUTDOWN_REQUESTED:
                return True
            if not card_management():
                current_action = "No available cards: waiting for signal"
                print(current_action)
                keep_alive(current_action=current_action)
                return "NO_CARDS"

            time.sleep(3)

            connect_new_random()
            time.sleep(3)
            try:
                with ThreadPoolExecutor(max_workers=CONCURRENT_WINDOWS) as executor:
                    pending = {
                        executor.submit(initialize, profile) for profile in profiles
                    }

                    while pending:
                        completed, pending = wait(pending, return_when=FIRST_COMPLETED)
                        for future in completed:
                            try:
                                result = future.result()
                                initialize_succeeded = (
                                    isinstance(result, tuple)
                                    and bool(result)
                                    and result[0] is True
                                )
                            except Exception as error:
                                print(f"Initialize thread failed: {error}")
                                initialize_succeeded = False

                            if initialize_succeeded or SHUTDOWN_REQUESTED:
                                continue

                            replacement_status, replacement_profiles = get_rec_from_db(
                                1
                            )
                            if replacement_status and replacement_profiles:
                                pending.add(
                                    executor.submit(initialize, replacement_profiles[0])
                                )
            except InterruptedError:
                return True
            if SHUTDOWN_REQUESTED:
                return True
        else:
            print("No input emails in database...")
            return True

        try:
            card_details_dict = get_processing_card()
            if card_details_dict:
                return_card_to_familybot_card_details(card_details_dict)
        except Exception as E:
            pass


def run_familybot_share():
    """
    Creates threads and signs in simultaneously
    """
    print(f"Starting Sharebot for country: {PREFERRED_SMS_COUNTRY} and IP: {SERVER_IP}")
    while True:
        status, new_profile_data = get_new_profile_data_from_history()
        keep_alive()
        if status:
            d = share_premium(new_profile_data)
            # time.sleep(30)
        else:
            print("No unshared family acc in database...")
            break


# import time
# import platform
# from datetime import timedelta, datetime, timezone
# import os
# import sys
# from selenium.webdriver.common.by import By
# from selenium.webdriver.support.ui import Select
# from selenium.webdriver.common.keys import Keys
# from selenium.webdriver.support.wait import WebDriverWait
# from selenium.webdriver.support import expected_conditions as EC


# from seleniumbase import Driver
# from seleniumbase import sb_cdp
# import pandas as pd
# import requests
# from dotenv import load_dotenv
# import threading
# from concurrent.futures import ThreadPoolExecutor
# import re
# import json
# import subprocess
# import mysql.connector
# import weakref
# from functools import wraps

# import random
# import msal

# SERVER_IP, BOT_TYPE = "1.1.1.1", "FAMILY_REXTRACT"
# PREFERRED_SMS_COUNTRY = "Netherlands"
# DB_HOST = "68.183.208.150"
# DB_USER = "root"
# DB_PASSWORD = "root101."
# DB_NAME = "oneapp"
# BASE_URL = "https://affworker.com"
# TEMPMAIL_API_KEY = "jcfPNcqnl7GZoYYBUp9gTHObSIQaRnwIIBtNRd5J"
wait_time = 10

ACTIVE_DRIVERS = weakref.WeakSet()


def _track_driver(driver):
    ACTIVE_DRIVERS.add(driver)
    return driver


def initialize_new_profile_driver_sbb():
    try:
        user_data_dir = ""
        proxy = "NO PROXY USED"
        user_data_dir = "Cookies not saved. SAVE_COOKIES option turned off."
        driver = sb_cdp.Chrome()
        driver.maximize()
        return driver
    except Exception as E:
        try:
            pass
        except:
            pass
        return False, f"Driver_init_error: {E}", None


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


def enter_recovery_email_2_sb(driver, recovery_email):
    try:
        input_element = 'input[type="text"]'
        driver.wait_for_element_visible(input_element, timeout=wait_time)
        time.sleep(3)
        driver.type(input_element, recovery_email)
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


def login_test_sb(new_profile_data):
    driver = initialize_new_profile_driver_sbb()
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
    clear_inbox_sb(email_token)
    code_status, code = wait_for_code_sb(email_token=email_token)
    if not code_status:
        print(f"{email}: Failed to get code from recovery email")
        return False
    print(f"{email}: Got code from recovery email: {code}")
    if not enter_code_and_click_next_after_pass_change_sb(driver, code):
        print(f"{email}: Failed to enter code")
        return False
    return True, driver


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
        click_stay_signed_in_button_sb(driver)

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
                # return True, o
                total_start_sharing_buttons = []

        print(
            f"{email_address} : Found {len(total_start_sharing_buttons)} members that need removal"
        )
        return True, len(total_start_sharing_buttons)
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

        return True
    except:
        _check_shutdown_requested()
        return False


def execute_db_action(action, retries=5, delay=5):
    attempt = 1
    while attempt <= retries:
        try:
            return action()
        except Exception as exc:
            if attempt == retries:
                raise
            print(
                f"Database action failed (attempt {attempt}/{retries}): {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1


def store_re_extracted_link_sb(new_profile_data, link, n_fahm):
    def db_action():
        email = new_profile_data.get("email")
        recovery_email = new_profile_data.get("recovery")
        password = new_profile_data.get("pass")
        times_used = n_fahm
        conn = mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
        )
        cursor = conn.cursor()
        insert_values = (
            SERVER_IP,
            BOT_TYPE,
            datetime.now(tz=timezone.utc),
            email,
            password,
            recovery_email,
            link,
            PREFERRED_SMS_COUNTRY,
        )
        insert_values_history = (
            SERVER_IP,
            BOT_TYPE,
            datetime.now(tz=timezone.utc),
            email,
            password,
            recovery_email,
            link,
            PREFERRED_SMS_COUNTRY,
            "re_extracted",
        )
        cursor.execute(
            "DELETE FROM familybot_extracted_family_links WHERE link = %s",
            (link,),
        )
        cursor.execute("DELETE FROM link_stats WHERE link = %s", (link,))
        cursor.execute(
            "INSERT INTO link_stats(server_ip, bot_type, date_time, link, times_used) VALUES(%s,%s,%s,%s,%s)",
            (SERVER_IP, BOT_TYPE, datetime.now(tz=timezone.utc), link, times_used),
        )
        cursor.execute(
            "INSERT INTO familybot_extracted_family_links (server_ip, bot_type, date_time, email, pass, recovery, link, country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            insert_values,
        )
        cursor.execute(
            "UPDATE familybot_extracted_family_links_history  SET link = %s WHERE email = %s",
            (link, email),
        )
        conn.commit()
        print(f"{email} : Committed changes for link: {link} into DB")
        if conn is not None:
            conn.close()
        return True

    try:
        email = "unidentified"
        email = new_profile_data.get("email")
        return execute_db_action(db_action)
    except Exception as db_e:
        print(
            f"Error inserting extracted link into DB for {email}. Link: {link}\nDB Error: {db_e}"
        )


def get_share_link(driver, new_profile_data, n_fahm):
    try:
        driver.get("https://account.microsoft.com/services/microsoft365/details")
        time.sleep(2)
        email_address = new_profile_data.get("email").strip()
        current_status = "clicking share button"
        SHARE_ELEMENT = 'button[aria-label="Share subscription"]'
        COPY_BUTTON_ELEMENT = 'button[aria-label="Copy link"]'
        LINK_INPUT_ELEMENT = 'input[aria-label="Sharing link"]'
        share_btn_element = driver.wait_for_element_visible(
            SHARE_ELEMENT, timeout=wait_time * 3
        )
        driver.click(SHARE_ELEMENT, timeout=wait_time, scroll=True)
        print(f"{email_address} : Clicked share button")
        time.sleep(2)
        current_status = "clicking copy link button"
        copy_btn_element = driver.wait_for_element_visible(
            COPY_BUTTON_ELEMENT, timeout=wait_time
        )
        driver.click(COPY_BUTTON_ELEMENT, timeout=wait_time, scroll=True)
        copy_btn_element.click()
        print(f"{email_address} : Clicked copy link button")
        time.sleep(5)
        current_status = "retrieving sharing link"
        link_input_element = driver.wait_for_element_visible(
            LINK_INPUT_ELEMENT, timeout=wait_time
        )
        link = link_input_element.get_attribute("value")
        print(f"{email_address} : Retrieved sharing link: {link}")
        if not store_re_extracted_link_sb(new_profile_data, link, n_fahm):
            print(f"{email_address} : Error updating removal status in database")
            return False, "Error updating removal status in database", driver
        else:
            print(f"{email_address} : Updated removal status in database successfully")
        print(f"{email_address} : Stored extracted link successfully")
        return True, link
    except Exception as E:
        print(f"{email_address} : Error copying sharing link: {E}")
        return False, "Error copying sharing link"


def processed_extractor_email(email_data):
    def db_action():
        import mysql.connector

        conn = None
        try:
            conn = mysql.connector.connect(
                host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
            )
            cursor = conn.cursor()
            # Insert into processed_emails
            insert_query = """
            INSERT INTO processed_emails(server_ip, bot_type,date_time,email, pass)
            VALUES (%s, %s, %s, %s, %s)
            """
            cursor.execute(
                insert_query,
                (
                    SERVER_IP,
                    BOT_TYPE,
                    datetime.now(tz=timezone.utc),
                    email_data.get("email"),
                    email_data.get("pass"),
                ),
            )
            # Delete from processing_family_extractor
            delete_query = """
            DELETE FROM processing_family_extractor
            WHERE server_ip = %s AND bot_type = %s AND email = %s 
            """
            cursor.execute(
                delete_query,
                (SERVER_IP, BOT_TYPE, email_data.get("email")),
            )
            conn.commit()
            cursor.close()
            print(
                f"{email_data.get('email')} : Updated database status as successfully processed."
            )
        finally:
            if conn is not None:
                conn.close()

    try:
        execute_db_action(db_action)
    except Exception as e:
        print(f"Error in processed_email: {e}")
        pass


def click_stay_signed_in_button_sb(driver):
    try:
        BUTTON_ELEMENT = 'button[data-testid="primaryButton"]'
        driver.wait_for_element_visible(BUTTON_ELEMENT, timeout=wait_time / 3)
        driver.click(BUTTON_ELEMENT)
        return True
    except:
        return False


def remove_family_sb(new_profile_data):
    try:
        country = new_profile_data.get("country").lower()
        connect_specific(country)
        driver = initialize_new_profile_driver_sbb()
        _check_shutdown_requested()
        email = new_profile_data.get("email")
        email_address = email
        recovery_email = new_profile_data.get("recovery")
        password = new_profile_data.get("pass")
        status, email_token = get_email_token_sb(recovery_email=recovery_email)
        clear_inbox_sb(email_token)
        _check_shutdown_requested()
        if not status:
            new_profile_logger(
                email_address,
                "FAIL",
                "Error getting email token for recovery email",
            )
            print(f"{email}: Error getting email token for recovery email")
            return False, "Error getting email token for recovery email"
        print(f"{email}: Got email token for recovery email")
        driver.get("https://login.microsoftonline.com/")
        _check_shutdown_requested()
        if not enter_email_sb(driver, email):
            new_profile_logger(
                email_address,
                "FAIL",
                "Error entering email",
            )
            print(f"{email}: Failed to enter email")
            return False
        if not click_next_button_sb(driver):
            new_profile_logger(email_address, "FAIL", "Error clicking next button")
            print(f"{email}: Failed to click next button")
            return False
        time.sleep(2)
        _check_shutdown_requested()
        if not enter_recovery_email_2_sb(driver, recovery_email):
            new_profile_logger(email_address, "FAIL", "Error entering recovery email")
            print(f"{email}: Failed to enter recovery email")
            return False
        time.sleep(2)
        if not click_send_code_button_sb(driver):
            new_profile_logger(email_address, "FAIL", "Error clicking send code button")
            print(f"{email}: Failed to click send code button")
            return False
        clear_inbox_sb(email_token=email_token)
        code_status, code = wait_for_code_sb(email_token=email_token)
        _check_shutdown_requested()
        if not code_status:
            new_profile_logger(
                email_address, "FAIL", "Error getting code from recovery email"
            )
            print(f"{email}: Failed to get code from recovery email")
            return False
        print(f"{email}: Got code from recovery email: {code}")
        _check_shutdown_requested()
        if not enter_code_and_click_next_after_pass_change_sb(driver, code):
            new_profile_logger(email_address, "FAIL", "Error entering code")
            print(f"{email}: Failed to enter code")
            return False
        time.sleep(3)
        _check_shutdown_requested()
        click_stay_signed_in_button_sb(driver)
        time.sleep(3)
        status, n_fahm = remove_from_family_page_sb(driver, new_profile_data)
        _check_shutdown_requested()
        if not status:
            new_profile_logger(
                email_address, "FAIL", "Error removing members from family page"
            )
        status, error = get_share_link(driver, new_profile_data, n_fahm)
        if not status:
            new_profile_logger(email_address, "FAIL", error)
            print(f"{email}: Failed to get share link: {error}")
            return False, error, driver
        new_profile_logger(email_address, "SUCCESS", "Successfully re-extracted link")
        return True, "Success"
    except Exception as E:
        new_profile_logger(email_address, "FAIL", f"Exception error occurred: {E}")
        print(f"{email_address} : Exception error occurred: {E}")
        return False, f"Error occurred: {E}", driver
    finally:
        try:
            driver.quit()
            processed_extractor_email(new_profile_data)
            pass
        except:
            pass


@_run_lifecycle
def run_family_link_extractor():
    """
    Creates threads and signs in simultaneously
    """
    global \
        PREFERRED_SMS_COUNTRY, \
        SHUTDOWN_REQUESTED, \
        PAUSE_REQUESTED, \
        CHANGE_COUNTRY, \
        CONCURRENT_WINDOWS, \
        initialize_barrier, \
        save_click_barrier, \
        get_premium_start_barrier

    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()
    # _start_auto_pause_timer()

    global BOT_TYPE
    BOT_TYPE = "family_link_extractor"
    print(f"Starting Family extractor for IP: {SERVER_IP}")

    while True:
        if SHUTDOWN_REQUESTED:
            return True
        status, new_profile_data = get_new_family_extractor_data()
        if status:
            d = remove_family_sb(new_profile_data)
        else:
            print("No unshared family acc in database...")
            break
        print("==" * 50)
