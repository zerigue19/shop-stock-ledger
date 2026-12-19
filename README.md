# Shop Stock Ledger

Offline inventory, sales invoices and customer credit ledger for small shops —
one Python file, zero dependencies, no account, no subscription, no network.
All data lives in a single local SQLite file you can copy and back up.

**Developer: Zeraig Amine** · Version 1.0.0 · MIT License

## Why

Small shops often run on a paper notebook for stock and customer credit
("the ledger"), while inventory apps charge a monthly subscription and need
an account and a connection. Shop Stock Ledger keeps the same three things —
stock, invoices, who owes what — on your own computer, working fully offline.

## Features

- Products with SKU, name, unit, cost price, sale price, stock and a
  low-stock threshold, with low-stock listing.
- Sales invoices (`SKU:QTY` items) that decrement stock atomically: a sale
  that exceeds available stock is rejected and nothing changes.
- Customer credit: pay part now, the remainder is recorded against the
  customer; record later payments and see every balance at a glance.
- Exact money handling with `Decimal`, stored as integer cents — totals
  never drift from floating point rounding.
- Daily report: invoices, sales, collected, on credit, gross profit
  (price minus cost) and stock value at cost.
- CSV import/export of the product list (open it in any spreadsheet).
- Printable HTML invoice export, with all names safely escaped.
- Stock movement history for every adjustment and sale.

## Requirements

Python 3.10 or newer. Nothing to install — only the standard library.

## Quick start

```bash
python shop_stock_ledger.py --db shop.db import examples/products.csv
python shop_stock_ledger.py --db shop.db sell MILK1:2 BREAD:3 --customer Sara --paid 20.00
python shop_stock_ledger.py --db shop.db balances
python shop_stock_ledger.py --db shop.db pay Sara 14.00
python shop_stock_ledger.py --db shop.db report
```

Real output from the commands above:

```text
Imported 4 product(s)
BREAD          x3          9.00
MILK1          x2         25.00
Invoice #1  total=34.00  paid=20.00  due=14.00
Sara                                14.00
Sara balance: 0.00
Date: 2026-12-19  invoices: 1
Sales: 34.00  collected: 20.00  on credit: 14.00
Gross profit: 10.60  stock value at cost: 611.10
Low stock: none
```

## Commands

| Command | What it does |
|---|---|
| `add-product SKU NAME PRICE [--cost C] [--stock N] [--unit U] [--low-stock N]` | Add a product |
| `list [--low]` | List products, or only low-stock ones |
| `adjust SKU DELTA [--reason R]` | Adjust stock, e.g. `adjust MILK1 +24 --reason delivery` |
| `sell SKU:QTY [...] [--customer NAME] [--paid AMOUNT]` | Create a sale invoice |
| `invoice ID [--html FILE] [--shop NAME] [--currency CUR]` | Show an invoice, optionally as printable HTML |
| `pay CUSTOMER AMOUNT` | Record a credit payment |
| `balances` | Show every customer credit balance |
| `report [--date YYYY-MM-DD] [--json]` | Daily sales report |
| `import FILE.csv` / `export FILE.csv` | Product list CSV import/export |

The database defaults to `shop.db` in the current folder; use `--db` to
keep several shops or to place the file where you back it up.

## Safety rules built in

- Stock can never go negative; overselling and overpaying are rejected
  with a clear error and no partial changes.
- A part-paid sale requires a customer name, so credit is never anonymous.
- Payments cannot exceed the customer's actual balance.
- CSV import is capped and reports the exact line that fails.
- No network access anywhere; your prices and customer names stay local.

## Tests

```bash
python -m unittest discover -s tests -v
```

27 tests cover money rounding, product and stock rules, credit sales and
payments, daily reports, CSV round trips, HTML escaping and the CLI end
to end. All 27 pass.

## Limits

- One currency per database (amounts are plain numbers; the HTML invoice
  can label them with `--currency`).
- Quantities are whole units; weighed goods can use a small unit such as
  grams or 100 g portions.
- Single-user local file: do not share one database over a network drive
  between several computers at once.
- This is a shop ledger, not tax/accounting software; keep your official
  invoices and tax records as your local rules require.

## License

MIT — see [LICENSE](LICENSE). Developer: **Zeraig Amine**.
