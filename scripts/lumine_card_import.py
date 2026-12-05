#!/usr/bin/env python3
"""
LUMINE CARD Statement Importer

Usage:
1. Copy raw data from CSV (confirmed) or browser eval (unconfirmed) into raw.txt
2. Set MANUAL_OVERRIDES for any transactions that need custom accounts/descriptions
3. Run: python3 scripts/lumine_card_import.py review    # Review transactions
4. Run: python3 scripts/lumine_card_import.py sql       # Generate SQL
"""

import csv
import io
import json
import os
import re
import sys
import unicodedata
import uuid
from datetime import datetime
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


SOURCE_ACCOUNT = get_guid("Liabilities:Credit Card:LUMINE CARD")
SUICA_ACCOUNT = get_guid("Assets:JPY - Current Assets:Prepaid:Suica iPhone")

CURRENCIES = {"JPY": "a77d4ee821e04f02bb7429e437c645e4"}

ACCOUNT_NAMES = {
    SUICA_ACCOUNT: "Suica iPhone",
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
# Format: ID: (ACCOUNT_GUID, 'Description') or ID: (ACCOUNT_GUID, None)
# ============================================================
MANUAL_OVERRIDES = {}


def parse_confirmed(raw_data):
    """Parse confirmed CSV format."""
    transactions = []
    reader = csv.reader(io.StringIO(raw_data))
    for row in reader:
        if not row or not re.match(r"\d{4}/\d{2}/\d{2}", row[0]):
            continue
        date = datetime.strptime(row[0], "%Y/%m/%d")
        merchant = row[1].strip()
        # Use billed amount (index 4), not usage amount (index 2). Refunded rows
        # bill 0 and the refund note row has text here; neither is a charge.
        amount_str = row[4].replace(",", "").replace('"', "").strip()
        if not re.fullmatch(r"-?\d+", amount_str) or int(amount_str) == 0:
            continue
        amount = -int(amount_str)
        transactions.append({"date": date, "merchant": merchant, "amount": amount})
    return transactions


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


def parse_unconfirmed(raw_data):
    """Parse unconfirmed HTML table eval format."""
    transactions = []
    # Normalize: replace literal \n and \t
    text = raw_data.replace("\\n", "\n").replace("\\t", "\t")
    lines = text.split("\n")

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        # Look for year line (4 digits)
        if re.match(r"^\d{4}$", line) and i + 1 < len(lines):
            year = line
            next_line = lines[i + 1]
            parts = next_line.split("\t")
            if parts and re.match(r"\d{2}/\d{2}", parts[0]):
                # date, [masked card number], merchant, amount
                check_field_count(i + 2, parts, (3, 4))
                date = datetime.strptime(f"{year}/{parts[0]}", "%Y/%m/%d")
                # Find merchant - skip card number fields
                merchant = None
                amount_field = None
                for p in parts[1:]:
                    p = p.strip()
                    if re.match(r"\*{4}-", p):
                        continue
                    if merchant is None and p and not re.match(r"^[\d,]+$", p):
                        merchant = p
                    elif merchant and re.match(r"^[\d,]+", p):
                        amount_field = p
                        break

                if amount_field:
                    # Check next line for discounted amount in parentheses
                    discounted = None
                    if i + 2 < len(lines):
                        following = lines[i + 2].strip()
                        m = re.match(r"^\(([0-9,]+)\)", following)
                        if m:
                            discounted = int(m.group(1).replace(",", ""))
                    # Extract discounted amount from parentheses in same field if present
                    m = re.search(r"\(([0-9,]+)\)", amount_field)
                    if m:
                        amount = -int(m.group(1).replace(",", ""))
                    elif discounted is not None:
                        amount = -discounted
                        i += 1  # consume the parentheses line
                    else:
                        amount = -int(amount_field.replace(",", ""))
                    transactions.append(
                        {"date": date, "merchant": merchant or "", "amount": amount}
                    )
                i += 2
                continue
        i += 1
    return transactions


def parse_transactions(raw_data):
    """Auto-detect format and parse."""
    stripped = raw_data.strip()
    if re.search(r"^\d{4}/\d{2}/\d{2},", stripped, re.MULTILINE):
        return parse_confirmed(stripped)
    return parse_unconfirmed(stripped)


def get_transaction_info(idx, tx):
    """Return (account_guid, description) for a transaction."""
    if idx in MANUAL_OVERRIDES:
        return MANUAL_OVERRIDES[idx]
    merchant = tx["merchant"]
    if "オートチャージ" in merchant:
        return SUICA_ACCOUNT, "Auto-charge (Mobile Suica)"
    raise NotImplementedError(
        f'ID {idx}: Unknown merchant "{merchant}" — add to MANUAL_OVERRIDES'
    )


def output_review(transactions):
    print(
        f"{'ID':<4} {'Date':<14} {'Merchant':<35} {'Desc':<30} {'Transfer':<25} {'Amount':>10}"
    )
    print("-" * 125)

    prev_date = None
    for idx, tx in enumerate(transactions, 1):
        weekday = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][
            tx["date"].weekday()
        ]
        date_str = f"{tx['date'].strftime('%Y-%m-%d')} {weekday}"

        if prev_date and prev_date != date_str:
            print("-" * 125)
        prev_date = date_str

        try:
            account, description = get_transaction_info(idx, tx)
        except NotImplementedError:
            account, description = None, "???"
        transfer = ACCOUNT_NAMES.get(account, account or "???")

        amt = f"¥{abs(tx['amount']):,}"
        print(
            f"{idx:<4} {date_str:<14} {tx['merchant']:<35} {description or '':<30} {transfer:<25} {amt:>10}"
        )


def output_sql(transactions):
    print("BEGIN;")
    print()

    total = len(transactions)
    for idx, tx in enumerate(transactions, 1):
        account, description = get_transaction_info(idx, tx)
        value_num = tx["amount"]
        tx_guid = uuid.uuid4().hex
        split1_guid = uuid.uuid4().hex
        split2_guid = uuid.uuid4().hex
        reverse_idx = total - idx + 1
        minutes, seconds = divmod(reverse_idx, 60)
        date_str = tx["date"].strftime(f"%Y-%m-%d 00:{minutes:02d}:{seconds:02d}")
        desc_sql = (
            f"'{description.replace(chr(39), chr(39) * 2)}'" if description else "NULL"
        )

        print(
            "INSERT INTO transactions (guid, currency_guid, num, post_date, enter_date, description)"
        )
        print(
            f"VALUES ('{tx_guid}', '{CURRENCIES['JPY']}', '', '{date_str}', NOW(), {desc_sql});"
        )
        print(
            "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
        )
        print(
            f"VALUES ('{split1_guid}', '{tx_guid}', '{SOURCE_ACCOUNT}', '', '', 'c', NULL, {value_num}, 1, {value_num}, 1, NULL);"
        )
        print(
            "INSERT INTO splits (guid, tx_guid, account_guid, memo, action, reconcile_state, reconcile_date, value_num, value_denom, quantity_num, quantity_denom, lot_guid)"
        )
        print(
            f"VALUES ('{split2_guid}', '{tx_guid}', '{account}', '', '', 'c', NULL, {-value_num}, 1, {-value_num}, 1, NULL);"
        )
        print()

    print("COMMIT;")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ["review", "sql"]:
        print("Usage: python3 lumine_card_import.py [review|sql]", file=sys.stderr)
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
