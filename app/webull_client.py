"""Minimal Webull OpenAPI client (raw HTTP + HMAC-SHA256 request signing).

Implements the auth flow from https://developer.webull.co.th/apis/llms.txt:
- every request is signed with the App Key / App Secret
- a Token (2FA) must be created once and verified in the Webull app
- afterwards the token is sent via the `x-access-token` header
"""
import base64
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DEFAULT_BASE_URL = "https://api.webull.co.th"
DEFAULT_CREDENTIALS_FILE = Path(__file__).resolve().parent.parent / "webull_credentials.json"


class WebullConfigError(Exception):
    """Credentials are missing."""


class WebullAuthError(Exception):
    """Authentication failed or token missing."""


class WebullTokenPendingError(Exception):
    """Token was created but not verified (2FA) yet."""


class WebullAPIError(Exception):
    """Webull API returned an error."""


# ---------- low-level signing ----------

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_signature(uri, query_params, body, app_key, app_secret, host, timestamp, nonce):
    """Compute the x-signature for one request (see docs/authentication/signature.md)."""
    sign_params = {
        "x-app-key": app_key,
        "x-timestamp": timestamp,
        "x-signature-version": "1.0",
        "x-signature-algorithm": "HMAC-SHA256",
        "x-signature-nonce": nonce,
        "host": host,
    }
    for key, value in (query_params or {}).items():
        if key in sign_params:
            sign_params[key] = str(sign_params[key]) + "&" + str(value)
        else:
            sign_params[key] = value
    joined = "&".join(f"{k}={v}" for k, v in sorted(sign_params.items()))
    string_to_sign = f"{uri}&{joined}" if uri else joined
    if body is not None:
        raw = json.dumps(body, separators=(",", ":"))
        string_to_sign += "&" + hashlib.sha256(raw.encode("utf-8")).hexdigest().upper()
    encoded = urllib.parse.quote(string_to_sign, safe="")
    key = (app_secret + "&").encode("utf-8")
    digest = hmac.new(key, encoded.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


# ---------- client ----------

class WebullClient:
    def __init__(self, app_key, app_secret, base_url=DEFAULT_BASE_URL, token=None, timeout=20):
        self.app_key = app_key
        self.app_secret = app_secret
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.token_status: Optional[str] = None

    # -- low-level request -------------------------------------------------

    def _signed_headers(self, uri, query_params, body):
        timestamp = _utc_now_iso()
        nonce = uuid.uuid4().hex
        host = urllib.parse.urlsplit(self.base_url).hostname
        signature = compute_signature(uri, query_params, body,
                                      self.app_key, self.app_secret,
                                      host, timestamp, nonce)
        headers = {
            "x-app-key": self.app_key,
            "x-timestamp": timestamp,
            "x-signature": signature,
            "x-signature-algorithm": "HMAC-SHA256",
            "x-signature-version": "1.0",
            "x-signature-nonce": nonce,
            "x-version": "v3",
        }
        if self.token is not None:
            headers["x-access-token"] = self.token
        return headers

    @staticmethod
    def _raise_for_status(code, raw):
        try:
            data = json.loads(raw.decode("utf-8"))
            message = data.get("message") or data
        except Exception:
            message = raw[:200]
        raise WebullAPIError(f"HTTP {code}: {message}")

    def call(self, method, path, query_params=None, body=None):
        uri = path
        headers = self._signed_headers(uri, query_params, body)
        url = self.base_url + path
        if query_params:
            url += "?" + urllib.parse.urlencode(query_params)
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            self._raise_for_status(exc.code, raw)
        except urllib.error.URLError as exc:
            raise WebullAPIError(f"connection error: {exc}") from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise WebullAPIError(f"non-JSON response: {raw[:200]!r}") from exc

    # -- token lifecycle ---------------------------------------------------

    def create_token(self):
        data = self.call("POST", "/auth/tokens/create")
        if not isinstance(data, dict) or "token" not in data:
            raise WebullAPIError(f"unexpected create-token response: {data}")
        self.token = data["token"]
        self.token_status = data.get("status", "PENDING")
        return data

    def check_token(self, token=None):
        token = token or self.token
        if token is None:
            raise WebullAuthError("no access token available")
        return self.call("POST", "/auth/tokens/check", body={"token": token})

    def ensure_token(self):
        if self.token is None:
            self.create_token()
        info = self.check_token()
        status = info.get("status") if isinstance(info, dict) else None
        if status != "NORMAL":
            raise WebullTokenPendingError(
                f"Token status is {status!r}; verify it in the Webull app "
                "(Menu > Messages > OpenAPI Notifications > Check Now > Authorize) "
                "and retry."
            )
        self.token_status = "NORMAL"
        return info

    # -- authed API methods -------------------------------------------------

    def _authed(self, method, path, query_params=None, body=None):
        self.ensure_token()
        return self.call(method, path, query_params=query_params, body=body)

    def list_accounts(self):
        return self._authed("GET", "/trading/accounts/list")

    def get_account_balance(self, account_id):
        return self._authed("GET", "/trading/assets/balances/get",
                            query_params={"account_id": account_id})

    def get_account_positions(self, account_id):
        return self._authed("GET", "/trading/assets/positions/list",
                            query_params={"account_id": account_id})

    def get_market_snapshots(self, symbols, category: str = "US_STOCK",
                             extend_hour: bool = False, overnight: bool = False):
        query = {
            "symbols": ",".join(symbols),
            "category": category,
            "extend_hour_required": "true" if extend_hour else "false",
            "overnight_required": "true" if overnight else "false",
        }
        return self._authed("GET", "/market-data/stocks/snapshots/list", query_params=query)

    def preview_order(self, account_id, new_orders):
        return self._authed("POST", "/trading/orders/preview",
                             body={"account_id": account_id, "new_orders": new_orders})

    def place_order(self, account_id, new_orders):
        return self._authed("POST", "/trading/orders/place",
                             body={"account_id": account_id, "new_orders": new_orders})

    def cancel_order(self, account_id, client_order_id):
        return self._authed("POST", "/trading/orders/cancel",
                             body={"account_id": account_id, "client_order_id": client_order_id})

    def replace_order(self, account_id, modify_orders):
        return self._authed("POST", "/trading/orders/replace",
                             body={"account_id": account_id, "modify_orders": modify_orders})

    def get_order_detail(self, account_id, client_order_id):
        return self._authed("GET", "/trading/orders/get",
                            query_params={"account_id": account_id,
                                          "client_order_id": client_order_id})

    def list_open_orders(self, account_id, pagination_key=None):
        query = {"account_id": account_id}
        if pagination_key is not None:
            query["pagination_key"] = pagination_key
        return self._authed("GET", "/trading/orders/open-orders/list", query_params=query)

    def list_order_history(self, account_id, start_time=None, end_time=None, pagination_key=None):
        query = {"account_id": account_id}
        if start_time is not None:
            query["start_time"] = start_time
        if end_time is not None:
            query["end_time"] = end_time
        if pagination_key is not None:
            query["pagination_key"] = pagination_key
        return self._authed("GET", "/trading/orders/historical-orders/list", query_params=query)


# ---------- order payload helpers ----------

def build_new_order(client_order_id, symbol, side, order_type, quantity, limit_price=None):
    order = {
        "combo_type": "NORMAL",
        "client_order_id": client_order_id,
        "symbol": symbol,
        "instrument_type": "EQUITY",
        "market": "US",
        "order_type": order_type,
        "side": side,
        "time_in_force": "DAY",
        "entrust_type": "QTY",
        "support_trading_session": "CORE",
        "quantity": str(quantity),
    }
    if limit_price is not None:
        order["limit_price"] = str(limit_price)
    return order


# ---------- configuration ----------

def load_credentials_from_file(path):
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not data.get("app_key") or not data.get("app_secret"):
        raise WebullConfigError(f"credentials file must contain app_key and app_secret: {path}")
    return data


def get_webull_client():
    """Create a WebullClient from env vars or the local credentials file."""
    app_key = os.environ.get("WEBULL_APP_KEY")
    app_secret = os.environ.get("WEBULL_APP_SECRET")
    token = os.environ.get("WEBULL_ACCESS_TOKEN")
    if not app_key or not app_secret:
        path = os.environ.get("WEBULL_CREDENTIALS_FILE", str(DEFAULT_CREDENTIALS_FILE))
        try:
            creds = load_credentials_from_file(path)
        except FileNotFoundError as exc:
            raise WebullConfigError(
                f"Webull credentials not found (set WEBULL_APP_KEY/WEBULL_APP_SECRET "
                f"or create {path})"
            ) from exc
        except json.JSONDecodeError as exc:
            raise WebullConfigError(f"invalid credentials file: {path}") from exc
        app_key = creds.get("app_key")
        app_secret = creds.get("app_secret")
        token = creds.get("token", token)
    if not app_key or not app_secret:
        raise WebullConfigError("missing Webull app_key or app_secret")
    return WebullClient(app_key, app_secret, token=token)


