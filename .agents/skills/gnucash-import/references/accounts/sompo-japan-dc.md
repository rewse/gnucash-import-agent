# Sompo Japan DC Securities Statement Import

Script: [`scripts/sompo_japan_dc_import.py`](../../../../../scripts/sompo_japan_dc_import.py)

## Accounts

- Transfer: `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities`
- `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:One Japan Stock Index Fund <DC Pension>`
- `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Index Fund Global Stock NoHedge (DC)`
- `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Tawara No-Load Developed Countries Stock`
- `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Tawara No-Load TOPIX`

A `買` row moves value from the transfer account to the fund on the settlement date; a `売` row moves value from the fund back to the transfer account.

## Access

Open `https://www.rk.sjdc.co.jp/RKWEB/RkDCMember/Common/JP_D_BFKLogin.aspx` with `agent-browser --cdp "$CDP"`. Retrieve the username and password from `op://gnucash/Sompo Japan DC Securities/username` and `op://gnucash/Sompo Japan DC Securities/password`. If prompted, select `今はパスワードを変更しない`.

Open `取引履歴等の確認 > 取引履歴`, select `当月を含む12ヶ月`, and click `実行`. Extract `document.querySelector('body').innerText`; capture each 10-row page with `次へ >>`. No CSV download is available.

## Statement Data

Each transaction is one tab-separated row:

```text
2026/01/28	2026/01/29	Ｏｎｅ国内株式インデックス	598	6.4375	10,000	買 掛金
2026/01/28	2026/01/30	インデックス海外株式ヘッジなし	4,599	11.1212	40,000	買 掛金
2026/09/25	2026/10/01	Ｏｎｅ国内株式インデックス	123,456	7.5000	925,920	売 ｽｲｯﾁﾝｸﾞ
2026/10/01	2026/10/02	たわらノーロード　ＴＯＰＩＸ	300,000	3.0864	925,920	買 ｽｲｯﾁﾝｸﾞ
```

Columns are trade date, settlement date, fund name, quantity in units (`口`), unit price (`円/口`), settlement amount in JPY, and transaction type. Quantities and amounts are positive on both buy and sell rows. The first character of the transaction type decides the side: `買` is a buy and `売` is a sell. The parser stops on any other transaction type. Dates use `YYYY/MM/DD`; numeric fields may contain commas. Write these rows directly to `raw.txt`. The parser retains both dates and posts on the settlement date.

## Mapping

| Browser fund name | Account |
|---|---|
| `インデックス海外株式ヘッジなし` | `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Index Fund Global Stock NoHedge (DC)` |
| `ＤＩＡＭ国内株式インデックス` | `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:One Japan Stock Index Fund <DC Pension>` |
| `Ｏｎｅ国内株式インデックス` | `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:One Japan Stock Index Fund <DC Pension>` |
| `たわらノーロード　ＴＯＰＩＸ` | `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Tawara No-Load TOPIX` |
| `たわらノーロード　先進国株式` | `Assets:JPY - Current Assets:Securities:Sompo Japan DC Securities:Tawara No-Load Developed Countries Stock` |

All transactions have a NULL description. Ask for a mapping when the fund name is unknown.

## Source-specific Rules

- Fund split: `value_num = settlement amount`, `value_denom = 1`, `quantity_num = units × 10000`, and `quantity_denom = 10000`.
- Transfer-account split: `value_num = quantity_num = -settlement amount`, with both denominators equal to 1.
- For a sell, negate both splits: the fund split uses `-settlement amount` and `-units × 10000`, and the transfer-account split uses `+settlement amount`.
- Import a switching (`ｽｲｯﾁﾝｸﾞ`) as separate sell and buy transactions, one per statement row on its own settlement date, through the transfer account. Do not combine them into one fund-to-fund transfer.
- The review and posting date is the settlement date; retain the trade date from the first input column for source comparison.
- For duplicate detection, compare both the trade date and settlement date against nearby GnuCash dates, then require the same fund account, settlement value, and exact unit quantity. Historical imports may have used the trade date, but new imports continue to post on the settlement date.
- History is limited to the current month plus the preceding 11 months.
- Source-specific commands are `review` and `sql`.
