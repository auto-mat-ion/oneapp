import math
import os
import random
import csv
import hashlib
import gc
import time
import streamlit as st
import pandas as pd
import json
import ijson
import io
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo
from sqlalchemy import URL, create_engine
import re
import string


try:
    import mysql.connector
except ImportError:
    mysql = None

try:
    import msal
except ImportError:
    msal = None

THE_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_bot_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "../bots/settings.json")

    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data.get("app", {})
    except Exception:
        return {}


def load_full_settings():
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "../bots/settings.json")

    try:
        with open(settings_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data
    except Exception:
        return {}


def get_email_sender_server_ips():
    settings = load_full_settings()
    server_ips = settings.get("email_sender", {}).get("SERVER_IPS", [])
    if not isinstance(server_ips, list):
        return []
    return [str(ip).strip() for ip in server_ips if str(ip).strip()]


def sanitize_state_key(value):
    return (
        str(value)
        .replace(".", "_")
        .replace(":", "_")
        .replace("/", "_")
        .replace(" ", "_")
    )


def parse_uploaded_values(uploaded_file, text_value):
    content = ""
    if uploaded_file is not None:
        try:
            content = uploaded_file.read().decode("utf-8", errors="replace")
        except Exception:
            content = ""
    elif isinstance(text_value, str):
        content = text_value

    if not isinstance(content, str) or not content.strip():
        return []

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    return lines


def replace_manualbot_content_rows(
    table_name,
    column_name,
    values,
    country=None,
    server_assignments=None,
):
    if not values:
        return False, "No content values were provided."
    if server_assignments is not None and len(server_assignments) != len(values):
        return False, "Server assignment count does not match content count."

    success, error = truncate_table(table_name)
    if not success:
        return False, f"Unable to clear {table_name}: {error}"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        params = []
        if country and country.strip():
            if server_assignments is not None:
                query = f"INSERT INTO {table_name} ({column_name}, server_ip, country) VALUES (%s, %s, %s)"
                params = [
                    (value, server_assignments[idx], country.strip())
                    for idx, value in enumerate(values)
                ]
            else:
                query = (
                    f"INSERT INTO {table_name} ({column_name}, country) VALUES (%s, %s)"
                )
                params = [(value, country.strip()) for value in values]
        else:
            if server_assignments is not None:
                query = f"INSERT INTO {table_name} ({column_name}, server_ip) VALUES (%s, %s)"
                params = [
                    (value, server_assignments[idx]) for idx, value in enumerate(values)
                ]
            else:
                query = f"INSERT INTO {table_name} ({column_name}) VALUES (%s)"
                params = [(value,) for value in values]

        cursor.executemany(query, params)
        conn.commit()
        return True, f"Inserted {len(values)} rows into {table_name}."
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def save_settings(settings):
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    settings_path = os.path.join(BASE_DIR, "../bots/settings.json")

    try:
        with open(settings_path, "w", encoding="utf-8") as handle:
            json.dump(settings, handle, indent=2)
        return True
    except Exception:
        return False


def get_db_config():
    env = load_bot_settings()
    return {
        "host": env.get("DB_HOST", "localhost"),
        "user": env.get("DB_USER", "root"),
        "password": env.get("DB_PASSWORD", ""),
        "database": env.get("DB_NAME", "oneapp"),
        "charset": "utf8mb4",
        "use_unicode": True,
    }


def get_db_connection(show_error=True):
    if mysql is None:
        if show_error:
            st.error(
                "mysql-connector-python is not installed. Install it with `pip install mysql-connector-python`."
            )
        return None
    try:
        return mysql.connector.connect(**get_db_config())
    except Exception as exc:
        if show_error:
            st.error(f"Unable to connect to database: {exc}")
        return None


def retry_db_operation(operation_name, operation, retries=5, delay_seconds=1.0):
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            return operation()
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(delay_seconds)
                continue
    raise RuntimeError(
        f"{operation_name} failed after {retries} attempts: {last_error}"
    ) from last_error


def insert_sender_recipients_with_retry(
    df,
    chunk_size=10000,
    retries=5,
    delay_seconds=1.0,
):
    if "server_ip" not in df.columns:
        return False, "Recipient upload is missing the server_ip column."

    blank_server_rows = int(df["server_ip"].astype("string").str.strip().eq("").sum())
    if blank_server_rows:
        return (
            False,
            f"Recipient upload is incomplete: {blank_server_rows} rows do not have a server assigned.",
        )

    total_rows = len(df)
    if total_rows == 0:
        return True, "Inserted 0 rows into sender_recipients."

    db_config = get_db_config()
    engine = create_engine(
        URL.create(
            "mysql+pymysql",
            username=db_config["user"],
            password=db_config["password"],
            host=db_config["host"],
            database=db_config["database"],
            query={"charset": db_config.get("charset", "utf8mb4")},
        )
    )
    chunk_size = min(max(int(chunk_size), 1), 10000)
    total_chunks = math.ceil(total_rows / chunk_size)
    progress_bar = st.progress(0.0)
    status_text = st.empty()
    inserted = 0

    try:
        for chunk_index, start in enumerate(range(0, total_rows, chunk_size), start=1):
            chunk_df = df.iloc[start : start + chunk_size]
            last_error = None

            for attempt in range(1, retries + 1):
                connection = None
                try:
                    connection = engine.connect()
                    transaction = connection.begin()
                    chunk_df.to_sql(
                        name="sender_recipients",
                        con=connection,
                        if_exists="append",
                        index=False,
                        method="multi",
                    )
                    transaction.commit()
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    if connection is not None:
                        try:
                            connection.rollback()
                        except Exception:
                            try:
                                connection.invalidate()
                            except Exception:
                                pass
                        try:
                            connection.close()
                        except Exception:
                            pass
                        connection = None
                    engine.dispose()
                    if attempt < retries:
                        status_text.text(
                            f"Chunk {chunk_index}/{total_chunks} failed "
                            f"(attempt {attempt}/{retries}); rolling back and retrying..."
                        )
                        time.sleep(delay_seconds)
                finally:
                    if connection is not None:
                        try:
                            connection.close()
                        except Exception:
                            pass

            if last_error is not None:
                return (
                    False,
                    f"Recipient upload chunk {chunk_index}/{total_chunks} "
                    f"failed after {retries} attempts: {last_error}",
                )

            inserted += len(chunk_df)
            progress_fraction = inserted / total_rows
            progress_bar.progress(
                progress_fraction,
                text=(
                    f"Uploaded {inserted:,} / {total_rows:,} rows into "
                    f"sender_recipients ({progress_fraction * 100:.2f}%)."
                ),
            )

        status_text.text(
            f"Finished uploading {inserted:,} rows into sender_recipients."
        )
        return True, f"Inserted {inserted} rows into sender_recipients."
    finally:
        engine.dispose()


def get_alibaba_db_connection():
    if mysql is None:
        st.error(
            "mysql-connector-python is not installed. Install it with `pip install mysql-connector-python`."
        )
        return None

    config = get_db_config()
    config["database"] = "alibaba"

    def connect_attempt():
        return mysql.connector.connect(**config)

    try:
        return retry_db_operation(
            "Alibaba database connection",
            connect_attempt,
            retries=5,
            delay_seconds=1,
        )
    except Exception as exc:
        st.error(f"Unable to connect to Alibaba database after 5 attempts: {exc}")
        return None


def get_alibaba_server_status_df():
    conn = get_alibaba_db_connection()
    if conn is None:
        return pd.DataFrame()

    cursor = None
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT server_ip, server_action, server_action_details, date_time
            FROM server_status
            ORDER BY server_ip, date_time DESC, id DESC
            """
        )
        status_rows = cursor.fetchall()
        cursor.execute(
            """
            SELECT server_ip, server_name
            FROM server_details
            ORDER BY server_ip, id DESC
            """
        )
        detail_rows = cursor.fetchall()

        server_names = {}
        for detail in detail_rows:
            server_ip = str(detail.get("server_ip") or "").strip()
            server_name = str(detail.get("server_name") or "").strip()
            if server_ip and server_ip not in server_names:
                server_names[server_ip] = server_name or "unrecognized"

        latest_status = {}
        for row in status_rows:
            server_ip = str(row.get("server_ip") or "").strip()
            if server_ip and server_ip not in latest_status:
                latest_status[server_ip] = row

        current_utc = datetime.now(UTC).replace(tzinfo=None)
        polish_timezone = ZoneInfo("Europe/Warsaw")
        table_rows = []
        for server_ip, row in latest_status.items():
            date_time = row.get("date_time")
            if date_time is None:
                status = "Offline"
                polish_date_time = ""
            else:
                if date_time.tzinfo is not None:
                    utc_date_time = date_time.astimezone(UTC).replace(tzinfo=None)
                else:
                    utc_date_time = date_time
                age_minutes = max(0, (current_utc - utc_date_time).total_seconds() / 60)
                status = (
                    "Good"
                    if age_minutes < 5
                    else "Mid"
                    if age_minutes < 8
                    else "Offline"
                )
                polish_date_time = (
                    date_time.replace(tzinfo=UTC)
                    .astimezone(polish_timezone)
                    .strftime("%Y-%m-%d %H:%M:%S")
                )

            table_rows.append(
                {
                    "Server IP": server_ip,
                    "Server Name": server_names.get(server_ip, "unrecognized"),
                    "Server Status": status,
                    "Last Uptime": polish_date_time,
                    "Server Action": row.get("server_action") or "",
                    "Server Action Details": row.get("server_action_details") or "",
                }
            )

        uptime_df = pd.DataFrame(
            table_rows,
            columns=[
                "Server IP",
                "Server Name",
                "Server Status",
                "Last Uptime",
                "Server Action",
                "Server Action Details",
            ],
        )

        def get_server_name_sort_key(row):
            name = str(row["Server Name"] or "").strip().lower()
            match = re.fullmatch(r"(alibaba|hotmail)(\d+)", name)
            if match:
                group = 0 if match.group(1) == "alibaba" else 1
                return (group, int(match.group(2)), name)
            if name.startswith("alibaba"):
                return (0, 10**9, name)
            if name.startswith("hotmail"):
                return (1, 10**9, name)
            return (2, 0, name)

        return uptime_df.sort_values(
            by="Server Name",
            key=lambda names: names.map(
                lambda name: get_server_name_sort_key({"Server Name": name})
            ),
            kind="mergesort",
        ).reset_index(drop=True)
    except Exception as exc:
        st.error(f"Unable to load Alibaba server status: {exc}")
        return pd.DataFrame()
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def parse_alibaba_company_urls(text_value):
    if not isinstance(text_value, str) or not text_value.strip():
        return []

    urls = []
    for raw_line in text_value.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        for fragment in re.split(r"[\n,]+", line):
            candidate = fragment.strip().strip("\"'")
            if candidate.startswith(("http://", "https://")):
                alibaba_host = re.match(
                    r"^(https?://(?:[^/\s,]+\.)*alibaba\.com)",
                    candidate,
                    re.IGNORECASE,
                )
                if alibaba_host:
                    candidate = f"{alibaba_host.group(1)}/productlist.html"
                elif not candidate.endswith("/productlist.html"):
                    candidate += "/productlist.html"
                urls.append(candidate)

    return list(dict.fromkeys(urls))


def save_alibaba_company_urls(text_value):
    company_urls = parse_alibaba_company_urls(text_value)
    if not company_urls:
        return False, "Please enter at least one Alibaba company URL."

    conn = get_alibaba_db_connection()
    if conn is None:
        return False, "Unable to connect to Alibaba database."

    cursor = None
    try:
        cursor = conn.cursor()
        submitted_at = datetime.now(UTC)
        cursor.executemany(
            "INSERT IGNORE INTO companies (company_url, date_time) VALUES (%s, %s)",
            [(company_url, submitted_at) for company_url in company_urls],
        )
        conn.commit()
        saved_count = cursor.rowcount
        skipped_count = len(company_urls) - saved_count
        message = f"Saved {saved_count} Alibaba company URL(s)."
        if skipped_count:
            message += f" Skipped {skipped_count} existing URL(s)."
        return True, message
    except Exception as exc:
        conn.rollback()
        return False, str(exc)
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def get_alibaba_available_scraped_data_df():
    conn = get_alibaba_db_connection()
    if conn is None:
        return pd.DataFrame()

    cursor = None
    try:

        def fetch_rows():
            nonlocal cursor
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                """
                SELECT
                    c.company_name,
                    c.company_url,
                    COUNT(st.id) AS num_items,
                    SUM(
                        CASE
                            WHEN st.scrape_status = 'completed' THEN 1
                            ELSE 0
                        END
                    ) AS completed_items
                FROM companies AS c
                INNER JOIN scrape_tracking AS st ON st.company_url = c.company_url
                WHERE COALESCE(LOWER(TRIM(c.downloaded)), 'false') = 'false'
                GROUP BY c.id, c.company_name, c.company_url, c.date_time
                HAVING SUM(
                    CASE
                        WHEN st.scrape_status = 'completed' THEN 1
                        ELSE 0
                    END
                ) / COUNT(st.id) >= 1
                ORDER BY c.date_time DESC, c.id DESC
                """
            )
            rows = cursor.fetchall()
            companies_df = pd.DataFrame(rows)
            if companies_df.empty:
                return companies_df

            companies_df["num_items"] = companies_df["num_items"].astype(int)
            companies_df["completed_items"] = (
                companies_df["completed_items"].fillna(0).astype(int)
            )
            companies_df["completion_percentage"] = (
                companies_df["completed_items"] / companies_df["num_items"] * 100
            ).round(1)
            companies_df["scraped"] = [
                f"{completed}/{total} ({percentage:.1f}%)"
                for completed, total, percentage in zip(
                    companies_df["completed_items"],
                    companies_df["num_items"],
                    companies_df["completion_percentage"],
                )
            ]
            return companies_df[
                [
                    "company_name",
                    "company_url",
                    "num_items",
                    "completed_items",
                    "completion_percentage",
                    "scraped",
                ]
            ].rename(
                columns={
                    "company_name": "Company Name",
                    "company_url": "Company URL",
                    "num_items": "Total Items",
                    "completed_items": "Items Scraped",
                    "completion_percentage": "Completion Percentage",
                    "scraped": "Scraped",
                }
            )

        return retry_db_operation(
            "Available Alibaba scraped data query",
            fetch_rows,
            retries=5,
            delay_seconds=1,
        )
    except Exception as exc:
        st.error(
            f"Unable to load available Alibaba scraped data after 5 attempts: {exc}"
        )
        return pd.DataFrame()
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def get_alibaba_currently_scraping_data_df():
    conn = get_alibaba_db_connection()
    if conn is None:
        return pd.DataFrame()

    cursor = None
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT
                c.company_name,
                c.company_url,
                COUNT(st.id) AS num_items,
                SUM(
                    CASE
                        WHEN st.scrape_status = 'completed' THEN 1
                        ELSE 0
                    END
                ) AS completed_items
            FROM companies AS c
            LEFT JOIN scrape_tracking AS st ON st.company_url = c.company_url
            WHERE COALESCE(LOWER(TRIM(c.downloaded)), 'false') = 'false'
            GROUP BY c.id, c.company_name, c.company_url, c.date_time
            HAVING SUM(
                CASE
                    WHEN st.scrape_status = 'completed' THEN 1
                    ELSE 0
                END
            ) / NULLIF(COUNT(st.id), 0) < 1
            OR COUNT(st.id) = 0
            ORDER BY c.date_time DESC, c.id DESC
            """
        )
        rows = cursor.fetchall()
        companies_df = pd.DataFrame(rows)
        if companies_df.empty:
            return companies_df

        companies_df["num_items"] = companies_df["num_items"].astype(int)
        companies_df["completed_items"] = (
            companies_df["completed_items"].fillna(0).astype(int)
        )
        companies_df["download_percentage"] = (
            (companies_df["completed_items"] / companies_df["num_items"] * 100)
            .where(companies_df["num_items"] > 0, 0)
            .fillna(0)
            .round(1)
        )
        companies_df["scraped"] = [
            f"{completed}/{total} ({percentage:.1f}%)"
            for completed, total, percentage in zip(
                companies_df["completed_items"],
                companies_df["num_items"],
                companies_df["download_percentage"],
            )
        ]
        return companies_df[
            [
                "company_name",
                "company_url",
                "num_items",
                "completed_items",
                "download_percentage",
                "scraped",
            ]
        ].rename(
            columns={
                "company_name": "Company Name",
                "company_url": "Company URL",
                "num_items": "Total Items",
                "completed_items": "Items Scraped",
                "download_percentage": "Download Percentage",
                "scraped": "Scraped",
            }
        )
    except Exception as exc:
        st.error(f"Unable to load currently scraping Alibaba data: {exc}")
        return pd.DataFrame()
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def get_alibaba_downloaded_company_urls():
    conn = get_alibaba_db_connection()
    if conn is None:
        return []

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT company_url
            FROM companies
            WHERE COALESCE(LOWER(TRIM(downloaded)), 'false') = 'true'
            ORDER BY date_time DESC, id DESC
            """
        )
        return [row[0] for row in cursor.fetchall() if row and row[0]]
    except Exception as exc:
        st.error(f"Unable to load downloaded Alibaba companies: {exc}")
        return []
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def build_alibaba_available_scraped_data_zip(company_urls, progress_callback=None):
    conn = get_alibaba_db_connection()
    if conn is None:
        return None, "Unable to connect to Alibaba database."

    cursor = None
    try:

        def fetch_zip_data():
            nonlocal cursor
            cursor = conn.cursor(dictionary=True)
            if not company_urls:
                return None, "No companies meet the 95% completion criterion."

            placeholders = ", ".join(["%s"] * len(company_urls))
            cursor.execute(
                f"""
                SELECT st.company_url, c.company_name, st.item_name, st.scrape_result
                FROM scrape_tracking AS st
                INNER JOIN companies AS c ON c.company_url = st.company_url
                WHERE st.company_url IN ({placeholders})
                  AND st.scrape_status = 'completed'
                ORDER BY st.company_url, st.id
                """,
                tuple(company_urls),
            )
            rows = cursor.fetchall()
            if not rows:
                return None, "No completed items found for the selected companies."

            rows_by_company = {}
            for row in rows:
                rows_by_company.setdefault(row["company_url"], []).append(row)

            archive_buffer = io.BytesIO()
            with zipfile.ZipFile(
                archive_buffer, "w", compression=zipfile.ZIP_DEFLATED
            ) as archive:
                used_company_names = set()
                total_items = sum(
                    len(rows_by_company.get(company_url, []))
                    for company_url in company_urls
                )
                processed_items = 0
                if progress_callback is not None:
                    progress_callback(0, total_items)

                for company_url in company_urls:
                    company_rows = rows_by_company.get(company_url, [])
                    if not company_rows:
                        continue

                    company_name = str(
                        company_rows[0].get("company_name") or company_url
                    ).strip()
                    safe_company_name = (
                        re.sub(r"[^A-Za-z0-9._ -]+", "_", company_name).strip()
                        or "company"
                    )
                    base_company_name = safe_company_name
                    suffix = 2
                    while safe_company_name.lower() in used_company_names:
                        safe_company_name = f"{base_company_name}_{suffix}"
                        suffix += 1
                    used_company_names.add(safe_company_name.lower())

                    company_buffer = io.BytesIO()
                    used_item_names = set()
                    with zipfile.ZipFile(
                        company_buffer, "w", compression=zipfile.ZIP_DEFLATED
                    ) as company_archive:
                        for row in company_rows:
                            item_name = str(row.get("item_name") or "item").strip()
                            safe_item_name = (
                                re.sub(r"[^A-Za-z0-9._ -]+", "_", item_name).strip()
                                or "item"
                            )
                            base_item_name = safe_item_name
                            suffix = 2
                            while safe_item_name.lower() in used_item_names:
                                safe_item_name = f"{base_item_name}_{suffix}"
                                suffix += 1
                            used_item_names.add(safe_item_name.lower())

                            scrape_result = row.get("scrape_result")
                            if isinstance(scrape_result, str):
                                try:
                                    scrape_result = json.loads(scrape_result)
                                except json.JSONDecodeError:
                                    pass
                            company_archive.writestr(
                                f"{safe_item_name}.json",
                                json.dumps(scrape_result, ensure_ascii=False, indent=2),
                            )
                            processed_items += 1
                            if progress_callback is not None:
                                progress_callback(processed_items, total_items)

                    company_buffer.seek(0)
                    archive.writestr(
                        f"{safe_company_name}.zip", company_buffer.getvalue()
                    )

            archive_buffer.seek(0)
            return archive_buffer.getvalue(), "available_scraped_data.zip"

        return retry_db_operation(
            "Alibaba available scraped data ZIP build",
            fetch_zip_data,
            retries=5,
            delay_seconds=1,
        )
    except Exception as exc:
        return None, f"Unable to prepare available scraped data after 5 attempts: {exc}"
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def mark_alibaba_companies_downloaded(company_urls):
    if not company_urls:
        return False, "No companies were included in the download."

    conn = get_alibaba_db_connection()
    if conn is None:
        return False, "Unable to connect to Alibaba database."

    cursor = None
    try:
        cursor = conn.cursor()
        placeholders = ", ".join(["%s"] * len(company_urls))
        cursor.execute(
            f"""
            UPDATE companies
            SET downloaded = 'true',
                download_time = UTC_TIMESTAMP()
            WHERE company_url IN ({placeholders})
              AND COALESCE(LOWER(TRIM(downloaded)), 'false') = 'false'
            """,
            tuple(company_urls),
        )
        updated_count = cursor.rowcount
        conn.commit()
        return True, f"Marked {updated_count} company download(s)."
    except Exception as exc:
        conn.rollback()
        return False, str(exc)
    finally:
        if cursor is not None:
            cursor.close()
        conn.close()


def get_db_tables():
    conn = get_db_connection()
    if conn is None:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute("SHOW TABLES")
        tables = [row[0] for row in cursor.fetchall()]
        return tables
    except Exception as exc:
        st.error(f"Unable to load tables: {exc}")
        return []
    finally:
        cursor.close()
        conn.close()


def get_current_server_ip():
    settings = load_bot_settings()
    return settings.get("SERVER_IP", "")


BATCHES = ["batch_1", "batch_2", "batch_3", "batch_4", "batch_5", "batch_6", "batch_7"]
SCHEDULER_INTERVAL = timedelta(minutes=180)


def get_poland_timezone():
    return ZoneInfo("Europe/Warsaw")


def get_now_poland():
    return datetime.now(get_poland_timezone())


def format_duration_for_display(total_seconds):
    seconds = int(abs(total_seconds))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)

    if days > 0:
        return f"{days} day{'s' if days != 1 else ''} {hours} hour{'s' if hours != 1 else ''} {minutes} minute{'s' if minutes != 1 else ''}"

    if hours > 0:
        return f"{hours} hour{'s' if hours != 1 else ''} {minutes} minute{'s' if minutes != 1 else ''} {seconds} second{'s' if seconds != 1 else ''}"

    if minutes > 0:
        return f"{minutes} minute{'s' if minutes != 1 else ''} {seconds} second{'s' if seconds != 1 else ''}"

    return f"{seconds} second{'s' if seconds != 1 else ''}"


def format_remaining_time(delta):
    total_seconds = int(delta.total_seconds())
    if total_seconds < 0:
        return f"ran {format_duration_for_display(total_seconds)} ago"
    return format_duration_for_display(total_seconds)


def get_smtp_scheduler_map():
    conn = get_db_connection()
    if conn is None:
        return {}

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT schedule_batch, schedule_time FROM smtp_scheduler ORDER BY schedule_batch"
        )
        rows = cursor.fetchall()
        result = {}
        for row in rows:
            batch_name = row.get("schedule_batch")
            schedule_time = row.get("schedule_time")
            if batch_name is None:
                continue
            if isinstance(schedule_time, str):
                try:
                    schedule_time = datetime.fromisoformat(
                        schedule_time.replace("Z", "+00:00")
                    )
                except ValueError:
                    schedule_time = None
            if schedule_time is not None and schedule_time.tzinfo is None:
                schedule_time = schedule_time.replace(tzinfo=UTC)
            result[batch_name] = schedule_time
        return result
    except Exception as exc:
        st.error(f"Unable to load SMTP scheduler data: {exc}")
        return {}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def ensure_smtp_scheduler_unique_index():
    conn = get_db_connection()
    if conn is None:
        return False

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SHOW INDEX FROM smtp_scheduler WHERE Key_name = 'unique_smtp_batch_name'"
        )
        if cursor.fetchone() is None:
            cursor.execute(
                "CREATE UNIQUE INDEX unique_smtp_batch_name ON smtp_scheduler(schedule_batch)"
            )
            conn.commit()
        return True
    except Exception:
        return False
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def get_smtp_scheduler_display_rows():
    conn = get_db_connection()
    if conn is None:
        return []

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT schedule_batch, schedule_time FROM smtp_scheduler ORDER BY schedule_batch"
        )
        rows = []
        for row in cursor.fetchall():
            batch_name = row.get("schedule_batch")
            schedule_time = row.get("schedule_time")
            if batch_name is None or schedule_time is None:
                continue
            if schedule_time.tzinfo is None:
                schedule_time = schedule_time.replace(tzinfo=UTC)
            local_time = schedule_time.astimezone(get_poland_timezone())
            remaining = schedule_time - datetime.now(UTC)
            rows.append(
                {
                    "Batch": batch_name,
                    "Scheduled (Poland)": local_time.strftime("%Y-%m-%d %H:%M:%S"),
                    "Time Remaining": format_remaining_time(remaining),
                }
            )
        return rows
    except Exception as exc:
        st.error(f"Unable to load SMTP scheduler display: {exc}")
        return []
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def save_smtp_scheduler_schedule(batch_values):
    if not batch_values:
        return False, "No schedule values provided."

    ensure_smtp_scheduler_unique_index()
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        for batch_name, date_value, time_value in batch_values:
            if batch_name not in BATCHES:
                continue
            if date_value is None:
                continue
            parsed_time = parse_scheduler_time(time_value)
            if parsed_time is None:
                continue
            local_dt = datetime.combine(date_value, parsed_time).replace(
                tzinfo=get_poland_timezone()
            )
            utc_dt = local_dt.astimezone(UTC).replace(tzinfo=None)
            cursor.execute(
                """
                INSERT INTO smtp_scheduler (schedule_batch, schedule_time)
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE schedule_time = VALUES(schedule_time)
                """,
                (batch_name, utc_dt),
            )
        conn.commit()
        return True, "SMTP schedule saved successfully."
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def apply_scheduler_autofill(start_batch_name, first_date, first_time, refresh=False):
    parsed_time = parse_scheduler_time(first_time)
    if first_date is None or parsed_time is None:
        return {}

    start_index = BATCHES.index(start_batch_name)
    start_dt = datetime.combine(first_date, parsed_time).replace(
        tzinfo=get_poland_timezone()
    )
    updates = {}

    for target_index in range(start_index + 1, len(BATCHES)):
        target_batch = BATCHES[target_index]
        if (not refresh) and st.session_state.get(
            f"manual_override_{target_batch}", False
        ):
            continue
        offset = target_index - start_index
        candidate_dt = start_dt + (SCHEDULER_INTERVAL * offset)
        updates[target_batch] = {
            "date": candidate_dt.date(),
            "time": candidate_dt.strftime("%H:%M"),
        }
        st.session_state[f"manual_override_{target_batch}"] = False

    return updates


def mark_scheduler_batch_manual(batch_name):
    st.session_state[f"manual_override_{batch_name}"] = True


def handle_scheduler_batch_change(batch_name):
    if batch_name not in BATCHES:
        return

    date_value = st.session_state.get(f"scheduler_date_{batch_name}")
    time_value = st.session_state.get(f"scheduler_time_{batch_name}")
    if date_value is not None and time_value is not None:
        st.session_state["scheduler_autofill_pending"] = {
            "start_batch_name": batch_name,
            "first_date": date_value,
            "first_time": time_value,
            "refresh": False,
        }


def refresh_scheduler_autofill_button():
    if not BATCHES:
        return

    first_batch = BATCHES[0]
    first_date = st.session_state.get(f"scheduler_date_{first_batch}")
    first_time = st.session_state.get(f"scheduler_time_{first_batch}")
    if first_date is not None and first_time is not None:
        for batch_name in BATCHES[1:]:
            st.session_state[f"manual_override_{batch_name}"] = False
        st.session_state["scheduler_autofill_pending"] = {
            "start_batch_name": first_batch,
            "first_date": first_date,
            "first_time": first_time,
            "refresh": True,
        }


def serialize_scheduler_time(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)


def parse_scheduler_time(value):
    if value is None:
        return None
    if hasattr(value, "hour") and hasattr(value, "minute"):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def hydrate_scheduler_state_from_db():
    db_values = get_smtp_scheduler_map()
    for batch_name in BATCHES:
        st.session_state.setdefault(f"manual_override_{batch_name}", False)
        if batch_name in db_values:
            schedule_dt = db_values[batch_name]
            if schedule_dt.tzinfo is None:
                schedule_dt = schedule_dt.replace(tzinfo=UTC)
            local_dt = schedule_dt.astimezone(get_poland_timezone())
            st.session_state.setdefault(f"scheduler_date_{batch_name}", local_dt.date())
            st.session_state.setdefault(
                f"scheduler_time_{batch_name}", local_dt.strftime("%H:%M")
            )
        else:
            default_now = get_now_poland()
            st.session_state.setdefault(
                f"scheduler_date_{batch_name}", default_now.date()
            )
            st.session_state.setdefault(
                f"scheduler_time_{batch_name}", default_now.strftime("%H:%M")
            )


def get_scheduler_default_values():
    now = get_now_poland()
    default_values = {}
    for batch_name in BATCHES:
        default_values[f"scheduler_date_{batch_name}"] = now.date()
        default_values[f"scheduler_time_{batch_name}"] = now.strftime("%H:%M")
        st.session_state.setdefault(f"manual_override_{batch_name}", False)
    return default_values


def get_smtp_server_stats_df():
    columns = [
        "server_number",
        "server_type",
        "server_ip",
        "stat_date",
        "total_senders",
        "total_failed_senders_today",
        "total_recipients_sent_today",
        "average_recipients_per_sender",
        "sent_recipients_percentage",
        "total_batches_sent_today",
        "average_batch_time",
        "average_batch_per_run",
        "updated_at",
    ]
    conn = get_db_connection()
    if conn is None:
        return pd.DataFrame(columns=columns)

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT
                stats.server_ip,
                COALESCE(sd.server_type, 'undefined') AS server_type,
                stats.stat_date,
                stats.total_senders,
                stats.total_failed_senders_today,
                stats.total_recipients_sent_today,
                stats.average_recipients_per_sender,
                stats.sent_recipients_percentage,
                stats.total_batches_sent_today,
                stats.average_batch_time,
                stats.average_batch_per_run,
                stats.updated_at
            FROM smtp_server_stats stats
            LEFT JOIN servers_details sd ON sd.server_ip = stats.server_ip
            ORDER BY stats.server_ip
            """
        )
        rows = cursor.fetchall()
        cursor.close()

        if not rows:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(rows)
        df["server_type"] = (
            df["server_type"].fillna("undefined").replace({"": "undefined"})
        )
        df.insert(0, "server_number", range(1, len(df) + 1))
        return df[columns]
    except Exception as exc:
        st.error(f"Unable to load SMTP server stats: {exc}")
        return pd.DataFrame(columns=columns)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def get_server_uptime_status_df():
    conn = get_db_connection()
    if conn is None:
        return pd.DataFrame(
            columns=[
                "server_number",
                "server_ip",
                "last_update_time_utc",
                "last_update_seconds",
                "status",
                "server_status",
                "server_type",
            ]
        )

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT
                ss.server_ip,
                ss.last_uptime AS last_update_time_utc,
                TIMESTAMPDIFF(SECOND, ss.last_uptime, UTC_TIMESTAMP()) AS last_update_seconds,
                ss.status AS server_status,
                COALESCE(sd.server_type, 'undefined') AS server_type
            FROM server_status ss
            LEFT JOIN servers_details sd ON sd.server_ip = ss.server_ip
            ORDER BY ss.server_ip
            """
        )
        rows = cursor.fetchall()
        cursor.close()

        if not rows:
            return pd.DataFrame(
                columns=[
                    "server_number",
                    "server_ip",
                    "last_update_time_utc",
                    "last_update_seconds",
                    "status",
                    "server_status",
                    "server_type",
                ]
            )

        df = pd.DataFrame(rows)
        df["server_ip"] = df["server_ip"].fillna("")
        df["last_update_time_utc"] = pd.to_datetime(
            df["last_update_time_utc"], errors="coerce"
        )
        df["last_update_seconds"] = pd.to_numeric(
            df["last_update_seconds"], errors="coerce"
        ).fillna(0)
        df["server_type"] = (
            df["server_type"].fillna("undefined").replace({"": "undefined"})
        )
        df["server_status"] = df["server_status"].fillna("")

        def get_status(seconds):
            if pd.isna(seconds):
                return "offline"
            if seconds < (60 * 2):
                return "good"
            if seconds <= (60 * 3):
                return "mid"
            return "offline"

        df["status"] = df["last_update_seconds"].apply(get_status)

        def get_server_sort_key(server_name):
            name = str(server_name or "").strip().lower()
            if "alibaba" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (0, number, name)
            if "ovh" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (1, number, name)
            if "smtp" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (2, number, name)
            if "hotmail" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (3, number, name)
            if "debian" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (4, number, name)
            if "contabo" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (5, number, name)
            if "inter" in name:
                match = re.search(r"(\d+)", name)
                number = int(match.group(1)) if match else 10**9
                return (6, number, name)
            return (3, 10**9, name)

        status_order = {"good": 0, "mid": 1, "offline": 2}
        df["status_rank"] = df["status"].map(status_order)
        df["server_sort_key"] = df["server_type"].apply(get_server_sort_key)
        df = df.sort_values(
            by=["status_rank", "server_sort_key"],
            kind="mergesort",
        ).reset_index(drop=True)
        df.insert(0, "server_number", range(1, len(df) + 1))

        df["last_update_time_utc"] = df["last_update_time_utc"].dt.strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        return df[
            [
                "server_number",
                "server_ip",
                "last_update_time_utc",
                "last_update_seconds",
                "status",
                "server_status",
                "server_type",
            ]
        ]
    except Exception as exc:
        st.error(f"Unable to load server uptime status: {exc}")
        return pd.DataFrame(
            columns=[
                "server_number",
                "server_ip",
                "last_update_time_utc",
                "last_update_seconds",
                "status",
                "server_status",
                "server_type",
            ]
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def get_family_hotmail_uptime_status_df():
    conn = get_db_connection()
    if conn is None:
        return pd.DataFrame(
            columns=[
                "server_number",
                "server_ip",
                "server_type",
                "status",
                "current_action",
                "last_update_time_utc",
            ]
        )

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT
                sd.server_id,
                sd.server_ip,
                sd.server_type,
                ss.last_uptime AS last_update_time_utc,
                ss.current_action
            FROM familybot_servers_details sd
            LEFT JOIN server_status_family_and_hotmail ss
                ON ss.server_ip = sd.server_ip
            ORDER BY sd.server_id ASC
            """
        )
        rows = cursor.fetchall()
        cursor.close()

        if not rows:
            return pd.DataFrame(
                columns=[
                    "server_number",
                    "server_ip",
                    "server_type",
                    "status",
                    "current_action",
                    "last_update_time_utc",
                ]
            )

        df = pd.DataFrame(rows)
        df["server_ip"] = df["server_ip"].fillna("")
        df["server_type"] = (
            df["server_type"].fillna("undefined").replace({"": "undefined"})
        )
        df["current_action"] = df["current_action"].fillna("—")
        df["last_update_time_utc"] = pd.to_datetime(
            df["last_update_time_utc"], errors="coerce", utc=True
        )
        df["last_update_seconds"] = (
            datetime.now(UTC) - df["last_update_time_utc"]
        ).dt.total_seconds()

        def get_status(seconds):
            if pd.isna(seconds):
                return "offline"
            if seconds < (60 * 10):
                return "online"
            if seconds <= (60 * 15):
                return "mid"
            return "offline"

        df["status"] = df["last_update_seconds"].apply(get_status)
        df["last_update_time_utc"] = df["last_update_time_utc"].dt.strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        df = df.sort_values(by=["server_id"], kind="mergesort").reset_index(drop=True)
        df.insert(0, "server_number", range(1, len(df) + 1))
        return df[
            [
                "server_number",
                "server_ip",
                "server_type",
                "status",
                "current_action",
                "last_update_time_utc",
            ]
        ]
    except Exception as exc:
        st.error(f"Unable to load family/hotmail server status: {exc}")
        return pd.DataFrame(
            columns=[
                "server_number",
                "server_ip",
                "server_type",
                "status",
                "current_action",
                "last_update_time_utc",
            ]
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def insert_family_hotmail_action(server_ip, action, country=None):
    """Insert or update an action for a family/hotmail server."""
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        now_utc = datetime.now(UTC)

        cursor.execute(
            """
            INSERT INTO familybot_actions_tracker 
            (server_ip, date_time, action)
            VALUES (%s, %s, %s)
            """,
            (server_ip, now_utc, f"{action}:{country}" if country else action),
        )
        conn.commit()
        return True, "Action recorded"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def bulk_insert_family_hotmail_actions(actions_list):
    """Bulk insert selected server actions as a single JSON payload.

    actions_list: List of dicts with keys: server_ip, action, country (optional)
    """
    if not actions_list:
        return False, "No actions to insert"

    normalized_actions = []
    for action_data in actions_list:
        server_ip = action_data.get("server_ip")
        action = action_data.get("action")
        country = action_data.get("country")

        if not server_ip or not action:
            continue

        normalized_actions.append(
            {
                "server_ip": server_ip,
                "action": action,
                "country": country,
            }
        )

    if not normalized_actions:
        return False, "No valid actions to insert"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        now_utc = datetime.now(UTC)
        payload = json.dumps(normalized_actions, ensure_ascii=False)
        server_ip_value = (
            ", ".join(
                item["server_ip"]
                for item in normalized_actions
                if item.get("server_ip")
            )
            or "multiple"
        )

        cursor.execute(
            """
            INSERT INTO familybot_actions_tracker 
            (server_ip, date_time, action)
            VALUES (%s, %s, %s)
            """,
            (server_ip_value, now_utc, payload),
        )

        conn.commit()
        return (
            True,
            f"Inserted {len(normalized_actions)} server action(s) in one payload",
        )
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def insert_manual_sender_action(batch_number=None):
    """Insert an action row into manualbot_actions_tracker.

    batch_number: optional int. If provided, will be stored in the batch_number column.
    """
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"
    try:
        cursor = conn.cursor()
        if batch_number is None:
            cursor.execute(
                "INSERT INTO manualbot_actions_tracker "
                "(server_ip, date_time, action, status) VALUES (%s, %s, %s, %s)",
                (get_current_server_ip(), datetime.now(UTC), "run_bots", "True"),
            )
        else:
            cursor.execute(
                "INSERT INTO manualbot_actions_tracker "
                "(server_ip, date_time, action, batch_number, status) VALUES (%s, %s, %s, %s, %s)",
                (
                    get_current_server_ip(),
                    datetime.now(UTC),
                    "run_bots",
                    int(batch_number),
                    "True",
                ),
            )

        conn.commit()
        return True, "Signal sent.."

    except Exception as exc:
        return False, f"Unable to insert action: {exc}"
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def get_today_used_run_bots_batches():
    """Return batch numbers already used today for run_bots actions."""
    conn = get_db_connection()
    if conn is None:
        return []
    try:
        cursor = conn.cursor()
        today_start = datetime.now(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        cursor.execute(
            "SELECT DISTINCT batch_number FROM manualbot_actions_tracker "
            "WHERE action = %s AND status = %s AND date_time >= %s "
            "AND batch_number IS NOT NULL",
            ("run_bots", "True", today_start),
        )
        rows = cursor.fetchall()
        return [int(row[0]) for row in rows if row and row[0] is not None]
    except Exception:
        return []
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def insert_manual_shutdown_action():
    """Insert a manual shutdown action into manualbot_actions_tracker."""
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO manualbot_actions_tracker "
            "(server_ip, date_time, action, status) VALUES (%s, %s, %s, %s)",
            (get_current_server_ip(), datetime.now(UTC), "manual_shutdown", "True"),
        )
        conn.commit()
        return True, "Shutdown signal sent.."
    except Exception as exc:
        return False, f"Unable to insert shutdown action: {exc}"
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def insert_manual_update_action():
    """Insert an update action into manualbot_actions_tracker."""
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO manualbot_actions_tracker "
            "(server_ip, date_time, action, status) VALUES (%s, %s, %s, %s)",
            (get_current_server_ip(), datetime.now(UTC), "update", "True"),
        )
        conn.commit()
        return True, "Update signal sent.."
    except Exception as exc:
        return False, f"Unable to insert update action: {exc}"
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def truncate_table(table_name):
    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"
    try:
        cursor = conn.cursor()
        cursor.execute(f"TRUNCATE TABLE `{table_name}`")
        conn.commit()
        return True, None
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def replace_manualbot_texts(text_value, country=None):
    if not isinstance(text_value, str) or not text_value.strip():
        return False, "Please enter text for manualbot_texts."

    success, error = truncate_table("manualbot_texts")
    if not success:
        return False, f"Unable to clear manualbot_texts: {error}"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        if country and country.strip():
            cursor.execute(
                "INSERT INTO manualbot_texts (text, country) VALUES (%s, %s)",
                (text_value.strip(), country.strip()),
            )
        else:
            cursor.execute(
                "INSERT INTO manualbot_texts (text) VALUES (%s)",
                (text_value.strip(),),
            )
        conn.commit()
        return True, "manualbot_texts replaced successfully."
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def replace_manualbot_subjects(subjects_value, country=None):
    if not isinstance(subjects_value, str) or not subjects_value.strip():
        return False, "Please enter one or more subjects for manualbot_subjects."

    values = [line.strip() for line in subjects_value.splitlines() if line.strip()]
    if not values:
        return False, "No valid subjects found. Enter one subject per line."

    success, error = truncate_table("manualbot_subjects")
    if not success:
        return False, f"Unable to clear manualbot_subjects: {error}"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        if country and country.strip():
            for subject in values:
                cursor.execute(
                    "INSERT INTO manualbot_subjects (subject, country) VALUES (%s, %s)",
                    (subject, country.strip()),
                )
        else:
            for subject in values:
                cursor.execute(
                    "INSERT INTO manualbot_subjects (subject) VALUES (%s)",
                    (subject,),
                )
        conn.commit()
        return True, f"manualbot_subjects replaced with {len(values)} record(s)."
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def replace_manualbot_hyperlink_text(uploaded_file, text_input="", country=None):
    content = ""
    if uploaded_file is not None:
        content = uploaded_file.read().decode("utf-8", errors="replace")
    elif text_input:
        content = text_input
    else:
        return (
            False,
            "Please upload a TXT or CSV file or paste hyperlinks for manualbot_hyperlink_text.",
        )

    values = [line.strip() for line in content.splitlines() if line.strip()]
    if values and values[0].strip().lower() in ("hyperlink_text", "link"):
        values = values[1:]
    values = [line for line in values if line]
    if not values:
        return False, "No hyperlinks were provided for manualbot_hyperlink_text."

    success, error = truncate_table("manualbot_hyperlink_text")
    if not success:
        return False, f"Unable to clear manualbot_hyperlink_text: {error}"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        if country and country.strip():
            for hyperlink in values:
                cursor.execute(
                    "INSERT INTO manualbot_hyperlink_text (hyperlink_text, country) VALUES (%s, %s)",
                    (hyperlink, country.strip()),
                )
        else:
            for hyperlink in values:
                cursor.execute(
                    "INSERT INTO manualbot_hyperlink_text (hyperlink_text) VALUES (%s)",
                    (hyperlink,),
                )
        conn.commit()
        return (
            True,
            f"manualbot_hyperlink_text replaced with {len(values)} hyperlink(s).",
        )
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def random_subdomain(length=6):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def generate_subdomains(domain, count=1000):
    return [domain]
    # subs = set()
    # while len(subs) < count:
    #     subs.add(f"http://{random_subdomain()}.{domain}")
    # return list(subs)


def replace_sender_link_from_domain(
    table_name,
    domain_input,
    country=None,
    server_assignments=None,
):
    if not isinstance(domain_input, str) or not domain_input.strip():
        return False, "Please enter one or more domains for sender_link generation."

    domains = [line.strip() for line in domain_input.splitlines() if line.strip()]
    if not domains:
        return False, "No valid domains found. Enter one domain per line."

    all_links = []
    for domain in domains:
        if "." not in domain:
            return (
                False,
                f"Invalid domain: {domain}. Please enter fully qualified domains.",
            )
        try:
            all_links.extend(generate_subdomains(domain, 1000))
        except Exception as exc:
            return False, f"Failed to generate subdomains for {domain}: {exc}"

    if not all_links:
        return False, "No subdomains were generated from the provided domains."

    success, error = truncate_table(table_name)
    if not success:
        return False, f"Unable to clear {table_name}: {error}"

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database"

    try:
        cursor = conn.cursor()
        if country and country.strip():
            values = [(link.lower(), country.strip()) for link in all_links]
            query = f"INSERT INTO {table_name} (link, country) VALUES (%s, %s)"
        else:
            values = [(link.lower(),) for link in all_links]
            query = f"INSERT INTO {table_name} (link) VALUES (%s)"

        cursor.executemany(query, values)
        conn.commit()
        return (
            True,
            f"{table_name} replaced with {len(all_links)} generated subdomain(s).",
        )
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def test_db_connection():
    if mysql is None:
        return False, (
            "mysql-connector-python is not installed. Install it with `pip install mysql-connector-python`."
        )
    try:
        conn = mysql.connector.connect(**get_db_config())
        conn.close()
        return True, "Database connection successful."
    except Exception as exc:
        return False, f"Unable to connect to database: {exc}"


def create_database():
    """Create the database and all tables from db_schema.sql"""
    schema_path = os.path.join(THE_BASE_DIR, "db_schema.sql")
    if not os.path.exists(schema_path):
        return False, "db_schema.sql not found"

    try:
        with open(schema_path, "r", encoding="utf-8") as f:
            schema_sql = f.read()

        # Connect without specifying database to create it
        config = get_db_config()
        config_no_db = {k: v for k, v in config.items() if k != "database"}
        conn = mysql.connector.connect(**config_no_db)
        cursor = conn.cursor()

        # Execute the schema
        for statement in schema_sql.split(";"):
            statement = statement.strip()
            if statement:
                cursor.execute(statement)

        conn.commit()
        cursor.close()
        conn.close()
        return True, "Database created successfully"
    except Exception as exc:
        return False, f"Error creating database: {str(exc)}"


def parse_schema(file_path):
    """Parse CREATE TABLE statements from a SQL file to get table and full column definitions"""
    tables = {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return tables

    create_table_pattern = re.compile(
        r"CREATE TABLE\s+`?(\w+)`?\s*\((.*?)\);", re.DOTALL | re.IGNORECASE
    )
    for match in create_table_pattern.finditer(content):
        table_name = match.group(1)
        table_def = match.group(2)
        columns = {}
        lines = [line.strip() for line in table_def.split(",") if line.strip()]
        for line in lines:
            if (
                line.upper().startswith("PRIMARY KEY")
                or line.upper().startswith("KEY")
                or line.upper().startswith("CONSTRAINT")
                or line.upper().startswith("INDEX")
                or line.upper().startswith("UNIQUE")
            ):
                continue
            col_match = re.match(r"`?(\w+)`?\s+(.+)$", line, re.IGNORECASE)
            if col_match:
                col_name = col_match.group(1)
                col_def = col_match.group(2).strip()
                columns[col_name] = col_def
        tables[table_name] = columns
    return tables


def get_current_schema():
    """Get the current database schema from the live database"""
    conn = get_db_connection()
    if conn is None:
        return {}

    try:
        cursor = conn.cursor()
        cursor.execute("SHOW TABLES")
        tables_list = [row[0] for row in cursor.fetchall()]

        schema = {}
        for table in tables_list:
            cursor.execute(f"SHOW COLUMNS FROM `{table}`")
            columns = {}
            for row in cursor.fetchall():
                col_name = row[0]
                col_type = row[1]
                is_nullable = row[2] == "YES"
                default = row[4]
                extra = row[5]
                full_def = col_type
                if not is_nullable:
                    full_def += " NOT NULL"
                if default is not None:
                    full_def += f" DEFAULT {default}"
                if extra:
                    full_def += f" {extra}"
                columns[col_name] = full_def
            schema[table] = columns

        cursor.close()
        conn.close()
        return schema
    except Exception:
        return {}


def compare_schemas(current_schema, new_schema):
    """Compare current and new schemas, return detailed differences"""
    differences = {"new_tables": [], "dropped_tables": [], "modified_tables": {}}

    for table in new_schema:
        if table not in current_schema:
            differences["new_tables"].append(table)

    for table in current_schema:
        if table not in new_schema:
            differences["dropped_tables"].append(table)

    for table in new_schema:
        if table in current_schema:
            current_cols = current_schema[table]
            new_cols = new_schema[table]

            table_changes = {
                "new_columns": [],
                "dropped_columns": [],
                "modified_columns": [],
            }

            for col in new_cols:
                if col not in current_cols:
                    table_changes["new_columns"].append((col, new_cols[col]))

            for col in current_cols:
                if col not in new_cols:
                    table_changes["dropped_columns"].append((col, current_cols[col]))

            for col in current_cols:
                if col in new_cols and current_cols[col] != new_cols[col]:
                    table_changes["modified_columns"].append(
                        {
                            "column": col,
                            "old_type": current_cols[col],
                            "new_type": new_cols[col],
                        }
                    )

            if (
                table_changes["new_columns"]
                or table_changes["dropped_columns"]
                or table_changes["modified_columns"]
            ):
                differences["modified_tables"][table] = table_changes

    return differences


def get_schema_comparison():
    """Get the current vs new schema comparison"""
    schema_path = os.path.join(THE_BASE_DIR, "db_schema.sql")
    if not os.path.exists(schema_path):
        return None, "db_schema.sql not found"

    current_schema = get_current_schema()
    if not current_schema:
        return None, "Could not read current database schema"

    new_schema = parse_schema(schema_path)
    differences = compare_schemas(current_schema, new_schema)

    return differences, None


def apply_schema_changes(differences, skip_drop_tables=True):
    """Apply schema changes with safety checks. Never drops tables by default."""
    conn = get_db_connection()
    if conn is None:
        return False, "No database connection"

    cursor = conn.cursor()
    changes_applied = []

    try:
        schema_path = os.path.join(THE_BASE_DIR, "db_schema.sql")
        schema_tables = parse_schema(schema_path)

        # Step 1: Create new tables
        for table in differences["new_tables"]:
            if table in schema_tables:
                try:
                    cols_def = []
                    for col_name, col_def in schema_tables[table].items():
                        cols_def.append(f"`{col_name}` {col_def}")
                    create_stmt = (
                        f"CREATE TABLE `{table}` (" + ", ".join(cols_def) + ")"
                    )
                    cursor.execute(create_stmt)
                    changes_applied.append(f"Created table: {table}")
                except Exception as e:
                    return False, f"Failed to create table {table}: {str(e)}"

        # Step 2: Modify existing tables - only alter structure, never drop tables
        for table, changes in differences["modified_tables"].items():
            try:
                # Add new columns
                for col_name, col_def in changes["new_columns"]:
                    cursor.execute(
                        f"ALTER TABLE `{table}` ADD COLUMN IF NOT EXISTS `{col_name}` {col_def}"
                    )
                    changes_applied.append(f"Added column {col_name} to {table}")

                # Modify changed columns
                for change in changes["modified_columns"]:
                    col_name = change["column"]
                    new_type = change["new_type"]
                    try:
                        cursor.execute(
                            f"ALTER TABLE `{table}` MODIFY COLUMN `{col_name}` {new_type}"
                        )
                        changes_applied.append(f"Modified column {col_name} in {table}")
                    except Exception as col_err:
                        return (
                            False,
                            f"Failed to modify column {col_name} in {table}: {str(col_err)}",
                        )

                # Drop columns ONLY if explicitly requested and only if they're not in schema
                if not skip_drop_tables:
                    for col_name, _ in changes["dropped_columns"]:
                        try:
                            cursor.execute(
                                f"ALTER TABLE `{table}` DROP COLUMN `{col_name}`"
                            )
                            changes_applied.append(
                                f"Dropped column {col_name} from {table}"
                            )
                        except Exception as drop_err:
                            pass  # Silently skip if column doesn't exist
            except Exception as e:
                return False, f"Error modifying table {table}: {str(e)}"

        # Step 3: Optional table dropping (disabled by default for safety)
        if not skip_drop_tables:
            for table in differences["dropped_tables"]:
                try:
                    cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
                    changes_applied.append(f"Dropped table: {table}")
                except Exception as e:
                    return False, f"Failed to drop table {table}: {str(e)}"

        conn.commit()
        summary = (
            "\n".join(changes_applied) if changes_applied else "No changes applied"
        )
        return True, f"Schema updated successfully!\n\n{summary}"
    except Exception as exc:
        conn.rollback()
        return False, f"Error applying schema changes: {str(exc)}"
    finally:
        cursor.close()
        conn.close()
    """Update database tables by comparing most recent backup with schema and syncing database"""
    schema_path = os.path.join(THE_BASE_DIR, "db_schema.sql")
    if not os.path.exists(schema_path):
        return False, "db_schema.sql not found"

    # Find most recent backup
    try:
        backup_dirs = [d for d in os.listdir(THE_BASE_DIR) if d.startswith("backup_")]
        if not backup_dirs:
            return False, "No backup found to compare with schema"
        backup_dirs.sort(reverse=True)
        latest_backup_dir = backup_dirs[0]
        backup_file = os.path.join(THE_BASE_DIR, latest_backup_dir, "backup.sql")
        if not os.path.exists(backup_file):
            return False, "Backup file not found"
    except Exception:
        return False, "Error finding backup"

    schema_tables = parse_schema(schema_path)
    backup_tables = parse_schema(backup_file)

    conn = get_db_connection()
    if conn is None:
        return False, "No database connection"

    cursor = conn.cursor()
    try:
        # Get current tables
        cursor.execute("SHOW TABLES")
        current_tables = [row[0] for row in cursor.fetchall()]

        # Create tables in schema but not in backup
        for table in schema_tables:
            if table not in backup_tables:
                create_stmt = f"CREATE TABLE IF NOT EXISTS {table} ("
                cols = [
                    f"{col_name} {col_type}"
                    for col_name, col_type in schema_tables[table]
                ]
                create_stmt += ", ".join(cols) + ")"
                cursor.execute(create_stmt)

        # Drop tables in backup but not in schema
        for table in backup_tables:
            if table not in schema_tables and table in current_tables:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")

        # Update columns for tables in both
        for table in schema_tables:
            if table in backup_tables and table in current_tables:
                # Get current columns
                cursor.execute(f"SHOW COLUMNS FROM {table}")
                current_cols = [row[0] for row in cursor.fetchall()]

                schema_cols = [col[0] for col in schema_tables[table]]
                backup_cols = [col[0] for col in backup_tables[table]]

                # Add columns in schema but not in backup
                for col in schema_cols:
                    if col not in backup_cols and col not in current_cols:
                        col_type = next(
                            c[1] for c in schema_tables[table] if c[0] == col
                        )
                        cursor.execute(
                            f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"
                        )

                # Drop columns in backup but not in schema
                for col in backup_cols:
                    if col not in schema_cols and col in current_cols:
                        cursor.execute(f"ALTER TABLE {table} DROP COLUMN {col}")

        conn.commit()
        return True, "Database updated successfully to match schema"
    except Exception as exc:
        return False, f"Error updating database: {str(exc)}"
    finally:
        cursor.close()
        conn.close()


def sql_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def backup_database(selected_tables=None):
    """Create a database backup using Python instead of external mysqldump."""
    config = get_db_config()
    if mysql is None:
        return (
            False,
            "mysql-connector-python is not installed. Install it with `pip install mysql-connector-python`.",
        )

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    backup_dir = os.path.join(THE_BASE_DIR, f"backup_{timestamp}")
    os.makedirs(backup_dir, exist_ok=True)
    backup_file = os.path.join(backup_dir, "backup.sql")

    try:
        conn = get_db_connection()
        if conn is None:
            return False, "No database connection"

        cursor = conn.cursor()
        cursor.execute("SHOW TABLES")
        tables = [row[0] for row in cursor.fetchall()]

        if selected_tables is None:
            selected_tables = tables
        selected_tables = [table for table in selected_tables if table in tables]
        if not selected_tables:
            return False, "No tables selected for backup."

        with open(backup_file, "w", encoding="utf-8") as f:
            f.write(f"CREATE DATABASE IF NOT EXISTS `{config['database']}`;\n")
            f.write(f"USE `{config['database']}`;\n\n")

            for table in selected_tables:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                create_stmt = cursor.fetchone()[1]
                f.write(f"DROP TABLE IF EXISTS `{table}`;\n")
                f.write(create_stmt + ";\n\n")

                cursor.execute(f"SELECT * FROM `{table}`")
                rows = cursor.fetchall()
                if rows:
                    columns = [f"`{name}`" for name in cursor.column_names]
                    for row in rows:
                        values = [sql_literal(value) for value in row]
                        f.write(
                            f"INSERT INTO `{table}` ({', '.join(columns)}) VALUES ({', '.join(values)});\n"
                        )
                    f.write("\n")

        cursor.close()
        conn.close()
        return True, f"Backup created successfully at {backup_file}"
    except Exception as exc:
        return False, f"Backup failed: {str(exc)}"


def parse_email_file(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    data = []
    for line in rows:
        if ":" in line:
            email, password = line.split(":")[:2]
            data.append({"email": email.strip(), "pass": password.strip()})
        elif "|" in line:
            email, password = line.split("|")[:2]
            data.append({"email": email.strip(), "pass": password.strip()})
        else:
            email, password = line.split(",")[:2]
            data.append({"email": email.strip(), "pass": password.strip()})
    return pd.DataFrame(data)


def normalize_card_number(value):
    if value is None or pd.isna(value):
        return None

    text = str(value)
    text = text.translate({ord(ch): None for ch in " \t\r\n\u00a0\u200b\u2060"})
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    return int(digits)


def parse_card_file(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    data = []
    for line in rows:
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 3:
            card_number = normalize_card_number(parts[0])
            if card_number is None:
                continue
            try:
                data.append(
                    {
                        "card_number": card_number,
                        "expiry_month_year": parts[1],
                        "cvv": str(parts[2]),
                    }
                )
            except ValueError:
                continue
    return pd.DataFrame(data)


def parse_smtp_file(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            continue
        if len(parts) >= 3:
            email, password, recovery = parts[0], parts[1], parts[2]
            data.append({"email": email, "password": password, "recovery": recovery})
    return pd.DataFrame(data)


def parse_email_sender_input_accounts(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            continue
        if len(parts) >= 3:
            email, password, recovery = parts[0], parts[1], parts[2]
            data.append({"email": email, "pass": password, "recovery": recovery})
    return pd.DataFrame(data)


def parse_second_app_input_accounts(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery", "country"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            continue
        if len(parts) >= 3:
            email, password, recovery = parts[0], parts[1], parts[2]
            country = parts[3] if len(parts) >= 4 else ""
            data.append(
                {
                    "email": email,
                    "pass": password,
                    "recovery": recovery,
                    "country": country,
                }
            )
    return pd.DataFrame(data)


def parse_family_extractor_accounts(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        elif "|" in line:
            parts = [part.strip() for part in line.split("|")]
        else:
            continue
        if len(parts) >= 3:
            email, password, recovery = parts[0], parts[1], parts[2]
            country = parts[3] if len(parts) >= 4 else ""
            data.append(
                {
                    "email": email,
                    "pass": password,
                    "recovery": recovery,
                    "country": country,
                }
            )
    return pd.DataFrame(data)


def parse_manualbot_input_accounts(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery", "country"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            continue
        if len(parts) >= 3:
            email, password, recovery = parts[0], parts[1], parts[2]
            country = parts[3] if len(parts) >= 4 else ""
            data.append(
                {
                    "email": email,
                    "password": password,
                    "recovery": recovery,
                    "country": country,
                }
            )
    return pd.DataFrame(data)


def parse_manualbot_sender_emails(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    if rows and all(
        field in rows[0].lower()
        for field in ["server_ip", "email", "password", "recovery"]
    ):
        rows = rows[1:]
    data = []
    for line in rows:
        if "," in line:
            parts = [part.strip() for part in line.split(",")]
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            continue
        if len(parts) >= 4:
            server_ip, email, password, recovery = (
                parts[0],
                parts[1],
                parts[2],
                parts[3],
            )
            data.append(
                {
                    "server_ip": server_ip,
                    "email": email,
                    "password": password,
                    "recovery": recovery,
                }
            )
    return pd.DataFrame(data)


def load_emails_from_cache_bins(
    selected_country=None,
    accounts_table="sender_input_accounts",
    cache_table="cache_bins",
    sender_failed_accounts_table="sender_failed_accounts",
):
    """
    Load emails from cache table, parse them, and get password/recovery/country from accounts_details.
    Returns a DataFrame with email, pass, recovery, and country columns.
    """
    if msal is None:
        st.error("msal is not installed. Cannot load from cache bins.")
        return None

    conn = get_db_connection()
    if conn is None:
        st.error("Unable to connect to database")
        return None

    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT cache_bin_file FROM {cache_table}")
        results = cursor.fetchall()

        # Parse all cache bins to extract emails
        combined_data = {
            "Account": {},
            "IdToken": {},
            "AccessToken": {},
            "RefreshToken": {},
            "AppMetadata": {},
        }

        for result in results:
            if result and result[0]:
                try:
                    temp_cache = msal.SerializableTokenCache()
                    temp_cache.deserialize(result[0].decode("utf-8"))
                    raw_data = json.loads(temp_cache.serialize())
                    for category in combined_data.keys():
                        if category in raw_data:
                            combined_data[category].update(raw_data[category])
                except Exception as e:
                    st.warning(f"Error parsing cache bin: {e}")
                    continue

        # Extract emails from Account data
        account_data = combined_data.get("Account", {})
        emails = set()
        for account_key, account_info in account_data.items():
            if isinstance(account_info, dict):
                username = account_info.get("username", "")
                if username:
                    emails.add(username.lower())

        if not emails:
            st.warning("No emails found in cache bins")
            return None

        cursor.execute(f"SELECT LOWER(email) FROM {accounts_table}")
        assigned_emails = {row[0] for row in cursor.fetchall() if row and row[0]}
        cursor.execute(f"SELECT LOWER(email) FROM {sender_failed_accounts_table}")
        failed_emails = {row[0] for row in cursor.fetchall() if row and row[0]}

        excluded_emails = set()
        extra_exclusion_tables = [
            "manualbot_accounts_details",
            "manualbot_input_accounts",
            "manualbot_sender_emails",
            "sender2_failed_accounts",
            "sender2_input_accounts",
        ]
        for exclusion_table in extra_exclusion_tables:
            try:
                cursor.execute(f"SELECT LOWER(email) FROM {exclusion_table}")
                excluded_emails.update(
                    row[0] for row in cursor.fetchall() if row and row[0]
                )
            except Exception:
                # Skip missing or inaccessible tables
                continue

        available_emails = [
            email
            for email in emails
            if email not in assigned_emails
            and email not in failed_emails
            and email not in excluded_emails
        ]
        if not available_emails:
            st.warning(
                "No available emails left after removing assigned and failed sender accounts."
            )
            cursor.close()
            conn.close()
            return None

        selected_country = selected_country.lower() if selected_country else None
        st.info(
            f"Found {len(available_emails)} available sender emails from cache bins. Getting full info for country '{selected_country}'..."
        )

        placeholders = ",".join(["%s"] * len(available_emails))
        query = (
            "SELECT email_acc, password, recovery_email, country "
            "FROM accounts_details "
            "WHERE LOWER(email_acc) IN (" + placeholders + ")"
        )
        params = tuple(available_emails)
        if selected_country:
            query += " AND LOWER(country) = %s"
            params = params + (selected_country,)

        cursor.execute(query, params)
        rows = cursor.fetchall()

        lookup = {
            row[0].lower(): (
                row[0],
                row[1],
                row[2] if row[2] else "",
                row[3] if row[3] else "",
            )
            for row in rows
        }

        data = []
        for email in sorted(available_emails):
            if email in lookup:
                row_email, password, recovery, country = lookup[email]
                data.append(
                    {
                        "email": row_email,
                        "pass": password,
                        "recovery": recovery,
                        "country": country,
                    }
                )

        cursor.close()
        conn.close()

        if not data:
            st.warning(
                "No matching sender accounts found in accounts_details for the selected country."
            )
            return None

        return pd.DataFrame(data)

    except Exception as e:
        st.error(f"Error loading emails from cache bins: {e}")
        return None
    finally:
        try:
            conn.close()
        except:
            pass


def get_cached_sender_emails():
    """Return a set of sender account emails found in all cache bins."""
    conn = get_db_connection()
    if conn is None:
        return set()

    emails = set()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT cache_bin_file FROM cache_bins")
        rows = cursor.fetchall()
        cursor.close()

        for row in rows:
            cache_bin = row[0]
            if not cache_bin:
                continue

            try:
                content = (
                    cache_bin.decode("utf-8")
                    if isinstance(cache_bin, (bytes, bytearray))
                    else str(cache_bin)
                )
                token_cache = msal.SerializableTokenCache()
                token_cache.deserialize(content)
                raw_data = json.loads(token_cache.serialize())
                account_data = raw_data.get("Account", {})
                for account_info in account_data.values():
                    if isinstance(account_info, dict):
                        username = account_info.get("username", "")
                        if username:
                            emails.add(username.lower())
            except Exception:
                continue

    except Exception:
        pass
    finally:
        try:
            conn.close()
        except:
            pass

    return emails


def _get_db_connection():
    return get_db_connection()


def log(message):
    try:
        st.write(message)
    except Exception:
        print(message)


def load_cache():
    try:
        conn = _get_db_connection()
        if conn is None:
            log("Warning: unable to connect to database for cache")
            return None

        cursor = conn.cursor()
        cursor.execute("SELECT cache_bin_file FROM cache_bins")
        results = cursor.fetchall()
        cursor.close()
        conn.close()

        combined_data = {
            "Account": {},
            "IdToken": {},
            "AccessToken": {},
            "RefreshToken": {},
            "AppMetadata": {},
        }

        for result in results:
            if result and result[0]:
                temp_cache = msal.SerializableTokenCache()
                cache_blob = result[0]
                cache_text = (
                    cache_blob.decode("utf-8")
                    if isinstance(cache_blob, (bytes, bytearray))
                    else str(cache_blob)
                )
                temp_cache.deserialize(cache_text)
                raw_data = json.loads(temp_cache.serialize())
                for category in combined_data.keys():
                    if category in raw_data:
                        combined_data[category].update(raw_data[category])

        num_accounts = len(combined_data.get("Account", {}))
        cache_data = json.dumps(combined_data).encode("utf-8")
        try:
            _shared_cache.deserialize(json.dumps(combined_data))
        except Exception:
            pass

        log(
            f"Cache loaded from database: {len(results)} servers caches, {num_accounts} accounts"
        )
        return cache_data
    except Exception as e:
        log(f"Cache load error: {e}")
        return None


def _normalize_cache_email(value):
    return str(value or "").strip().casefold()


def _index_cache_management_accounts(accounts_file, cache_file, database):
    database.execute(
        "CREATE TABLE input_emails ("
        "email TEXT PRIMARY KEY, original_email TEXT NOT NULL, "
        "has_cache INTEGER NOT NULL DEFAULT 0)"
    )
    database.execute(
        "CREATE TABLE matched_home_accounts (home_account_id TEXT PRIMARY KEY)"
    )

    accounts_file.seek(0)
    text_stream = io.TextIOWrapper(
        accounts_file,
        encoding="utf-8-sig",
        newline="",
    )
    first_row = True
    try:
        account_reader = csv.reader(text_stream)
        account_batch = []
        for row in account_reader:
            if not row:
                continue
            original_email = row[0].strip()
            email = _normalize_cache_email(original_email)
            if not email:
                continue
            if first_row and email in {"email", "email_address", "account"}:
                first_row = False
                continue
            first_row = False
            account_batch.append((email, original_email))
            if len(account_batch) >= 1000:
                database.executemany(
                    "INSERT OR IGNORE INTO input_emails (email, original_email) "
                    "VALUES (?, ?)",
                    account_batch,
                )
                account_batch.clear()
        if account_batch:
            database.executemany(
                "INSERT OR IGNORE INTO input_emails (email, original_email) "
                "VALUES (?, ?)",
                account_batch,
            )
        database.commit()
    finally:
        text_stream.detach()

    cache_file.seek(0)
    for _account_key, account in ijson.kvitems(cache_file, "Account", use_float=True):
        if not isinstance(account, dict):
            continue
        email = _normalize_cache_email(account.get("username"))
        if not email:
            continue
        cursor = database.execute(
            "UPDATE input_emails SET has_cache = 1 WHERE email = ?", (email,)
        )
        if cursor.rowcount and account.get("home_account_id"):
            database.execute(
                "INSERT OR IGNORE INTO matched_home_accounts (home_account_id) "
                "VALUES (?)",
                (str(account["home_account_id"]),),
            )
    database.commit()


def _cache_management_entry_matches(category, entry, database):
    if category == "AppMetadata" or not isinstance(entry, dict):
        return True
    if category == "Account":
        email = _normalize_cache_email(entry.get("username"))
        if not email:
            return False
        cursor = database.execute(
            "SELECT 1 FROM input_emails WHERE email = ?", (email,)
        )
        return cursor.fetchone() is not None

    home_account_id = str(entry.get("home_account_id") or "")
    if home_account_id:
        cursor = database.execute(
            "SELECT 1 FROM matched_home_accounts WHERE home_account_id = ?",
            (home_account_id,),
        )
        return cursor.fetchone() is not None

    email = _normalize_cache_email(entry.get("username"))
    if email:
        cursor = database.execute(
            "SELECT 1 FROM input_emails WHERE email = ?", (email,)
        )
        return cursor.fetchone() is not None
    return False


def _write_filtered_cache_file(cache_file, output_path, database):
    cache_categories = (
        "Account",
        "IdToken",
        "AccessToken",
        "RefreshToken",
        "AppMetadata",
    )
    temporary_path = output_path.with_name(output_path.name + ".tmp")
    try:
        with temporary_path.open("w", encoding="utf-8", newline="") as output:
            output.write("{")
            for category_index, category in enumerate(cache_categories):
                if category_index:
                    output.write(",")
                json.dump(category, output)
                output.write(":{")

                cache_file.seek(0)
                first_entry = True
                for entry_key, entry in ijson.kvitems(
                    cache_file,
                    category,
                    use_float=True,
                ):
                    if not _cache_management_entry_matches(
                        category,
                        entry,
                        database,
                    ):
                        continue
                    if not first_entry:
                        output.write(",")
                    first_entry = False
                    json.dump(entry_key, output, ensure_ascii=False)
                    output.write(":")
                    json.dump(
                        entry,
                        output,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                output.write("}")
            output.write("}")
        temporary_path.replace(output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def filter_uploaded_cache(accounts_file, cache_file, output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filtered_cache_path = output_dir / f"filtered_cache_{timestamp}.bin"
    missing_accounts_path = output_dir / "accounts_without_cache.csv"

    with tempfile.TemporaryDirectory(prefix="cache_management_") as temp_dir:
        database = sqlite3.connect(Path(temp_dir) / "accounts.sqlite3")
        try:
            database.execute("PRAGMA journal_mode=OFF")
            database.execute("PRAGMA synchronous=OFF")
            _index_cache_management_accounts(accounts_file, cache_file, database)
            _write_filtered_cache_file(cache_file, filtered_cache_path, database)

            with missing_accounts_path.open(
                "w",
                encoding="utf-8-sig",
                newline="",
            ) as output:
                writer = csv.writer(output)
                writer.writerow(["email"])
                cursor = database.execute(
                    "SELECT original_email FROM input_emails "
                    "WHERE has_cache = 0 ORDER BY rowid"
                )
                while rows := cursor.fetchmany(1000):
                    writer.writerows(rows)

            total_accounts = database.execute(
                "SELECT COUNT(*) FROM input_emails"
            ).fetchone()[0]
            accounts_with_cache = database.execute(
                "SELECT COUNT(*) FROM input_emails WHERE has_cache = 1"
            ).fetchone()[0]
        except Exception:
            filtered_cache_path.unlink(missing_ok=True)
            missing_accounts_path.unlink(missing_ok=True)
            raise
        finally:
            database.close()

    return (
        filtered_cache_path,
        missing_accounts_path,
        total_accounts,
        accounts_with_cache,
    )


def create_cache_management_download(filtered_cache_path, missing_accounts_path):
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(
        archive_buffer,
        mode="w",
        compression=zipfile.ZIP_STORED,
        allowZip64=True,
    ) as archive:
        archive.write(filtered_cache_path, arcname=Path(filtered_cache_path).name)
        archive.write(missing_accounts_path, arcname=Path(missing_accounts_path).name)
    return archive_buffer.getvalue()


def cache_management():
    filtered_path_key = "cache_management_filtered_cache_path"
    missing_path_key = "cache_management_missing_accounts_path"
    st.header("Cache Management")
    st.subheader("Filter cache")
    st.write("Keep cache entries for emails in the first column of the accounts CSV.")

    accounts_file = st.file_uploader(
        "Accounts CSV",
        type=["csv"],
        key="cache_management_accounts_csv",
    )
    cache_file = st.file_uploader(
        "Cache bin",
        type=["bin", "cache", "dat"],
        key="cache_management_cache_bin",
    )

    if st.button(
        "Filter cache",
        type="primary",
        key="cache_management_filter_button",
        disabled=accounts_file is None or cache_file is None,
    ):
        output_dir = Path(THE_BASE_DIR) / "cache_management_output"
        try:
            with st.spinner("Filtering cache entries..."):
                (
                    filtered_cache_path,
                    missing_accounts_path,
                    total_accounts,
                    accounts_with_cache,
                ) = filter_uploaded_cache(accounts_file, cache_file, output_dir)
            st.session_state[filtered_path_key] = str(filtered_cache_path)
            st.session_state[missing_path_key] = str(missing_accounts_path)
            st.success(
                f"Matched {accounts_with_cache:,} of {total_accounts:,} input accounts."
            )
            st.write(f"Filtered cache file: `{filtered_cache_path}`")
            st.write(f"Accounts without cache: `{missing_accounts_path}`")
        except Exception as exc:
            st.error(f"Unable to filter cache: {exc}")

    output_dir = Path(THE_BASE_DIR) / "cache_management_output"
    filtered_cache_path = Path(st.session_state.get(filtered_path_key, ""))
    missing_accounts_path = Path(st.session_state.get(missing_path_key, ""))
    if not filtered_cache_path.is_file() or not missing_accounts_path.is_file():
        existing_cache_files = sorted(
            output_dir.glob("filtered_cache_*.bin"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if (
            existing_cache_files
            and (output_dir / "accounts_without_cache.csv").is_file()
        ):
            filtered_cache_path = existing_cache_files[0]
            missing_accounts_path = output_dir / "accounts_without_cache.csv"
    if filtered_cache_path.is_file() and missing_accounts_path.is_file():
        st.download_button(
            "Download both files",
            data=lambda: create_cache_management_download(
                filtered_cache_path,
                missing_accounts_path,
            ),
            file_name=f"cache_management_{filtered_cache_path.stem.removeprefix('filtered_cache_')}.zip",
            mime="application/zip",
            key="cache_management_download_both",
            on_click="ignore",
        )


def get_cache_bin_emails():
    """Return a sorted list of sender emails and a unified cache file from cache_bins."""
    if msal is None:
        return [], None

    conn = get_db_connection()
    if conn is None:
        return [], None

    emails = set()
    cache_bin_data = None
    combined_data = {
        "Account": {},
        "IdToken": {},
        "AccessToken": {},
        "RefreshToken": {},
        "AppMetadata": {},
    }

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT cache_bin_file FROM cache_bins")
        rows = cursor.fetchall()
        cursor.close()

        for row in rows:
            cache_bin = row[0]
            if not cache_bin:
                continue

            try:
                content = (
                    cache_bin.decode("utf-8")
                    if isinstance(cache_bin, (bytes, bytearray))
                    else str(cache_bin)
                )
                token_cache = msal.SerializableTokenCache()
                token_cache.deserialize(content)
                raw_data = json.loads(token_cache.serialize())
                account_data = raw_data.get("Account", {})
                for account_info in account_data.values():
                    if isinstance(account_info, dict):
                        username = account_info.get("username", "")
                        if username:
                            emails.add(username.strip())
                for category in combined_data.keys():
                    if category in raw_data:
                        combined_data[category].update(raw_data[category])
            except Exception:
                continue

        cache_bin_data = json.dumps(combined_data).encode("utf-8")
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except:
            pass

    return sorted(emails), cache_bin_data


def _get_undistributed_sender_accounts(exclude_tables=None):
    """Return a DataFrame of undistributed sender accounts enriched from accounts_details."""
    cache_emails, _cache_bin = get_cache_bin_emails()
    if not cache_emails:
        return pd.DataFrame(
            columns=[
                "email_acc",
                "password",
                "recovery_email",
                "country",
                "date_time",
            ]
        )

    conn = get_db_connection()
    if conn is None:
        return pd.DataFrame(
            columns=[
                "email_acc",
                "password",
                "recovery_email",
                "country",
                "date_time",
            ]
        )

    exclude_tables = exclude_tables or []
    try:
        cursor = conn.cursor()
        excluded_emails = set()
        for table in exclude_tables:
            try:
                cursor.execute(f"SELECT LOWER(email) FROM {table}")
                excluded_emails.update(
                    row[0] for row in cursor.fetchall() if row and row[0]
                )
            except Exception:
                continue

        remaining_emails = [
            email for email in cache_emails if email.lower() not in excluded_emails
        ]

        if not remaining_emails:
            cursor.close()
            conn.close()
            return pd.DataFrame(
                columns=[
                    "email_acc",
                    "password",
                    "recovery_email",
                    "country",
                    "date_time",
                ]
            )

        placeholders = ",".join(["%s"] * len(remaining_emails))
        query = (
            "SELECT LOWER(email_acc), email_acc, password, recovery_email, country, date_time "
            "FROM accounts_details "
            "WHERE LOWER(email_acc) IN (" + placeholders + ")"
        )
        cursor.execute(query, tuple(email.lower() for email in remaining_emails))
        details = {row[0]: row[1:] for row in cursor.fetchall()}
        cursor.close()

        data = []
        for email in remaining_emails:
            lookup_key = email.lower()
            if lookup_key in details:
                email_acc, password, recovery_email, country, date_time = details[
                    lookup_key
                ]
            else:
                email_acc = email
                password = ""
                recovery_email = ""
                country = ""
                date_time = ""
            data.append(
                {
                    "email_acc": email_acc,
                    "password": password,
                    "recovery_email": recovery_email,
                    "country": country,
                    "date_time": date_time,
                }
            )

        return pd.DataFrame(data)
    except Exception:
        return pd.DataFrame(
            columns=[
                "email_acc",
                "password",
                "recovery_email",
                "country",
                "date_time",
            ]
        )
    finally:
        try:
            conn.close()
        except:
            pass


def get_undistributed_sender_accounts():
    return _get_undistributed_sender_accounts(
        exclude_tables=[
            "sender_input_accounts",
            "sender_failed_accounts",
            "familybot_removed_family_members",
            "invalid_senders",
            "old_sendors_removed",
            "unknown_senders_accounts",
            # "manualbot_sender_emails",
        ]
    )


def get_undistributed_sender_accounts_for_manualbot():
    return _get_undistributed_sender_accounts(
        exclude_tables=[
            "sender2_input_accounts",
            "sender_input_accounts",
            "manualbot_input_accounts",
            "sender2_failed_accounts",
            "sender_failed_accounts",
            "manualbot_accounts_details",
            "manualbot_sender_emails",
            "manualbot_signin_log",
        ]
    )


def count_unassigned_sender_accounts(return_country_distribution=False):
    cached_emails = get_cached_sender_emails()
    if not cached_emails:
        return (0, []) if return_country_distribution else 0

    conn = get_db_connection()
    if conn is None:
        return (0, []) if return_country_distribution else 0

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT LOWER(email) FROM sender_input_accounts")
        assigned_emails = {row[0] for row in cursor.fetchall() if row and row[0]}
        cursor.execute("SELECT LOWER(email) FROM sender_failed_accounts")
        failed_emails = {row[0] for row in cursor.fetchall() if row and row[0]}
        cursor.execute("SELECT LOWER(email) FROM invalid_senders")
        failed_emails_ = {row[0] for row in cursor.fetchall() if row and row[0]}
        cursor.execute("SELECT LOWER(email) FROM familybot_removed_family_members")
        failed_emails__ = {row[0] for row in cursor.fetchall() if row and row[0]}
        cursor.execute("SELECT LOWER(email) FROM old_sendors_removed")
        old_sender_emails = {row[0] for row in cursor.fetchall() if row and row[0]}

        available_emails = [
            email
            for email in cached_emails
            if email
            and email.lower() not in assigned_emails
            and email.lower() not in failed_emails
            and email.lower() not in failed_emails_
            and email.lower() not in failed_emails__
            and email.lower() not in old_sender_emails
        ]
        unassigned_count = len(available_emails)

        if return_country_distribution:
            distribution = {}
            if available_emails:
                placeholders = ",".join(["%s"] * len(available_emails))
                query = (
                    "SELECT LOWER(email_acc), country FROM accounts_details "
                    f"WHERE LOWER(email_acc) IN ({placeholders})"
                )
                cursor.execute(
                    query, tuple(email.lower() for email in available_emails)
                )
                rows = cursor.fetchall()

                matched_emails = set()
                for email_acc_lower, country in rows:
                    matched_emails.add(email_acc_lower)
                    country_key = (country or "Unknown").strip() or "Unknown"
                    distribution[country_key] = distribution.get(country_key, 0) + 1

                missing_count = sum(
                    1
                    for email in available_emails
                    if email.lower() not in matched_emails
                )
                if missing_count:
                    distribution["Unknown"] = (
                        distribution.get("Unknown", 0) + missing_count
                    )

            distribution_rows = sorted(
                [
                    {"country": country, "unassigned_count": count}
                    for country, count in distribution.items()
                ],
                key=lambda item: (-item["unassigned_count"], item["country"]),
            )
            return unassigned_count, distribution_rows

        return unassigned_count
    except Exception:
        return (0, []) if return_country_distribution else 0
    finally:
        try:
            conn.close()
        except:
            pass


def parse_text_list(uploaded_file, column_name):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    values = [line.strip() for line in content.splitlines() if line.strip()]
    if values and values[0].strip().lower() == column_name.lower():
        values = values[1:]
    return pd.DataFrame({column_name: values})


def parse_cache_bin_file(uploaded_file):
    # For cache_bins, we upload binary files, but since insert_into_db expects DataFrame,
    # we'll create a DataFrame with the binary data
    binary_data = uploaded_file.read()
    return pd.DataFrame({"cache_bin_file": [binary_data]})


def parse_family_links_file(uploaded_file):
    content = uploaded_file.read().decode("utf-8", errors="replace")
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    data = []
    if rows and all(
        field in rows[0].lower() for field in ["email", "pass", "recovery", "link"]
    ):
        rows = rows[1:]

    for line in rows:
        if "," in line:
            reader = csv.reader([line])
            parts = next(reader, [])
        elif ":" in line:
            parts = [part.strip() for part in line.split(":")]
        else:
            parts = [part.strip() for part in line.split()]

        parts = [part.strip() for part in parts if part is not None]
        if len(parts) >= 4:
            email, password, recovery, link = parts[0], parts[1], parts[2], parts[3]
            country = parts[4] if len(parts) >= 5 else ""
            data.append(
                {
                    "email": email,
                    "password": password,
                    "recovery": recovery,
                    "link": link,
                    "country": country,
                }
            )
    return pd.DataFrame(data)


def parse_fake_json(uploaded_file):
    payload = json.load(uploaded_file)
    data = []

    if isinstance(payload, dict):
        for country, value in payload.items():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        data.append(
                            {
                                "country": country,
                                "address_line1": item.get("address_line1", ""),
                                "city": item.get("city", ""),
                                "state": item.get("state", ""),
                                "postal_code": item.get("postal_code", ""),
                            }
                        )
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                data.append(
                    {
                        "country": item.get("country", ""),
                        "address_line1": item.get("address_line1", ""),
                        "city": item.get("city", ""),
                        "state": item.get("state", ""),
                        "postal_code": item.get("postal_code", ""),
                    }
                )

    return pd.DataFrame(data)


def enrich_familybot_card_details(df):
    if (
        "country" not in df.columns
        or df["country"].astype(str).str.strip().eq("").all()
    ):
        return (
            False,
            "familybot_card_details upload requires a country selection to assign fake details.",
        )

    country_values = df["country"].astype(str).str.strip().str.lower().unique()
    if len(country_values) != 1:
        return (
            False,
            "All uploaded familybot_card_details rows must use the same country.",
        )

    country = country_values[0]
    details_country = (
        "poland" if country == "poland2" else "%" if country == "cyprus" else country
    )
    conn = get_db_connection()
    if conn is None:
        return False, "No database connection available for card enrichment."

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT firstnames FROM familybot_first_names WHERE LOWER(country) LIKE %s",
            (details_country,),
        )
        first_names = [row[0].strip() for row in cursor.fetchall() if row[0]]

        cursor.execute(
            "SELECT surnames FROM familybot_surnames WHERE LOWER(country) LIKE %s",
            (details_country,),
        )
        surnames = [row[0].strip() for row in cursor.fetchall() if row[0]]
        details_country = "poland" if country == "poland2" else country
        cursor.execute(
            "SELECT address_line1, city, state, postal_code FROM familybot_fake_details WHERE LOWER(country) = %s",
            (details_country,),
        )
        fake_rows = [
            {
                "address_line1": row[0] or "",
                "city": row[1] or "",
                "state": row[2] or "",
                "postal_code": row[3] or "",
            }
            for row in cursor.fetchall()
        ]
        cursor.close()

        if not first_names:
            return False, f"No first names found for country '{country}'."
        if not surnames:
            return False, f"No surnames found for country '{country}'."
        if not fake_rows:
            return False, f"No fake details found for country '{country}'."

        df = df.copy()
        df["name_on_card"] = [
            f"{random.choice(first_names)} {random.choice(surnames)}"
            for _ in range(len(df))
        ]
        chosen_fake_rows = [random.choice(fake_rows) for _ in range(len(df))]
        df["address_line1"] = [item["address_line1"] for item in chosen_fake_rows]
        df["city"] = [item["city"] for item in chosen_fake_rows]
        df["state"] = [item["state"] for item in chosen_fake_rows]
        df["postal_code"] = [item["postal_code"] for item in chosen_fake_rows]
        return True, df
    except Exception as exc:
        return False, str(exc)


def insert_into_db(
    table_name, df, server_ip=None, bot_type=None, overwrite=False, chunk_size=30000
):
    if table_name == "sender_recipients":
        return insert_sender_recipients_with_retry(df, chunk_size=chunk_size)

    conn = get_db_connection()
    if conn is None:
        return False, "No database connection"
    try:
        if table_name == "familybot_card_details":
            if "card_number" in df.columns:
                df = df.copy()
                df["card_number"] = df["card_number"].map(normalize_card_number)
                df = df.dropna(subset=["card_number"]).copy()
            success, enriched = enrich_familybot_card_details(df)
            if not success:
                return False, enriched
            df = enriched

        cursor = conn.cursor()
        if overwrite and table_name == "sender_link":
            cursor.execute("DELETE FROM sender_link")
            conn.commit()
        if table_name == "smtp_accounts":
            columns = "server_ip, bot_type, email, pass, recovery"
            placeholders = "%s, %s, %s, %s, %s"
            values = [
                (server_ip, bot_type, row.email, row.password, row.recovery)
                for row in df.itertuples(index=False)
            ]
        elif table_name == "cache_bins":
            columns = "server_ip, bot_type, date_time, cache_bin_file"
            placeholders = "%s, %s, %s, %s"
            values = [
                (server_ip, bot_type, datetime.now(), row.cache_bin_file)
                for row in df.itertuples(index=False)
            ]
        elif table_name == "familybot_extracted_family_links":
            server_ip = "manual"
            bot_type = "manual"
            columns = (
                "server_ip, bot_type, date_time, email, pass, recovery, link, country"
            )
            placeholders = "%s, %s, %s, %s, %s, %s, %s, %s"
            values = [
                (
                    server_ip,
                    bot_type,
                    datetime.now(),
                    row.email,
                    row.password,
                    row.recovery,
                    row.link,
                    getattr(row, "country", ""),
                )
                for row in df.itertuples(index=False)
            ]
            history_columns = columns
            history_placeholders = placeholders
            history_query = f"INSERT INTO familybot_extracted_family_links_history ({history_columns}) VALUES ({history_placeholders})"
        elif table_name == "password_changer_accounts":
            columns = "email, pass, recovery"
            placeholders = "%s, %s, %s"
            values = [
                (row.email, row.password, row.recovery)
                for row in df.itertuples(index=False)
            ]
        else:
            columns = ", ".join(df.columns)
            placeholders = ", ".join(["%s"] * len(df.columns))
            values = [tuple(row) for row in df.itertuples(index=False, name=None)]
        query = f"INSERT INTO {table_name} ({columns}) VALUES ({placeholders})"
        total_rows = len(values)
        if total_rows == 0:
            cursor.close()
            conn.close()
            return True, f"Inserted 0 rows into {table_name}."

        if total_rows > chunk_size:
            progress_bar = st.progress(0)
            status_text = st.empty()
            inserted = 0
            for start in range(0, total_rows, chunk_size):
                chunk_values = values[start : start + chunk_size]
                cursor.executemany(query, chunk_values)
                if table_name == "familybot_extracted_family_links":
                    cursor.executemany(history_query, chunk_values)
                conn.commit()
                inserted += len(chunk_values)
                progress_bar.progress(min(inserted / total_rows, 1.0))
                status_text.text(
                    f"Uploaded {inserted} / {total_rows} rows into {table_name}. {min(inserted / total_rows, 1.0) * 100:.2f}% complete."
                )
            status_text.text(
                f"Finished uploading {inserted} / {total_rows} rows into {table_name}."
            )
        else:
            cursor.executemany(query, values)
            if table_name == "familybot_extracted_family_links":
                cursor.executemany(history_query, values)
            conn.commit()
            inserted = cursor.rowcount if cursor.rowcount != -1 else total_rows
        cursor.close()
        conn.close()
        return True, f"Inserted {inserted} rows into {table_name}."
    except Exception as exc:
        return False, str(exc)


def validate_dataframe(table_name, df):
    if df.empty:
        return False, "No valid data was found in the uploaded file."
    if table_name in ["input_emails", "input_emails2"]:
        if not all(col in df.columns for col in ["email", "pass"]):
            return False, f"Table {table_name} requires columns: email, pass"
    if table_name == "sender_input_accounts":
        if not all(col in df.columns for col in ["email", "pass", "recovery"]):
            return (
                False,
                "Table sender_input_accounts requires columns: email, pass, recovery",
            )
    if table_name == "second_app_input_accounts":
        if not all(
            col in df.columns for col in ["email", "pass", "recovery", "country"]
        ):
            return (
                False,
                "Table second_app_input_accounts requires columns: email, pass, recovery, country",
            )
    if table_name == "manualbot_input_accounts":
        if not all(
            col in df.columns for col in ["email", "password", "recovery", "country"]
        ):
            return (
                False,
                "Table manualbot_input_accounts requires columns: email, password, recovery, country",
            )
    if table_name == "family_extractor_accounts":
        if not all(
            col in df.columns for col in ["email", "pass", "recovery", "country"]
        ):
            return (
                False,
                "Table family_extractor_accounts requires columns: email, pass, recovery, country",
            )
    if table_name == "manualbot_sender_emails":
        if not all(
            col in df.columns for col in ["server_ip", "email", "password", "recovery"]
        ):
            return (
                False,
                "Table manualbot_sender_emails requires columns: server_ip, email, password, recovery",
            )
    if table_name == "sender_hyperlink_text_2":
        if "hyperlink_text" not in df.columns:
            return (
                False,
                "Table sender_hyperlink_text_2 requires column: hyperlink_text",
            )
    if table_name == "sender_link":
        if "link" not in df.columns:
            return False, "Table sender_link requires column: link"
    if table_name == "sender_recipients":
        if "recipient_email" not in df.columns:
            return False, "Table sender_recipients requires column: recipient_email"
    if table_name == "sender_subjects_2":
        if "subject" not in df.columns:
            return False, "Table sender_subjects_2 requires column: subject"
    if table_name == "sender_texts_2":
        if "text" not in df.columns:
            return False, "Table sender_texts_2 requires column: text"
    if table_name == "familybot_first_names":
        if "firstnames" not in df.columns:
            return False, "Table familybot_first_names requires column: firstnames"
    if table_name == "familybot_surnames":
        if "surnames" not in df.columns:
            return False, "Table familybot_surnames requires column: surnames"
    if table_name == "familybot_card_details":
        if not all(
            col in df.columns for col in ["card_number", "expiry_month_year", "cvv"]
        ):
            return (
                False,
                "Table familybot_card_details requires columns: card_number, expiry_month_year, cvv",
            )
    if table_name == "familybot_fake_details":
        if not all(
            col in df.columns
            for col in ["country", "address_line1", "city", "state", "postal_code"]
        ):
            return (
                False,
                "Table familybot_fake_details requires columns: country, address_line1, city, state, postal_code",
            )
    if table_name == "family_link":
        if "link" not in df.columns:
            return False, "Table family_link requires column: link"
    if table_name in ["smtp_accounts", "password_changer_accounts"]:
        if not all(col in df.columns for col in ["email", "password", "recovery"]):
            return (
                False,
                f"Table {table_name} requires columns: email, password, recovery",
            )
    if table_name == "cache_bins":
        if "cache_bin_file" not in df.columns:
            return False, "Table cache_bins requires column: cache_bin_file"
    if table_name == "familybot_extracted_family_links":
        if not all(
            col in df.columns for col in ["email", "password", "recovery", "link"]
        ):
            return (
                False,
                "Table familybot_extracted_family_links requires columns: email, password, recovery, link",
            )
    return True, "Data looks good."


def general_uploader():
    table_options = {
        "input_emails": "Email Accounts",
        "input_emails2": "Hotmail Emails",
        "familybot_first_names": "First Names",
        "familybot_surnames": "Surnames",
        "familybot_card_details": "Card Details",
        "familybot_fake_details": "Fake Details",
        "family_extractor_accounts": "Family Extractor Accounts",
        # "family_link": "Family Links",
        "familybot_extracted_family_links": "Extracted Family Links",
        "password_changer_accounts": "Password Changer Accounts",
        "cache_bins": "Cache Bin Files",
        "second_app_input_accounts": "Second App Input Accounts",
        "manualbot_input_accounts": "Manual Bot Input Accounts",
    }

    table_name = st.selectbox(
        "Select destination table",
        list(table_options.keys()),
        format_func=lambda x: table_options[x],
        key="general_table",
    )
    st.markdown(f"**Target table:** `{table_name}`")

    country_options = [
        "United States",
        "Poland",
        "Sweden",
        "United Kingdom",
        "Italy",
        "Cyprus",
    ]
    if table_name == "familybot_card_details":
        country_options = [
            "United States",
            "Poland",
            "Poland2",
            "Sweden",
            "United Kingdom",
            "Italy",
            "Cyprus",
        ]

    selected_country = None
    if table_name in [
        # "second_app_input_accounts",
        "familybot_first_names",
        "familybot_surnames",
        "familybot_card_details",
        "familybot_extracted_family_links",
        "family_extractor_accounts",
    ]:
        selected_country = st.selectbox(
            "Select country for uploaded rows",
            country_options,
            key=f"general_country_{table_name}",
        )

    file_types = (
        ["json"]
        if table_name == "familybot_fake_details"
        else ["bin", "dat", "cache"]
        if table_name == "cache_bins"
        else ["txt", "csv"]
    )
    uploaded_file = st.file_uploader(
        "Choose your file", type=file_types, key=f"general_file_{table_name}"
    )

    if uploaded_file is not None:
        if table_name in ["input_emails", "input_emails2"]:
            df = parse_email_file(uploaded_file)
        elif table_name == "familybot_first_names":
            df = parse_text_list(uploaded_file, "firstnames")
        elif table_name == "familybot_surnames":
            df = parse_text_list(uploaded_file, "surnames")
        elif table_name == "familybot_card_details":
            df = parse_card_file(uploaded_file)
        elif table_name == "second_app_input_accounts":
            df = parse_second_app_input_accounts(uploaded_file)
        elif table_name == "manualbot_input_accounts":
            df = parse_manualbot_input_accounts(uploaded_file)
        elif table_name == "family_extractor_accounts":
            df = parse_family_extractor_accounts(uploaded_file)
        elif table_name == "family_link":
            df = parse_text_list(uploaded_file, "link")
        elif table_name == "familybot_extracted_family_links":
            df = parse_family_links_file(uploaded_file)
        elif table_name == "password_changer_accounts":
            df = parse_smtp_file(uploaded_file)
        elif table_name == "cache_bins":
            df = parse_cache_bin_file(uploaded_file)
        else:
            df = parse_fake_json(uploaded_file)

        if selected_country:
            if table_name in [
                "familybot_extracted_family_links",
                "family_extractor_accounts",
            ]:
                if "country" in df.columns:
                    df["country"] = (
                        df["country"]
                        .fillna("")
                        .astype(str)
                        .replace("", selected_country)
                    )
                else:
                    df["country"] = selected_country
            else:
                df["country"] = selected_country

        if table_name == "familybot_card_details":
            preview_df = df.copy()
            if "card_number" in preview_df.columns:
                preview_df["card_number"] = preview_df["card_number"].astype(str)
            st.subheader("Preview all card rows")
            st.dataframe(preview_df, width="stretch")
        else:
            st.subheader("Preview top 10 files")
            st.dataframe(df.head(10), width="stretch")

        valid, message = validate_dataframe(table_name, df)
        if not valid:
            st.error(message)
            return

        if table_name == "familybot_card_details":
            with st.spinner("Getting enriched card details..."):
                success, enriched_df = enrich_familybot_card_details(df)
            if not success:
                st.error(enriched_df)
                return
            df = enriched_df
            st.success("Enriched card details are ready.")
            st.subheader("Preview all enriched card rows")
            preview_enriched_df = df.copy()
            if "card_number" in preview_enriched_df.columns:
                preview_enriched_df["card_number"] = preview_enriched_df[
                    "card_number"
                ].astype(str)
            st.dataframe(preview_enriched_df, width="stretch")
            st.info(
                "These rows include the card number, assigned name_on_card, state, city, address_line1, and postal_code."
            )
        else:
            st.success(message)
            st.write(f"Rows found: {len(df)}")

        server_ip = None
        bot_type = None
        if table_name == "cache_bins":
            server_ip = st.text_input(
                "Server IP", value="", key=f"general_server_ip_{table_name}"
            )
            bot_type = st.text_input(
                "Bot Type", value="", key=f"general_bot_type_{table_name}"
            )
            if not server_ip or not bot_type:
                st.warning("Please provide Server IP and Bot Type for this table.")
                return

        if st.button("Upload to database", key=f"general_upload_{table_name}"):
            with st.spinner("Uploading..."):
                success, result_message = insert_into_db(
                    table_name, df, server_ip, bot_type
                )
                if success:
                    st.success(result_message)
                else:
                    st.error(result_message)


def email_sender_uploader():
    table_options = {
        "sender_input_accounts": "Sender Input Accounts",
        "manualbot_sender_emails": "Manual Sender Emails",
        "sender_hyperlink_text_2": "Sender Hyperlink Text",
        "sender_link": "Sender Links",
        "sender_recipients": "Sender Recipients",
        "sender_subjects_2": "Sender Subjects",
        "sender_texts_2": "Sender Texts",
    }

    country_options = [
        "Netherlands",
        "All",
        "United States",
        "Poland",
        "Sweden",
        "United Kingdom",
        "Italy",
        "Cyprus",
    ]

    # Initialize session state keys at function start
    if "sender_table_selected" not in st.session_state:
        st.session_state.sender_table_selected = None
    if "sender_df" not in st.session_state:
        st.session_state.sender_df = None
    if "sender_country" not in st.session_state:
        st.session_state.sender_country = None
    if "sender_data_source" not in st.session_state:
        st.session_state.sender_data_source = None
    if "sender_use_country" not in st.session_state:
        st.session_state.sender_use_country = ""

    table_name = st.selectbox(
        "Select destination table",
        list(table_options.keys()),
        format_func=lambda x: table_options[x],
        key="sender_table",
    )

    target_table = table_name
    is_new_app_sender = False
    if table_name == "sender_input_accounts":
        selected_app = st.radio(
            "Select app",
            ["Old app", "New app"],
            index=0,
            key=f"sender_input_app_{table_name}",
            horizontal=True,
        )
        is_new_app_sender = selected_app == "New app"
        target_table = "sender2_input_accounts" if is_new_app_sender else table_name

    st.session_state.sender_table_selected = table_name
    st.markdown(f"**Target table:** `{target_table}`")

    selected_country = st.selectbox(
        "Select country for uploaded rows",
        country_options,
        key=f"sender_country_{table_name}",
    )
    st.session_state.sender_country = selected_country

    use_country = ""
    if table_name == "sender_input_accounts":
        use_country = st.text_input(
            "Use country for all senders (optional)",
            value=st.session_state.sender_use_country,
            key=f"sender_use_country_{table_name}",
        )
        st.session_state.sender_use_country = use_country

    upload_method = None
    if table_name == "sender_link":
        upload_method = st.radio(
            "Upload method",
            ["Add to existing links", "Overwrite existing links"],
            key=f"sender_link_method_{table_name}",
        )

    # Data source option for sender_input_accounts
    data_source = None
    if table_name == "sender_input_accounts":
        data_source = st.radio(
            "Data source",
            ["Upload file", "Get from Database (Cache Bins)"],
            key=f"sender_data_source_{table_name}",
        )
        st.session_state.sender_data_source = data_source

    file_types = ["txt", "csv"]
    uploaded_file = None
    df = None

    # Handle file upload or database loading
    if (
        table_name == "sender_input_accounts"
        and data_source == "Get from Database (Cache Bins)"
    ):
        cache_table = "second_app_cache_bins" if is_new_app_sender else "cache_bins"
        sender_failed_accounts_table = (
            "sender2_failed_accounts" if is_new_app_sender else "sender_failed_accounts"
        )
        st.info(
            f"This will load emails from {cache_table}, parse them, and get password/recovery from the database."
        )
        if st.button("Load emails from cache bins", key=f"load_cache_{table_name}"):
            with st.spinner("Loading emails from cache bins..."):
                df = load_emails_from_cache_bins(
                    None if selected_country == "All" else selected_country,
                    accounts_table=target_table,
                    cache_table=cache_table,
                    sender_failed_accounts_table=sender_failed_accounts_table,
                )
            if df is not None:
                st.session_state.sender_df = df
                st.rerun()
    else:
        uploaded_file = st.file_uploader(
            "Choose your file", type=file_types, key=f"sender_file_{table_name}"
        )

    if uploaded_file is not None:
        if table_name == "sender_input_accounts":
            if is_new_app_sender:
                df = parse_second_app_input_accounts(uploaded_file)
            else:
                df = parse_email_sender_input_accounts(uploaded_file)
        elif table_name == "sender_hyperlink_text_2":
            df = parse_text_list(uploaded_file, "hyperlink_text")
        elif table_name == "manualbot_sender_emails":
            df = parse_manualbot_sender_emails(uploaded_file)
        elif table_name == "sender_link":
            df = parse_text_list(uploaded_file, "link")
        elif table_name == "sender_recipients":
            recipient_upload_id = getattr(uploaded_file, "file_id", None)
            if (
                recipient_upload_id is not None
                and st.session_state.get("sender_recipients_upload_id")
                == recipient_upload_id
                and st.session_state.get("sender_recipients_df") is not None
            ):
                df = st.session_state.sender_recipients_df.copy()
            else:
                df = (
                    parse_text_list(uploaded_file, "recipient_email")
                    .drop_duplicates()
                    .sample(frac=1)
                    .reset_index(drop=True)
                )
                st.session_state.sender_recipients_upload_id = recipient_upload_id
                st.session_state.sender_recipients_df = df.copy()
        elif table_name == "sender_subjects_2":
            df = parse_text_list(uploaded_file, "subject")
        elif table_name == "sender_texts_2":
            df = parse_text_list(uploaded_file, "text")

        if df is not None:
            st.session_state.sender_df = df

    # Use cached dataframe if available
    if df is None and st.session_state.sender_df is not None:
        df = st.session_state.sender_df

    if df is not None:
        if selected_country != "All" and "country" not in df.columns:
            if table_name in [
                "sender_input_accounts",
                "sender_hyperlink_text_2",
                "sender_link",
                "sender_recipients",
                "sender_subjects_2",
                "sender_texts_2",
            ]:
                df["country"] = selected_country

        if table_name == "sender_input_accounts":
            if use_country:
                df["country"] = use_country

        st.subheader("Preview top 10 files")
        st.dataframe(df.head(10), width="stretch")

        valid, message = validate_dataframe(target_table, df)
        if not valid:
            st.error(message)
            return

        st.success(message)
        st.write(f"Rows found: {len(df)}")

        if table_name == "sender_recipients":
            st.subheader("Step 6: Assign servers to recipients")

            settings = load_full_settings()
            server_ips = settings.get("email_sender", {}).get("SERVER_IPS", [])

            # Server management in expander
            with st.expander("Manage Servers", expanded=False):
                # Add new server
                col1, col2 = st.columns([4, 1])
                with col1:
                    new_server = st.text_input(
                        "Add new server IP", key=f"new_server_{table_name}"
                    )
                with col2:
                    if st.button("Add Server", key=f"add_server_{table_name}"):
                        if new_server and new_server not in server_ips:
                            server_ips.append(new_server)
                            settings["email_sender"]["SERVER_IPS"] = server_ips
                            save_settings(settings)
                            st.success(f"Added server {new_server}")
                            st.rerun()

                # Remove server
                if server_ips:
                    col3, col4 = st.columns([4, 1])
                    with col3:
                        remove_server = st.selectbox(
                            "Select server to remove",
                            server_ips,
                            key=f"remove_server_{table_name}",
                        )
                    with col4:
                        if st.button(
                            "Remove Server", key=f"remove_server_btn_{table_name}"
                        ):
                            if remove_server in server_ips:
                                server_ips.remove(remove_server)
                                settings["email_sender"]["SERVER_IPS"] = server_ips
                                save_settings(settings)
                                st.success(f"Removed server {remove_server}")
                                st.rerun()

            if not server_ips:
                st.error("No servers configured. Please add servers first.")
                return

            selected_servers = [
                str(server).strip()
                for server in st.multiselect(
                    "Select servers for recipient assignment",
                    server_ips,
                    default=server_ips,
                    key=f"selected_servers_multi_{table_name}",
                )
                if str(server).strip()
            ]
            selected_servers = list(dict.fromkeys(selected_servers))

            if not selected_servers:
                st.warning("Select at least one server to proceed.")
                return

            dist_key = f"recipient_distribution_{table_name}"
            dist_signature_key = f"{dist_key}_signature"
            current_signature = (len(df), tuple(selected_servers))
            saved_signature = st.session_state.get(dist_signature_key)
            if saved_signature != current_signature:
                st.session_state[dist_key] = []
                st.session_state[dist_signature_key] = current_signature

            if dist_key not in st.session_state:
                st.session_state[dist_key] = []
            distribution = st.session_state[dist_key]

            dist_method = st.radio(
                "Recipient distribution method",
                ["Equal", "Manual"],
                key=f"recipient_dist_method_{table_name}",
                horizontal=True,
            )

            if dist_method == "Equal":
                total = len(df)
                num_servers = len(selected_servers)
                if num_servers == 0:
                    st.warning("Select at least one server to proceed.")
                    return

                base, remainder = divmod(total, num_servers)
                fresh_distribution = [
                    {
                        "server": server,
                        "count": base + (1 if i < remainder else 0),
                    }
                    for i, server in enumerate(selected_servers)
                ]

                if (
                    not distribution
                    or sum(item.get("count", 0) for item in distribution) != total
                    or {
                        item.get("server")
                        for item in distribution
                        if isinstance(item, dict) and item.get("server")
                    }
                    != set(selected_servers)
                ):
                    distribution = fresh_distribution
                    st.session_state[dist_key] = distribution

                if st.button(
                    "Distribute recipients equally",
                    key=f"equal_recipient_dist_{table_name}",
                ):
                    distribution = fresh_distribution
                    st.session_state[dist_key] = distribution
                    st.session_state[dist_signature_key] = current_signature
                    st.success("Recipients distributed equally across servers.")
                    st.rerun()
            else:
                st.write(
                    "**Manual distribution**: set how many recipients each selected server should receive."
                )
                manual_counts = {}
                total_assigned = 0
                for server in selected_servers:
                    count = st.number_input(
                        f"Recipients for {server}",
                        min_value=0,
                        max_value=len(df),
                        value=0,
                        key=f"manual_recipient_count_{server}_{table_name}",
                    )
                    manual_counts[server] = count
                    total_assigned += count

                st.write(f"Total assigned: {total_assigned} / {len(df)}")
                if total_assigned != len(df):
                    st.warning(
                        "Total recipient counts must equal the number of uploaded recipients."
                    )
                if st.button(
                    "Apply manual distribution",
                    key=f"apply_manual_recipient_dist_{table_name}",
                ):
                    if total_assigned != len(df):
                        st.error(
                            "Please assign exactly the total number of recipients across selected servers."
                        )
                    else:
                        distribution = [
                            {"server": server, "count": count}
                            for server, count in manual_counts.items()
                            if count > 0
                        ]
                        st.session_state[dist_key] = distribution
                        st.session_state[dist_signature_key] = (
                            len(df),
                            tuple(sorted(selected_servers)),
                        )
                        st.success("Manual recipient distribution saved.")
                        st.rerun()

            total_assigned = sum(d["count"] for d in distribution)
            st.write("---")
            st.write("**Current Recipient Distribution:**")
            if distribution:
                dist_summary = pd.DataFrame(
                    [
                        {"Server": d["server"], "Assigned recipients": int(d["count"])}
                        for d in distribution
                    ]
                )
                st.dataframe(
                    dist_summary,
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.info("No distribution configured yet.")

            if total_assigned != len(df):
                st.info("Please complete recipient distribution before upload.")
                return

            df = df.reset_index(drop=True)
            df["server_ip"] = ""
            start_idx = 0
            server_col_idx = df.columns.get_loc("server_ip")
            for d in distribution:
                server = str(d["server"]).strip()
                server_count = int(d["count"])
                end_idx = start_idx + server_count
                df.iloc[start_idx:end_idx, server_col_idx] = server
                start_idx = end_idx

            unassigned = int(
                df["server_ip"].fillna("").astype(str).str.strip().eq("").sum()
            )
            if unassigned > 0:
                st.error(
                    f"Recipient upload is incomplete: {unassigned} rows do not have a server assigned."
                )
                return

            st.success("Recipients assigned to servers.")
            server_counts = (
                df["server_ip"].dropna().astype(str).str.strip().value_counts()
            )
            st.write("**Assigned recipients by server:**")
            for server, count in server_counts.items():
                st.write(f"- Server {server}: {int(count)} recipients")
            st.write(
                f"Assigned {len(df)} recipients across servers: {', '.join([str(d['server']) for d in distribution])}"
            )
        elif table_name == "sender_input_accounts":
            st.subheader("Step 6: Server Distribution & Batching")

            settings = load_full_settings()
            server_ips = settings.get("email_sender", {}).get("SERVER_IPS", [])

            # Server management in expander
            with st.expander("Manage Servers", expanded=False):
                # Add new server
                col1, col2 = st.columns([4, 1])
                with col1:
                    new_server = st.text_input(
                        "Add new server IP", key=f"new_server_{table_name}"
                    )
                with col2:
                    if st.button("Add Server", key=f"add_server_{table_name}"):
                        if new_server and new_server not in server_ips:
                            server_ips.append(new_server)
                            settings["email_sender"]["SERVER_IPS"] = server_ips
                            save_settings(settings)
                            st.success(f"Added server {new_server}")
                            st.rerun()

                # Remove server
                if server_ips:
                    col3, col4 = st.columns([4, 1])
                    with col3:
                        remove_server = st.selectbox(
                            "Select server to remove",
                            server_ips,
                            key=f"remove_server_{table_name}",
                        )
                    with col4:
                        if st.button(
                            "Remove Server", key=f"remove_server_btn_{table_name}"
                        ):
                            if remove_server in server_ips:
                                server_ips.remove(remove_server)
                                settings["email_sender"]["SERVER_IPS"] = server_ips
                                save_settings(settings)
                                st.success(f"Removed server {remove_server}")
                                st.rerun()

            if not server_ips:
                st.error("No servers configured. Please add servers first.")
                return

            # Select servers with session state key that persists
            selected_servers = st.multiselect(
                "Select servers for distribution",
                server_ips,
                key=f"selected_servers_multi_{table_name}",
            )

            if not selected_servers:
                st.warning("Select at least one server to proceed.")
                return

            # Store selected servers in session state
            servers_key = f"selected_servers_{table_name}"
            st.session_state[servers_key] = selected_servers

            # Configure batches for each server
            st.write("**Configure batch count for each server:**")
            server_batches = {}
            for server in selected_servers:
                batch_count_key = f"batch_count_{server}_{table_name}"
                num_batches = st.number_input(
                    f"Number of batches for server {server}",
                    min_value=1,
                    value=1,
                    key=batch_count_key,
                )
                server_batches[server] = num_batches

            max_batches = max(server_batches.values(), default=1)
            preset_key_root = f"batch_preset_{table_name}"
            if preset_key_root not in st.session_state:
                st.session_state[preset_key_root] = {}

            st.write("**Batch preset defaults:**")
            st.caption(
                "Set a default count for each batch number. These values auto-fill each server/batch and can still be changed manually per server."
            )
            batch_preset_values = st.session_state[preset_key_root]
            for batch_index in range(1, max_batches + 1):
                batch_name = f"batch_{batch_index}"
                preset_key = f"{preset_key_root}_{batch_name}"
                preset_value = st.number_input(
                    f"{batch_name} preset",
                    min_value=0,
                    value=int(
                        batch_preset_values.get(
                            batch_name, st.session_state.get(preset_key, 0)
                        )
                    ),
                    step=1,
                    key=preset_key,
                )
                batch_preset_values[batch_name] = int(preset_value)
            st.session_state[preset_key_root] = batch_preset_values

            # Distribution method
            dist_method = st.radio(
                "Server distribution method",
                ["Manual", "Equal", "Autoequal"],
                key=f"dist_method_{table_name}",
                horizontal=True,
            )

            # Initialize distribution in session state
            dist_key = f"distribution_{table_name}"
            if dist_key not in st.session_state:
                st.session_state[dist_key] = []

            distribution = st.session_state[dist_key]

            if dist_method == "Equal":
                if st.button(
                    "Distribute Equally Across Servers", key=f"equal_dist_{table_name}"
                ):
                    total = len(df)
                    num_servers = len(selected_servers)
                    base = total // num_servers
                    remainder = total % num_servers
                    distribution = []
                    for i, server in enumerate(selected_servers):
                        count = base + (1 if i < remainder else 0)
                        distribution.append(
                            {"server": server, "count": count, "batches": []}
                        )
                    st.session_state[dist_key] = distribution
                    st.success("Distributed equally across servers.")
                    st.rerun()
            elif dist_method == "Autoequal":
                st.write(
                    "Autoequal fills each selected server up to the current highest server total, then distributes any remaining rows so final totals differ by at most one where possible."
                )
                if st.button(
                    "Autoequal Across Servers",
                    key=f"autoequal_dist_{table_name}",
                ):
                    conn = get_db_connection()
                    if conn is None:
                        st.error(
                            "Unable to connect to the database for autoequal distribution."
                        )
                    else:
                        try:
                            placeholders = ", ".join(["%s"] * len(selected_servers))
                            cursor = conn.cursor(dictionary=True)
                            cursor.execute(
                                f"SELECT server_ip AS server, batch, COUNT(*) AS row_count "
                                f"FROM oneapp.sender_input_accounts "
                                f"WHERE server_ip IN ({placeholders}) "
                                f"GROUP BY server_ip, batch",
                                tuple(selected_servers),
                            )
                            existing_rows = cursor.fetchall()

                            existing_batches = {
                                server: {} for server in selected_servers
                            }
                            for row in existing_rows:
                                server = str(row.get("server", "")).strip()
                                batch = str(row.get("batch", "")).strip()
                                if server in existing_batches and batch:
                                    existing_batches[server][batch] = int(
                                        row.get("row_count") or 0
                                    )

                            existing_totals = {
                                server: sum(existing_batches[server].values())
                                for server in selected_servers
                            }
                            highest_total = max(existing_totals.values(), default=0)
                            total_to_assign = len(df)
                            server_assignments = {
                                server: 0 for server in selected_servers
                            }
                            remaining = total_to_assign

                            while remaining > 0:
                                below_highest = [
                                    server
                                    for server in selected_servers
                                    if existing_totals[server]
                                    + server_assignments[server]
                                    < highest_total
                                ]
                                eligible_servers = below_highest or selected_servers
                                target_server = min(
                                    eligible_servers,
                                    key=lambda server: (
                                        existing_totals[server]
                                        + server_assignments[server],
                                        selected_servers.index(server),
                                    ),
                                )
                                server_assignments[target_server] += 1
                                remaining -= 1

                            distribution = []
                            for server in selected_servers:
                                assigned_count = server_assignments[server]
                                num_batches = server_batches[server]
                                batch_totals = {
                                    f"batch_{index + 1}": existing_batches[server].get(
                                        f"batch_{index + 1}", 0
                                    )
                                    for index in range(num_batches)
                                }
                                batch_assignments = {batch: 0 for batch in batch_totals}

                                for _ in range(assigned_count):
                                    target_batch = min(
                                        batch_totals,
                                        key=lambda batch: (
                                            batch_totals[batch]
                                            + batch_assignments[batch],
                                            list(batch_totals).index(batch),
                                        ),
                                    )
                                    batch_assignments[target_batch] += 1

                                distribution.append(
                                    {
                                        "server": server,
                                        "count": assigned_count,
                                        "batches": [
                                            {
                                                "batch": batch,
                                                "count": count,
                                            }
                                            for batch, count in batch_assignments.items()
                                            if count > 0
                                        ],
                                    }
                                )

                            st.session_state[dist_key] = distribution
                            st.success(
                                "Autoequal distribution applied using current server batch counts."
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(
                                f"Unable to calculate autoequal distribution: {exc}"
                            )
                        finally:
                            try:
                                cursor.close()
                            except Exception:
                                pass
                            conn.close()
            else:  # Manual
                st.write(
                    "Assign servers sequentially. First assignment gets the top rows, etc."
                )
                remaining = len(df) - sum(d["count"] for d in distribution)
                st.write(f"Remaining rows to assign: **{remaining}**")

                if remaining > 0:
                    col1, col2, col3 = st.columns([2, 1, 1])
                    with col1:
                        manual_server = st.selectbox(
                            "Select server",
                            selected_servers,
                            key=f"manual_server_{table_name}",
                        )
                    with col2:
                        manual_count = st.number_input(
                            "Number to assign",
                            min_value=1,
                            max_value=remaining,
                            value=min(1, remaining),
                            key=f"manual_count_{table_name}",
                        )
                    with col3:
                        if st.button("Assign", key=f"assign_{table_name}"):
                            found = False
                            for d in distribution:
                                if d["server"] == manual_server:
                                    d["count"] = manual_count
                                    found = True
                                    break
                            if not found:
                                distribution.append(
                                    {
                                        "server": manual_server,
                                        "count": manual_count,
                                        "batches": [],
                                    }
                                )
                            st.session_state[dist_key] = distribution
                            st.success(
                                f"Assigned {manual_count} rows to {manual_server}"
                            )
                            st.rerun()

            # Show current distribution and configure batches
            st.write("---")
            st.write("**Current Distribution & Batch Configuration:**")
            total_assigned = sum(d["count"] for d in distribution)
            progress_text = f"Total: {len(df)} | Assigned: {total_assigned} | Remaining: {len(df) - total_assigned}"

            if total_assigned > 0:
                progress = min(total_assigned / len(df), 1.0)
                st.progress(progress, text=progress_text)
            else:
                st.info(progress_text)

            if distribution:
                for i, d in enumerate(distribution):
                    server = d["server"]
                    count = d["count"]
                    num_batches = server_batches.get(server, 1)

                    status_icon = (
                        "✓ Complete"
                        if d.get("batches")
                        and sum(b["count"] for b in d["batches"]) == count
                        else "⧖ Pending"
                    )
                    with st.expander(
                        f"**{i + 1}. Server {server}: {count} rows** ({status_icon})",
                        expanded=False,
                    ):
                        # Batch distribution for this server
                        batch_dist_method = st.radio(
                            f"Batch distribution method for {server}",
                            ["Manual", "Equal"],
                            key=f"batch_dist_{server}_{table_name}",
                            horizontal=True,
                        )

                        if batch_dist_method == "Equal":
                            if st.button(
                                f"Distribute {server} batches equally",
                                key=f"equal_batch_{server}_{table_name}",
                            ):
                                base = count // num_batches
                                remainder = count % num_batches
                                batches = []
                                for j in range(num_batches):
                                    batch_count = base + (1 if j < remainder else 0)
                                    batches.append(
                                        {
                                            "batch": f"batch_{j + 1}",
                                            "count": batch_count,
                                        }
                                    )
                                d["batches"] = batches
                                st.session_state[dist_key] = distribution
                                st.success(f"✓ Distributed {server} batches equally.")
                                st.rerun()
                        else:  # Manual batch distribution
                            st.write(
                                f"Enter counts for each batch (total must equal {count}):"
                            )

                            # Init per-server batches from the shared preset values.
                            batch_counts_key = f"batch_counts_{server}_{table_name}"
                            if batch_counts_key not in st.session_state:
                                st.session_state[batch_counts_key] = [
                                    int(batch_preset_values.get(f"batch_{j + 1}", 0))
                                    for j in range(num_batches)
                                ]

                            batch_counts = st.session_state[batch_counts_key]

                            if len(batch_counts) != num_batches:
                                batch_counts = [
                                    int(batch_preset_values.get(f"batch_{j + 1}", 0))
                                    for j in range(num_batches)
                                ]
                                st.session_state[batch_counts_key] = batch_counts

                            preset_counts = [
                                int(batch_preset_values.get(f"batch_{j + 1}", 0))
                                for j in range(num_batches)
                            ]
                            auto_apply_key = (
                                f"batch_preset_auto_applied_{server}_{table_name}"
                            )
                            current_total = sum(batch_counts)
                            if (
                                not d.get("batches")
                                and batch_counts == preset_counts
                                and current_total == count
                                and not st.session_state.get(auto_apply_key, False)
                            ):
                                d["batches"] = [
                                    {
                                        "batch": f"batch_{j + 1}",
                                        "count": preset_counts[j],
                                    }
                                    for j in range(num_batches)
                                    if preset_counts[j] > 0
                                ]
                                st.session_state[dist_key] = distribution
                                st.session_state[auto_apply_key] = True
                                st.success(
                                    f"Batch presets auto-applied for server {server}."
                                )
                                st.rerun()

                            if st.button(
                                f"Use batch presets for {server}",
                                key=f"apply_preset_{server}_{table_name}",
                            ):
                                st.session_state[batch_counts_key] = [
                                    int(batch_preset_values.get(f"batch_{j + 1}", 0))
                                    for j in range(num_batches)
                                ]
                                st.rerun()

                            # Input boxes for each batch
                            cols = st.columns(min(num_batches, 3))  # Max 3 columns
                            for j in range(num_batches):
                                col_idx = j % 3
                                with cols[col_idx]:
                                    batch_counts[j] = st.number_input(
                                        f"Batch {j + 1}",
                                        min_value=0,
                                        max_value=count,
                                        value=batch_counts[j],
                                        key=f"batch_{j}_{server}_{table_name}",
                                    )

                            st.session_state[batch_counts_key] = batch_counts
                            current_total = sum(batch_counts)
                            st.write(f"Total: {current_total} / {count}")

                            if current_total != count:
                                st.warning(f"Batch counts must total exactly {count}")
                            else:
                                if st.button(
                                    f"Apply batch distribution for {server}",
                                    key=f"apply_batches_{server}_{table_name}",
                                ):
                                    batches = []
                                    for j in range(num_batches):
                                        if batch_counts[j] > 0:
                                            batches.append(
                                                {
                                                    "batch": f"batch_{j + 1}",
                                                    "count": batch_counts[j],
                                                }
                                            )
                                    d["batches"] = batches
                                    st.session_state[dist_key] = distribution
                                    st.success(
                                        f"Applied batch distribution for {server}"
                                    )
                                    st.rerun()

                        # Show batches for this server
                        if d.get("batches"):
                            st.write("**Configured batches:**")
                            for j, batch in enumerate(d["batches"]):
                                st.write(f"  • {batch['batch']}: {batch['count']} rows")

                            if st.button(
                                f"Clear batches for {server}",
                                key=f"clear_batches_{server}_{table_name}",
                            ):
                                d["batches"] = []
                                batch_counts_key = f"batch_counts_{server}_{table_name}"
                                if batch_counts_key in st.session_state:
                                    del st.session_state[batch_counts_key]
                                st.session_state[dist_key] = distribution
                                st.rerun()

                st.write("---")

                if st.button("Reset Distribution", key=f"clear_dist_{table_name}"):
                    st.session_state[dist_key] = []
                    for server in selected_servers:
                        batch_counts_key = f"batch_counts_{server}_{table_name}"
                        if batch_counts_key in st.session_state:
                            del st.session_state[batch_counts_key]
                    st.rerun()

            # Check if distribution and batching is complete
            distribution_complete = total_assigned == len(df)
            batching_complete = all(
                sum(b.get("count", 0) for b in d.get("batches", [])) == d["count"]
                for d in distribution
            )

            if not distribution_complete:
                st.info("Please complete the server distribution before uploading.")
                return
            if not batching_complete:
                st.info(
                    "Please complete the batch distribution for all servers before uploading."
                )
                return

            st.success("✓ All distributions configured!")

            # Assign server_ip and batch to df
            df["server_ip"] = ""
            df["batch"] = ""
            start_idx = 0
            for d in distribution:
                server = d["server"]
                server_count = d["count"]
                end_idx = start_idx + server_count

                # Assign server_ip
                df.loc[start_idx : end_idx - 1, "server_ip"] = server

                # Assign batches within this server's rows
                batch_start = start_idx
                for batch in d.get("batches", []):
                    batch_end = batch_start + batch["count"]
                    df.loc[batch_start : batch_end - 1, "batch"] = batch["batch"]
                    batch_start = batch_end

                start_idx = end_idx
        # else:
        #     # For other tables without distribution
        #     df["server_ip"] = ""
        #     df["batch"] = ""

        # Final upload step
        st.subheader("Step 7: Upload to Database")
        overwrite = (
            upload_method == "Overwrite existing links"
            if table_name == "sender_link"
            else False
        )

        if st.button("Upload to database", key=f"sender_upload_{table_name}"):
            with st.spinner("Uploading..."):
                success, result_message = insert_into_db(
                    target_table,
                    df,
                    overwrite=overwrite,
                    chunk_size=50000 if table_name == "sender_recipients" else 50000,
                )
                if success:
                    st.success(result_message)
                    st.session_state.sender_df = (
                        None  # Clear state after successful upload
                    )
                else:
                    st.error(result_message)


def email_sender_content_uploader():
    content_tables = {
        "sender_content_hyperlink_text_3": ("Hyperlink Text", "hyperlink_text"),
        "sender_content_subjects_3": ("Subjects", "subject"),
        "sender_content_texts_3": ("Text", "text"),
        "sender_content_links_3": ("Links", "link"),
    }

    table_name = st.selectbox(
        "Content table",
        list(content_tables),
        key="email_sender_content_table",
    )
    label, column_name = content_tables[table_name]
    st.subheader(label)

    part = st.selectbox(
        "Part",
        [i for i in range(41)],
        key="email_sender_content_part",
    )
    country = st.selectbox(
        "Country",
        [
            "All",
            "Netherlands",
            "United States",
            "Poland",
            "Sweden",
            "United Kingdom",
            "Italy",
            "Cyprus",
        ],
        key="email_sender_content_country",
    )
    uploaded_file = st.file_uploader(
        f"Upload {label} file",
        type=["txt", "csv"],
        key=f"email_sender_content_file_{table_name}",
    )

    if uploaded_file is None:
        return

    df = parse_text_list(uploaded_file, column_name)
    if df.empty:
        st.warning(f"No {label.lower()} values found in the uploaded file.")
        return

    df["part"] = str(part)
    df["country"] = None if country == "All" else country
    st.dataframe(df.head(10), width="stretch")
    st.write(f"Rows found: {len(df)}")

    if st.button(f"Upload {label}", key=f"email_sender_content_upload_{table_name}"):
        with st.spinner(f"Uploading {label.lower()}..."):
            success, message = insert_into_db(table_name, df)
        if success:
            st.success(message)
        else:
            st.error(message)


def db_count(table, where_clause=None, params=None):
    conn = get_db_connection()
    if conn is None:
        return 0
    try:
        cursor = conn.cursor()
        query = f"SELECT COUNT(*) FROM {table}"
        if where_clause:
            query += f" WHERE {where_clause}"
        cursor.execute(query, params or ())
        result = cursor.fetchone()
        return result[0] if result else 0
    except Exception as e:
        st.error(f"Database error in db_count: {e}")
        return 0
    finally:
        try:
            conn.close()
        except:
            pass


def db_group_count(table, group_column, where_clause=None, params=None, limit=5):
    conn = get_db_connection()
    if conn is None:
        return []
    try:
        cursor = conn.cursor()
        query = f"SELECT LOWER({group_column}), COUNT(*) as total FROM {table}"
        if where_clause:
            query += f" WHERE {where_clause}"
        query += " GROUP BY LOWER(" + group_column + ") ORDER BY total DESC"
        if limit:
            query += " LIMIT %s"
            params = tuple(params or ()) + (limit,)
        cursor.execute(query, params or ())
        return cursor.fetchall()
    except Exception as e:
        st.error(f"Database error in db_group_count: {e}")
        return []
    finally:
        try:
            conn.close()
        except:
            pass


def db_top_servers(table, bot_type=None, start_date=None, end_date=None, limit=5):
    conn = get_db_connection()
    if conn is None:
        return []
    try:
        cursor = conn.cursor()
        query = f"SELECT server_ip, COUNT(*) as total FROM {table}"
        conditions = []
        params = []
        if bot_type:
            conditions.append("bot_type = %s")
            params.append(bot_type)
        if start_date and end_date:
            conditions.append("date_time BETWEEN %s AND %s")
            params.append(start_date)
            params.append(end_date)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " GROUP BY server_ip ORDER BY total DESC LIMIT %s"
        params.append(limit)
        cursor.execute(query, tuple(params))
        return cursor.fetchall()
    except Exception as e:
        st.error(f"Database error in db_top_servers: {e}")
        return []
    finally:
        try:
            conn.close()
        except:
            pass


def get_table_distinct_values(table, column, where_clause=None, params=None):
    conn = get_db_connection()
    if conn is None:
        return []
    try:
        cursor = conn.cursor()
        query = f"SELECT DISTINCT {column} FROM {table}"
        if where_clause:
            query += f" WHERE {where_clause}"
        cursor.execute(query, params or ())
        return [row[0] for row in cursor.fetchall() if row and row[0]]
    except Exception:
        return []
    finally:
        try:
            conn.close()
        except:
            pass


def get_familybot_card_interval_hours():
    settings = load_full_settings()
    try:
        interval = int(
            settings.get("familybot", {}).get("CREDIT_CARD_INTERVAL_HRS", 50)
        )
        if interval <= 0:
            interval = 50
    except Exception:
        interval = 50
    return interval


def get_familybot_available_cards():
    conn = get_db_connection()
    if conn is None:
        return 0, []

    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT card_number, expiry_month_year, cvv FROM familybot_card_details"
        )
        cards = cursor.fetchall()

        cursor.execute(
            "SELECT card_num, `exp_month/year` AS exp_month_year, cvv, use_datetime FROM familybot_card_usage_log"
        )
        usage_rows = cursor.fetchall()

        usage = {}
        for row in usage_rows:
            key = (
                str(row["card_num"]),
                row["exp_month_year"],
                str(row["cvv"]),
            )
            usage.setdefault(key, []).append(row["use_datetime"])

        interval_hours = get_familybot_card_interval_hours()
        now = datetime.now()
        available_cards = []

        for card in cards:
            card_num = str(card.get("card_number", ""))
            expiry = card.get("expiry_month_year") or ""
            cvv = str(card.get("cvv", ""))
            key = (card_num, expiry, cvv)
            timestamps = sorted(usage.get(key, []))
            uses = len(timestamps)
            can_use = False
            if uses >= 5:
                continue
            if uses in [0, 1, 3]:
                can_use = True
            elif uses in [2, 4] and timestamps:
                if now > timestamps[-1] + timedelta(hours=interval_hours):
                    can_use = True
            if can_use:
                available_cards.append(card)

        return len(available_cards), available_cards
    except Exception:
        return 0, []
    finally:
        try:
            conn.close()
        except:
            pass


def get_familybot_available_cards_count():
    return get_familybot_available_cards()[0]


def load_familybot_return_preview(country):
    conn = get_db_connection()
    if conn is None:
        return [], "Unable to connect to database."

    cursor = None

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT card_number, expiry_month_year, cvv "
            "FROM oneapp.familybot_failed_cards WHERE country = %s",
            (country,),
        )
        source_rows = cursor.fetchall()
        if not source_rows:
            return [], None

        row_count = len(source_rows)
        # name_country = country
        # if country == "cyprus":
        #     name_country = "united states"
        # country = "italy"
        # country = "cyprus"

        name_and_address_country = (
            "poland" if country.lower() == "poland2" else country.lower()
        )
        name_country = (
            "poland"
            if country.lower() == "poland2"
            else "%a%"
            if country.lower() == "cyprus"
            else country.lower()
        )
        cursor.execute(
            "SELECT firstnames FROM oneapp.familybot_first_names "
            "WHERE country LIKE %s AND firstnames IS NOT NULL AND TRIM(firstnames) <> '' "
            "ORDER BY RAND() LIMIT %s",
            (name_country, row_count),
        )
        first_names = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT surnames FROM oneapp.familybot_surnames "
            "WHERE country LIKE %s AND surnames IS NOT NULL AND TRIM(surnames) <> '' "
            "ORDER BY RAND() LIMIT %s",
            (name_country, row_count),
        )
        surnames = [row[0] for row in cursor.fetchall()]

        cursor.execute(
            "SELECT address_line1, city, state, postal_code FROM oneapp.familybot_fake_details "
            "WHERE country = %s "
            "ORDER BY RAND() LIMIT %s",
            (name_and_address_country, row_count),
        )
        addresses = cursor.fetchall()

        if len(first_names) < row_count or len(surnames) < row_count:
            return [], (
                f"Not enough names for {row_count} records in {country}: "
                f"found {len(first_names)} first names and {len(surnames)} surnames."
            )

        return [
            {
                "card_number": source[0],
                "expiry_month_year": source[1],
                "cvv": source[2],
                "name_on_card": f"{first_names[index]} {surnames[index]}",
                "address_line1": addresses[index][0],
                "city": addresses[index][1],
                "state": addresses[index][2],
                "postal_code": addresses[index][3],
            }
            for index, source in enumerate(source_rows)
        ], None

    except Exception as exc:
        return [], str(exc)
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        conn.close()


def upload_familybot_returns(country, return_rows):
    if not return_rows:
        return False, "There are no records to return."

    conn = get_db_connection()
    if conn is None:
        return False, "Unable to connect to database."

    cursor = None
    stage = "initial"
    try:
        cursor = conn.cursor()

        insert_columns = [
            "card_number",
            "expiry_month_year",
            "cvv",
            "country",
            "name_on_card",
            "address_line1",
            "city",
            "state",
            "postal_code",
        ]

        quoted_columns = ", ".join(f"`{column}`" for column in insert_columns)
        placeholders = ", ".join(["%s"] * len(insert_columns))
        insert_query = f"INSERT INTO oneapp.familybot_card_details ({quoted_columns}) VALUES ({placeholders})"
        stage = "starting transaction"
        conn.start_transaction()
        insert_values = []
        for row in return_rows:
            values = [
                row["card_number"],
                row["expiry_month_year"],
                row["cvv"],
                country,
                row["name_on_card"],
                row["address_line1"],
                row["city"],
                row["state"],
                row["postal_code"],
            ]

            insert_values.append(tuple(values))

        cursor.executemany(insert_query, insert_values)
        stage = "deleting from familybot_failed_cards"
        # BATCH DELETE from familybot_failed_cards for the returned records

        delete_values = []
        for row in return_rows:
            values = [
                country,
                row["card_number"],
                row["expiry_month_year"],
                row["cvv"],
            ]

            delete_values.append(tuple(values))

        # placeholders = ", ".join(["(?, ?, ?, ?)"] * len(delete_values))
        # flat_data = [item for sublist in delete_values for item in sublist]

        DELETE_QUERY = f"DELETE FROM oneapp.familybot_failed_cards WHERE country = %s AND card_number = %s AND expiry_month_year = %s AND cvv = %s"

        cursor.executemany(DELETE_QUERY, delete_values)

        conn.commit()
        return True, f"Successfully returned {len(return_rows)} records for {country}."
    except Exception as exc:
        conn.rollback()
        return False, f"{str(exc)} (Stage: {stage})"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        conn.close()


@st.fragment
def render_familybot_return_section():
    st.divider()
    st.subheader("Return")

    # conn = get_db_connection()
    # if conn is None:
    #     return
    # cursor = None
    # try:
    #     cursor = conn.cursor()
    #     cursor.execute(
    #         "SELECT DISTINCT country FROM oneapp.table1 "
    #         "WHERE country IS NOT NULL AND TRIM(country) <> '' ORDER BY country"
    #     )
    #     countries = [row[0] for row in cursor.fetchall()]
    # except Exception as exc:
    #     st.error(f"Unable to load return countries: {exc}")
    #     return
    # finally:
    #     if cursor is not None:
    #         try:
    #             cursor.close()
    #         except Exception:
    #             pass
    #     conn.close()

    success_message = st.session_state.pop("familybot_return_success", None)
    if success_message:
        st.success(success_message)

    # if not countries:
    #     st.info("No countries with records available to return.")
    #     return
    countries = [
        "Poland",
        "Poland2",
        "Italy",
        "Cyprus",
        "Sweden",
        "United Kingdom",
        "United States",
    ]
    selected_country = st.selectbox(
        "Country",
        countries,
        key="familybot_return_country",
    )
    preview_country_key = "familybot_return_preview_country"
    preview_rows_key = "familybot_return_preview_rows"
    if st.session_state.get(preview_country_key) != selected_country:
        preview_rows, error = load_familybot_return_preview(selected_country)
        st.session_state[preview_country_key] = selected_country
        st.session_state[preview_rows_key] = preview_rows
        st.session_state["familybot_return_preview_error"] = error

    preview_rows = st.session_state.get(preview_rows_key, [])
    preview_error = st.session_state.get("familybot_return_preview_error")
    if preview_error:
        st.warning(preview_error)
    elif not preview_rows:
        st.info("No records found for the selected country.")
        return

    preview_df = pd.DataFrame(
        [
            {
                "card_number": row["card_number"],
                "expiry_month_year": row["expiry_month_year"],
                "cvv": row["cvv"],
                "name_on_card": row["name_on_card"],
                "address_line1": row["address_line1"],
                "city": row["city"],
                "state": row["state"],
                "postal_code": row["postal_code"],
            }
            for row in preview_rows
        ]
    )
    st.dataframe(preview_df, width="stretch")
    st.info(f"Previewing {len(preview_rows)} records for {selected_country}.")

    if preview_rows and st.button("Confirm Return", key="familybot_confirm_return"):
        with st.spinner("Returning records..."):
            uploaded, message = upload_familybot_returns(selected_country, preview_rows)
        if uploaded:
            st.session_state["familybot_return_success"] = message
            st.session_state[preview_country_key] = None
            st.rerun(scope="fragment")
        else:
            st.error(f"Return upload failed: {message}")


def render_stats_cards(cards):
    for i in range(0, len(cards), 3):
        row = cards[i : i + 3]
        cols = st.columns(len(row))
        for col, stat in zip(cols, row):
            col.metric(stat["label"], stat["value"], stat.get("delta", ""))


def render_hotmail_stats():
    st.header("Hotmail Bot Stats")

    try:
        cards = [
            {
                "label": "Total Available Input Accounts",
                "value": db_count("input_emails2"),
            },
            {
                "label": "Total Available Family Links (from FamilyBot)",
                "value": db_count("familybot_extracted_family_links"),
            },
            {
                "label": "Total Processed Hotmail Accounts",
                "value": db_count("processed_emails", "bot_type = %s", ("hotmailbot",)),
            },
            {
                "label": "Total Failed Accounts",
                "value": db_count("failed_smtp", "bot_type = %s", ("hotmailbot",)),
            },
        ]
        render_stats_cards(cards)
    except Exception as e:
        st.error(f"Error loading Hotmail Bot stats: {e}")

    st.divider()


def render_familybot_stats():
    st.header("Family Bot Stats")

    today = datetime.now().date()
    default_start = today - timedelta(days=30)
    date_range = st.date_input(
        "Select date range",
        [default_start, today],
        key="familybot_stats_date_range",
    )
    if not isinstance(date_range, list) and not isinstance(date_range, tuple):
        st.error("Please select a valid start and end date.")
        return
    if len(date_range) != 2:
        st.error("Please select both a start date and an end date.")
        return

    start_date, end_date = date_range
    if start_date is None or end_date is None:
        st.error("Please select a valid date range.")
        return

    start_dt = datetime.combine(start_date, datetime.min.time())
    end_dt = datetime.combine(end_date, datetime.max.time())
    if start_dt > end_dt:
        st.error("Start date must be before end date.")
        return

    total_cards = db_count("familybot_card_details")
    total_failed_cards = db_count(
        "familybot_failed_cards",
        "date_time BETWEEN %s AND %s",
        (start_dt, end_dt),
    )
    available_cards = get_familybot_available_cards_count()
    total_fully_used_cards = db_count(
        "familybot_fully_used_cards",
        "date_time BETWEEN %s AND %s",
        (start_dt, end_dt),
    )
    total_firstnames = sum(
        count for _, count in db_group_count("familybot_first_names", "country")
    )
    total_surnames = sum(
        count for _, count in db_group_count("familybot_surnames", "country")
    )
    total_fake_details = sum(
        count for _, count in db_group_count("familybot_fake_details", "country")
    )

    try:
        cards = [
            {
                "label": "Total Email Inputs",
                "value": db_count("input_emails"),
            },
            {
                "label": "Extracted Family Links",
                "value": db_count("familybot_extracted_family_links"),
            },
            {"label": "Total Cards", "value": total_cards},
            {"label": "Total Failed Cards", "value": total_failed_cards},
            {"label": "Cards Available for Use", "value": available_cards},
            {"label": "Total Fully Used Cards", "value": total_fully_used_cards},
            {"label": "Available First Names", "value": total_firstnames},
            {"label": "Available Surnames", "value": total_surnames},
        ]
        render_stats_cards(cards)
    except Exception as e:
        st.error(f"Error loading Family Bot stats: {e}")
        return

    st.divider()

    try:
        card_by_country = db_group_count(
            "familybot_card_details",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        extracted_links_by_country = db_group_count(
            "familybot_extracted_family_links",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        failed_by_country = db_group_count(
            "familybot_failed_cards",
            "country",
            "date_time BETWEEN %s AND %s AND country IS NOT NULL AND country <> ''",
            (start_dt, end_dt),
            limit=1000,
        )
        fully_used_by_country = db_group_count(
            "familybot_fully_used_cards",
            "country",
            "date_time BETWEEN %s AND %s AND country IS NOT NULL AND country <> ''",
            (start_dt, end_dt),
            limit=1000,
        )
        firstnames_by_country = db_group_count(
            "familybot_first_names",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        surnames_by_country = db_group_count(
            "familybot_surnames",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        fake_details_by_country = db_group_count(
            "familybot_fake_details",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )

        if card_by_country:
            st.subheader("Total Cards by Country")
            st.dataframe(
                pd.DataFrame(card_by_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if extracted_links_by_country:
            st.subheader("Extracted Family Links by Country")
            st.dataframe(
                pd.DataFrame(extracted_links_by_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if failed_by_country:
            st.subheader("Failed Cards by Country")
            st.dataframe(
                pd.DataFrame(failed_by_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if fully_used_by_country:
            st.subheader("Fully Used Cards by Country")
            st.dataframe(
                pd.DataFrame(fully_used_by_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if firstnames_by_country or surnames_by_country or fake_details_by_country:
            st.subheader("Available Data by Country")
            country_rows = {}
            for country, count in firstnames_by_country:
                country_rows.setdefault(country, {})["First Names"] = count
            for country, count in surnames_by_country:
                country_rows.setdefault(country, {})["Surnames"] = count
            for country, count in fake_details_by_country:
                country_rows.setdefault(country, {})["Fake Details"] = count

            breakdown = []
            for country, values in sorted(country_rows.items()):
                breakdown.append(
                    {
                        "Country": country,
                        "First Names": values.get("First Names", 0),
                        "Surnames": values.get("Surnames", 0),
                        "Fake Details": values.get("Fake Details", 0),
                    }
                )
            st.dataframe(pd.DataFrame(breakdown), width="stretch")

    except Exception as e:
        st.error(f"Error building Family Bot breakdowns: {e}")

    st.divider()
    st.subheader("All Available Links")
    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
        else:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT date_time, email, pass, recovery, link, country "
                "FROM familybot_extracted_family_links "
                "ORDER BY country"
            )
            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            available_links_df = pd.DataFrame(
                rows,
                columns=[
                    "date_time",
                    "email",
                    "pass",
                    "recovery",
                    "link",
                    "country",
                ],
            )
            st.dataframe(available_links_df, width="stretch")
    except Exception as e:
        st.error(f"Error loading available links: {e}")

    st.divider()
    st.subheader("Failed Links")
    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
        else:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT date_time, link "
                "FROM expired_family_links "
                "ORDER BY date_time DESC"
            )
            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            failed_links_df = pd.DataFrame(
                rows,
                columns=["datetime", "link"],
            )
            st.dataframe(failed_links_df, width="stretch")
    except Exception as e:
        st.error(f"Error loading failed links: {e}")

    st.divider()
    st.subheader("Assigned Mother Accounts to Link")
    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
        else:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT date_time, email, pass, recovery, country, link "
                "FROM familybot_extracted_family_links_history "
                "ORDER BY date_time desc"
            )
            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            assigned_mother_df = pd.DataFrame(
                rows,
                columns=[
                    "date_time",
                    "email",
                    "pass",
                    "recovery",
                    "country",
                    "link",
                ],
            )
            st.dataframe(assigned_mother_df, width="stretch")
    except Exception as e:
        st.error(f"Error loading assigned mother accounts: {e}")

    st.divider()
    st.subheader("Available cards usage")
    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
        else:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT d.card_number AS card_num, d.expiry_month_year AS exp_month_year, d.cvv, d.country, "
                "COUNT(u.card_num) AS times_used "
                "FROM familybot_card_details d "
                "LEFT JOIN familybot_card_usage_log u "
                "ON u.card_num = d.card_number "
                "AND u.`exp_month/year` = d.expiry_month_year "
                "AND u.cvv = d.cvv "
                "GROUP BY d.card_number, d.expiry_month_year, d.cvv, d.country "
                "ORDER BY times_used DESC, d.country, d.card_number"
            )

            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            available_cards_usage_df = pd.DataFrame(
                rows,
                columns=[
                    "card_num",
                    "exp_month/year",
                    "cvv",
                    "country",
                    "times used",
                ],
            )

            available_cards_usage_df["times used"] = available_cards_usage_df[
                "times used"
            ].apply(lambda x: 5 if x >= 5 else x)  # Cap times used at 5 for display
            st.dataframe(available_cards_usage_df, width="stretch")
    except Exception as e:
        st.error(f"Error loading available cards usage: {e}")

    st.divider()
    st.subheader("All cards used in history stats")
    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
        else:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT u.card_num AS card_num, u.`exp_month/year` AS exp_month_year, u.cvv, d.country, COUNT(*) AS times_used "
                "FROM familybot_card_usage_log u "
                "INNER JOIN familybot_card_details d ON u.card_num = d.card_number "
                "GROUP BY u.card_num, u.`exp_month/year`, u.cvv, d.country "
                "HAVING COUNT(*) < 5 "
                "ORDER BY COUNT(*) DESC"
            )
            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            card_usage_df = pd.DataFrame(
                rows,
                columns=[
                    "card_num",
                    "exp_month/year",
                    "cvv",
                    "country",
                    "times used",
                ],
            )
            st.dataframe(card_usage_df, width="stretch")
    except Exception as e:
        st.error(f"Error loading card usage: {e}")

    st.divider()
    st.subheader("Failed Cards")

    failed_countries = get_table_distinct_values("familybot_failed_cards", "country")
    if failed_countries:
        selected_failed_countries = st.multiselect(
            "Filter failed cards by country",
            failed_countries,
            default=failed_countries,
            key="failed_cards_country_filter",
        )
    else:
        selected_failed_countries = []

    failed_where = "date_time BETWEEN %s AND %s"
    failed_params = [start_dt, end_dt]
    if selected_failed_countries:
        placeholders = ",".join(["%s"] * len(selected_failed_countries))
        failed_where += f" AND country IN ({placeholders})"
        failed_params += selected_failed_countries

    try:
        conn = get_db_connection()
        if conn is None:
            st.error("Unable to connect to database")
            return

        cursor = conn.cursor()
        query = (
            "SELECT date_time, card_number, expiry_month_year, cvv, reason_for_fail, country "
            f"FROM familybot_failed_cards WHERE {failed_where} ORDER BY date_time DESC"
        )
        cursor.execute(query, tuple(failed_params))
        failed_rows = cursor.fetchall()
        cursor.close()
        conn.close()

        if not failed_rows:
            st.info("No failed cards found for the selected filters.")
        else:
            failed_df = pd.DataFrame(
                failed_rows,
                columns=[
                    "Date Time",
                    "Card Number",
                    "Expiry Month/Year",
                    "CVV",
                    "Reason For Fail",
                    "Country",
                ],
            )
            st.dataframe(failed_df, width="stretch")

            csv = failed_df.to_csv(index=False)
            st.download_button(
                "Download failed cards as CSV",
                csv,
                file_name="familybot_failed_cards.csv",
                mime="text/csv",
            )
    except Exception as e:
        st.error(f"Error loading failed cards table: {e}")

    render_familybot_return_section()


def render_email_sender_stats():
    st.header("Email Sender Stats")

    today = datetime.now().date()
    default_start = today - timedelta(days=30)
    date_range = st.date_input(
        "Select date range for date-based sender stats",
        [default_start, today],
        key="email_sender_stats_date_range",
    )
    if not isinstance(date_range, (list, tuple)):
        st.error("Please select a valid start and end date.")
        return
    if len(date_range) != 2:
        st.error("Please select both a start date and an end date.")
        return

    start_date, end_date = date_range
    if start_date is None or end_date is None:
        st.error("Please select a valid date range.")
        return

    start_dt = datetime.combine(start_date, datetime.min.time())
    end_dt = datetime.combine(end_date, datetime.max.time())
    if start_dt > end_dt:
        st.error("Start date must be before end date.")
        return

    # Unassigned sender accounts insight from cache bins
    try:
        unassigned_count, unassigned_country_distribution = (
            count_unassigned_sender_accounts(return_country_distribution=True)
        )
        st.info(f"Total unassigned sender accounts in cache bins: {unassigned_count}")

        if unassigned_country_distribution:
            st.subheader("Unassigned Sender Accounts by Country")
            st.table(pd.DataFrame(unassigned_country_distribution))
        else:
            st.info(
                "No unassigned sender account country distribution was found in accounts_details."
            )
    except Exception as e:
        st.warning(f"Unable to compute unassigned sender accounts: {e}")

    try:
        total_sender_accounts = db_count("sender_input_accounts")
        total_recipients = db_count("sender_recipients")
        total_invalid_recipients = db_count("sender_invalid_recipients")
        total_available_hyperlinks = db_count("sender_hyperlink_text_2")
        total_links = db_count("sender_link")
        total_subjects = db_count("sender_subjects_2")
        total_texts = db_count("sender_texts_2")

        total_processed_range = db_count(
            "sender_processed_accounts",
            "date_time BETWEEN %s AND %s",
            (start_dt, end_dt),
        )
        total_failed_range = db_count(
            "sender_failed_accounts",
            "date_time BETWEEN %s AND %s",
            (start_dt, end_dt),
        )
        # total_sent_recipients_range = db_count(
        #     "sender_sent_recipients",
        #     "date_time BETWEEN %s AND %s",
        #     (start_dt, end_dt),
        # )

        cards = [
            {"label": "Total Sender Accounts", "value": total_sender_accounts},
            {"label": "Total Recipients", "value": total_recipients},
            {"label": "Invalid Recipients", "value": total_invalid_recipients},
            {"label": "Available Hyperlinks", "value": total_available_hyperlinks},
            {"label": "Total Links", "value": total_links},
            {"label": "Total Subjects", "value": total_subjects},
            {"label": "Total Texts", "value": total_texts},
            {
                "label": "Processed Accounts in Range",
                "value": total_processed_range,
            },
            {
                "label": "Failed Accounts in Range",
                "value": total_failed_range,
            },
            # {
            #     "label": "Sent Recipients in Range",
            #     "value": total_sent_recipients_range,
            # },
        ]
        render_stats_cards(cards)
    except Exception as e:
        st.error(f"Error loading Email Sender stats: {e}")

    st.divider()
    st.subheader("Sender Breakdown by Country")

    try:
        sender_country = db_group_count(
            "sender_input_accounts",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        recipient_country = db_group_count(
            "sender_recipients",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        hyperlink_country = db_group_count(
            "sender_hyperlink_text_2",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        link_country = db_group_count(
            "sender_link",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        subject_country = db_group_count(
            "sender_subjects_2",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        text_country = db_group_count(
            "sender_texts_2",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )
        invalid_recipient_country = db_group_count(
            "sender_invalid_recipients",
            "country",
            "country IS NOT NULL AND country <> ''",
            (),
            limit=1000,
        )

        if sender_country:
            st.markdown("**Sender Accounts by Country**")
            st.dataframe(
                pd.DataFrame(sender_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if recipient_country:
            st.markdown("**Recipients by Country**")
            st.dataframe(
                pd.DataFrame(recipient_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if hyperlink_country:
            st.markdown("**Available Hyperlinks by Country**")
            st.dataframe(
                pd.DataFrame(hyperlink_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if link_country:
            st.markdown("**Links by Country**")
            st.dataframe(
                pd.DataFrame(link_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if subject_country:
            st.markdown("**Subjects by Country**")
            st.dataframe(
                pd.DataFrame(subject_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if text_country:
            st.markdown("**Text Templates by Country**")
            st.dataframe(
                pd.DataFrame(text_country, columns=["Country", "Count"]),
                width="stretch",
            )

        if invalid_recipient_country:
            st.markdown("**Invalid Recipients by Country**")
            st.dataframe(
                pd.DataFrame(invalid_recipient_country, columns=["Country", "Count"]),
                width="stretch",
            )
    except Exception as e:
        st.error(f"Error building email sender country breakdowns: {e}")

    st.divider()
    st.subheader("Sender Accounts by IP")

    try:
        server_ip_counts = db_group_count(
            "sender_input_accounts",
            "server_ip",
            "server_ip IS NOT NULL AND server_ip <> ''",
            (),
            limit=1000,
        )
        if server_ip_counts:
            st.dataframe(
                pd.DataFrame(server_ip_counts, columns=["Server IP", "Count"]),
                width="stretch",
            )
        else:
            st.info("No sender server IP data available.")
    except Exception as e:
        st.error(f"Error building sender IP breakdown: {e}")

    st.divider()
    st.subheader("Sender Accounts by Server & Batch")

    try:
        conn = get_db_connection()
        if conn is not None:
            cursor = conn.cursor()

            cursor.execute("""
                SELECT
                    COALESCE(server_ip, 'Unassigned') as server,
                    COALESCE(batch, 'No Batch') as batch_name,
                    COUNT(*) as count
                FROM sender_input_accounts
                GROUP BY server_ip, batch
                ORDER BY server_ip, batch
            """)

            results = cursor.fetchall()
            cursor.close()
            conn.close()

            if results:
                server_data = {}
                for server, batch, count in results:
                    if server not in server_data:
                        server_data[server] = []
                    server_data[server].append((batch, count))

                for server in sorted(server_data.keys()):
                    with st.expander(
                        f"**Server: {server}** (Total: {sum(count for _, count in server_data[server])} accounts)"
                    ):
                        batch_data = server_data[server]
                        if batch_data:
                            batch_df = pd.DataFrame(
                                batch_data, columns=["Batch", "Count"]
                            )
                            batch_df = batch_df.sort_values("Batch")
                            st.dataframe(batch_df, width="stretch")

                            total_accounts = batch_df["Count"].sum()
                            unique_batches = len(batch_df)
                            st.write(
                                f"**Summary:** {total_accounts} accounts across {unique_batches} batches"
                            )
                        else:
                            st.write("No batch data available")
            else:
                st.info("No sender accounts found in the database.")
        else:
            st.error("Unable to connect to database")
    except Exception as e:
        st.error(f"Error loading server/batch breakdown: {e}")

    st.divider()
    st.subheader("Quick Insights")
    st.write(
        "Monitor your email sender distribution across servers, countries, and template resources."
    )
    st.write(
        "Use the date filter above to inspect processed, failed, and sent recipient activity in the selected range."
    )


def render_password_changer_stats():
    st.header("Password Changer Stats")

    try:
        cards = [
            {
                "label": "Total Password Changer Accounts",
                "value": db_count("password_changer_accounts"),
            },
            {
                "label": "Total Saved Accounts",
                "value": db_count(
                    "accounts_details", "bot_type = %s", ("password_changer",)
                ),
            },
            {
                "label": "Total Failed SMTP Records",
                "value": db_count(
                    "failed_smtp", "bot_type = %s", ("password_changer",)
                ),
            },
        ]
        render_stats_cards(cards)
    except Exception as e:
        st.error(f"Error loading Password Changer stats: {e}")

    st.divider()
    st.subheader("Password Changer Quick Insights")
    st.write(
        "🔐 Use these stats to monitor account supply, results, and failures for password changer runs."
    )


def stats_page():
    stats_area = st.empty()

    with st.spinner("Loading stats..."):
        with stats_area.container():
            st.header("Bot Stats")

            selected_tab = st.radio(
                "Select stats tab",
                [
                    "Hotmail Bot",
                    "Family Bot",
                    "Email Sender",
                    "Password Changer",
                ],
                index=0,
                horizontal=True,
                key="stats_page_selected_tab",
            )

            if selected_tab == "Hotmail Bot":
                render_hotmail_stats()
            elif selected_tab == "Family Bot":
                render_familybot_stats()
            elif selected_tab == "Email Sender":
                render_email_sender_stats()
            elif selected_tab == "Password Changer":
                render_password_changer_stats()


def render_setting_input(key, value, setting_key):
    """Render appropriate input widget based on value type"""
    if isinstance(value, bool):
        return st.checkbox(f"{key}", value=value, key=f"setting_{setting_key}_{key}")
    elif isinstance(value, int):
        return st.number_input(
            f"{key}", value=value, step=1, key=f"setting_{setting_key}_{key}"
        )
    elif isinstance(value, float):
        return st.number_input(
            f"{key}",
            value=value,
            step=0.1,
            format="%.2f",
            key=f"setting_{setting_key}_{key}",
        )
    elif isinstance(value, list):
        # For lists, show as text area
        list_str = "\n".join(str(item) for item in value)
        text_result = st.text_area(
            f"{key} (one item per line)",
            value=list_str,
            key=f"setting_{setting_key}_{key}",
            height=100,
        )
        return [item.strip() for item in text_result.split("\n") if item.strip()]
    else:
        return st.text_input(
            f"{key}", value=str(value), key=f"setting_{setting_key}_{key}"
        )


def split_scraper_input(content, server_count):
    line_starts = [0]
    position = 0
    while position < len(content):
        if content[position] == 13:
            if position + 1 < len(content) and content[position + 1] == 10:
                position += 1
            line_starts.append(position + 1)
        elif content[position] == 10:
            line_starts.append(position + 1)
        position += 1
    if line_starts[-1] != len(content):
        line_starts.append(len(content))

    line_total = len(line_starts) - 1
    base_count, remainder = divmod(line_total, server_count)
    distribution = []
    start_line = 0
    for index in range(server_count):
        line_count = base_count + (index < remainder)
        end_line = start_line + line_count
        byte_start = line_starts[start_line]
        byte_end = line_starts[end_line]
        distribution.append(
            {
                "start": byte_start,
                "end": byte_end,
                "line_count": line_count,
                "byte_count": byte_end - byte_start,
            }
        )
        start_line = end_line
    return distribution


def get_scraper_server_ips():
    conn = get_db_connection()
    if conn is None:
        return None, "Unable to connect to database."

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT DISTINCT server_ip
            FROM oneapp.server_status
            WHERE server_ip IS NOT NULL AND TRIM(server_ip) <> ''
            ORDER BY last_uptime
            """
        )
        server_ips = [
            str(row[0]).strip()
            for row in cursor.fetchall()
            if row and row[0] and str(row[0]).strip()
        ]
        if not server_ips:
            return None, "No server IPs were found in oneapp.server_status."
        return server_ips, ""
    except Exception as exc:
        return None, f"Unable to load scraper servers: {exc}"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


def get_scraper_stats_df():
    columns = [
        "No.",
        "Server Name",
        "Server IP",
        "Date/time",
        "Total input at start",
        "Remaining input to process",
        "Total processed so far",
        "Processed %",
        "Suppliers",
        "Suppliers %",
        "Failed",
        "Failed %",
        "Casino",
        "Events",
        "Others",
    ]
    stat_columns = [
        "total_input_at_start",
        "remaining_input_to_process",
        "total_processed_so_far",
        "suppliers_count",
        "failed_count",
        "casino_count",
        "events_count",
        "others_count",
    ]
    conn = get_db_connection()
    if conn is None:
        return pd.DataFrame(columns=columns)

    cursor = None
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT
                COALESCE(NULLIF(TRIM(sd.server_type), ''), 'undefined') AS server_name,
                stats.server_ip,
                stats.date_time,
                stats.total_input_at_start,
                stats.remaining_input_to_process,
                stats.total_processed_so_far,
                stats.suppliers_count,
                stats.failed_count,
                stats.casino_count,
                stats.events_count,
                stats.others_count
            FROM oneapp.scraper_stats AS stats
            LEFT JOIN oneapp.servers_details AS sd
                ON sd.server_ip = stats.server_ip
            ORDER BY stats.server_ip
            """
        )
        rows = cursor.fetchall()
        if not rows:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(rows)
        df.insert(0, "row_number", range(1, len(df) + 1))
        for column in stat_columns:
            df[column] = (
                pd.to_numeric(df[column], errors="coerce").fillna(0).astype("int64")
            )
        df["processed_percentage"] = [
            processed / total * 100 if total else 0
            for processed, total in zip(
                df["total_processed_so_far"], df["total_input_at_start"]
            )
        ]
        df["suppliers_percentage"] = [
            suppliers / processed * 100 if processed else 0
            for suppliers, processed in zip(
                df["suppliers_count"], df["total_processed_so_far"]
            )
        ]
        df["failed_percentage"] = [
            failed / processed * 100 if processed else 0
            for failed, processed in zip(
                df["failed_count"], df["total_processed_so_far"]
            )
        ]

        total_row = {column: None for column in df.columns}
        total_row["server_name"] = "Total"
        for column in stat_columns:
            total_row[column] = int(df[column].sum())
        total_row["processed_percentage"] = (
            total_row["total_processed_so_far"]
            / total_row["total_input_at_start"]
            * 100
            if total_row["total_input_at_start"]
            else 0
        )
        total_row["suppliers_percentage"] = (
            total_row["suppliers_count"] / total_row["total_processed_so_far"] * 100
            if total_row["total_processed_so_far"]
            else 0
        )
        total_row["failed_percentage"] = (
            total_row["failed_count"] / total_row["total_processed_so_far"] * 100
            if total_row["total_processed_so_far"]
            else 0
        )
        df = pd.concat([df, pd.DataFrame([total_row])], ignore_index=True)
        df["row_number"] = df["row_number"].astype("Int64")

        return df.rename(
            columns={
                "row_number": "No.",
                "server_name": "Server Name",
                "server_ip": "Server IP",
                "date_time": "Date/time",
                "total_input_at_start": "Total input at start",
                "remaining_input_to_process": "Remaining input to process",
                "total_processed_so_far": "Total processed so far",
                "processed_percentage": "Processed %",
                "suppliers_count": "Suppliers",
                "suppliers_percentage": "Suppliers %",
                "failed_count": "Failed",
                "failed_percentage": "Failed %",
                "casino_count": "Casino",
                "events_count": "Events",
                "others_count": "Others",
            }
        )[columns]
    except Exception as exc:
        st.error(f"Unable to load scraper stats: {exc}")
        return pd.DataFrame(columns=columns)
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


def save_scraper_server_input(server_ip, file_chunk):
    conn = get_db_connection(show_error=False)
    if conn is None:
        return False, "Unable to connect to database."

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT txt_id FROM oneapp.scraper_input_txt "
            "WHERE server_ip = %s ORDER BY txt_id LIMIT 1",
            (server_ip,),
        )
        if cursor.fetchone():
            cursor.execute(
                "UPDATE oneapp.scraper_input_txt "
                "SET txt_file = %s, date_time = UTC_TIMESTAMP() "
                "WHERE server_ip = %s",
                (file_chunk, server_ip),
            )
        else:
            cursor.execute(
                "INSERT INTO oneapp.scraper_input_txt "
                "(server_ip, date_time, txt_file) "
                "VALUES (%s, UTC_TIMESTAMP(), %s)",
                (server_ip, file_chunk),
            )
        conn.commit()
        return True, ""
    except Exception as exc:
        try:
            conn.rollback()
        except Exception as rollback_exc:
            return (
                False,
                f"Unable to save input for {server_ip}: {exc}; "
                f"rollback failed: {rollback_exc}",
            )
        return False, f"Unable to save input for {server_ip}: {exc}"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


SUPPLIER_DB_BATCH_SIZE = 5
SUPPLIER_EXPORT_PART_MAX_BYTES = 180 * 1024 * 1024
SUPPLIER_EXPORT_MAX_AGE_SECONDS = 24 * 60 * 60
SUPPLIER_DOWNLOADS_DIR = Path(r"C:\Users\Administrator\Downloads")


def _supplier_blob_text_stream(content):
    if isinstance(content, str):
        return io.StringIO(content, newline="")
    if isinstance(content, memoryview):
        content = content.tobytes()
    return io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="")


def _supplier_csv_header_text(headers):
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerow(headers)
    return buffer.getvalue()


def _supplier_csv_row_text(headers, row):
    buffer = io.StringIO(newline="")
    csv.DictWriter(
        buffer,
        fieldnames=headers,
        extrasaction="ignore",
    ).writerow(row)
    return buffer.getvalue()


def _supplier_record_key(record):
    normalized = sorted(
        (str(field), value)
        for field, value in record.items()
        if value not in (None, "")
    )
    serialized = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).digest()


def _load_existing_supplier_record_keys(downloads_dir):
    if not downloads_dir.is_dir():
        raise FileNotFoundError(
            f"Supplier download history folder was not found: {downloads_dir}"
        )

    record_keys = set()
    existing_record_count = 0
    existing_files = []
    for csv_path in sorted(downloads_dir.glob("suppliers*.csv")):
        existing_files.append(csv_path.name)
        with csv_path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            for record in csv.DictReader(csv_file):
                if record:
                    existing_record_count += 1
                    record_keys.add(_supplier_record_key(record))
    return record_keys, existing_record_count, existing_files


def _count_supplier_csv_blobs(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT COUNT(*) FROM scraper_data WHERE suppliers_txt_file IS NOT NULL"
        )
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] else 0
    finally:
        cursor.close()


def _find_supplier_csv_headers(conn, total_blobs=0, progress_callback=None):
    headers = []
    processed_blobs = 0
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT suppliers_txt_file FROM scraper_data "
            "WHERE suppliers_txt_file IS NOT NULL "
            "ORDER BY server_ip, content_id"
        )
        while rows := cursor.fetchmany(SUPPLIER_DB_BATCH_SIZE):
            for (content,) in rows:
                if not content:
                    continue
                text_stream = _supplier_blob_text_stream(content)
                try:
                    fields = next(csv.reader(text_stream), [])
                    for field in fields:
                        if field and field not in headers:
                            headers.append(field)
                finally:
                    text_stream.close()
            processed_blobs += len(rows)
            if progress_callback is not None:
                progress_callback(processed_blobs, total_blobs)
            del rows
            gc.collect()
    finally:
        cursor.close()
    return headers


def _cleanup_old_supplier_exports(output_dir):
    expired_before = time.time() - SUPPLIER_EXPORT_MAX_AGE_SECONDS
    for pattern in ("suppliers_*.csv", ".suppliers_*.tmp"):
        for export_path in output_dir.glob(pattern):
            try:
                if export_path.stat().st_mtime < expired_before:
                    export_path.unlink()
            except FileNotFoundError:
                pass


def _write_supplier_csv_parts(
    conn,
    output_dir,
    export_id,
    headers,
    existing_record_keys,
    total_blobs=0,
    progress_callback=None,
):
    header_text = _supplier_csv_header_text(headers)
    header_size = len(header_text.encode("utf-8")) + 3
    if header_size > SUPPLIER_EXPORT_PART_MAX_BYTES:
        raise ValueError("Supplier CSV headers exceed the maximum part size.")

    part_paths = []
    current_file = None
    current_writer = None
    current_temp_path = None
    current_part_path = None
    current_part_size = 0
    part_number = 0
    record_count = 0
    database_record_count = 0
    filtered_record_count = 0
    processed_blobs = 0

    def open_next_part():
        nonlocal current_file, current_writer, current_temp_path
        nonlocal current_part_path, current_part_size, part_number
        part_number += 1
        filename = f"suppliers_{export_id}_part_{part_number:04d}.csv"
        current_part_path = output_dir / filename
        current_temp_path = output_dir / f".{filename}.tmp"
        current_file = current_temp_path.open("w", encoding="utf-8-sig", newline="")
        current_writer = csv.DictWriter(
            current_file,
            fieldnames=headers,
            extrasaction="ignore",
        )
        current_writer.writeheader()
        current_part_size = header_size

    def finish_part():
        nonlocal current_file, current_writer, current_temp_path, current_part_path
        if current_file is None:
            return
        current_file.close()
        current_file = None
        current_writer = None
        current_temp_path.replace(current_part_path)
        part_paths.append(current_part_path)
        current_temp_path = None
        current_part_path = None

    try:
        open_next_part()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT suppliers_txt_file FROM scraper_data "
                "WHERE suppliers_txt_file IS NOT NULL "
                "ORDER BY server_ip, content_id"
            )
            while rows := cursor.fetchmany(SUPPLIER_DB_BATCH_SIZE):
                for (content,) in rows:
                    if not content:
                        continue
                    text_stream = _supplier_blob_text_stream(content)
                    try:
                        for record in csv.DictReader(text_stream):
                            if not record:
                                continue
                            database_record_count += 1
                            record_key = _supplier_record_key(record)
                            if record_key in existing_record_keys:
                                filtered_record_count += 1
                                continue
                            existing_record_keys.add(record_key)
                            row_text = _supplier_csv_row_text(headers, record)
                            row_size = len(row_text.encode("utf-8"))
                            if header_size + row_size > SUPPLIER_EXPORT_PART_MAX_BYTES:
                                raise ValueError(
                                    "A supplier row exceeds the maximum part size."
                                )
                            if (
                                current_part_size + row_size
                                > SUPPLIER_EXPORT_PART_MAX_BYTES
                            ):
                                finish_part()
                                open_next_part()
                            current_writer.writerow(record)
                            current_part_size += row_size
                            record_count += 1
                    finally:
                        text_stream.close()
                processed_blobs += len(rows)
                if progress_callback is not None:
                    progress_callback(processed_blobs, total_blobs)
                del rows
                gc.collect()
        finally:
            cursor.close()
        finish_part()
        return (
            part_paths,
            database_record_count,
            filtered_record_count,
            record_count,
        )
    except Exception:
        if current_file is not None:
            current_file.close()
        if current_temp_path is not None:
            current_temp_path.unlink(missing_ok=True)
        for part_path in part_paths:
            part_path.unlink(missing_ok=True)
        raise


def scraper_management():
    st.header("Scraper")
    st.subheader("Update input_txt")
    st.session_state.setdefault("scraper_input_bytes", None)
    st.session_state.setdefault("scraper_input_distribution", None)
    st.session_state.setdefault("scraper_uploaded_servers", [])

    with st.form("scraper_input_txt_form"):
        uploaded_file = st.file_uploader(
            "Upload a TXT file",
            type=["txt"],
            max_upload_size=5072,
            key="scraper_input_txt_upload",
        )
        submitted = st.form_submit_button("Distribute input", type="primary")

    if submitted:
        if uploaded_file is None:
            st.warning("Upload a TXT file first.")
        else:
            content = uploaded_file.getvalue()
            if not content.strip():
                st.error("The uploaded TXT file is empty.")
            else:
                with st.spinner("Preparing server distribution..."):
                    server_ips, message = get_scraper_server_ips()
                if server_ips:
                    distribution = split_scraper_input(content, len(server_ips))
                    st.session_state.scraper_input_bytes = content
                    st.session_state.scraper_input_distribution = [
                        {"server_ip": server_ip, **allocation}
                        for server_ip, allocation in zip(server_ips, distribution)
                    ]
                    st.session_state.scraper_uploaded_servers = []
                else:
                    st.error(message)

    distribution = st.session_state.scraper_input_distribution
    if distribution:
        uploaded_servers = st.session_state.scraper_uploaded_servers
        preview = [
            {
                "server_ip": item["server_ip"],
                "lines": item["line_count"],
                "size_bytes": item["byte_count"],
                "status": "Uploaded"
                if item["server_ip"] in uploaded_servers
                else "Pending",
            }
            for item in distribution
        ]
        distribution_display = st.empty()
        distribution_display.dataframe(
            pd.DataFrame(preview),
            hide_index=True,
            alt="Per-server scraper input distribution",
        )

        remaining_count = len(distribution) - len(uploaded_servers)
        if remaining_count == 0:
            st.success("All server input files have been uploaded.")
        elif st.button(
            "Upload to DB",
            type="primary",
            key="upload_scraper_input_to_db",
        ):
            total_servers = len(distribution)
            completed_servers = len(uploaded_servers)
            progress_fraction = completed_servers / total_servers
            progress = st.progress(
                progress_fraction,
                text=f"{completed_servers}/{total_servers} "
                f"({progress_fraction * 100:.1f}%)",
            )
            max_retries = 3
            for item in distribution:
                server_ip = item["server_ip"]
                if server_ip in uploaded_servers:
                    continue
                file_chunk = st.session_state.scraper_input_bytes[
                    item["start"] : item["end"]
                ]
                success = False
                message = ""
                for attempt in range(max_retries + 1):
                    progress_fraction = completed_servers / total_servers
                    progress.progress(
                        progress_fraction,
                        text=(
                            f"{completed_servers}/{total_servers} "
                            f"({progress_fraction * 100:.1f}%) - "
                            f"Uploading {server_ip} "
                            f"(attempt {attempt + 1}/{max_retries + 1})"
                        ),
                    )
                    success, message = save_scraper_server_input(server_ip, file_chunk)

                    if success:
                        break
                    if attempt < max_retries:
                        time.sleep(20)
                        input(
                            f"Retrying upload for {server_ip} (attempt {attempt + 2}/{max_retries + 1})..."
                        )
                if not success:
                    st.error(
                        f"Upload failed for {server_ip} after "
                        f"{max_retries + 1} attempts: {message}"
                    )
                    break
                uploaded_servers.append(server_ip)
                completed_servers += 1
                for row in preview:
                    if row["server_ip"] == server_ip:
                        row["status"] = "Uploaded"
                        break
                distribution_display.dataframe(
                    pd.DataFrame(preview),
                    hide_index=True,
                    alt="Per-server scraper input distribution",
                )
                progress_fraction = completed_servers / total_servers
                progress.progress(
                    progress_fraction,
                    text=(
                        f"{completed_servers}/{total_servers} "
                        f"({progress_fraction * 100:.1f}%)"
                    ),
                )

                time.sleep(5)

            if len(uploaded_servers) == len(distribution):
                st.success("All server input files have been uploaded.")
            else:
                st.warning(
                    "Upload paused. Click Upload to DB to resume pending servers."
                )

    st.divider()
    st.subheader("Scraper stats")
    scraper_stats_df = get_scraper_stats_df()
    if scraper_stats_df.empty:
        st.info("No scraper statistics are available yet.")
    else:
        st.dataframe(
            scraper_stats_df,
            column_config={
                "Processed %": st.column_config.NumberColumn(format="%.1f%%"),
                "Failed %": st.column_config.NumberColumn(format="%.1f%%"),
                "Suppliers %": st.column_config.NumberColumn(format="%.1f%%"),
            },
            hide_index=True,
            alt="Scraper statistics by server with aggregate totals",
        )

    st.divider()
    st.subheader("Suppliers")
    prepared_suppliers_key = "prepared_suppliers_parts"
    if st.button("Prepare suppliers data", key="prepare_suppliers_data"):
        st.session_state.pop(prepared_suppliers_key, None)
        st.session_state.pop("prepared_suppliers_count", None)
        st.session_state.pop("prepared_suppliers_metrics", None)
        st.session_state.pop("prepared_suppliers_history_files", None)
        conn = get_db_connection()
        if conn is not None:
            with st.spinner("Fetching and combining supplier data..."):
                try:
                    (
                        existing_record_keys,
                        existing_record_count,
                        existing_files,
                    ) = _load_existing_supplier_record_keys(SUPPLIER_DOWNLOADS_DIR)
                    total_blobs = _count_supplier_csv_blobs(conn)
                    progress_bar = st.progress(
                        0.0, text="Scanning supplier CSV headers..."
                    )

                    def update_header_progress(completed, total):
                        fraction = completed / total if total else 1.0
                        progress_bar.progress(
                            0.35 * fraction,
                            text=f"Scanning CSV headers: {completed:,}/{total:,} source rows",
                        )

                    headers = _find_supplier_csv_headers(
                        conn,
                        total_blobs=total_blobs,
                        progress_callback=update_header_progress,
                    )
                    if not headers:
                        progress_bar.empty()
                        st.warning("No supplier CSV data was found in scraper_data.")
                    else:
                        output_dir = Path(THE_BASE_DIR) / "supplier_exports"
                        output_dir.mkdir(parents=True, exist_ok=True)
                        _cleanup_old_supplier_exports(output_dir)

                        def update_write_progress(completed, total):
                            fraction = completed / total if total else 1.0
                            progress_bar.progress(
                                0.35 + 0.65 * fraction,
                                text=f"Writing supplier data: {completed:,}/{total:,} source rows",
                            )

                        (
                            part_paths,
                            database_record_count,
                            filtered_record_count,
                            record_count,
                        ) = _write_supplier_csv_parts(
                            conn,
                            output_dir,
                            datetime.now().strftime("%Y%m%d_%H%M%S_%f"),
                            headers,
                            existing_record_keys,
                            total_blobs=total_blobs,
                            progress_callback=update_write_progress,
                        )
                        progress_bar.progress(1.0, text="Supplier data ready")
                        st.session_state[prepared_suppliers_key] = [
                            str(path) for path in part_paths
                        ]
                        st.session_state["prepared_suppliers_count"] = record_count
                        st.session_state["prepared_suppliers_metrics"] = {
                            "database": database_record_count,
                            "existing": existing_record_count,
                            "filtered": filtered_record_count,
                            "new": record_count,
                        }
                        st.session_state["prepared_suppliers_history_files"] = (
                            existing_files
                        )
                except Exception as exc:
                    st.error(f"Unable to prepare supplier data: {exc}")
                finally:
                    conn.close()

    prepared_suppliers_parts = st.session_state.get(prepared_suppliers_key, [])
    if prepared_suppliers_parts:
        metrics = st.session_state.get("prepared_suppliers_metrics", {})
        st.write(f"Total records from db count: {metrics.get('database', 0):,}")
        st.write(f"Total existing records count: {metrics.get('existing', 0):,}")
        st.write(f"Filtered records count: {metrics.get('filtered', 0):,}")
        st.write(f"New undownloaded records count: {metrics.get('new', 0):,}")
        st.write("Files checked in Downloads:")
        st.write(st.session_state.get("prepared_suppliers_history_files", []))
        st.write("New files prepared:")
        st.write([Path(path).name for path in prepared_suppliers_parts])
        st.write(
            f"Prepared {st.session_state.get('prepared_suppliers_count', 0):,} "
            f"supplier records in {len(prepared_suppliers_parts)} CSV part(s)."
        )
        if len(prepared_suppliers_parts) > 1:
            st.caption("Each CSV part includes the same header row.")
        for part_number, part_path in enumerate(prepared_suppliers_parts, start=1):
            part_path = Path(part_path)
            label = (
                "Download prepared suppliers data"
                if len(prepared_suppliers_parts) == 1
                else f"Download suppliers CSV part {part_number} of {len(prepared_suppliers_parts)}"
            )
            st.download_button(
                label=label,
                data=lambda path=part_path: path.read_bytes(),
                file_name=part_path.name,
                mime="text/csv",
                key=f"download_prepared_suppliers_part_{part_number}",
                on_click="ignore",
            )


def database_management():
    """Dedicated page for all database operations"""
    st.header("Database Management")

    # Connection status
    col1, col2, col3 = st.columns(3)
    with col1:
        if st.button("Test Connection", width="stretch"):
            with st.spinner("Testing connection..."):
                success, message = test_db_connection()
                if success:
                    st.success(message)
                else:
                    st.error(message)

    config = get_db_config()
    with col2:
        st.metric("Host", config.get("host", "localhost"))
    with col3:
        st.metric("Database", config.get("database", "oneapp"))

    st.divider()

    # Create tabs for different operations
    tab1, tab2, tab3, tab4, tab5 = st.tabs(
        [
            "🆕 Create Database",
            "📊 Update Schema",
            "💾 Backup",
            "⬇️ Download CSVs",
            "📋 New App Inventory",
        ]
    )

    with tab3:
        st.subheader("Backup Database")
        st.info(
            "Creates a timestamped backup in `database/backup_YYYY-MM-DD_HH-MM-SS/backup.sql`."
        )

        tables = get_db_tables()
        selected_tables = []

        if tables:
            st.write(
                "Select the tables to include in the backup. All tables are selected by default."
            )
            for table in tables:
                if st.checkbox(table, value=True, key=f"backup_table_{table}"):
                    selected_tables.append(table)

            if not selected_tables:
                st.warning("Select one or more tables before creating a backup.")
        else:
            st.warning("Unable to load tables. Check database connection settings.")

        if st.button("💾 Create Backup", width="stretch"):
            if not selected_tables:
                st.error("Please select at least one table to back up.")
            else:
                with st.spinner("Backing up selected tables..."):
                    success, message = backup_database(selected_tables=selected_tables)
                    if success:
                        st.success(message)
                        st.balloons()
                    else:
                        st.error(message)

        # List recent backups
        try:
            backup_dirs = sorted(
                [d for d in os.listdir(THE_BASE_DIR) if d.startswith("backup_")],
                reverse=True,
            )
            if backup_dirs:
                st.divider()
                st.subheader("Recent Backups")
                for backup_dir in backup_dirs[:10]:
                    backup_file = os.path.join(THE_BASE_DIR, backup_dir, "backup.sql")
                    if os.path.exists(backup_file):
                        file_size = os.path.getsize(backup_file) / 1024
                        st.write(f"📦 {backup_dir} ({file_size:.1f} KB)")
        except Exception:
            pass

    with tab4:
        st.subheader("Download CSVs")

        if "download_data_loaded" not in st.session_state:
            st.session_state.download_data_loaded = False

        if st.button("Load CSV download data", key="load_csv_download_data"):
            st.session_state.download_data_loaded = True

        if not st.session_state.download_data_loaded:
            st.info(
                "Click the button above to load downloadable CSV exports from the database."
            )
            sender_df = pd.DataFrame()
            failed_df = pd.DataFrame()
            mother_df = pd.DataFrame()
            undistributed_df = pd.DataFrame()
            cache_emails = []
            cache_bin_data = None
            now = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        else:
            now = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

            sender_df = pd.DataFrame()
            failed_df = pd.DataFrame()
            mother_df = pd.DataFrame()
            undistributed_df = pd.DataFrame()

            with st.spinner("Loading CSV download data from the database..."):
                conn = get_db_connection()
                if conn is not None:
                    try:
                        cursor = conn.cursor()
                        cursor.execute(
                            "SELECT country, email, pass, recovery, batch, last_used FROM sender_input_accounts"
                        )
                        sender_df = pd.DataFrame(
                            cursor.fetchall(),
                            columns=[
                                "country",
                                "email",
                                "pass",
                                "recovery",
                                "batch",
                                "last_used",
                            ],
                        )

                        cursor.execute(
                            "SELECT email, pass, recovery, country, fail_reason, date_time FROM sender_failed_accounts"
                        )
                        failed_df = pd.DataFrame(
                            cursor.fetchall(),
                            columns=[
                                "email",
                                "pass",
                                "recovery",
                                "country",
                                "fail_reason",
                                "date_time",
                            ],
                        )

                        cursor.execute(
                            "SELECT email, pass, recovery, link, country, card_number, date_time FROM familybot_extracted_family_links_history"
                        )
                        mother_df = pd.DataFrame(
                            cursor.fetchall(),
                            columns=[
                                "email",
                                "pass",
                                "recovery",
                                "link",
                                "country",
                                "card_number",
                                "date_time",
                            ],
                        )
                        cursor.close()
                    except Exception as exc:
                        st.error(f"Unable to load download data: {exc}")
                    finally:
                        try:
                            conn.close()
                        except:
                            pass

                undistributed_df = get_undistributed_sender_accounts()
                manualbot_undistributed_df = (
                    get_undistributed_sender_accounts_for_manualbot()
                )

        if st.session_state.download_data_loaded:
            if not sender_df.empty:
                sender_csv = sender_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="Download sender emails",
                    data=sender_csv,
                    file_name=f"sender_emails_{now}.csv",
                    mime="text/csv",
                )
                st.write(f"Found {len(sender_df)} sender email records.")
            else:
                st.warning("No sender email records found in sender_input_accounts.")

            if not failed_df.empty:
                failed_csv = failed_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="Download suspended accounts",
                    data=failed_csv,
                    file_name=f"suspended_accounts_{now}.csv",
                    mime="text/csv",
                )
                st.write(f"Found {len(failed_df)} suspended accounts.")
            else:
                st.warning(
                    "No suspended account records found in sender_failed_accounts."
                )

            if not mother_df.empty:
                mother_csv = mother_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="Download mother accounts",
                    data=mother_csv,
                    file_name=f"mother_accounts_{now}.csv",
                    mime="text/csv",
                )
                st.write(f"Found {len(mother_df)} mother account records.")
            else:
                st.warning(
                    "No mother account records found in familybot_extracted_family_links_history."
                )

            cache_emails, cache_bin_data = get_cache_bin_emails()
            if cache_bin_data:
                st.download_button(
                    label="Download cache_bin file",
                    data=cache_bin_data,
                    file_name=f"cache_bin_{now}.bin",
                    mime="application/octet-stream",
                )
                st.write(f"Found {len(cache_emails)} emails in cache bins.")
            else:
                st.warning("No cache bin data found or unable to parse cache_bins.")

            if not undistributed_df.empty:
                undistributed_csv = undistributed_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="Download undistributed accounts",
                    data=undistributed_csv,
                    file_name=f"undistributed_accounts_{now}.csv",
                    mime="text/csv",
                )
                st.write(
                    f"Found {len(undistributed_df)} undistributed sender accounts."
                )
            else:
                st.warning(
                    "No undistributed sender accounts found after filtering assigned and failed accounts."
                )

            if not manualbot_undistributed_df.empty:
                manualbot_download_df = manualbot_undistributed_df.rename(
                    columns={
                        "email_acc": "email",
                        "password": "pass",
                        "recovery_email": "recovery",
                    }
                )[["email", "pass", "recovery", "country"]]
                manualbot_csv = manualbot_download_df.to_csv(index=False).encode(
                    "utf-8"
                )
                st.download_button(
                    label="Download manualbot undistributed emails",
                    data=manualbot_csv,
                    file_name=f"manualbot_undistributed_emails_{now}.csv",
                    mime="text/csv",
                )
                st.write(
                    f"Found {len(manualbot_download_df)} manualbot undistributed email records."
                )
            else:
                st.warning(
                    "No manualbot undistributed emails found after filtering distributed tables."
                )

    with tab5:
        st.subheader("New App Email Inventory")
        inventory_key = "new_app_email_inventory"
        cache_bin_key = "new_app_combined_cache_bin"

        if inventory_key not in st.session_state:
            st.session_state[inventory_key] = pd.DataFrame(
                columns=["email", "date_time", "password", "recovery_email"]
            )
        if cache_bin_key not in st.session_state:
            st.session_state[cache_bin_key] = None

        if st.button("Load email inventory", key="load_new_app_email_inventory"):
            st.session_state[inventory_key] = pd.DataFrame(
                columns=["email", "date_time", "password", "recovery_email"]
            )
            st.session_state[cache_bin_key] = None
            conn = get_db_connection()

            if conn is None:
                st.error("Unable to connect to database")
            else:
                cursor = None
                with st.spinner("Loading cache email inventory from the database..."):
                    progress = st.progress(0, text="Reading cache-bin rows...")
                    try:
                        cursor = conn.cursor()
                        cursor.execute("SELECT cache_bin_file FROM cache_bins2")
                        cache_rows = cursor.fetchall()
                        cache_emails = set()
                        combined_cache_data = {}
                        parsed_cache_bins = 0
                        progress_step = max(1, len(cache_rows) // 100)

                        for index, row in enumerate(cache_rows, start=1):
                            if row and row[0]:
                                try:
                                    cache_bin = row[0]
                                    cache_text = (
                                        cache_bin.decode("utf-8")
                                        if isinstance(cache_bin, (bytes, bytearray))
                                        else str(cache_bin)
                                    )
                                    cache_data = json.loads(cache_text)
                                    if isinstance(cache_data, dict):
                                        parsed_cache_bins += 1
                                        accounts = cache_data.get("Account", {})
                                        if isinstance(accounts, dict):
                                            for account_info in accounts.values():
                                                if isinstance(account_info, dict):
                                                    email = account_info.get("username")
                                                    if (
                                                        isinstance(email, str)
                                                        and email.strip()
                                                    ):
                                                        cache_emails.add(email.strip())
                                        for (
                                            category,
                                            category_data,
                                        ) in cache_data.items():
                                            if isinstance(category_data, dict):
                                                combined_cache_data.setdefault(
                                                    category, {}
                                                ).update(category_data)
                                except (
                                    UnicodeDecodeError,
                                    json.JSONDecodeError,
                                    AttributeError,
                                    TypeError,
                                ):
                                    pass

                            if index % progress_step == 0 or index == len(cache_rows):
                                progress.progress(
                                    0.8 * index / max(1, len(cache_rows)),
                                    text=f"Parsed {index} of {len(cache_rows)} cache bins",
                                )

                        details_by_email = {}
                        normalized_emails = {email.lower() for email in cache_emails}
                        if normalized_emails:
                            placeholders = ",".join("%s" for _ in normalized_emails)
                            cursor.execute(
                                "SELECT email_acc, date_time, password, recovery_email "
                                "FROM accounts_details "
                                f"WHERE LOWER(email_acc) IN ({placeholders}) "
                                "ORDER BY date_time DESC, account_id DESC",
                                tuple(normalized_emails),
                            )
                            for (
                                email,
                                date_time,
                                password,
                                recovery_email,
                            ) in cursor.fetchall():
                                if email:
                                    details_by_email.setdefault(
                                        email.strip().lower(),
                                        (date_time, password, recovery_email),
                                    )

                        if parsed_cache_bins:
                            st.session_state[cache_bin_key] = json.dumps(
                                combined_cache_data
                            ).encode("utf-8")
                        st.session_state[inventory_key] = pd.DataFrame(
                            [
                                {
                                    "email": email,
                                    "date_time": details_by_email.get(
                                        email.lower(), (None, "", "")
                                    )[0],
                                    "password": details_by_email.get(
                                        email.lower(), (None, "", "")
                                    )[1],
                                    "recovery_email": details_by_email.get(
                                        email.lower(), (None, "", "")
                                    )[2],
                                }
                                for email in sorted(cache_emails, key=str.lower)
                            ],
                            columns=[
                                "email",
                                "date_time",
                                "password",
                                "recovery_email",
                            ],
                        )
                        progress.progress(1.0, text="Inventory loaded")
                    except Exception as exc:
                        st.error(f"Unable to load email inventory: {exc}")
                    finally:
                        if cursor is not None:
                            cursor.close()
                        conn.close()

        inventory_df = st.session_state[inventory_key]
        if st.session_state[cache_bin_key] is not None:
            st.download_button(
                label="Download combined cache bin",
                data=st.session_state[cache_bin_key],
                file_name=f"cache_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.bin",
                mime="application/octet-stream",
            )
        if not inventory_df.empty:
            inventory_csv_df = inventory_df.rename(
                columns={
                    "password": "pass",
                    "recovery_email": "recovery",
                    "date_time": "date",
                }
            )[["email", "pass", "recovery", "date"]]
            st.download_button(
                label="Download email inventory CSV",
                data=inventory_csv_df.to_csv(index=False).encode("utf-8"),
                file_name=f"senders_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.csv",
                mime="text/csv",
            )
            st.write(f"Found {len(inventory_df)} cache email records.")
        elif st.session_state[inventory_key].empty:
            st.info("Load the inventory to see cache email addresses and timestamps.")


def bot_settings():
    """Manage bot settings from settings.json"""
    # st.header("Bot Settings Manager")
    # st.markdown("View and manage all bot configuration settings.")

    # Load settings
    settings = load_full_settings()
    if not settings:
        st.error("Could not load settings.json")
        return

    # Category buttons using columns for horizontal layout
    st.subheader("Select Configuration Category")

    categories = {
        "app": "General App Settings",
        "email_sender": "Email Sender",
        "familybot": "Family Bot",
        "hotmailbot": "Hotmail Bot",
        "password_changer": "Password Changer",
    }

    # Initialize session state for category selection
    if "selected_category" not in st.session_state:
        st.session_state.selected_category = "app"

    # Create button columns
    cols = st.columns(len(categories))
    for idx, (cat_key, cat_label) in enumerate(categories.items()):
        with cols[idx]:
            if st.button(cat_label, width="stretch", key=f"btn_{cat_key}"):
                st.session_state.selected_category = cat_key
                st.rerun()

    # Display current category
    selected_cat = st.session_state.selected_category
    st.divider()

    if selected_cat not in settings:
        st.warning(
            f"No settings found for {categories.get(selected_cat, selected_cat)}"
        )
        return

    cat_settings = settings[selected_cat]

    st.subheader(f"{categories.get(selected_cat, selected_cat)}")
    st.markdown(f"**Category:** `{selected_cat}`")
    st.markdown(f"**Total settings:** {len(cat_settings)}")

    st.divider()

    # Display settings in an editable format
    st.markdown("### Current Settings")

    # Create a form for editing
    with st.form(f"settings_form_{selected_cat}"):
        edited_settings = {}

        for setting_key, setting_value in cat_settings.items():
            col1, col2 = st.columns([1, 2])

            with col1:
                st.markdown(f"**{setting_key}**")

            with col2:
                edited_settings[setting_key] = render_setting_input(
                    setting_key, setting_value, selected_cat
                )

        st.divider()

        # Submit button
        col1, col2, col3 = st.columns([1, 1, 2])
        with col1:
            submitted = st.form_submit_button("💾 Save Changes", width="stretch")
        with col2:
            reset = st.form_submit_button("↻ Reset", width="stretch")

        if submitted:
            # Update the settings
            settings[selected_cat] = edited_settings
            if save_settings(settings):
                st.success(
                    f"✅ Settings saved successfully for {categories.get(selected_cat, selected_cat)}"
                )
                st.rerun()
            else:
                st.error("❌ Failed to save settings. Check file permissions.")

        if reset:
            st.info("Form has been reset to current values.")

    # Display info section
    st.divider()
    st.markdown("### Information")

    info_cols = st.columns(3)
    with info_cols[0]:
        st.metric("Settings Count", len(cat_settings))
    with info_cols[1]:
        st.metric("Last Updated", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    with info_cols[2]:
        settings_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "../bots/settings.json"
        )
        st.metric(
            "Settings File",
            "✓ Exists" if os.path.exists(settings_path) else "✗ Missing",
        )


def main():
    st.set_page_config(page_title="FamilyBot Upload", layout="wide")
    st.markdown(
        """
        <style>
            :root { color-scheme: dark; }
            .stApp {
                background: #0b1220;
            }
            .block-container {
                background: #111827;
                color: #e5e7eb;
                border-radius: 24px;
                padding: 2rem 2.5rem;
                box-shadow: 0 25px 80px rgba(0, 0, 0, 0.4);
            }
            .stSidebar {
                background: #0f172a;
                color: #e5e7eb;
            }
            .stSidebar .css-1d391kg {
                background: #0f172a;
            }
            .stButton>button {
                background: linear-gradient(135deg, #4f46e5, #2563eb);
                color: white;
                border: none;
                border-radius: 10px;
                padding: 0.7rem 1rem;
            }
            .stButton>button:hover {
                background: linear-gradient(135deg, #2563eb, #3b82f6);
                color: white;
            }
            .stTextInput>div>div>input,
            .stTextArea>div>div>textarea,
            .stSelectbox>div>div>div>div,
            .stNumberInput>div>div>input,
            .stRadio>div>label,
            .stMultiselect>div>div>div {
                background-color: #1f2937;
                color: #e5e7eb;
                border: 1px solid #334155;
            }
            .stMarkdown p,
            .stMarkdown h1,
            .stMarkdown h2,
            .stMarkdown h3,
            .stMarkdown h4,
            .stMarkdown h5,
            .stMarkdown h6,
            .stMarkdown span {
                color: #e5e7eb;
            }
            .css-1d391kg .stMarkdown {
                color: #e5e7eb;
            }
            .stTabs [role="tab"] {
                color: #cbd5e1;
            }
            .alibaba-table-heading {
                color: #94a3b8;
                font-size: 0.72rem;
                font-weight: 700;
                letter-spacing: 0.04em;
                text-transform: uppercase;
                padding: 0.25rem 0;
            }
            .alibaba-table-url a {
                color: #93c5fd;
                text-decoration: none;
            }
            .alibaba-table-url a:hover {
                color: #bfdbfe;
                text-decoration: underline;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    if "selected_page" not in st.session_state:
        st.session_state.selected_page = "Bot Settings"

    st.sidebar.markdown("### Pages")
    if st.sidebar.button(
        "Bot Settings", width="stretch", key="sidebar_page_bot_settings"
    ):
        st.session_state.selected_page = "Bot Settings"
    if st.sidebar.button(
        "General Upload", width="stretch", key="sidebar_page_general_upload"
    ):
        st.session_state.selected_page = "General Upload"
    if st.sidebar.button(
        "Email Sender", width="stretch", key="sidebar_page_email_sender"
    ):
        st.session_state.selected_page = "Email Sender"
    if st.sidebar.button(
        "Email Sender Upload",
        width="stretch",
        key="sidebar_page_email_sender_upload",
    ):
        st.session_state.selected_page = "Email Sender Upload"
    if st.sidebar.button("Stats", width="stretch", key="sidebar_page_stats"):
        st.session_state.selected_page = "Stats"
    if st.sidebar.button(
        "Database Management",
        width="stretch",
        key="sidebar_page_database_management",
    ):
        st.session_state.selected_page = "Database Management"
    if st.sidebar.button("Scraper", width="stretch", key="sidebar_page_scraper"):
        st.session_state.selected_page = "Scraper"
    if st.sidebar.button(
        "Cache Management",
        width="stretch",
        key="sidebar_page_cache_management",
    ):
        st.session_state.selected_page = "Cache Management"

    st.sidebar.markdown("---")
    st.sidebar.subheader("Manual Sender Bot")
    if st.sidebar.button("SMTP", width="stretch", key="sidebar_page_smtp"):
        st.session_state.selected_page = "SMTP"

    if st.sidebar.button(
        "Family and Hotmailbots",
        width="stretch",
        key="sidebar_page_family_and_hotmailbots",
    ):
        st.session_state.selected_page = "Family and Hotmailbots"
    if st.sidebar.button("Alibaba", width="stretch", key="sidebar_page_alibaba"):
        st.session_state.selected_page = "Alibaba"

    if "manualbot_editor_open" not in st.session_state:
        st.session_state.manualbot_editor_open = False

    if st.sidebar.button(
        "Open Manualbot Content Editor"
        if not st.session_state.manualbot_editor_open
        else "Close Manualbot Content Editor",
        width="stretch",
        key="toggle_manualbot_editor",
    ):
        st.session_state.manualbot_editor_open = (
            not st.session_state.manualbot_editor_open
        )

    st.sidebar.markdown("---")
    st.sidebar.markdown("**Database Configuration**")
    st.sidebar.write(f"**Host:** {get_db_config().get('host', 'localhost')}")
    st.sidebar.write(f"**Database:** {get_db_config().get('database', 'oneapp')}")
    st.sidebar.write(f"**Refreshed:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    if st.session_state.manualbot_editor_open:
        st.title("Manual Sender Content")
        st.markdown("---")

        bot_type = st.radio(
            "Bot type",
            ["manualbot", "smtp"],
            index=0,
            key="manualbot_or_smtp_bot",
            horizontal=True,
        )

        content_option = st.selectbox(
            "Content to replace",
            ["Email subject", "Email text", "Hyperlink text", "Link domain"],
            key="manualbot_content_option",
        )

        country_option = st.selectbox(
            "Country",
            [
                "Netherlands",
                "All",
                "United States",
                "Poland",
                "Sweden",
                "United Kingdom",
            ],
            index=0,
            key="manualbot_content_country",
        )

        table_prefix = "manualbot" if bot_type == "manualbot" else "smtp"

        input_mode = st.radio(
            "Input mode",
            ["Upload file", "Paste content"],
            index=0,
            key="manualbot_content_input_mode",
            horizontal=True,
        )

        upload_file = None
        text_value = ""
        if input_mode == "Upload file":
            upload_file = st.file_uploader(
                "Upload a TXT or CSV file",
                type=["txt", "csv"],
                key="manualbot_content_file",
            )
        else:
            text_value = st.text_area(
                "Paste content here",
                value="",
                key="manualbot_content_text",
                help=(
                    "Enter one value per line. For Link domain, use one domain per line. "
                    "For email subject/text, paste the content to replace."
                ),
                height=200,
            )

        values = parse_uploaded_values(upload_file, text_value)

        if values:
            column_name = {
                "Email subject": "subject",
                "Email text": "text",
                "Hyperlink text": "hyperlink_text",
                "Link domain": "link",
            }[content_option]

            st.subheader(f"Preview: {len(values)} records")
            st.dataframe(pd.DataFrame({column_name: values}).head(10), width="stretch")

            if content_option != "Link domain":
                server_ips = get_email_sender_server_ips()
                if not server_ips:
                    st.warning(
                        "No SERVER_IPS configured in bots/settings.json under email_sender."
                    )
                else:
                    selected_servers = st.multiselect(
                        "Select servers to assign",
                        server_ips,
                        default=server_ips,
                        key="manualbot_selected_servers",
                    )
                    if not selected_servers:
                        st.warning("Select at least one server to distribute content.")
                    else:
                        dist_method = st.radio(
                            "Distribution method",
                            ["Equal", "Manual"],
                            index=0,
                            key="manualbot_distribution_method",
                            horizontal=True,
                        )

                        total_rows = len(values)
                        assigned_counts = []
                        if dist_method == "Equal":
                            base, remainder = divmod(total_rows, len(selected_servers))
                            assigned_counts = [
                                base + (1 if i < remainder else 0)
                                for i in range(len(selected_servers))
                            ]
                            st.write("### Server assignments")
                            st.table(
                                pd.DataFrame(
                                    {
                                        "server_ip": selected_servers,
                                        "assigned_rows": assigned_counts,
                                    }
                                )
                            )
                        else:
                            st.write("### Manual server distribution")
                            assigned_counts = []
                            for server in selected_servers:
                                key = f"manualbot_count_{sanitize_state_key(server)}"
                                count = st.number_input(
                                    f"Rows for {server}",
                                    min_value=0,
                                    max_value=total_rows,
                                    value=0,
                                    step=1,
                                    key=key,
                                )
                                assigned_counts.append(count)

                        total_assigned = sum(assigned_counts)
                    if total_assigned != total_rows:
                        st.warning(
                            f"Total assigned rows ({total_assigned}) must equal uploaded rows ({total_rows})."
                        )

                    if total_assigned == total_rows:
                        if st.button(
                            "Save content with server distribution",
                            key="manualbot_save_content",
                        ):
                            server_assignments = []
                            for server, count in zip(selected_servers, assigned_counts):
                                server_assignments.extend([server] * count)

                            target_table = {
                                "Email subject": f"{table_prefix}_subjects",
                                "Email text": f"{table_prefix}_texts",
                                "Hyperlink text": f"{table_prefix}_hyperlink_text",
                            }[content_option]
                            country_param = (
                                None if country_option == "All" else country_option
                            )
                            success, message = replace_manualbot_content_rows(
                                target_table,
                                column_name,
                                values,
                                country=country_param,
                                server_assignments=server_assignments,
                            )
                            if success:
                                st.success(message)
                            else:
                                st.error(message)
            else:
                target_link_table = "sender_link"
                st.info(
                    f"Link domain upload will generate 1000 subdomains per domain and save all links to the {target_link_table} table."
                )
                if st.button(
                    "Save sender links",
                    key="manualbot_save_links",
                ):
                    success, message = replace_sender_link_from_domain(
                        target_link_table,
                        "\n".join(values),
                        None if country_option == "All" else country_option,
                    )
                    if success:
                        st.success(message)
                    else:
                        st.error(message)
        else:
            st.info("Upload a file or paste content to enable distribution and save.")
    else:
        st.title(st.session_state.selected_page)
        st.markdown("---")

        if st.session_state.selected_page == "Bot Settings":
            bot_settings()
        elif st.session_state.selected_page == "General Upload":
            general_uploader()
        elif st.session_state.selected_page == "Email Sender":
            email_sender_content_uploader()
        elif st.session_state.selected_page == "Email Sender Upload":
            email_sender_uploader()
        elif st.session_state.selected_page == "Stats":
            # pass
            stats_page()
        elif st.session_state.selected_page == "Database Management":
            database_management()
        elif st.session_state.selected_page == "Scraper":
            scraper_management()
        elif st.session_state.selected_page == "Cache Management":
            cache_management()
        elif st.session_state.selected_page == "SMTP":
            st.title("SMTP")

            st.markdown("---")
            mapping = {
                "batch_1": 1,
                "batch_2": 2,
                "batch_3": 3,
                "batch_4": 4,
                "batch_5": 5,
                "batch_6": 6,
            }
            all_batch_options = [
                "batch_1",
                "batch_2",
                "batch_3",
                "batch_4",
                "batch_5",
                "batch_6",
            ]

            used_batches = get_today_used_run_bots_batches()

            # available_options = [
            #     opt for opt in all_batch_options if mapping.get(opt) not in used_batches
            # ]

            available_options = [opt for opt in all_batch_options]

            if used_batches:
                used_labels = [f"batch_{num}" for num in sorted(used_batches)]
                st.info(
                    "The following batch(es) were already used today and are not available: "
                    + ", ".join(used_labels)
                )

            if not available_options:
                available_options = ["No batch available (all used today)"]

            batch_option = st.selectbox("Batch number:", available_options, index=0)
            run_disabled = batch_option not in mapping
            if run_disabled:
                st.warning(
                    "No available batch can be selected because all batch numbers were used today."
                )

            col1, col2, col3 = st.columns([2, 1, 1])
            with col1:
                if st.button("Run SMTP", key="run_smtp_button", disabled=run_disabled):
                    batch_num = mapping.get(batch_option, None)
                    with st.spinner("Writing manual sender action..."):
                        success, message = insert_manual_sender_action(
                            batch_number=batch_num
                        )
                        if success:
                            st.success(message)
                        else:
                            st.error(message)
            with col2:
                # pass
                if st.button("Shutdown", key="shutdown_smtp_button"):
                    with st.spinner("Writing shutdown action..."):
                        success, message = insert_manual_shutdown_action()
                        if success:
                            st.success(message)
                        else:
                            st.error(message)
            with col3:
                if st.button("Update servers", key="update_smtp_button"):
                    with st.spinner("Writing update action..."):
                        success, message = insert_manual_update_action()
                        if success:
                            st.success(message)
                        else:
                            st.error(message)
            st.markdown("---")

            st.markdown("### Scheduler for SMTP")
            st.markdown("Current Poland Time:")
            st.components.v1.html(
                """
                <div id="poland-clock" style="font-size: 1.1rem; font-weight: 600; color: white; margin-bottom: 0.5rem;"></div>
                <script>
                    function pad(value) {
                        return value.toString().padStart(2, '0');
                    }
                    function updateClock() {
                        const now = new Date();
                        const options = {
                            timeZone: 'Europe/Warsaw',
                            year: 'numeric',
                            month: '2-digit',
                            day: '2-digit',
                            hour: '2-digit',
                            minute: '2-digit',
                            second: '2-digit',
                            hour12: false,
                        };
                        const formatter = new Intl.DateTimeFormat('sv-SE', options);
                        const parts = formatter.formatToParts(now);
                        const values = {};
                        for (const part of parts) {
                            if (part.type !== 'literal') {
                                values[part.type] = part.value;
                            }
                        }
                        const output = `${values.year}-${values.month}-${values.day} ${values.hour}:${values.minute}:${values.second}`;
                        const el = document.getElementById('poland-clock');
                        if (el) {
                            el.textContent = output;
                        }
                    }
                    updateClock();
                    setInterval(updateClock, 1000);
                </script>
                """,
                height=80,
            )

            hydrate_scheduler_state_from_db()

            pending_autofill = st.session_state.pop("scheduler_autofill_pending", None)
            if pending_autofill:
                updates = apply_scheduler_autofill(
                    pending_autofill["start_batch_name"],
                    pending_autofill["first_date"],
                    pending_autofill["first_time"],
                    refresh=pending_autofill.get("refresh", False),
                )
                for batch_name, batch_values in updates.items():
                    st.session_state[f"scheduler_date_{batch_name}"] = batch_values[
                        "date"
                    ]
                    st.session_state[f"scheduler_time_{batch_name}"] = batch_values[
                        "time"
                    ]

            scheduler_header = st.columns([1.5, 2, 2])
            with scheduler_header[0]:
                st.markdown("**Batch**")
            with scheduler_header[1]:
                st.markdown("**Date**")
            with scheduler_header[2]:
                st.markdown("**Time**")

            for batch_name in BATCHES:
                col_batch, col_date, col_time = st.columns([1.5, 2, 2])
                with col_batch:
                    st.markdown(f"**{batch_name}**")
                with col_date:
                    current_date = st.session_state.get(
                        f"scheduler_date_{batch_name}", get_now_poland().date()
                    )
                    st.date_input(
                        f"{batch_name} date",
                        key=f"scheduler_date_{batch_name}",
                        label_visibility="collapsed",
                        value=current_date,
                        on_change=lambda batch_name=batch_name: (
                            handle_scheduler_batch_change(batch_name)
                        ),
                    )
                with col_time:
                    current_time = st.session_state.get(
                        f"scheduler_time_{batch_name}",
                        get_now_poland().strftime("%H:%M"),
                    )
                    time_value = st.text_input(
                        f"{batch_name} time",
                        key=f"scheduler_time_{batch_name}",
                        label_visibility="collapsed",
                        value=serialize_scheduler_time(current_time),
                        help="Enter time in HH:MM format",
                        on_change=lambda batch_name=batch_name: (
                            handle_scheduler_batch_change(batch_name)
                        ),
                    )
                    if parse_scheduler_time(time_value) is None and time_value:
                        st.caption("Use HH:MM format")

            col_autofill, col_save = st.columns([1, 2])
            with col_autofill:
                if st.button("Refresh Autofill", key="refresh_scheduler_autofill"):
                    refresh_scheduler_autofill_button()
            with col_save:
                if st.button("Save Schedule", key="save_smtp_schedule"):
                    batch_values = []
                    for batch_name in BATCHES:
                        date_value = st.session_state.get(
                            f"scheduler_date_{batch_name}"
                        )
                        time_value = st.session_state.get(
                            f"scheduler_time_{batch_name}"
                        )
                        batch_values.append((batch_name, date_value, time_value))
                    success, message = save_smtp_scheduler_schedule(batch_values)
                    if success:
                        st.success(message)
                    else:
                        st.error(message)

            st.markdown("---")
            st.subheader("Current Schedule")
            schedule_rows = get_smtp_scheduler_display_rows()
            if not schedule_rows:
                st.info("No SMTP batches are scheduled yet.")
            else:
                st.dataframe(
                    pd.DataFrame(schedule_rows),
                    use_container_width=True,
                    hide_index=True,
                )

            st.markdown("---")

            st.subheader("Server Uptime Status")
            col_refresh, _ = st.columns([1, 4])
            with col_refresh:
                if st.button("Refresh", key="refresh_server_uptime_status"):
                    st.session_state["server_uptime_status_refresh"] = True
                    st.rerun()

            if st.session_state.get("server_uptime_status_refresh"):
                st.session_state["server_uptime_status_refresh"] = False

            uptime_df = get_server_uptime_status_df()
            if uptime_df.empty:
                st.info("No server uptime data available yet.")
            else:
                display_df = uptime_df.copy()
                display_df["status"] = display_df["status"].map(
                    {
                        "good": "🟢 good",
                        "mid": "🟡 mid",
                        "offline": "🔴 offline",
                    }
                )
                st.dataframe(display_df, use_container_width=True, hide_index=True)

            st.markdown("---")
            if st.button("Refresh", key="refresh_family_hotmail_uptime_status"):
                st.session_state["family_hotmail_uptime_status_refresh"] = True
                st.rerun()

            st.subheader("SMTP Server Stats")
            stats_df = get_smtp_server_stats_df()
            if stats_df.empty:
                st.info("No SMTP server stats available yet.")
            else:
                st.dataframe(stats_df, use_container_width=True, hide_index=True)

        elif st.session_state.selected_page == "Family and Hotmailbots":
            st.title("Family and Hotmailbots")
            st.markdown("---")

            col_refresh, _ = st.columns([1, 4])
            with col_refresh:
                if st.button("Refresh", key="refresh_family_hotmail_uptime_status"):
                    st.session_state["family_hotmail_uptime_status_refresh"] = True
                    st.rerun()

            if st.session_state.get("family_hotmail_uptime_status_refresh"):
                st.session_state["family_hotmail_uptime_status_refresh"] = False

            uptime_df = get_family_hotmail_uptime_status_df()
            if uptime_df.empty:
                st.info("No family/hotmail server uptime data available yet.")
            else:
                st.markdown("### Server Status & Bulk Actions")

                # Initialize session state for preset
                if "fhm_preset_ip" not in st.session_state:
                    st.session_state.fhm_preset_ip = ""
                if "fhm_preset_action" not in st.session_state:
                    st.session_state.fhm_preset_action = "—"
                if "fhm_preset_country" not in st.session_state:
                    st.session_state.fhm_preset_country = "—"
                if "fhm_last_action_success" not in st.session_state:
                    st.session_state.fhm_last_action_success = False
                if "fhm_last_action_message" not in st.session_state:
                    st.session_state.fhm_last_action_message = ""
                if "fhm_last_action_count" not in st.session_state:
                    st.session_state.fhm_last_action_count = 0

                # Header row with the checkbox column on the far left
                hcol1, hcol2, hcol3, hcol4, hcol5, hcol6, hcol7, hcol8 = st.columns(
                    [0.7, 0.8, 1.8, 1.2, 1.8, 1.8, 1.2, 1.8]
                )
                with hcol1:
                    st.markdown("**P**")
                with hcol2:
                    st.markdown("**#**")
                with hcol3:
                    st.markdown("**IP**")
                with hcol4:
                    st.markdown("**Status**")
                with hcol5:
                    st.markdown("**Current**")
                with hcol6:
                    st.markdown("**Action**")
                with hcol7:
                    st.markdown("**Country**")
                with hcol8:
                    st.markdown("**Updated**")

                st.divider()

                # PRESET CONFIGURATION ROW
                st.markdown("**PRESET Configuration**")
                pcol1, pcol2, pcol3, pcol4, pcol5, pcol6, pcol7, pcol8 = st.columns(
                    [0.7, 0.8, 1.8, 1.2, 1.8, 1.8, 1.2, 1.8]
                )

                with pcol1:
                    select_all_checked = st.checkbox(
                        "Select All",
                        key="fhm_select_all",
                        label_visibility="collapsed",
                    )
                    all_rows_selected = all(
                        st.session_state.get(f"fhm_preset_check_{idx}", False)
                        for idx in range(len(uptime_df))
                    )
                    if select_all_checked:
                        for idx in range(len(uptime_df)):
                            st.session_state[f"fhm_preset_check_{idx}"] = True
                    elif all_rows_selected:
                        for idx in range(len(uptime_df)):
                            st.session_state[f"fhm_preset_check_{idx}"] = False

                with pcol2:
                    st.write("—")
                with pcol3:
                    preset_ip = st.text_input(
                        "Preset IP (optional)",
                        value=st.session_state.fhm_preset_ip,
                        key="fhm_preset_ip_input",
                        label_visibility="collapsed",
                        placeholder="Leave empty for all",
                    )
                    st.session_state.fhm_preset_ip = preset_ip
                with pcol4:
                    st.write("—")
                with pcol5:
                    st.write("—")
                with pcol6:
                    preset_action = st.selectbox(
                        "Preset Action",
                        [
                            "—",
                            "pause",
                            "resume",
                            "shutdown",
                            "restart",
                            "run familybot",
                            "run hotmailbot",
                            "run family extractor",
                            "run alibaba",
                            "update",
                            "run hotmailbot new app",
                            "run resetupbot",
                            "run resetupbot2",
                            "run webde",
                        ],
                        key="fhm_preset_action_sel",
                        label_visibility="collapsed",
                    )
                    st.session_state.fhm_preset_action = preset_action
                with pcol7:
                    if preset_action not in {
                        "—",
                        "pause",
                        "resume",
                        "shutdown",
                        "restart",
                        "run family extractor",
                        "run alibaba",
                        "update",
                        "run resetupbot",
                        "run resetupbot2",
                        "run webde",
                    }:
                        preset_country = st.selectbox(
                            "Preset Country",
                            ["—", "poland", "poland2", "sweden", "italy", "Cyprus"],
                            key="fhm_preset_country_sel",
                            label_visibility="collapsed",
                        )
                        st.session_state.fhm_preset_country = preset_country
                    else:
                        st.write("—")
                with pcol8:
                    st.write("—")

                st.divider()

                # DATA ROWS with independent checkboxes on the far left
                for idx, row in uptime_df.iterrows():
                    col1, col2, col3, col4, col5, col6, col7, col8 = st.columns(
                        [0.7, 0.8, 1.8, 1.2, 1.8, 1.8, 1.2, 1.8]
                    )

                    with col1:
                        st.checkbox(
                            " ",
                            key=f"fhm_preset_check_{idx}",
                            label_visibility="collapsed",
                        )

                    with col2:
                        st.write(str(row["server_number"]))
                    with col3:
                        st.write(f"{row['server_type']} - {row['server_ip']}")
                    with col4:
                        status_icon = {
                            "online": "🟢",
                            "mid": "🟡",
                            "offline": "🔴",
                        }.get(row["status"], "—")
                        st.write(f"{status_icon} {row['status']}")
                    with col5:
                        st.write(str(row["current_action"] or "—"))

                    # Show action/country only if Preset is checked
                    preset_checked = st.session_state.get(
                        f"fhm_preset_check_{idx}", False
                    )

                    with col6:
                        if preset_checked:
                            st.write(
                                st.session_state.fhm_preset_action
                                if st.session_state.fhm_preset_action != "—"
                                else "—"
                            )
                        else:
                            st.write("—")
                    with col7:
                        if (
                            preset_checked
                            and st.session_state.fhm_preset_action != "—"
                            and st.session_state.fhm_preset_action
                            not in {
                                "pause",
                                "resume",
                                "shutdown",
                                "restart",
                                "run family extractor",
                                "run alibaba",
                                "update",
                                "run resetupbot",
                                "run resetupbot2",
                                "run webde",
                            }
                        ):
                            st.write(
                                st.session_state.fhm_preset_country
                                if st.session_state.fhm_preset_country != "—"
                                else "—"
                            )
                        else:
                            st.write("—")
                    with col8:
                        st.write(str(row["last_update_time_utc"] or "—"))

                st.divider()

                # Bulk send button
                if st.button(
                    "🚀 Send to Selected Servers",
                    use_container_width=True,
                    key="fhm_bulk_send",
                ):
                    if st.session_state.fhm_preset_action == "—":
                        st.error("Please select an action in the PRESET row.")
                    else:
                        # Collect rows with Preset checked
                        preset_rows = []
                        for idx, row in uptime_df.iterrows():
                            preset_key = f"fhm_preset_check_{idx}"
                            if st.session_state.get(preset_key, False):
                                preset_rows.append(row)

                        if not preset_rows:
                            st.error(
                                "Please select at least one server using the Preset column (P)."
                            )
                        else:
                            # Build actions
                            action_value = st.session_state.fhm_preset_action
                            country_value = None

                            if (
                                action_value
                                not in {
                                    "pause",
                                    "resume",
                                    "shutdown",
                                    "restart",
                                    "run family extractor",
                                    "update",
                                    "run resetupbot",
                                    "run resetupbot2",
                                    "run webde",
                                }
                                and st.session_state.fhm_preset_country != "—"
                            ):
                                country_value = st.session_state.fhm_preset_country

                            actions_to_insert = []
                            for row in preset_rows:
                                server_ip = row["server_ip"]

                                # Format action
                                if action_value == "shutdown":
                                    formatted_action = f"shutdown"
                                elif action_value == "restart":
                                    formatted_action = "restart"
                                elif action_value == "pause":
                                    formatted_action = "pause"
                                elif action_value == "resume":
                                    formatted_action = "resume"
                                elif action_value == "update":
                                    formatted_action = "update"
                                elif action_value == "run familybot":
                                    formatted_action = f"run_familybot"
                                elif action_value == "run hotmailbot":
                                    formatted_action = f"run_hotmailbot"
                                elif action_value == "run family extractor":
                                    formatted_action = "run_familyextractor"
                                elif action_value == "run alibaba":
                                    formatted_action = "run_alibaba"
                                elif action_value == "run hotmailbot new app":
                                    formatted_action = "run_hotmailbot_new_app"
                                elif action_value == "run resetupbot":
                                    formatted_action = "run_resetupbot"
                                elif action_value == "run resetupbot2":
                                    formatted_action = "run_resetupbot2"
                                elif action_value == "run webde":
                                    formatted_action = "run_webde"
                                else:
                                    continue

                                # Format action
                                # if action_value == "shutdown":
                                #     formatted_action = f"shutdown:{server_ip}"
                                # elif action_value == "run familybot":
                                #     formatted_action = f"run_familybot:{server_ip}"
                                # elif action_value == "run hotmailbot":
                                #     formatted_action = f"run_hotmailbot:{server_ip}"
                                # else:
                                #     continue

                                actions_to_insert.append(
                                    {
                                        "server_ip": server_ip,
                                        "action": formatted_action,
                                        "country": country_value,
                                    }
                                )

                            # Bulk insert with spinner
                            with st.spinner("📤 Sending signal to selected servers..."):
                                success, message = bulk_insert_family_hotmail_actions(
                                    actions_to_insert
                                )

                            if success:
                                st.session_state.fhm_last_action_success = True
                                signal_name = actions_to_insert[0]["action"]
                                st.session_state.fhm_last_action_message = (
                                    f"Send {signal_name} signal to {len(actions_to_insert)} "
                                    "servers successfully."
                                )
                                st.session_state.fhm_last_action_count = len(
                                    actions_to_insert
                                )
                                st.session_state[
                                    "family_hotmail_uptime_status_refresh"
                                ] = True
                                st.rerun()
                            else:
                                st.error(f"❌ Failed: {message}")

                st.divider()

                # Display persistent success message if available (below the button)
                if st.session_state.fhm_last_action_success:
                    st.success(st.session_state.fhm_last_action_message)
                    # st.info(
                    #     f"📡 Dispatched to {st.session_state.fhm_last_action_count} server(s). Bots will receive and process shortly."
                    # )
                    st.session_state.fhm_last_action_success = False

        elif st.session_state.selected_page == "Alibaba":
            st.title("Alibaba")
            if st.button("Refresh", key="refresh_alibaba_companies"):
                st.rerun()
            st.markdown("---")
            st.subheader("Server Uptime Status")
            server_status_df = get_alibaba_server_status_df()
            if server_status_df.empty:
                st.info("No Alibaba server status has been reported yet.")
            else:

                def color_server_status(column):
                    colors = {
                        "Good": "background-color: #166534; color: #f0fdf4; font-weight: 700;",
                        "Mid": "background-color: #a16207; color: #fefce8; font-weight: 700;",
                        "Offline": "background-color: #b91c1c; color: #fef2f2; font-weight: 700;",
                    }
                    return [colors.get(value, "") for value in column]

                st.dataframe(
                    server_status_df.style.apply(
                        color_server_status,
                        subset=["Server Status"],
                        axis=0,
                    ),
                    width="stretch",
                    hide_index=True,
                )

            st.divider()
            ####################################
            st.subheader("Available scrapped data")
            available_scraped_df = get_alibaba_available_scraped_data_df()
            total_available_companies = len(available_scraped_df)
            total_available_items = (
                int(available_scraped_df["Items Scraped"].sum())
                if not available_scraped_df.empty
                else 0
            )
            total_available_items_in_db = (
                int(available_scraped_df["Total Items"].sum())
                if not available_scraped_df.empty
                else 0
            )

            summary_columns = st.columns(3)
            with summary_columns[0]:
                st.metric("Total companies", total_available_companies)
            with summary_columns[1]:
                st.metric("Total items scraped", total_available_items)
            with summary_columns[2]:
                st.metric("Total items", total_available_items_in_db)

            if not available_scraped_df.empty:
                if st.button(
                    "Prepare available scraped data ZIP",
                    key="prepare_alibaba_available_scraped_data",
                ):
                    progress_bar = st.progress(0)
                    progress_status = st.empty()

                    def update_zip_progress(processed_items, total_items):
                        progress = processed_items / total_items if total_items else 1.0
                        progress_bar.progress(min(progress, 1.0))
                        progress_status.info(
                            f"Preparing scraped data: {processed_items:,} / "
                            f"{total_items:,} items"
                        )

                    with st.spinner("Loading scraped data and creating ZIP..."):
                        available_zip_data, available_zip_name = (
                            build_alibaba_available_scraped_data_zip(
                                available_scraped_df["Company URL"].tolist(),
                                progress_callback=update_zip_progress,
                            )
                        )
                    if available_zip_data is not None:
                        st.session_state.alibaba_available_zip_data = available_zip_data
                        st.session_state.alibaba_available_zip_name = available_zip_name
                        progress_bar.progress(1.0)
                        progress_status.success("Scraped data ZIP is ready.")
                    else:
                        st.session_state.pop("alibaba_available_zip_data", None)
                        st.session_state.pop("alibaba_available_zip_name", None)
                        progress_status.error(available_zip_name)

                available_zip_data = st.session_state.get("alibaba_available_zip_data")
                available_zip_name = st.session_state.get(
                    "alibaba_available_zip_name", "available_scraped_data.zip"
                )
                if available_zip_data is not None:
                    available_company_urls = available_scraped_df[
                        "Company URL"
                    ].tolist()
                    st.download_button(
                        "Download available scraped data",
                        data=available_zip_data,
                        file_name=available_zip_name,
                        mime="application/zip",
                        key="download_alibaba_available_scraped_data",
                        on_click=mark_alibaba_companies_downloaded,
                        args=(available_company_urls,),
                    )

                display_scraped_df = available_scraped_df.sort_values(
                    by="Completion Percentage", ascending=False, kind="mergesort"
                )[["Company Name", "Company URL", "Scraped"]].rename(
                    columns={
                        "Company Name": "Company name",
                        "Company URL": "Company url",
                        "Scraped": "Total items scraped/total items (percentage)",
                    }
                )
                st.dataframe(
                    display_scraped_df,
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.info("No companies meet the 95% scraped-data completion criterion.")

            st.divider()
            st.subheader("Currently scraping data")
            currently_scraping_df = get_alibaba_currently_scraping_data_df()
            total_scraping_companies = len(currently_scraping_df)
            total_scraping_items = (
                int(currently_scraping_df["Total Items"].sum())
                if not currently_scraping_df.empty
                else 0
            )
            total_scraped_items = (
                int(currently_scraping_df["Items Scraped"].sum())
                if not currently_scraping_df.empty
                else 0
            )
            scraping_download_percentage = (
                total_scraped_items / total_scraping_items * 100
                if total_scraping_items
                else 0
            )

            scraping_summary_columns = st.columns(4)
            with scraping_summary_columns[0]:
                st.metric("Total companies", total_scraping_companies)
            with scraping_summary_columns[1]:
                st.metric("Total items", total_scraping_items)
            with scraping_summary_columns[2]:
                st.metric("Total scraped items", total_scraped_items)
            with scraping_summary_columns[3]:
                st.metric(
                    "Download percentage",
                    f"{scraping_download_percentage:.1f}%",
                )

            if currently_scraping_df.empty:
                st.info("No remaining companies are currently being scraped.")
            else:
                display_scraping_df = (
                    currently_scraping_df.assign(
                        _has_scraped_items=currently_scraping_df["Items Scraped"] > 0
                    )
                    .sort_values(
                        by=["_has_scraped_items", "Download Percentage"],
                        ascending=[False, False],
                        kind="mergesort",
                    )[["Company Name", "Company URL", "Scraped"]]
                    .rename(
                        columns={
                            "Company Name": "Company name",
                            "Company URL": "Company url",
                            "Scraped": "Total items scraped/total items (percentage)",
                        }
                    )
                )
                st.dataframe(
                    display_scraping_df,
                    width="stretch",
                    hide_index=True,
                )

            st.divider()
            st.subheader("Downloaded data")
            downloaded_company_urls = get_alibaba_downloaded_company_urls()
            if downloaded_company_urls:
                if st.button(
                    "Prepare downloaded data ZIP",
                    key="prepare_alibaba_downloaded_data",
                ):
                    progress_bar = st.progress(0)
                    progress_status = st.empty()

                    def update_downloaded_zip_progress(processed_items, total_items):
                        progress = processed_items / total_items if total_items else 1.0
                        progress_bar.progress(min(progress, 1.0))
                        progress_status.info(
                            f"Preparing downloaded data: {processed_items:,} / "
                            f"{total_items:,} items"
                        )

                    with st.spinner("Loading downloaded data and creating ZIP..."):
                        downloaded_zip_data, downloaded_zip_name = (
                            build_alibaba_available_scraped_data_zip(
                                downloaded_company_urls,
                                progress_callback=update_downloaded_zip_progress,
                            )
                        )
                    if downloaded_zip_data is not None:
                        st.session_state.alibaba_downloaded_zip_data = (
                            downloaded_zip_data
                        )
                        st.session_state.alibaba_downloaded_zip_name = (
                            "downloaded_scraped_data.zip"
                        )
                        progress_bar.progress(1.0)
                        progress_status.success("Downloaded data ZIP is ready.")
                    else:
                        st.session_state.pop("alibaba_downloaded_zip_data", None)
                        st.session_state.pop("alibaba_downloaded_zip_name", None)
                        progress_status.error(downloaded_zip_name)

                downloaded_zip_data = st.session_state.get(
                    "alibaba_downloaded_zip_data"
                )
                downloaded_zip_name = st.session_state.get(
                    "alibaba_downloaded_zip_name", "available_scraped_data.zip"
                )
                if downloaded_zip_data is not None:
                    st.download_button(
                        "Download downloaded data",
                        data=downloaded_zip_data,
                        file_name=downloaded_zip_name,
                        mime="application/zip",
                        key="download_alibaba_downloaded_data",
                    )
            else:
                st.info("No downloaded companies are available.")

            ####################################

            st.divider()
            st.subheader("Upload company URLs")
            company_urls = st.text_area(
                "Alibaba links (one per line or comma-separated)",
                height=220,
                placeholder="Paste one Alibaba company URL per line",
                key="alibaba_company_urls",
            )

            if st.button("Add Alibaba Links", key="save_alibaba_links"):
                success, message = save_alibaba_company_urls(company_urls)
                if success:
                    st.success(message)
                else:
                    st.error(message)

            st.divider()


if __name__ == "__main__":
    main()
