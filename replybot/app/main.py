import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from threading import RLock
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware


APP_DIR = Path(__file__).resolve().parent
REPLYBOT_DIR = APP_DIR.parent
load_dotenv(REPLYBOT_DIR / ".env")


def _database_settings() -> dict[str, Any]:
    settings_path = REPLYBOT_DIR.parent / "bots" / "settings.json"
    try:
        with settings_path.open("r", encoding="utf-8") as settings_file:
            app_settings = json.load(settings_file).get("app", {})
    except (OSError, json.JSONDecodeError):
        app_settings = {}

    return {
        "host": os.environ.get(
            "REPLYBOT_DB_HOST", app_settings.get("DB_HOST", "localhost")
        ),
        "user": os.environ.get("REPLYBOT_DB_USER", app_settings.get("DB_USER", "root")),
        "password": os.environ.get(
            "REPLYBOT_DB_PASSWORD", app_settings.get("DB_PASSWORD", "")
        ),
        "database": os.environ.get("REPLYBOT_DB_NAME", "replybot"),
        "port": int(os.environ.get("REPLYBOT_DB_PORT", "3306")),
        "charset": "utf8mb4",
        "use_unicode": True,
    }


def _load_database_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        import mysql.connector
    except ImportError as exc:
        raise RuntimeError(
            "Install the packages in app/requirements.txt to connect to MySQL."
        ) from exc

    connection = mysql.connector.connect(**_database_settings())
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT acc_id, email FROM sender_accounts ORDER BY acc_id")
        accounts = cursor.fetchall()
        cursor.execute(
            "SELECT email_id, microsoft_email_id, date_time, to_, from_, text "
            "FROM chat_data ORDER BY date_time ASC, email_id ASC"
        )
        messages = cursor.fetchall()
        return accounts, messages
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def _isoformat(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value) if value is not None else None


def _build_snapshot(
    account_rows: list[dict[str, Any]], message_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    accounts: dict[str, dict[str, Any]] = {}
    for row in account_rows:
        email = str(row.get("email") or "").strip()
        key = email.casefold()
        if email and key not in accounts:
            accounts[key] = {"email": email, "chats": {}}

    for row in message_rows:
        sender = str(row.get("from_") or "").strip()
        recipient = str(row.get("to_") or "").strip()
        sender_key = sender.casefold()
        recipient_key = recipient.casefold()

        for account_key, account in accounts.items():
            if sender_key == account_key:
                client_email, outgoing = recipient, True
            elif recipient_key == account_key:
                client_email, outgoing = sender, False
            else:
                continue

            client_key = client_email.casefold()
            if not client_email or client_key == account_key:
                continue

            chats = account["chats"]
            chat = chats.setdefault(
                client_key,
                {"id": client_email, "client_email": client_email, "messages": []},
            )
            email_id = row.get("email_id")
            if any(message["email_id"] == email_id for message in chat["messages"]):
                continue
            chat["messages"].append(
                {
                    "email_id": email_id,
                    "microsoft_email_id": row.get("microsoft_email_id"),
                    "date_time": _isoformat(row.get("date_time")),
                    "from": sender,
                    "to": recipient,
                    "text": row.get("text") or "",
                    "outgoing": outgoing,
                }
            )

    for account in accounts.values():
        account["chats"] = sorted(
            account["chats"].values(),
            key=lambda chat: (
                chat["messages"][-1]["date_time"] or "",
                chat["client_email"].casefold(),
            ),
            reverse=True,
        )
        for chat in account["chats"]:
            chat["message_count"] = len(chat["messages"])
            chat["last_message_at"] = chat["messages"][-1]["date_time"]
            chat["preview"] = chat["messages"][-1]["text"]

    return {
        "accounts": sorted(
            accounts.values(), key=lambda account: account["email"].casefold()
        ),
        "loaded_at": datetime.now().astimezone().isoformat(),
    }


class ChatStore:
    def __init__(self) -> None:
        self._lock = RLock()
        self._snapshot: dict[str, Any] = {"accounts": [], "loaded_at": None}
        self._error: str | None = None

    def refresh(self) -> dict[str, Any]:
        accounts, messages = _load_database_rows()
        snapshot = _build_snapshot(accounts, messages)
        with self._lock:
            self._snapshot = snapshot
            self._error = None
            return self.metadata()

    def metadata(self) -> dict[str, Any]:
        with self._lock:
            return {
                "loaded_at": self._snapshot["loaded_at"],
                "account_count": len(self._snapshot["accounts"]),
                "chat_count": sum(
                    len(account["chats"]) for account in self._snapshot["accounts"]
                ),
                "error": self._error,
            }

    def record_error(self, error: Exception) -> None:
        with self._lock:
            self._error = str(error)

    def accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            summaries = []
            for account in self._snapshot["accounts"]:
                chats = account["chats"]
                summaries.append(
                    {
                        "email": account["email"],
                        "chat_count": len(chats),
                        "latest_chat_at": max(
                            (
                                chat["last_message_at"]
                                for chat in chats
                                if chat["last_message_at"]
                            ),
                            default=None,
                        ),
                        "message_count": sum(chat["message_count"] for chat in chats),
                    }
                )
            return summaries

    def chats(self, account_email: str) -> list[dict[str, Any]]:
        account = self._find_account(account_email)
        return [
            {key: value for key, value in chat.items() if key != "messages"}
            for chat in account["chats"]
        ]

    def chat(self, account_email: str, client_email: str) -> dict[str, Any]:
        account = self._find_account(account_email)
        for chat in account["chats"]:
            if chat["client_email"].casefold() == client_email.casefold():
                return chat
        raise HTTPException(status_code=404, detail="Chat not found")

    def _find_account(self, email: str) -> dict[str, Any]:
        key = email.casefold()
        with self._lock:
            for account in self._snapshot["accounts"]:
                if account["email"].casefold() == key:
                    return account
        raise HTTPException(status_code=404, detail="Sender account not found")


store = ChatStore()


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        store.refresh()
    except Exception as exc:
        store.record_error(exc)
    yield


app = FastAPI(title="Replybot Chat Review API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return store.metadata()


@app.get("/api/accounts")
def get_accounts() -> dict[str, Any]:
    metadata = store.metadata()
    if metadata["error"] and metadata["loaded_at"] is None:
        raise HTTPException(status_code=503, detail=metadata["error"])
    return {"accounts": store.accounts(), **metadata}


@app.get("/api/chats")
def get_chats(account: str = Query(min_length=1)) -> dict[str, Any]:
    return {"chats": store.chats(account)}


@app.get("/api/chat")
def get_chat(
    account: str = Query(min_length=1), client: str = Query(min_length=1)
) -> dict[str, Any]:
    return store.chat(account, client)


@app.post("/api/refresh")
def refresh_chats() -> dict[str, Any]:
    try:
        return store.refresh()
    except Exception as exc:
        store.record_error(exc)
        raise HTTPException(
            status_code=503, detail=f"Could not refresh chats: {exc}"
        ) from exc
