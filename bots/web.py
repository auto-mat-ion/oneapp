# .venv\scripts\activate

# py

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
from faker import Faker
import requests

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
import re
import msal

import secrets
import string

import time
import threading
import functools

from urllib.parse import urlsplit, parse_qs

import asyncio

# __file__ = "c:\\Users\\USER\\Desktop\\serious\\freelance\\oneapp\\bots\\web.py"


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from utils.server_ip_helper import get_server_ip
from bots.family_and_hotmail_manager import get_signal_from_db, request_pc_restart


THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

utils_dir = os.path.normpath(os.path.join(THE_BASE_DIR, "../utils"))


def connect_berlin_nord():
    # Check standard Windows installation folders
    possible_paths = [
        r"C:\Program Files\NordVPN\nordvpn.exe",
        r"C:\Program Files (x86)\NordVPN\nordvpn.exe",
    ]

    exe_path = next((p for p in possible_paths if os.path.exists(p)), None)

    if not exe_path:
        print("Error: nordvpn.exe not found in default Program Files folders.")
        return

    print(f"Found NordVPN at: {exe_path}")

    try:
        print("Disconnecting current session...")
        subprocess.run([exe_path, "-d"], check=False)
        time.sleep(3)

        print("Connecting to Berlin...")
        # Try connecting with "Berlin" first
        subprocess.run([exe_path, "-c", "-g", "Berlin"], check=False)

        print("Command sent! Check the NordVPN app window in a few seconds.")

    except Exception as e:
        print(f"An error occurred: {e}")


def connect_new_random():
    try:
        vpn_country = PREFERRED_SMS_COUNTRY.lower()
        if vpn_country == "poland2":
            vpn_country = "poland"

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
            df = get_locations()
            rand_locations = df[
                df.country.apply(
                    lambda x: (
                        x.lower()
                        .strip()
                        .startswith(
                            "usa"
                            if vpn_country.lower() == "united states"
                            else vpn_country.lower()
                        )
                    )
                )
            ].id.to_list()
            # random_location = str(random.choice(rand_locations))
            random_location = str(rand_locations[0])
            print(f"Connecting to : {vpn_country}")
        except Exception as E:
            print(f"Failed to get server: {E}")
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
        return True
    except Exception as E:
        print(f"Exception: E ")
        return False


def load_app_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")
    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("app", {})
    except Exception:
        return {}


def load_bot_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")
    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("hotmailbot", {})
    except Exception:
        return {}


def load_webdebot_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "settings.json")
    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("webde", {})
    except Exception:
        return {}


FAMILYBOT_SETTINGS = load_bot_settings()
WEBDEBOT_SETTINGS = load_webdebot_settings()
APP_SETTINGS = load_app_settings()

DB_HOST = APP_SETTINGS.get("DB_HOST")
DB_USER = APP_SETTINGS.get("DB_USER")
DB_PASSWORD = APP_SETTINGS.get("DB_PASSWORD")
DB_NAME = APP_SETTINGS.get("DB_NAME")

BOT_TYPE = "webde_pass_changer"
SERVER_IP = "1.1.1.1"
SERVER_IP = get_server_ip()

PREFERRED_SMS_COUNTRY = "germany"

BASE_URL = WEBDEBOT_SETTINGS.get("BASE_URL")
TEMPMAIL_API_KEY = WEBDEBOT_SETTINGS.get("TEMPMAIL_API_KEY")
HERO_SMS_API_KEY = WEBDEBOT_SETTINGS.get("HERO_SMS_API_KEY")
EXPRESSVPN_CMD = WEBDEBOT_SETTINGS.get("EXPRESSVPN_CMD")

wait_time = 10
lock = threading.Lock()

ACTIVE_DRIVERS = weakref.WeakSet()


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
    ACTIVE_DRIVERS.add(driver)
    return driver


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


def initialize_new_profile_driver_sbb():
    try:
        # from fp.fp import FreeProxy
        # cust_proxy = FreeProxy(timeout=2, https=True, country_id="DE").get()
        # print(cust_proxy)
        # cust_proxy = get_proxy()
        # print(cust_proxy)
        proxy = "VPN"
        driver = sb_cdp.Chrome()
        driver.maximize()
        time.sleep(2)
        driver.open("https://web.de/")
        return True, driver, proxy
    except Exception as E:
        try:
            pass
        except:
            pass
        return False, f"Driver_init_error: {E}", False


def safe_nested_element(driver, parent_selector, child_selector, timeout=1):
    async def _find():
        parent = await driver.page.find(parent_selector, timeout=timeout)
        if not parent:
            return None
        return await parent.query_selector(child_selector)

    try:
        return driver.loop.run_until_complete(
            asyncio.wait_for(_find(), timeout=timeout)
        )
    except asyncio.TimeoutError:
        # print(f"Timed out finding {child_selector} inside {parent_selector}")
        return None


def nested_watchout_(func, timeout=10):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        result_box = {"value": False, "done": False}

        def _target():
            try:
                result_box["value"] = func(*args, **kwargs)
            except Exception:
                result_box["value"] = False
            finally:
                result_box["done"] = True

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if not result_box["done"]:
            # Force-stop any stalled loop task on the driver if passed as first arg
            driver = args[0] if args else kwargs.get("driver")
            if driver and hasattr(driver, "loop") and driver.loop.is_running():
                driver.loop.call_soon_threadsafe(driver.loop.stop)
            return False
        return result_box["value"]

    return wrapper


@nested_watchout_
def click_consent_bttn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[class="permission-core-iframe"]'
        IFRAME_ELEMENT2 = 'iframe[referrerpolicy="origin"][scrolling="yes"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[-1]
        buttons = find_buttons(second_html)
        button = buttons[-1]
        button_element = driver._CDPMethods__add_sync_methods(button)
        button_element.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def click__after_login_accept_consent_bttn(driver: sb_cdp.Chrome):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_upp_dialog"]'
        IFRAME_ELEMENT2 = 'iframe[id="__upp-content__"]'
        IFRAME_ELEMENT3 = 'lux-panel[class="wrapper hydrated"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[-1]
        buttons = find_buttons(second_html)
        button = buttons[0]
        button_element = driver._CDPMethods__add_sync_methods(button)
        button_element.click()
        return True
    except Exception as E:
        return False


@nested_watchout_
def click__after_login_page2_accept_consent_bttn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_upp_dialog"]'
        IFRAME_ELEMENT2 = 'iframe[id="__upp-content__"]'
        IFRAME_ELEMENT3 = 'lux-panel[class="wrapper hydrated"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[-1]
        buttons = find_buttons(second_html)
        button = buttons[
            [i.text.lower() for i in buttons].index("beiden zustimmen und weiter")
        ]
        button_element = driver._CDPMethods__add_sync_methods(button)
        button_element.gui_click()
        driver.maximize()
        return True
    except Exception as E:
        return False


@nested_watchout_
def click_change_pass_btn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
        # IFRAME_ELEMENT2 = 'iframe[id="__upp-content__"]'
        BTN_ELEMENT = 'a[href*="changePassword"]'
        # inner_iframe = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT)
        change_pass_btn = driver.get_nested_element(IFRAME_ELEMENT, BTN_ELEMENT)
        change_pass_btn.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_registration_btn(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'a[data-testid="register_button"]'
        reg_btn = driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10 * 2)
        # reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_login_btn(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[data-size="m"]'
        reg_btn = driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10 * 2)
        # reg_btn.highlight_overlay()
        time.sleep(random.uniform(3, 5))
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def click_reminder_f_page(driver):
    """
    Clicks the next button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[referrerpolicy="origin"]'
        BUTTON_ELEMENT = 'button[id="reminder"]'
        driver.wait_for_element_visible(IFRAME_ELEMENT, timeout=10)
        inner_iframe = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT)
        target_el = inner_iframe.find_element(BUTTON_ELEMENT)
        target_el.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_first_option_element(driver, wait_time=30):
    """
    Clicks the next button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'a[class="key l button"]'
        reg_btn = driver.wait_for_element_visible(
            NEXT_BUTTON_ELEMENT, timeout=wait_time
        )
        # reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def get_name_and_address(gender="male"):
    fake_de = Faker("de_DE")
    name = ""
    while len(name.split()) < 2:
        if gender == "female":
            name = fake_de.name_female()
        else:
            name = fake_de.name_male()
    address = fake_de.address()
    pref_email = fake_de.ascii_safe_email()
    dob_dt = fake_de.date_of_birth(minimum_age=23, maximum_age=52)
    data = {
        "first_name": name.split()[0],
        "last_name": name.split()[-1],
        "street_address": address.split("\n")[0],
        "city_state_zip": address.split("\n")[1].split(" ")[0],
        "city": address.split("\n")[1].split(" ")[1],
        "pref_email": pref_email,
        "dob": dob_dt,
        "cat_phrase": re.sub(r"[^a-zA-Z0-9]", "_", fake_de.catch_phrase())[:20],
    }
    return data


def enter_login_email_visible(driver: sb_cdp.Chrome, timeout: int = 30):
    try:
        """
        Enters the first name in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="input-username"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        retries = 0
        while retries < 10:
            try:
                driver.click(INPUT_ELEMENT)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


def enter_login_email(driver: sb_cdp.Chrome, email: str, timeout: int = 30):
    try:
        """
        Enters the email in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="input-username"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        # time.sleep(10)
        driver.type(INPUT_ELEMENT, email, timeout=wait_time)
        return True
    except:
        return False


def enter_login_password_visible(driver: sb_cdp.Chrome, timeout: int = 30):
    try:
        """
        Enters the first name in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'lux-password[id="input-password"]'
        # INPUT_ELEMENT = 'input[type="password"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        retries = 0
        while retries < 10:
            try:
                driver.click(INPUT_ELEMENT)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


def enter_login_password(driver: sb_cdp.Chrome, password: str, timeout: int = 30):
    try:
        """
        Enters the password in the password input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'lux-password[id="input-password"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        # time.sleep(10)
        driver.type(INPUT_ELEMENT, password, timeout=wait_time)
        return True
    except:
        return False


def click_cancel_passkey(driver: sb_cdp.Chrome, timeout: int = 30):
    try:
        """
        Clicks the cancel passkey button
        """
        wait_time = timeout
        INPUT_ELEMENT = 'button[data-testid="register-passkey-no-thanks-button"]'
        # INPUT_ELEMENT = 'input[type="password"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        retries = 0
        while retries < 10:
            try:
                driver.click(INPUT_ELEMENT)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


@nested_watchout_
def enter_current_password_input_visible(
    driver: sb_cdp.Chrome, password: str, timeout: int = 30
):
    try:
        """
        Enters the first name in the email input box
        """
        retries = 0
        while retries < 10:
            try:
                IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
                INPUT_ELEMENT = 'input[autocomplete="current-password"]'
                input_element = driver.get_nested_element(IFRAME_ELEMENT, INPUT_ELEMENT)
                input_element.click()
                time.sleep(1)
                input_element.type(password)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


@nested_watchout_
def enter_new_password_input_visible(
    driver: sb_cdp.Chrome, password: str, timeout: int = 30
):
    try:
        """
        Enters the first name in the email input box
        """
        retries = 0
        while retries < 10:
            try:
                IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
                INPUT_ELEMENT = 'input[id *= "newPasswordFieldPanel"]'
                input_element = driver.get_nested_element(IFRAME_ELEMENT, INPUT_ELEMENT)
                input_element.click()
                time.sleep(1)
                input_element.type(password)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


@nested_watchout_
def enter_confirm_new_password_input_visible(
    driver: sb_cdp.Chrome, password: str, timeout: int = 30
):
    try:
        """
        Enters the first name in the email input box
        """
        retries = 0
        while retries < 10:
            try:
                IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
                INPUT_ELEMENT = 'input[id *= "retypeNewPasswordFieldPanel"]'
                input_element = driver.get_nested_element(IFRAME_ELEMENT, INPUT_ELEMENT)
                input_element.click()
                time.sleep(1)
                input_element.type(password)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


@nested_watchout_
def click_change_password_button(driver: sb_cdp.Chrome, timeout: int = 30):
    try:
        """
        Clicks the change password button
        """
        retries = 0
        while retries < 10:
            try:
                IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
                INPUT_ELEMENT = 'form > button[type="button"]'
                input_element = driver.get_nested_element(IFRAME_ELEMENT, INPUT_ELEMENT)
                input_element.click()
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


def first_name_element_visible(driver: sb_cdp.Chrome, timeout: int = 30):
    try:
        """
        Enters the first name in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="firstName"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        retries = 0
        while retries < 10:
            try:
                driver.click(INPUT_ELEMENT)
                return True
            except:
                time.sleep(2)
                retries += 1
        return False
    except:
        return False


def enter_first_name(driver: sb_cdp.Chrome, first_name: str, timeout: int = 30):
    try:
        """
        Enters the first name in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="firstName"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        # time.sleep(10)
        driver.type(INPUT_ELEMENT, first_name, timeout=wait_time)
        return True
    except:
        return False


def enter_last_name(driver: sb_cdp.Chrome, last_name: str, timeout: int = 10):
    try:
        """
        Enters the last name in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="lastName"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, last_name, timeout=wait_time)
        return True
    except:
        return False


def enter_dob_day(driver: sb_cdp.Chrome, birth_day: str, timeout: int = 10):
    try:
        """
        Enters the birth day in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="birthDay"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, birth_day, timeout=wait_time)
        return True
    except:
        return False


def enter_birth_month(driver: sb_cdp.Chrome, birth_month: str, timeout: int = 10):
    try:
        """
        Enters the birth month in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="birthMonth"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, birth_month, timeout=wait_time)
        return True
    except:
        return False


def enter_birth_year(driver: sb_cdp.Chrome, birth_year: str, timeout: int = 10):
    try:
        """
        Enters the birth year in the email input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="birthYear"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, birth_year, timeout=wait_time)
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


def get_balance():
    response = requests.get(
        "https://hero-sms.com/stubs/handler_api.php?action=getBalance",
        params={"api_key": HERO_SMS_API_KEY},
    )
    return response.content


def get_phone_number_from_api(
    HERO_SMS_API_KEY=HERO_SMS_API_KEY, PREFERRED_SMS_COUNTRY="germany"
):
    """
    Gets a new phone number from API
    """
    try:
        try:
            country_id = "43"
            resp2 = requests.get(
                "https://hero-sms.com/stubs/handler_api.php?action=getCountries",
                params={"api_key": HERO_SMS_API_KEY},
            )
            dta = resp2.json().values()
            df2 = pd.DataFrame(dta)
            country_id = str(
                df2[
                    df2.eng.apply(lambda x: x.lower().startswith(PREFERRED_SMS_COUNTRY))
                ].id.iloc[0]
            )
            resp2 = requests.get(
                "https://hero-sms.com/stubs/handler_api.php?action=getServicesList",
                params={"api_key": HERO_SMS_API_KEY},
            )
            dta2 = resp2.json().get("services")
            df3 = pd.DataFrame(dta2)
            service_code = df3[df3.name.apply(lambda x: "webde" in x.lower())].iloc[0][
                "code"
            ]
        except:
            print(
                f"{PREFERRED_SMS_COUNTRY} number NOT AVAILABLE in herosms. Defaulting to Netherlands"
            )
            service_code = "abo"
        response = requests.get(
            "https://hero-sms.com/stubs/handler_api.php?action=getNumberV2",
            params={
                "service": service_code,
                "country": country_id,
                "api_key": HERO_SMS_API_KEY,
            },
        )
        phone_data = response.json()
        phone_data
        if phone_data.get("title") == "NO_NUMBERS":
            return False, "No numbers available for the selected country and service."
            service_code = "ot"
            response = requests.get(
                "https://hero-sms.com/stubs/handler_api.php?action=getNumberV2",
                params={
                    "service": service_code,
                    "country": country_id,
                    "api_key": HERO_SMS_API_KEY,
                },
            )
            phone_data = response.json()
            phone_data
        if phone_data.get("phoneNumber") and len(phone_data.get("phoneNumber")) > 5:
            return True, phone_data
        else:
            return False, phone_data
    except Exception as E:
        return False, f"Exception: {E}"


def click_get_started_btn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[type="submit"]'
        reg_btn = driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def bring_to_front(driver):
    try:
        driver.minimize()
        driver.maximize()
    except:
        pass


def click_checkbox_btn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'div[aria-label*="CaptchaFox"]'
        reg_btn = driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        bring_to_front(driver)
        reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def get_prefilled_email_address(driver, wait_time=30):
    """
    Gets the email address from the page
    """
    try:
        EMAIL_ELEMENT = 'input[id="alias"]'
        email_el = driver.wait_for_element_visible(EMAIL_ELEMENT, timeout=wait_time)
        email_el.highlight_overlay()
        time.sleep(5)
        email_address = email_el.text + "@web.de"
        return email_address
    except Exception as E:
        print(f"Exception: {E}")
        return False


def select_gender_rbtn(driver, gender="male", wait_time=30):
    try:
        MALE_ELEMENT = 'input[id="MALE"]'
        FEMALE_ELEMENT = 'input[id="FEMALE"]'
        if gender == "male":
            driver.wait_for_element_visible(MALE_ELEMENT, timeout=wait_time)
            time.sleep(5)
            driver.click(MALE_ELEMENT)
        else:
            driver.wait_for_element_visible(FEMALE_ELEMENT, timeout=wait_time)
            time.sleep(5)
            driver.click(FEMALE_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def enter_zip(driver: sb_cdp.Chrome, zip_code: str, timeout: int = 10):
    try:
        """
        Enters the zip code in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="postalCode"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, zip_code, timeout=wait_time)
        return True
    except:
        return False


def enter_city(driver: sb_cdp.Chrome, city: str, timeout: int = 10):
    try:
        """
        Enters the city in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="city"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, city, timeout=wait_time)
        return True
    except:
        return False


def enter_street(driver: sb_cdp.Chrome, street: str, timeout: int = 10):
    try:
        """
        Enters the street in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="street"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, street, timeout=wait_time)
        return True
    except:
        return False


def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    # Guarantee at least one character from each category
    password_chars = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*()-_=+"),
    ]
    # Fill the rest of the length securely
    password_chars += [secrets.choice(alphabet) for _ in range(length - 4)]
    # Shuffle using cryptographically secure randomness
    secrets.SystemRandom().shuffle(password_chars)
    return "".join(password_chars)


def enter_password(driver: sb_cdp.Chrome, password: str, timeout: int = 30):
    try:
        """
        Enters the password in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="password"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        time.sleep(7)
        driver.type(INPUT_ELEMENT, password, timeout=wait_time)
        return True
    except:
        return False


def enter_confirm_password(driver: sb_cdp.Chrome, password: str, timeout: int = 10):
    try:
        """
        Enters the confirm password in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="confirmPassword"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, password, timeout=wait_time)
        return True
    except:
        return False


def enter_mobilePhone_number(
    driver: sb_cdp.Chrome, mobile_phone_number: str, timeout: int = 10
):
    try:
        """
        Enters the mobile phone number in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="mobilePhone"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        time.sleep(5)
        driver.type(INPUT_ELEMENT, mobile_phone_number, timeout=wait_time)
        return True
    except:
        return False


def enter_confirmation_code(driver: sb_cdp.Chrome, code: str, timeout: int = 10):
    try:
        """
        Enters the confirm password in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = 'input[id="confirmationCode.0.digit"]'
        driver.wait_for_element_visible(INPUT_ELEMENT, timeout=wait_time)
        driver.type(INPUT_ELEMENT, code, timeout=wait_time)
        return True
    except:
        return False


def assert_acc_created_successfully(driver: sb_cdp.Chrome, timeout: int = 20):
    try:
        """
        Enters the confirm password in the input box
        """
        wait_time = timeout
        INPUT_ELEMENT = "h1"
        return (
            driver.wait_for_element_visible(
                INPUT_ELEMENT, timeout=wait_time
            ).text.lower()
            == "perfect!"
        )
    except:
        return False


def click_main_acc_btn(driver: sb_cdp.Chrome):
    """
    Clicks the get started button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'button[title="Mein Account"]'
        reg_btn = driver.wait_for_element(NEXT_BUTTON_ELEMENT, timeout=10)
        reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_main_acc_btn_fallback(driver: sb_cdp.Chrome):
    """
    Clicks the get started button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = (
            'account-avatar-navigator[aria-controls="appa-account-flyout"]'
        )
        reg_btn = driver.wait_for_element(NEXT_BUTTON_ELEMENT, timeout=15)
        reg_btn.highlight_overlay()
        time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_verwalten_btn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        NEXT_BUTTON_ELEMENT = 'a[class="lux-navigation-row"]'
        reg_btn = driver.wait_for_element_visible(NEXT_BUTTON_ELEMENT, timeout=10)
        reg_btn.highlight_overlay()
        # time.sleep(2)
        driver.click(NEXT_BUTTON_ELEMENT)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def click_verwalten_btn_fallback(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        NESTER_ELEMENT = 'account-avatar-navigator[data-component-name="avatar"]'
        reg_btn = driver.wait_for_element_visible(NESTER_ELEMENT, timeout=10)
        a_elements = find_cust_elements(reg_btn, "a")
        verwalten_btn = a_elements[0]
        app_name_input_element = driver._CDPMethods__add_sync_methods(verwalten_btn)
        verwalten_btn.highlight_overlay()
        time.sleep(1)
        verwalten_btn.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def click_login_and_security_menu(driver: sb_cdp.Chrome):
    """
    Clicks the get started button on gmail login
    """
    retries = 0
    while retries < 3:
        try:
            IFRAME_ELEMENT = 'iframe[name="ciss"]'
            NEXT_BUTTON_ELEMENT = 'li[data-icon="security"] > div > a'
            btn = driver.get_nested_element(IFRAME_ELEMENT, NEXT_BUTTON_ELEMENT)
            # btn.highlight_overlay()
            time.sleep(1)
            btn.click()
            return True
        except Exception as E:
            # print(f"Exception: {E}")
            pass
        time.sleep(2)
        retries += 1

    return False


def click_app_pass_verwalten_btn(driver: sb_cdp.Chrome):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[data-test="third-party-frame_ciss"] '
        NEXT_BUTTON_ELEMENT = "a"
        iframe_element = driver.find_element(IFRAME_ELEMENT)
        a_elements = iframe_element.query_selector_all(NEXT_BUTTON_ELEMENT)
        btn = [i for i in a_elements if i.text == "App-Passwörter verwalten"][0]
        btn.scroll_into_view()
        # btn.highlight_overlay()
        time.sleep(1)
        btn.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


def find_buttons(node):
    divs = []
    if getattr(node, "node_name", "").lower() == "button":
        divs.append(node)
    for child in getattr(node, "children", None) or []:
        divs.extend(find_buttons(child))
    return divs


def find_cust_elements(node, a):
    divs = []
    if getattr(node, "node_name", "").lower() == a:
        divs.append(node)
    for child in getattr(node, "children", None) or []:
        divs.extend(find_cust_elements(child, a))
    return divs


def find_inputs(node):
    divs = []
    if getattr(node, "node_name", "").lower() == "input":
        divs.append(node)
    for child in getattr(node, "children", None) or []:
        divs.extend(find_inputs(child))
    return divs


@nested_watchout_
def click_add_password_bttn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
        IFRAME_ELEMENT2 = 'iframe[id="iframe"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[1]
        buttons = find_buttons(second_html)
        button = buttons[0]
        button_element = driver._CDPMethods__add_sync_methods(button)
        button_element.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def click_app_pass_created_bttn(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
        IFRAME_ELEMENT2 = 'iframe[id="iframe"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[1]
        buttons = find_buttons(second_html)
        button = buttons[-1]
        button_element = driver._CDPMethods__add_sync_methods(button)
        button_element.click()
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def enter_app_name(driver, app_name_text):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
        IFRAME_ELEMENT2 = 'iframe[id="iframe"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[1]
        buttons = find_inputs(second_html)
        app_name_input = buttons[0]
        app_name_input_element = driver._CDPMethods__add_sync_methods(app_name_input)
        app_name_input_element.type(app_name_text)
        return True
    except Exception as E:
        print(f"Exception: {E}")
        return False


@nested_watchout_
def get_app_pass(driver):
    """
    Clicks the get started button on gmail login
    """
    try:
        IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_ciss"]'
        IFRAME_ELEMENT2 = 'iframe[id="iframe"]'
        iframe_el = driver.get_nested_element(IFRAME_ELEMENT, IFRAME_ELEMENT2)
        second_html = iframe_el.children[1]
        buttons = find_cust_elements(second_html, "h2")
        app_name_input = buttons[-1]
        app_name_input_element = driver._CDPMethods__add_sync_methods(app_name_input)
        app_pass = app_name_input_element.text
        return True, app_pass
    except Exception as E:
        return False, f"Exception: {E}"


################################### FUNKEYY


def _track_driver(driver):
    with lock:
        ACTIVE_DRIVERS.add(driver)
    return driver


def _signal_applies_to_country(action, country, source):
    if source != "card_control" or action not in {"pause", "shutdown", "shutdown_all"}:
        return True
    return str(country or "").strip().lower() == PREFERRED_SMS_COUNTRY.lower()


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


def _check_shutdown_requested():
    global SHUTDOWN_REQUESTED
    if SHUTDOWN_REQUESTED:
        print("shutdown initiated!")
        raise InterruptedError("shutdown initiated")
    _check_pause_requested()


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


def execute_db_action(action, retries=7, delay=10):
    attempt = 1
    while attempt <= retries:
        try:
            # _check_shutdown_requested()
            return action()
        except Exception as exc:
            # _check_shutdown_requested()
            if attempt == retries:
                raise
            print(
                f"Database action failed (attempt {attempt}/{retries}): {exc}. Retrying in {delay} seconds..."
            )
            time.sleep(delay)
            attempt += 1


def get_new_profile_data():
    def db_action():
        conn = mysql.connector.connect(
            host=DB_HOST, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        cursor = conn.cursor()
        cursor.execute(
            "SELECT email, pass FROM processing_emails "
            "WHERE server_ip = %s AND bot_type = %s LIMIT 1",
            (SERVER_IP, BOT_TYPE),
        )
        row = cursor.fetchone()
        if row:
            print(f"Found processing email for this server: {row[0]}. Using it.")
            cursor.close()
            conn.close()
            return True, {"email": row[0], "pass": row[1], "country": "germany"}
        cursor.execute("SELECT email, pass FROM webde_input_emails LIMIT 1")
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return False, {"email": "", "pass": "", "country": "germany"}
        email, password = row
        recovery = ""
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
            "DELETE FROM webde_input_emails WHERE email = %s AND pass = %s",
            (email, password),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True, {
            "email": email,
            "pass": password,
            "country": "germany",
        }

    try:
        return execute_db_action(db_action, retries=5, delay=10)
    except Exception as e:
        print(f"Error getting email from db after retries: {e}")
        return False, {"email": "", "pass": "", "recovery": "", "country": ""}


def update_accounts_data(
    email,
    password=None,
    date_time=None,
    proxy_used=None,
    has_recovery_email=None,
    recovery_email=None,
    has_recovery_phone=None,
    recovery_phone_number=None,
    changed_pass=None,
    old_password=None,
    app_password=None,
    country=None,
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
                "SELECT account_id FROM oneapp.webde_accounts_details WHERE email = %s",
                (email,),
            )
            result = cursor.fetchone()
            if result:
                # Update existing record
                update_fields = []
                update_values = []
                if password is not None:
                    update_fields.append("password = %s")
                    update_values.append(password)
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
                if changed_pass is not None:
                    update_fields.append("changed_pass = %s")
                    update_values.append(changed_pass)
                if old_password is not None:
                    update_fields.append("old_password = %s")
                    update_values.append(old_password)
                if app_password is not None:
                    update_fields.append("app_password = %s")
                    update_values.append(app_password)
                if has_recovery_phone is not None:
                    update_fields.append("has_recovery_phone = %s")
                    update_values.append(str(has_recovery_phone))
                if recovery_phone_number is not None:
                    update_fields.append("recovery_phone_number = %s")
                    update_values.append(recovery_phone_number)
                if country is not None:
                    update_fields.append("country = %s")
                    update_values.append(country)
                if update_fields:
                    update_fields.append("date_time = %s")
                    update_values.append(datetime.now())
                    update_values.append(email)
                    query = (
                        "UPDATE oneapp.webde_accounts_details SET "
                        f"{', '.join(update_fields)} WHERE email = %s"
                    )
                    cursor.execute(query, tuple(update_values))
            else:
                # Insert new record
                cursor.execute(
                    "INSERT INTO oneapp.webde_accounts_details "
                    "(server_ip, bot_type, date_time, email, password, proxy_used, "
                    "has_recovery_email, recovery_email, changed_pass, old_password, "
                    "app_password, has_recovery_phone, recovery_phone_number, country) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        SERVER_IP,
                        BOT_TYPE,
                        datetime.now(),
                        email,
                        password,
                        proxy_used,
                        str(has_recovery_email)
                        if has_recovery_email is not None
                        else None,
                        recovery_email,
                        changed_pass,
                        old_password,
                        app_password,
                        str(has_recovery_phone)
                        if has_recovery_phone is not None
                        else None,
                        recovery_phone_number,
                        PREFERRED_SMS_COUNTRY,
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


def new_profile_logger(email, status, error):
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


#########################################
def create_account():
    try:
        status, driver, proxy = initialize_new_profile_driver_sbb()
        ## Consent and shii
        click_consent_bttn(driver)
        click_registration_btn(driver)
        click_first_option_element(driver)
        ## Get name and address
        p_dta = get_name_and_address(gender="male")
        print(p_dta)
        # Enter page 1
        first_name_element_visible()
        time.sleep(random.uniform(0.1, 1.2))
        enter_first_name(driver, p_dta["first_name"])
        time.sleep(random.uniform(0.1, 1.2))
        enter_last_name(driver, p_dta["last_name"])
        time.sleep(random.uniform(0.1, 1.2))
        enter_dob_day(driver, str(p_dta.get("dob").day))
        time.sleep(random.uniform(0.1, 1.2))
        enter_birth_month(driver, str(p_dta.get("dob").month))
        time.sleep(random.uniform(0.1, 1.2))
        enter_birth_year(driver, str(p_dta.get("dob").year))
        time.sleep(random.uniform(0.1, 1.2))
        # Click checkbox button to solve captcha
        click_checkbox_btn(driver)
        time.sleep(10)
        # click_get_started_btn(driver)
        # Get the prefilled email address
        email_address = get_prefilled_email_address(driver)
        click_get_started_btn(driver)
        # Enter page 2
        select_gender_rbtn(driver, gender="male")
        time.sleep(random.uniform(0.1, 1.2))
        enter_zip(driver, p_dta["city_state_zip"])
        time.sleep(random.uniform(0.1, 1.2))
        enter_city(driver, p_dta["city"])
        time.sleep(random.uniform(0.1, 1.2))
        enter_street(driver, p_dta["street_address"])
        time.sleep(random.uniform(0.1, 1.2))
        click_get_started_btn(driver)
        #  Enter page 3
        password = generate_password(length=random.randint(12, 16))
        enter_password(driver, password)
        time.sleep(random.uniform(0.1, 1.2))
        enter_confirm_password(driver, password)
        time.sleep(random.uniform(0.1, 1.2))
        click_get_started_btn(driver)
        # Enter page 4
        status, data = get_phone_number_from_api()
        if not status:
            print(f"Failed to get phone number: {data}")
        else:
            print(f"Got phone number: {data}")
        activation_id = data.get("activationId")
        phone_number = str(data.get("phoneNumber")).removeprefix(
            str(data.get("countryPhoneCode"))
        )
        enter_mobilePhone_number(driver, phone_number)
        click_get_started_btn(driver)
        status, code = get_code(activation_id)
        if status:
            enter_confirmation_code(driver, code)
            click_get_started_btn(driver)
        else:
            print("CODE NOT SENT")
            pass
        # Page 5
        if assert_acc_created_successfully(driver):
            click_get_started_btn(driver)
        time.sleep(10)
        # Get app password
        if not click_main_acc_btn(driver):
            click_main_acc_btn_fallback(driver)
        if not click_verwalten_btn(driver):
            click_verwalten_btn_fallback(driver)
        click_login_and_security_menu(driver)
        click_app_pass_verwalten_btn(driver)
        time.sleep(random.uniform(10, 12))
        click_add_password_bttn(driver)
        time.sleep(random.uniform(10, 12))
        enter_app_name(driver, "my_key_app")
        click_add_password_bttn(driver)
        status, err = get_app_pass(driver)
        data = {
            "status": status,
            "email": email_address,
            "password": password,
            "app_pass": err if not status else err,
            "phone_number": phone_number,
            "first_name": p_dta["first_name"],
            "last_name": p_dta["last_name"],
            "birthdate": str(p_dta.get("dob")),
            "street_address": p_dta["street_address"],
            "city": p_dta["city"],
            "zip_code": p_dta["city_state_zip"],
        }
    except:
        return {"status": False, "error": "Account creation failed"}


def change_pass_and_get_new_app_pass(driver, profile_data, proxy):
    """
    Changes the password and gets a new app password
    """
    try:
        global PREFERRED_SMS_COUNTRY
        stage = "Initializing data"
        email = profile_data.get("email")
        password = profile_data.get("pass")
        # new_password = generate_password(length=random.randint(12, 16))
        # print(f"Generated new password: {new_password}")
        stage = "Initializing driver"
        country = PREFERRED_SMS_COUNTRY
        update_accounts_data(
            email,
            # password=new_password,
            # old_password=password,
            proxy_used=proxy,
            country=country,
            has_recovery_phone="NONE",
            recovery_phone_number="NONE",
            has_recovery_email="NO",
            recovery_email="NONE",
        )
        stage = "Clicking consent button"
        retries = 0
        while retries < 5:
            status = click_consent_bttn(driver)
            if status:
                break
            retries += 1
            time.sleep(2)
        if not status:
            print(f"{email} : Failed to click consent button")
            # return {"status": False, "error": "Failed to click consent button", "stage": stage}
        else:
            print(f"{email} : Clicked consent button")
        stage = "Clicking login button"
        status = click_login_btn(driver)
        if not status:
            print(f"{email} : Failed to click login button")
            return {
                "status": False,
                "error": "Failed to click login button",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked login button")
        stage = "Entering login email"
        status = enter_login_email_visible(driver)
        if not status:
            print(f"{email} : Failed to enter login email")
            return {
                "status": False,
                "error": "Failed to enter login email",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Login email input visible")
        time.sleep(random.uniform(0.1, 1.2))
        status = enter_login_email(driver, email)
        if not status:
            print(f"{email} : Failed to enter login email")
            return {
                "status": False,
                "error": "Failed to enter login email",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Entered login email")
        time.sleep(random.uniform(0.1, 1.2))
        stage = "Clicking btn after entering email"
        status = click_get_started_btn(driver)
        if not status:
            print(f"{email} : Failed to click get started button")
            return {
                "status": False,
                "error": "Failed to click get started button",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked get started button")
        time.sleep(random.uniform(0.1, 1.2))
        stage = "Entering login password"
        status = enter_login_password_visible(driver)
        if not status:
            print(f"{email} : Failed to enter login password")
            return {
                "status": False,
                "error": "Failed to enter login password",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Login password input visible")
        time.sleep(random.uniform(0.1, 1.2))
        status = enter_login_password(driver, password)
        if not status:
            print(f"{email} : Failed to enter login password")
            return {
                "status": False,
                "error": "Failed to enter login password",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Entered login password")
        time.sleep(random.uniform(0.1, 1.2))
        stage = "Clicking btn after entering password"
        status = click_get_started_btn(driver)
        if not status:
            print(f"{email} : Failed to click get started button")
            return {
                "status": False,
                "error": "Failed to click get started button",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked get started button")
        time.sleep(random.uniform(0.1, 1.2))
        stage = "Clicking cancel passkey button"
        status = click_cancel_passkey(driver)
        if not status:
            print(f"{email} : Failed to click cancel passkey button")
            # return {"status": False, "error": "Failed to click cancel passkey button", "stage": stage,"profile_data":profile_data}
        print(f"{email} : Clicked cancel passkey button")
        stage = "Clicking accept consent button after login"
        retries = 0
        try:
            IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_upp_dialog"]'
            IFRAME_ELEMENT2 = 'iframe[id="__upp-content__"]'
            IFRAME_ELEMENT3 = 'lux-panel[class="wrapper hydrated"]'
            driver.wait_for_element_visible(IFRAME_ELEMENT, timeout=20)
            time.sleep(random.uniform(1.5, 3.7))
        except:
            pass
        while retries < 2:
            status = click__after_login_accept_consent_bttn(driver)
            if status:
                break
            retries += 1
            time.sleep(1)
        if not status:
            print(f"{email} : Failed to click accept consent button after login")
            driver.refresh()
        else:
            print(f"{email} : Clicked accept consent button after login")
        time.sleep(random.uniform(3.5, 6.7))
        stage = "Clicking accept consent button after login page 2"
        retries = 0
        try:
            IFRAME_ELEMENT = 'iframe[id="thirdPartyFrame_upp_dialog"]'
            driver.wait_for_element_visible(IFRAME_ELEMENT, timeout=10)
            time.sleep(random.uniform(1.5, 2.7))
        except:
            pass
        while retries < 2:
            status = click__after_login_page2_accept_consent_bttn(driver)
            if status:
                break
            retries += 1
            time.sleep(1)
        if not status:
            print(f"{email} : Failed to click accept consent button after login page 2")
        else:
            print(f"{email} : Clicked accept consent button after login page 2")
        time.sleep(random.uniform(0.1, 1.2))
        driver.refresh()
        time.sleep(random.uniform(0.1, 1.2))
        stage = "Clicking main account button"
        status = click_main_acc_btn_fallback(driver)
        if not status:
            status = click_main_acc_btn(driver)
            if not status:
                print(f"{email} : Failed to click main account button")
                return {
                    "status": False,
                    "error": "Failed to click main account button",
                    "stage": stage,
                    "profile_data": profile_data,
                }
            time.sleep(random.uniform(0.1, 1.2))
        print(f"{email} : Clicked main account button")
        stage = "Clicking manage button"
        status = click_verwalten_btn_fallback(driver)
        if not status:
            status = click_verwalten_btn(driver)
            if not status:
                print(f"{email} : Failed to click manage button")
                return {
                    "status": False,
                    "error": "Failed to click manage button",
                    "stage": stage,
                    "profile_data": profile_data,
                }
        time.sleep(random.uniform(3.1, 5.2))
        print(f"{email} : Clicked manage button")
        stage = "Clicking login and security menu"
        # status = click_login_and_security_menu(driver)
        # if not status:
        #     print(f"{email} : Failed to click login and security menu")
        #     return {
        #         "status": False,
        #         "error": "Failed to click login and security menu",
        #         "stage": stage,
        #         "profile_data": profile_data,
        #     }
        # print(f"{email} : Clicked login and security menu")
        # time.sleep(random.uniform(1.1, 3.2))
        # stage = "Clicking change password button"
        # status = click_change_pass_btn(driver)
        # if not status:
        #     print(f"{email} : Failed to click change password button")
        #     return {
        #         "status": False,
        #         "error": "Failed to click change password button",
        #         "stage": stage,
        #         "profile_data": profile_data,
        #     }
        # print(f"{email} : Clicked change password button")
        # stage = "Entering current password"
        # time.sleep(random.uniform(1.1, 3.2))
        # status = enter_current_password_input_visible(driver, password)
        # if not status:
        #     print(f"{email} : Failed to enter current password")
        #     return {
        #         "status": False,
        #         "error": "Failed to enter current password",
        #         "stage": stage,
        #         "profile_data": profile_data,
        #     }
        # print(f"{email} : Entered current password")
        # time.sleep(random.uniform(1.1, 3.2))
        # stage = "Entering new password"
        # status = enter_new_password_input_visible(driver, new_password)
        # if not status:
        #     print(f"{email} : Failed to enter new password")
        #     return {
        #         "status": False,
        #         "error": "Failed to enter new password",
        #         "stage": stage,
        #         "profile_data": profile_data,
        #     }
        # print(f"{email} : Entered new password")
        # time.sleep(random.uniform(1.1, 3.2))
        # stage = "Entering confirm new password"
        # status = enter_confirm_new_password_input_visible(driver, new_password)
        # if not status:
        #     print(f"{email} : Failed to enter confirm new password")
        #     return {
        #         "status": False,
        #         "error": "Failed to enter confirm new password",
        #         "stage": stage,
        #         "profile_data": profile_data,
        #     }
        # print(f"{email} : Entered confirm new password")
        # time.sleep(random.uniform(1.1, 3.2))
        # stage = "Clicking change password button"
        # status = click_change_password_button(driver)
        # if not status:
        #     print(f"{email} : Failed to click change password button")
        #     update_accounts_data(email, changed_pass="NO")
        #     # return {"status": False, "error": "Failed to click change password button", "stage": stage,"profile_data":profile_data}
        # else:
        #     profile_data["pass"] = new_password
        #     update_accounts_data(email, changed_pass="YES")
        # print(f"{email} : Clicked change password button")
        # time.sleep(random.uniform(3.1, 5.2))
        stage = "Clicking login and security menu"
        status = click_login_and_security_menu(driver)
        if not status:
            print(f"{email} : Failed to click login and security menu")
            return {
                "status": False,
                "error": "Failed to click login and security menu",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked login and security menu")
        time.sleep(random.uniform(3.1, 5.2))
        stage = "Clicking manage app passwords button"
        status = click_app_pass_verwalten_btn(driver)
        if not status:
            print(f"{email} : Failed to click manage app passwords button")
            return {
                "status": False,
                "error": "Failed to click manage app passwords button",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked manage app passwords button")
        time.sleep(random.uniform(3.1, 5.2))
        stage = "Clicking add password button"
        status = click_add_password_bttn(driver)
        if not status:
            print(f"{email} : Failed to click add password button")
            return {
                "status": False,
                "error": "Failed to click add password button",
                "stage": stage,
                "profile_data": profile_data,
            }
        time.sleep(random.uniform(3.5, 6.5))
        stage = "Entering app name"
        fake_de = Faker("de_DE")
        app_name__ = re.sub(r"[^a-zA-Z0-9]", "_", fake_de.catch_phrase()).lower()[:20]
        status = enter_app_name(driver, app_name__)
        if not status:
            print(f"{email} : Failed to enter app name")
            return {
                "status": False,
                "error": "Failed to enter app name",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Entered app name")
        time.sleep(random.uniform(1.5, 6.5))
        status = click_add_password_bttn(driver)
        if not status:
            print(f"{email} : Failed to click add password button")
            return {
                "status": False,
                "error": "Failed to click add password button",
                "stage": stage,
                "profile_data": profile_data,
            }
        print(f"{email} : Clicked add password button")
        stage = "Getting app password"
        time.sleep(random.uniform(3.1, 5.2))
        status, err = get_app_pass(driver)
        if status:
            print(f"{email} : App password : {err}")
            stage = "Clicking app password created button"
            update_accounts_data(email, app_password=err)
            time.sleep(random.uniform(3.1, 5.2))
            status = click_app_pass_created_bttn(driver)
            if not status:
                print(f"{email} : Failed to click app password created button")
            return {
                "status": True,
                "new_password": password,
                "app_pass": err,
                "profile_data": profile_data,
                "stage": "PROCESSED SUCCESSFULLY",
            }
        else:
            print(f"{email} : Failed to get app password: {err}")
            return {
                "status": False,
                "error": f"{email} : Failed to get app password: {err}",
                "stage": stage,
                "profile_data": profile_data,
            }
    except Exception as E:
        try:
            print(f"{email} : Exception: {E}")
            return {
                "status": False,
                "error": f"{email} : Exception: {E}",
                "stage": stage,
                "profile_data": profile_data,
            }
        except:
            print(f"Exception: {E}")
            return {
                "status": False,
                "error": f"Exception: {E}",
                "stage": stage,
                "profile_data": profile_data,
            }
    finally:
        try:
            # mark_proxy_as_used()
            pass
        except:
            pass


def run_webde():
    SHUTDOWN_REQUESTED = False
    PAUSE_REQUESTED = False
    _start_shutdown_watcher()
    n = 1
    while True:
        try:
            keep_alive(current_action=f"running webde : {n}")
            status, profile_data = get_new_profile_data()
            connect_new_random()
            # connect_berlin_nord()
            status, driver, proxy = initialize_new_profile_driver_sbb()
            res = change_pass_and_get_new_app_pass(driver, profile_data, proxy)
            status = "SUCCESS" if res.get("status") else "FAIL"
            error = res.get("stage")
            email = res.get("profile_data").get("email")
            password = res.get("profile_data").get("pass")
            processed_email({"email": email, "pass": password})
            new_profile_logger(email, status, error)
            print("===" * 20)
            print("\n")
            time.sleep(2)
            _check_shutdown_requested()
            n += 1
        except Exception as E:
            try:
                _check_shutdown_requested()
            except:
                print("SHUTDOWN INITIATED!!")
                return True
            print(f"Exception error in main process: {E}")
        finally:
            driver.quit()
