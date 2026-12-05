#!/usr/bin/env python3
"""PayPay Card JCB Statement Importer

Usage:
1. Copy raw data from browser snapshot into raw.txt (tab-separated: merchant, date, amount)
2. Set MANUAL_OVERRIDES for any transactions that need custom accounts/descriptions
3. Run: python3 scripts/paypay_card_jcb_import.py review
4. Run: python3 scripts/paypay_card_jcb_import.py sql
"""

import json
import os
import re
import sys
import unicodedata
import uuid
from datetime import date
from pathlib import Path


def find_project_root():
    configured_root = os.environ.get("GNUCASH_IMPORT_ROOT")
    candidates = [Path(configured_root)] if configured_root else []
    candidates.extend([Path.cwd(), Path(__file__).resolve().parent.parent])
    for candidate in candidates:
        if (candidate / ".agents/skills/gnucash-import").is_dir():
            return candidate
    raise FileNotFoundError(
        "Cannot find the repository root. Run from the repository root or set GNUCASH_IMPORT_ROOT."
    )


PROJECT_ROOT = find_project_root()
ACCOUNTS_FILE = (
    PROJECT_ROOT / ".agents/skills/gnucash-import/references/account-guid-cache.json"
)


def load_accounts():
    with open(ACCOUNTS_FILE) as account_file:
        data = json.load(account_file)
    raw_accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(raw_accounts, dict):
        raise ValueError("Malformed account GUID cache.")  # noqa: TRY004 a malformed cache file is bad data, and tests expect ValueError
    accounts = {}
    for path, value in raw_accounts.items():
        if (
            not isinstance(path, str)
            or not isinstance(value, str)
            or len(value) != 32
            or any(character not in "0123456789abcdef" for character in value)
        ):
            raise ValueError("Malformed account GUID cache.")
        accounts[path.replace("Root Account:", "")] = value
    return accounts


ACCOUNTS = load_accounts()


def get_guid(path):
    return ACCOUNTS.get(path) or ACCOUNTS.get("Root Account:" + path)


SOURCE_ACCOUNT = get_guid("Liabilities:Credit Card:PayPay Card JCB")
PAYPAY = get_guid("Assets:JPY - Current Assets:Prepaid:PayPay")
DINING = get_guid("Expenses:Foods:Dining")
JPY_CURRENCY = "a77d4ee821e04f02bb7429e437c645e4"

ACCOUNT_NAMES = {
    PAYPAY: "Assets:Prepaid:PayPay",
    DINING: "Expenses:Foods:Dining",
}

# ============================================================
# Statement data loading
# ============================================================
RAW_DATA_FILE = "raw.txt"


# Bidirectional formatting characters can reorder review table columns.
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def strip_control_characters(text):
    """Remove control characters other than tab and newline.

    Statement text is echoed into SQL comments, where PostgreSQL ends a
    comment at a carriage return, and into the review table, where terminal
    escapes can rewrite rows. Stripping at load time keeps both identical.
    """
    return "".join(
        character
        for character in text
        if character in "\t\n"
        or (unicodedata.category(character) != "Cc" and character not in BIDI_CONTROLS)
    )


def load_raw_data(file_name=RAW_DATA_FILE, environment_variable="GNUCASH_RAW_DATA"):
    """Read statement data from a UTF-8 file next to this script.

    Keep statement text out of Python source: a triple quote or escape
    sequence in a merchant name would otherwise run as code or change bytes.
    The environment variable, when set, names the file to read instead.
    """
    configured = os.environ.get(environment_variable)
    path = (
        Path(configured)
        if configured
        else Path(__file__).resolve().with_name(file_name)
    )
    try:
        # newline="" keeps a carriage return inside a field from splitting a row.
        with open(path, encoding="utf-8-sig", newline="") as raw_file:
            text = raw_file.read()
    except FileNotFoundError:
        return ""
    return strip_control_characters(text.replace("\r\n", "\n"))


# ============================================================
# Statement data: write it to raw.txt next to this script, or set
# GNUCASH_RAW_DATA to the file path. Never paste statement text here.
# ============================================================
RAW_DATA = load_raw_data()

# ============================================================
# EDIT BELOW: Manual overrides by ID (1-based)
# Simple: ID: (ACCOUNT_GUID, 'Description')
# Split:  ID: [(ACCOUNT_GUID, amount, 'Description'), ...]
# ============================================================
MANUAL_OVERRIDES = {}


def check_field_count(line_number, parts, expected):
    """Exit when a row does not have one of the expected field counts.

    A tab or newline inside a statement field would otherwise shift columns
    or split the row. The error omits the row because it comes from
    statement data.
    """
    if len(parts) not in expected:
        print(
            f"Error: line {line_number} has {len(parts)} tab-separated fields; "
            f"expected {' or '.join(str(count) for count in expected)}.",
            file=sys.stderr,
        )
        sys.exit(1)


def parse_transactions(raw_data):
    transactions = []
    for line_number, line in enumerate(raw_data.strip().split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        if "\t" in line:
            parts = line.split("\t")
            check_field_count(line_number, parts, (3,))
            merchant, date_str, amount_str = parts
        else:
            # Fallback: parse "merchant YYYY年M月D日 amount円" format
            m = re.match(r"(.+?)\s+(\d{4}年\d{1,2}月\d{1,2}日)\s+([\d,]+)円?$", line)
            if not m:
                continue
            merchant, date_str, amount_str = m.group(1), m.group(2), m.group(3)
        dm = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日", date_str)
        if not dm:
            continue
        transactions.append(
            {
                "date": date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))),
                "amount": -int(amount_str.replace(",", "")),
                "merchant": merchant.strip(),
            }
        )
    return transactions


def get_transaction_info(idx, tx):
    """Return (account_guid, description) or list of (account_guid, amount, description) for splits."""
    if idx in MANUAL_OVERRIDES:
        return MANUAL_OVERRIDES[idx]
    m = tx["merchant"]
    if m == "チャージ":
        return PAYPAY, None
    if "ヤフージャパン" in m or "Yahoo" in m:
        raise ValueError(
            f"ID {idx}: Yahoo! transaction requires split amounts (ask user)"
        )
    if "請求書払い" in m:
        raise ValueError(
            f"ID {idx}: Invoice payment requires account and description (ask user)"
        )
    # Check for dining patterns
    dining_keywords = [
        "オリジン",
        "キッチンオリジン",
        "マーラータン",
        "セブン",
        "ファミリーマート",
        "ローソン",
        "マクドナルド",
        "すき家",
        "吉野家",
        "松屋",
        "ガスト",
        "サイゼリヤ",
        "RESTAURANT",
    ]
    if any(k in m for k in dining_keywords):
        return DINING, m
    raise ValueError(
        f"Unknown transaction at ID {idx}: {m} (check past GnuCash transactions or ask user)"
    )


def output_review(transactions):
    print(
        f"{'ID':<4} {'Date':<14} {'Merchant':<30} {'Desc':<25} {'Transfer':<40} {'Amount':>10}"
    )
    print("-" * 127)
    prev_date = None
    for idx, tx in enumerate(transactions, 1):
        if prev_date and prev_date != tx["date"]:
            print("-" * 127)
        prev_date = tx["date"]
        weekday = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        date_str = f"{tx['date']} {weekday[tx['date'].weekday()]}"
        try:
            info = get_transaction_info(idx, tx)
            if isinstance(info, list):
                # Split transaction
                for i, (acct, amt, desc) in enumerate(info):
                    transfer = ACCOUNT_NAMES.get(acct, acct or "")
                    prefix = tx["merchant"][:28] if i == 0 else ""
                    desc_display = desc or ""
                    print(
                        f"{idx if i == 0 else '':<4} {date_str if i == 0 else '':<14} {prefix:<30} {desc_display:<25} {transfer:<40} {f'¥{abs(amt):,}':>10}"
                    )
            else:
                account, description = info
                transfer = ACCOUNT_NAMES.get(account, account or "")
                amount_display = f"¥{abs(tx['amount']):,}"
                print(
                    f"{idx:<4} {date_str:<14} {tx['merchant'][:28]:<30} {description or '':<25} {transfer:<40} {amount_display:>10}"
                )
        except ValueError as e:
            amount_display = f"¥{abs(tx['amount']):,}"
            print(
                f"{idx:<4} {date_str:<14} {tx['merchant'][:28]:<30} {'ERROR':<25} {e!s:<40} {amount_display:>10}"
            )


def output_sql(transactions):
    print("BEGIN;")
    print()
    total = len(transactions)
    for idx, tx in enumerate(transactions, 1):
        info = get_transaction_info(idx, tx)
        tx_guid = uuid.uuid4().hex
        reverse_idx = total - idx + 1
        minutes, seconds = divmod(reverse_idx, 60)
        date_str = f"{tx['date']} 00:{minutes:02d}:{seconds:02d}"

        if isinstance(info, list):
            # Split transaction: one debit from credit card, multiple credits
            description = info[0][2] if info[0][2] else ""
            desc_sql = (
                f"'{description.replace(chr(39), chr(39) * 2)}'"
                if description
                else "NULL"
            )
            print(
                "INSERT INTO transactions (guid, currency_guid, num, post_date, enter_date, description)"
            )
            print(
                f"VALUES ('{tx_guid}', '{JPY_CURRENCY}', '', '{date_str}', NOW(), {desc_sql});"
            )
            s_guid = uuid.uuid4().hex
            print(
                "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
            )
            print(
                f"VALUES ('{s_guid}', '{tx_guid}', '{SOURCE_ACCOUNT}', '', '', 'c', NULL, {tx['amount']}, 1, {tx['amount']}, 1, NULL);"
            )
            for acct, amt, _ in info:
                s_guid = uuid.uuid4().hex
                print(
                    "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
                )
                print(
                    f"VALUES ('{s_guid}', '{tx_guid}', '{acct}', '', '', 'c', NULL, {amt}, 1, {amt}, 1, NULL);"
                )
        else:
            account, description = info
            desc_sql = (
                f"'{description.replace(chr(39), chr(39) * 2)}'"
                if description
                else "NULL"
            )
            s1_guid = uuid.uuid4().hex
            s2_guid = uuid.uuid4().hex
            print(
                "INSERT INTO transactions (guid, currency_guid, num, post_date, enter_date, description)"
            )
            print(
                f"VALUES ('{tx_guid}', '{JPY_CURRENCY}', '', '{date_str}', NOW(), {desc_sql});"
            )
            print(
                "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
            )
            print(
                f"VALUES ('{s1_guid}', '{tx_guid}', '{SOURCE_ACCOUNT}', '', '', 'c', NULL, {tx['amount']}, 1, {tx['amount']}, 1, NULL);"
            )
            print(
                "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
            )
            print(
                f"VALUES ('{s2_guid}', '{tx_guid}', '{account}', '', '', 'c', NULL, {-tx['amount']}, 1, {-tx['amount']}, 1, NULL);"
            )
        print()
    print("COMMIT;")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("review", "sql"):
        print("Usage: python3 paypay_card_jcb_import.py [review|sql]", file=sys.stderr)
        sys.exit(1)
    if not RAW_DATA.strip():
        print(
            "Error: statement data is empty. Write it to raw.txt next to this script or set GNUCASH_RAW_DATA.",
            file=sys.stderr,
        )
        sys.exit(1)
    transactions = parse_transactions(RAW_DATA)
    if sys.argv[1] == "review":
        output_review(transactions)
    else:
        output_sql(transactions)


if __name__ == "__main__":
    main()
