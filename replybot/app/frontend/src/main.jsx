import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  AlertCircle,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Check,
  ChevronDown,
  Inbox,
  LoaderCircle,
  Mail,
  MessageSquareText,
  Moon,
  RefreshCw,
  Search,
  Sun,
} from "lucide-react";
import "./styles.css";

const API_BASE = import.meta.env.VITE_API_BASE || "";

async function api(path, options) {
  const response = await fetch(`${API_BASE}${path}`, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "The API request failed.");
  return data;
}

function formatDate(value, timeOnly = false) {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const today = new Date();
  if (timeOnly || date.toDateString() === today.toDateString()) {
    return new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
    }).format(date);
  }
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    year: date.getFullYear() === today.getFullYear() ? undefined : "numeric",
  }).format(date);
}

function initials(email = "") {
  return (
    email
      .split("@")[0]
      .split(/[._-]/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0])
      .join("")
      .toUpperCase() || "•"
  );
}

function sortEntries(
  items,
  criterion,
  direction,
  nameField,
  dateField,
  countField,
) {
  const directionMultiplier = direction === "asc" ? 1 : -1;
  return [...items].sort((left, right) => {
    let comparison;
    if (criterion === "name") {
      comparison = String(left[nameField]).localeCompare(
        String(right[nameField]),
        undefined,
        { sensitivity: "base" },
      );
    } else if (criterion === "newest") {
      const leftDate = Date.parse(left[dateField] || "") || 0;
      const rightDate = Date.parse(right[dateField] || "") || 0;
      comparison = leftDate - rightDate;
    } else if (criterion === "conversations") {
      comparison = Number(left.chat_count || 0) - Number(right.chat_count || 0);
    } else {
      comparison =
        Number(left[countField] || 0) - Number(right[countField] || 0);
    }
    return comparison * directionMultiplier;
  });
}

function getSavedTheme() {
  try {
    return window.localStorage.getItem("replybot-theme") === "dark"
      ? "dark"
      : "light";
  } catch {
    return "light";
  }
}

function App() {
  const [theme, setTheme] = useState(getSavedTheme);
  const [accounts, setAccounts] = useState([]);
  const [selectedAccount, setSelectedAccount] = useState("");
  const [chats, setChats] = useState([]);
  const [selectedClient, setSelectedClient] = useState("");
  const [messages, setMessages] = useState([]);
  const [accountSearch, setAccountSearch] = useState("");
  const [chatSearch, setChatSearch] = useState("");
  const [accountSort, setAccountSort] = useState("name");
  const [accountSortDirection, setAccountSortDirection] = useState("asc");
  const [chatSort, setChatSort] = useState("newest");
  const [chatSortDirection, setChatSortDirection] = useState("desc");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [loadedAt, setLoadedAt] = useState(null);
  const [snapshotVersion, setSnapshotVersion] = useState(0);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem("replybot-theme", theme);
    } catch {
      // Theme still works for this session when storage is unavailable.
    }
  }, [theme]);

  async function loadAccounts(preferredAccount) {
    const data = await api("/api/accounts");
    setAccounts(data.accounts);
    setLoadedAt(data.loaded_at);
    const nextAccount = data.accounts.some(
      (item) => item.email === preferredAccount,
    )
      ? preferredAccount
      : data.accounts.find((item) => item.chat_count > 0)?.email ||
        data.accounts[0]?.email ||
        "";
    setSelectedAccount(nextAccount);
    return nextAccount;
  }

  useEffect(() => {
    let active = true;
    api("/api/accounts")
      .then((data) => {
        if (!active) return;
        setAccounts(data.accounts);
        setLoadedAt(data.loaded_at);
        setSelectedAccount(
          data.accounts.find((item) => item.chat_count > 0)?.email ||
            data.accounts[0]?.email ||
            "",
        );
      })
      .catch((cause) => active && setError(cause.message))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!selectedAccount) {
      setChats([]);
      setSelectedClient("");
      return;
    }
    let active = true;
    setChats([]);
    setSelectedClient("");
    setMessages([]);
    api(`/api/chats?account=${encodeURIComponent(selectedAccount)}`)
      .then((data) => {
        if (!active) return;
        setChats(data.chats);
        setSelectedClient(data.chats[0]?.client_email || "");
      })
      .catch((cause) => active && setError(cause.message));
    return () => {
      active = false;
    };
  }, [selectedAccount, snapshotVersion]);

  useEffect(() => {
    if (!selectedAccount || !selectedClient) {
      setMessages([]);
      return;
    }
    let active = true;
    setMessages([]);
    api(
      `/api/chat?account=${encodeURIComponent(selectedAccount)}&client=${encodeURIComponent(selectedClient)}`,
    )
      .then((data) => active && setMessages(data.messages))
      .catch((cause) => active && setError(cause.message));
    return () => {
      active = false;
    };
  }, [selectedAccount, selectedClient, snapshotVersion]);

  async function refresh() {
    setRefreshing(true);
    setError("");
    try {
      const metadata = await api("/api/refresh", { method: "POST" });
      setLoadedAt(metadata.loaded_at);
      await loadAccounts(selectedAccount);
      setSnapshotVersion((version) => version + 1);
    } catch (cause) {
      setError(cause.message);
    } finally {
      setRefreshing(false);
    }
  }

  const filteredAccounts = sortEntries(
    accounts.filter((account) =>
      account.email.toLowerCase().includes(accountSearch.toLowerCase()),
    ),
    accountSort,
    accountSortDirection,
    "email",
    "latest_chat_at",
    "message_count",
  );
  const filteredChats = sortEntries(
    chats.filter((chat) =>
      chat.client_email.toLowerCase().includes(chatSearch.toLowerCase()),
    ),
    chatSort,
    chatSortDirection,
    "client_email",
    "last_message_at",
    "message_count",
  );
  const activeChat = chats.find((chat) => chat.client_email === selectedClient);
  const outgoingCount = messages.filter((message) => message.outgoing).length;

  return (
    <main
      className={`workspace ${selectedClient ? "showing-conversation" : ""}`}
    >
      <header className="topbar">
        <a className="brand" href="#" aria-label="Replybot home">
          <span className="brand-mark">
            <MessageSquareText size={18} strokeWidth={2.2} />
          </span>
          <span>
            replybot<span className="brand-dot">.</span>
          </span>
        </a>
        <div className="topbar-right">
          <span className="sync-label">
            <span className={`sync-dot ${error ? "sync-dot-error" : ""}`} />
            {error
              ? "Needs attention"
              : loadedAt
                ? `Synced ${formatDate(loadedAt, true)}`
                : "Connecting"}
          </span>
          <button
            className="theme-toggle"
            onClick={() =>
              setTheme((current) => (current === "light" ? "dark" : "light"))
            }
            aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
            title={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
          >
            {theme === "light" ? <Moon size={16} /> : <Sun size={16} />}
          </button>
          <button
            className="refresh-button"
            onClick={refresh}
            disabled={refreshing}
            title="Refresh chats from database"
          >
            {refreshing ? (
              <LoaderCircle className="spin" size={16} />
            ) : (
              <RefreshCw size={16} />
            )}
            <span>{refreshing ? "Refreshing" : "Refresh chats"}</span>
          </button>
        </div>
      </header>

      <section className="inbox-shell">
        <aside className="accounts-panel">
          <div className="panel-heading account-heading">
            <div>
              <p className="eyebrow">Workspace</p>
              <h1>
                Accounts <span>{accounts.length}</span>
              </h1>
            </div>
            <button
              className="icon-button mobile-account-toggle"
              title="Choose sender account"
            >
              <ChevronDown size={17} />
            </button>
          </div>
          <label className="search-box account-search">
            <Search size={16} />
            <input
              value={accountSearch}
              onChange={(event) => setAccountSearch(event.target.value)}
              placeholder="Find an account"
              aria-label="Search sender accounts"
            />
          </label>
          <select
            className="mobile-account-select"
            value={selectedAccount}
            onChange={(event) => setSelectedAccount(event.target.value)}
            aria-label="Select sender account"
          >
            {accounts.map((account) => (
              <option key={account.email} value={account.email}>
                {account.email}
              </option>
            ))}
          </select>
          <div className="sort-controls account-sort-controls">
            <select
              aria-label="Sort accounts by"
              value={accountSort}
              onChange={(event) => setAccountSort(event.target.value)}
            >
              <option value="name">Name</option>
              <option value="newest">Newest</option>
              <option value="conversations">Most conversations</option>
              <option value="messages">Most messages</option>
            </select>
            <button
              className="sort-direction"
              onClick={() =>
                setAccountSortDirection((direction) =>
                  direction === "asc" ? "desc" : "asc",
                )
              }
              aria-label={`Sort accounts ${accountSortDirection === "asc" ? "ascending" : "descending"}`}
              title={`Ascending/descending: currently ${accountSortDirection}`}
            >
              {accountSortDirection === "asc" ? (
                <ArrowUp size={15} />
              ) : (
                <ArrowDown size={15} />
              )}
            </button>
          </div>
          <div className="account-list">
            {filteredAccounts.map((account) => (
              <button
                className={`account-item ${selectedAccount === account.email ? "selected" : ""}`}
                key={account.email}
                onClick={() => setSelectedAccount(account.email)}
              >
                <span className="avatar account-avatar">
                  {initials(account.email)}
                </span>
                <span className="account-copy">
                  <span className="account-email">{account.email}</span>
                  <span className="account-subtitle">Sender inbox</span>
                </span>
                <span className="account-count">{account.chat_count}</span>
              </button>
            ))}
            {!loading && filteredAccounts.length === 0 && (
              <p className="empty-quiet">No matching accounts</p>
            )}
          </div>
          <div className="accounts-footer">
            <span className="footer-icon">
              <Inbox size={16} />
            </span>
            <span>
              <strong>All sender inboxes</strong>
              <small>Support conversation review</small>
            </span>
          </div>
        </aside>

        <aside className="chats-panel">
          <div className="panel-heading chats-heading">
            <div>
              <p className="eyebrow">Conversations</p>
              <h2>
                {selectedAccount ? selectedAccount.split("@")[0] : "Inbox"}
              </h2>
            </div>
            <span className="total-count">{chats.length}</span>
          </div>
          <label className="search-box chat-search">
            <Search size={16} />
            <input
              value={chatSearch}
              onChange={(event) => setChatSearch(event.target.value)}
              placeholder="Search people"
              aria-label="Search chats"
            />
          </label>
          <div className="sort-controls chat-sort-controls">
            <select
              aria-label="Sort conversations by"
              value={chatSort}
              onChange={(event) => setChatSort(event.target.value)}
            >
              <option value="name">Name</option>
              <option value="newest">Newest</option>
              <option value="messages">Most messages</option>
            </select>
            <button
              className="sort-direction"
              onClick={() =>
                setChatSortDirection((direction) =>
                  direction === "asc" ? "desc" : "asc",
                )
              }
              aria-label={`Sort conversations ${chatSortDirection === "asc" ? "ascending" : "descending"}`}
              title={`Ascending/descending: currently ${chatSortDirection}`}
            >
              {chatSortDirection === "asc" ? (
                <ArrowUp size={15} />
              ) : (
                <ArrowDown size={15} />
              )}
            </button>
          </div>
          <div className="chat-list">
            {filteredChats.map((chat) => (
              <button
                className={`chat-item ${selectedClient === chat.client_email ? "selected" : ""}`}
                key={chat.client_email}
                onClick={() => setSelectedClient(chat.client_email)}
              >
                <span className="avatar client-avatar">
                  {initials(chat.client_email)}
                </span>
                <span className="chat-copy">
                  <span className="chat-topline">
                    <strong>{chat.client_email.split("@")[0]}</strong>
                    <time>{formatDate(chat.last_message_at, true)}</time>
                  </span>
                  <span className="chat-email">{chat.client_email}</span>
                  <span className="chat-preview">
                    {chat.preview || "No message text"}
                  </span>
                </span>
              </button>
            ))}
            {!loading && filteredChats.length === 0 && (
              <div className="empty-list">
                <span className="empty-icon">
                  <Mail size={18} />
                </span>
                <strong>No conversations</strong>
                <span>Messages to or from this account will appear here.</span>
              </div>
            )}
          </div>
          <div className="chat-list-footer">
            {chats.length}{" "}
            {chats.length === 1 ? "conversation" : "conversations"}
          </div>
        </aside>

        <section className="conversation-panel" aria-label="Conversation">
          {error && (
            <div className="error-banner">
              <AlertCircle size={16} />
              <span>{error}</span>
              <button onClick={() => setError("")} aria-label="Dismiss error">
                ×
              </button>
            </div>
          )}
          {loading ? (
            <div className="center-state">
              <LoaderCircle className="spin" size={26} />
              <span>Loading your inboxes</span>
            </div>
          ) : activeChat ? (
            <>
              <header className="conversation-header">
                <button
                  className="back-to-chats"
                  onClick={() => setSelectedClient("")}
                  aria-label="Back to conversations"
                >
                  <ArrowLeft size={17} />
                </button>
                <span className="avatar client-avatar header-avatar">
                  {initials(activeChat.client_email)}
                </span>
                <div className="conversation-person">
                  <h2>{activeChat.client_email.split("@")[0]}</h2>
                  <span>{activeChat.client_email}</span>
                </div>
                <div className="conversation-stats">
                  <span>
                    <MessageSquareText size={15} />
                    {messages.length || activeChat.message_count} messages
                  </span>
                  <span>
                    <Check size={15} />
                    {outgoingCount} replies
                  </span>
                </div>
              </header>
              <div className="conversation-meta">
                <span className="date-rule" />
                <span>Conversation history</span>
                <span className="date-rule" />
              </div>
              <div
                className="message-scroll"
                key={`${selectedAccount}:${selectedClient}`}
              >
                {messages.length ? (
                  messages.map((message, index) => (
                    <article
                      className={`message-row ${message.outgoing ? "outgoing" : "incoming"}`}
                      key={message.email_id ?? `${message.date_time}-${index}`}
                    >
                      {!message.outgoing && (
                        <span className="avatar message-avatar">
                          {initials(activeChat.client_email)}
                        </span>
                      )}
                      <div className="message-content">
                        <div className="message-authorline">
                          <strong>
                            {message.outgoing
                              ? selectedAccount
                              : activeChat.client_email}
                          </strong>
                          <time>{formatDate(message.date_time, true)}</time>
                        </div>
                        <div className="message-bubble">
                          {message.text || (
                            <span className="no-text">(No message text)</span>
                          )}
                        </div>
                      </div>
                      {message.outgoing && (
                        <span className="avatar message-avatar sender-avatar">
                          {initials(selectedAccount)}
                        </span>
                      )}
                    </article>
                  ))
                ) : (
                  <div className="center-state">
                    <LoaderCircle className="spin" size={22} />
                    <span>Opening conversation</span>
                  </div>
                )}
                {messages.length > 0 && (
                  <div className="end-marker">
                    <span />
                    <ArrowDown size={13} />
                    <span />
                  </div>
                )}
              </div>
              <div className="conversation-footer">
                <span>
                  <span className="footer-status-dot" />
                  Read-only review
                </span>
                <span>
                  Latest message {formatDate(activeChat.last_message_at)}
                </span>
              </div>
            </>
          ) : (
            <div className="welcome-state">
              <div className="welcome-mark">
                <MessageSquareText size={26} />
              </div>
              <p className="eyebrow">Replybot review</p>
              <h2>
                {accounts.length
                  ? "Choose a conversation"
                  : "Your inbox is waiting"}
              </h2>
              <p>
                {accounts.length
                  ? "Select a customer from the conversation list to inspect the full exchange."
                  : "No sender accounts are available yet. Check the API connection, then refresh chats."}
              </p>
              <div className="welcome-detail">
                <span>{accounts.length}</span> sender accounts <i />{" "}
                <span>{chats.length}</span> conversations
              </div>
            </div>
          )}
        </section>
      </section>
    </main>
  );
}

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
