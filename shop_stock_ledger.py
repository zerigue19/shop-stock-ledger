#!/usr/bin/env python3
"""Shop Stock Ledger - offline inventory, invoices and customer credit.

Developer: Zeraig Amine
License: MIT

A zero-dependency command line tool for small shops. All data lives in a
single local SQLite file: products, stock movements, sales invoices and
customer credit balances. No network, no account, no subscription.
Money is handled with Decimal and stored as integer minor units (cents),
so totals never drift from binary floating point rounding.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import sqlite3
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

__version__ = "1.0.0"
DEVELOPER = "Zeraig Amine"
MAX_IMPORT_ROWS = 100_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'pcs',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    stock INTEGER NOT NULL DEFAULT 0,
    low_stock INTEGER NOT NULL DEFAULT 5
);
CREATE TABLE IF NOT EXISTS customers (
    name TEXT PRIMARY KEY,
    phone TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    customer TEXT NOT NULL DEFAULT '',
    total_cents INTEGER NOT NULL,
    paid_cents INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS invoice_lines (
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    price_cents INTEGER NOT NULL,
    cost_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    sku TEXT NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    customer TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""


class ShopError(Exception):
    """User-facing error with a clear message."""


def money_to_cents(text: str) -> int:
    try:
        value = Decimal(str(text).strip())
    except (InvalidOperation, AttributeError):
        raise ShopError(f"invalid amount: {text!r}")
    if not value.is_finite():
        raise ShopError(f"invalid amount: {text!r}")
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def add_product(conn, sku, name, price, cost="0", stock=0, unit="pcs", low_stock=5):
    sku = sku.strip()
    if not sku:
        raise ShopError("SKU must not be empty")
    if not name.strip():
        raise ShopError("product name must not be empty")
    price_cents, cost_cents = money_to_cents(price), money_to_cents(cost)
    if price_cents < 0 or cost_cents < 0:
        raise ShopError("price and cost must not be negative")
    if stock < 0 or low_stock < 0:
        raise ShopError("stock and low-stock threshold must not be negative")
    try:
        conn.execute(
            "INSERT INTO products VALUES (?,?,?,?,?,?,?)",
            (sku, name.strip(), unit, cost_cents, price_cents, stock, low_stock),
        )
    except sqlite3.IntegrityError:
        raise ShopError(f"SKU already exists: {sku}")
    if stock:
        conn.execute(
            "INSERT INTO movements(created_at,sku,delta,reason) VALUES (?,?,?,?)",
            (_now(), sku, stock, "initial stock"),
        )
    conn.commit()
    return get_product(conn, sku)


def get_product(conn, sku):
    row = conn.execute("SELECT * FROM products WHERE sku=?", (sku,)).fetchone()
    if row is None:
        raise ShopError(f"unknown SKU: {sku}")
    return dict(row)


def list_products(conn, low_only=False):
    query = "SELECT * FROM products"
    if low_only:
        query += " WHERE stock <= low_stock"
    return [dict(r) for r in conn.execute(query + " ORDER BY sku")]


def adjust_stock(conn, sku, delta, reason="adjustment"):
    product = get_product(conn, sku)
    new_stock = product["stock"] + delta
    if new_stock < 0:
        raise ShopError(
            f"stock for {sku} would become negative ({product['stock']} + {delta})"
        )
    conn.execute("UPDATE products SET stock=? WHERE sku=?", (new_stock, sku))
    conn.execute(
        "INSERT INTO movements(created_at,sku,delta,reason) VALUES (?,?,?,?)",
        (_now(), sku, delta, reason),
    )
    conn.commit()
    return get_product(conn, sku)


def parse_sale_items(specs):
    """Parse ['SKU:2', 'SKU2:1'] into [(sku, qty), ...] merging duplicates."""
    merged: dict[str, int] = {}
    for spec in specs:
        if ":" not in spec:
            raise ShopError(f"sale item must look like SKU:QTY, got {spec!r}")
        sku, _, qty_text = spec.rpartition(":")
        sku = sku.strip()
        try:
            qty = int(qty_text)
        except ValueError:
            raise ShopError(f"invalid quantity in {spec!r}")
        if not sku or qty <= 0:
            raise ShopError(f"invalid sale item: {spec!r}")
        merged[sku] = merged.get(sku, 0) + qty
    if not merged:
        raise ShopError("a sale needs at least one item")
    return sorted(merged.items())


def create_sale(conn, items, customer="", paid=None, note=""):
    """Create an invoice, decrement stock atomically, record credit.

    items: list of (sku, qty). paid: amount text; defaults to full total.
    Any unpaid remainder becomes customer credit, so a customer name is
    required when paid < total.
    """
    lines = []
    total = 0
    for sku, qty in items:
        product = get_product(conn, sku)
        if product["stock"] < qty:
            raise ShopError(
                f"not enough stock for {sku}: have {product['stock']}, need {qty}"
            )
        lines.append((product, qty))
        total += product["price_cents"] * qty
    paid_cents = total if paid is None else money_to_cents(paid)
    if paid_cents < 0:
        raise ShopError("paid amount must not be negative")
    if paid_cents > total:
        raise ShopError(
            f"paid {cents_to_money(paid_cents)} exceeds total {cents_to_money(total)}"
        )
    customer = customer.strip()
    if paid_cents < total and not customer:
        raise ShopError("a customer name is required when part of the sale is on credit")
    try:
        if customer:
            conn.execute("INSERT OR IGNORE INTO customers(name) VALUES (?)", (customer,))
        cur = conn.execute(
            "INSERT INTO invoices(created_at,customer,total_cents,paid_cents,note)"
            " VALUES (?,?,?,?,?)",
            (_now(), customer, total, paid_cents, note),
        )
        invoice_id = cur.lastrowid
        for product, qty in lines:
            conn.execute(
                "INSERT INTO invoice_lines VALUES (?,?,?,?,?,?)",
                (invoice_id, product["sku"], product["name"], qty,
                 product["price_cents"], product["cost_cents"]),
            )
            conn.execute(
                "UPDATE products SET stock = stock - ? WHERE sku=?",
                (qty, product["sku"]),
            )
            conn.execute(
                "INSERT INTO movements(created_at,sku,delta,reason) VALUES (?,?,?,?)",
                (_now(), product["sku"], -qty, f"sale invoice #{invoice_id}"),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_invoice(conn, invoice_id)


def get_invoice(conn, invoice_id):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if row is None:
        raise ShopError(f"unknown invoice: {invoice_id}")
    invoice = dict(row)
    invoice["lines"] = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY sku", (invoice_id,)
        )
    ]
    invoice["due_cents"] = invoice["total_cents"] - invoice["paid_cents"]
    return invoice


def customer_balance(conn, customer):
    """Credit owed by a customer: unpaid invoice remainders minus payments."""
    owed = conn.execute(
        "SELECT COALESCE(SUM(total_cents - paid_cents),0) FROM invoices WHERE customer=?",
        (customer,),
    ).fetchone()[0]
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount_cents),0) FROM payments WHERE customer=?",
        (customer,),
    ).fetchone()[0]
    return int(owed) - int(paid)


def record_payment(conn, customer, amount, note=""):
    customer = customer.strip()
    if not customer:
        raise ShopError("customer name is required")
    amount_cents = money_to_cents(amount)
    if amount_cents <= 0:
        raise ShopError("payment amount must be positive")
    balance = customer_balance(conn, customer)
    if amount_cents > balance:
        raise ShopError(
            f"payment {cents_to_money(amount_cents)} exceeds balance "
            f"{cents_to_money(balance)} for {customer}"
        )
    conn.execute("INSERT OR IGNORE INTO customers(name) VALUES (?)", (customer,))
    conn.execute(
        "INSERT INTO payments(created_at,customer,amount_cents,note) VALUES (?,?,?,?)",
        (_now(), customer, amount_cents, note),
    )
    conn.commit()
    return customer_balance(conn, customer)


def list_balances(conn):
    names = [r[0] for r in conn.execute("SELECT name FROM customers ORDER BY name")]
    return [(name, customer_balance(conn, name)) for name in names]


def daily_report(conn, day=None):
    day = day or date.today().isoformat()
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ShopError(f"invalid date (expected YYYY-MM-DD): {day!r}")
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(total_cents),0), COALESCE(SUM(paid_cents),0)"
        " FROM invoices WHERE substr(created_at,1,10)=?",
        (day,),
    ).fetchone()
    profit = conn.execute(
        "SELECT COALESCE(SUM((l.price_cents - l.cost_cents) * l.qty),0)"
        " FROM invoice_lines l JOIN invoices i ON i.id = l.invoice_id"
        " WHERE substr(i.created_at,1,10)=?",
        (day,),
    ).fetchone()[0]
    stock_value = conn.execute(
        "SELECT COALESCE(SUM(cost_cents * stock),0) FROM products"
    ).fetchone()[0]
    return {
        "date": day,
        "invoices": row[0],
        "sales_cents": int(row[1]),
        "collected_cents": int(row[2]),
        "credit_cents": int(row[1]) - int(row[2]),
        "gross_profit_cents": int(profit),
        "stock_value_at_cost_cents": int(stock_value),
        "low_stock": [p["sku"] for p in list_products(conn, low_only=True)],
    }


def import_csv(conn, path):
    """Import products from CSV with header sku,name,price[,cost,stock,unit,low_stock]."""
    path = Path(path)
    if not path.is_file():
        raise ShopError(f"file not found: {path}")
    added = 0
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"sku", "name", "price"}
        if reader.fieldnames is None or not required.issubset(
            {f.strip().lower() for f in reader.fieldnames}
        ):
            raise ShopError("CSV header must include sku,name,price")
        for line_no, raw in enumerate(reader, start=2):
            if line_no - 1 > MAX_IMPORT_ROWS:
                raise ShopError(f"import exceeds {MAX_IMPORT_ROWS} rows")
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            if not row.get("sku"):
                continue
            try:
                add_product(
                    conn,
                    row["sku"],
                    row["name"],
                    row["price"],
                    cost=row.get("cost") or "0",
                    stock=int(row.get("stock") or 0),
                    unit=row.get("unit") or "pcs",
                    low_stock=int(row.get("low_stock") or 5),
                )
            except (ValueError, ShopError) as exc:
                raise ShopError(f"line {line_no}: {exc}")
            added += 1
    return added


def export_csv(conn, path):
    products = list_products(conn)
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sku", "name", "unit", "cost", "price", "stock", "low_stock"])
        for p in products:
            writer.writerow([
                p["sku"], p["name"], p["unit"], cents_to_money(p["cost_cents"]),
                cents_to_money(p["price_cents"]), p["stock"], p["low_stock"],
            ])
    return len(products)


def invoice_html(invoice, shop_name="My Shop", currency=""):
    rows = "\n".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(line["sku"]), html.escape(line["name"]), line["qty"],
            cents_to_money(line["price_cents"]),
            cents_to_money(line["price_cents"] * line["qty"]),
        )
        for line in invoice["lines"]
    )
    cur = f" {html.escape(currency)}" if currency else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Invoice #{invoice['id']} - {html.escape(shop_name)}</title>
<style>body{{font-family:sans-serif;margin:2em}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #999;padding:.4em;text-align:left}}.total{{font-weight:bold}}</style>
</head><body>
<h1>{html.escape(shop_name)}</h1>
<p>Invoice #{invoice['id']} &middot; {html.escape(invoice['created_at'])}<br>
Customer: {html.escape(invoice['customer'] or 'Walk-in')}</p>
<table><tr><th>SKU</th><th>Item</th><th>Qty</th><th>Price</th><th>Amount</th></tr>
{rows}
</table>
<p class="total">Total: {cents_to_money(invoice['total_cents'])}{cur}<br>
Paid: {cents_to_money(invoice['paid_cents'])}{cur}<br>
Due: {cents_to_money(invoice['due_cents'])}{cur}</p>
<p><small>Generated by Shop Stock Ledger, developer {DEVELOPER}.</small></p>
</body></html>
"""


def _print_product(p):
    flag = "  LOW" if p["stock"] <= p["low_stock"] else ""
    print(f"{p['sku']:<14} {p['name']:<28} stock={p['stock']:>6} {p['unit']:<6}"
          f" price={cents_to_money(p['price_cents']):>10}"
          f" cost={cents_to_money(p['cost_cents']):>10}{flag}")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="shop_stock_ledger",
        description="Offline inventory, invoices and customer credit for small shops. "
                    f"Developer: {DEVELOPER}.",
    )
    parser.add_argument("--db", default="shop.db", help="SQLite database file (default shop.db)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add-product", help="add a product")
    p.add_argument("sku"); p.add_argument("name"); p.add_argument("price")
    p.add_argument("--cost", default="0"); p.add_argument("--stock", type=int, default=0)
    p.add_argument("--unit", default="pcs"); p.add_argument("--low-stock", type=int, default=5)

    p = sub.add_parser("list", help="list products")
    p.add_argument("--low", action="store_true", help="only low-stock products")

    p = sub.add_parser("adjust", help="adjust stock by a signed delta, e.g. +20 or -3")
    p.add_argument("sku"); p.add_argument("delta", type=int)
    p.add_argument("--reason", default="adjustment")

    p = sub.add_parser("sell", help="create a sale invoice, items as SKU:QTY")
    p.add_argument("items", nargs="+")
    p.add_argument("--customer", default="")
    p.add_argument("--paid", default=None, help="amount paid now; remainder is credit")
    p.add_argument("--note", default="")

    p = sub.add_parser("invoice", help="show an invoice")
    p.add_argument("id", type=int)
    p.add_argument("--html", metavar="FILE", help="also write a printable HTML invoice")
    p.add_argument("--shop", default="My Shop"); p.add_argument("--currency", default="")

    p = sub.add_parser("pay", help="record a customer credit payment")
    p.add_argument("customer"); p.add_argument("amount"); p.add_argument("--note", default="")

    sub.add_parser("balances", help="show customer credit balances")

    p = sub.add_parser("report", help="daily sales report")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (default today)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("import", help="import products from CSV")
    p.add_argument("file")
    p = sub.add_parser("export", help="export products to CSV")
    p.add_argument("file")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    conn = connect(args.db)
    try:
        if args.command == "add-product":
            _print_product(add_product(conn, args.sku, args.name, args.price,
                                       args.cost, args.stock, args.unit, args.low_stock))
        elif args.command == "list":
            products = list_products(conn, low_only=args.low)
            for product in products:
                _print_product(product)
            print(f"{len(products)} product(s)")
        elif args.command == "adjust":
            _print_product(adjust_stock(conn, args.sku, args.delta, args.reason))
        elif args.command == "sell":
            invoice = create_sale(conn, parse_sale_items(args.items),
                                  args.customer, args.paid, args.note)
            for line in invoice["lines"]:
                print(f"{line['sku']:<14} x{line['qty']:<4} "
                      f"{cents_to_money(line['price_cents'] * line['qty']):>10}")
            print(f"Invoice #{invoice['id']}  total={cents_to_money(invoice['total_cents'])}"
                  f"  paid={cents_to_money(invoice['paid_cents'])}"
                  f"  due={cents_to_money(invoice['due_cents'])}")
        elif args.command == "invoice":
            invoice = get_invoice(conn, args.id)
            print(json.dumps(invoice, indent=2, ensure_ascii=False))
            if args.html:
                Path(args.html).write_text(
                    invoice_html(invoice, args.shop, args.currency), encoding="utf-8")
                print(f"HTML invoice written to {args.html}")
        elif args.command == "pay":
            balance = record_payment(conn, args.customer, args.amount, args.note)
            print(f"{args.customer} balance: {cents_to_money(balance)}")
        elif args.command == "balances":
            for name, balance in list_balances(conn):
                print(f"{name:<28} {cents_to_money(balance):>12}")
        elif args.command == "report":
            report = daily_report(conn, args.date)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print(f"Date: {report['date']}  invoices: {report['invoices']}")
                print(f"Sales: {cents_to_money(report['sales_cents'])}  "
                      f"collected: {cents_to_money(report['collected_cents'])}  "
                      f"on credit: {cents_to_money(report['credit_cents'])}")
                print(f"Gross profit: {cents_to_money(report['gross_profit_cents'])}  "
                      f"stock value at cost: "
                      f"{cents_to_money(report['stock_value_at_cost_cents'])}")
                print("Low stock: " + (", ".join(report["low_stock"]) or "none"))
        elif args.command == "import":
            print(f"Imported {import_csv(conn, args.file)} product(s)")
        elif args.command == "export":
            print(f"Exported {export_csv(conn, args.file)} product(s) to {args.file}")
    except ShopError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
