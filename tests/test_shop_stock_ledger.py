"""Tests for Shop Stock Ledger. Developer: Zeraig Amine."""

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import shop_stock_ledger as ssl


class ShopTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "shop.db"
        self.conn = ssl.connect(self.db)
        ssl.add_product(self.conn, "MILK1", "Milk 1L", "12.50", cost="9.00",
                        stock=20, low_stock=5)
        ssl.add_product(self.conn, "BREAD", "Bread loaf", "3.00", cost="1.80",
                        stock=4, low_stock=5)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class MoneyTests(unittest.TestCase):
    def test_money_round_trip(self):
        self.assertEqual(ssl.money_to_cents("12.50"), 1250)
        self.assertEqual(ssl.cents_to_money(1250), "12.50")

    def test_money_rounds_half_up(self):
        self.assertEqual(ssl.money_to_cents("1.005"), 101)

    def test_money_negative_format(self):
        self.assertEqual(ssl.cents_to_money(-305), "-3.05")

    def test_money_invalid(self):
        with self.assertRaises(ssl.ShopError):
            ssl.money_to_cents("abc")


class ProductTests(ShopTestCase):
    def test_add_and_get(self):
        product = ssl.get_product(self.conn, "MILK1")
        self.assertEqual(product["stock"], 20)
        self.assertEqual(product["price_cents"], 1250)

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ssl.ShopError):
            ssl.add_product(self.conn, "MILK1", "Other", "1.00")

    def test_negative_price_rejected(self):
        with self.assertRaises(ssl.ShopError):
            ssl.add_product(self.conn, "X1", "Thing", "-1.00")

    def test_unknown_sku(self):
        with self.assertRaises(ssl.ShopError):
            ssl.get_product(self.conn, "NOPE")

    def test_low_stock_listing(self):
        low = [p["sku"] for p in ssl.list_products(self.conn, low_only=True)]
        self.assertEqual(low, ["BREAD"])

    def test_adjust_stock(self):
        product = ssl.adjust_stock(self.conn, "BREAD", 10, "delivery")
        self.assertEqual(product["stock"], 14)

    def test_adjust_below_zero_rejected(self):
        with self.assertRaises(ssl.ShopError):
            ssl.adjust_stock(self.conn, "BREAD", -99)


class SaleTests(ShopTestCase):
    def test_parse_items_merges_duplicates(self):
        self.assertEqual(ssl.parse_sale_items(["A:1", "B:2", "A:3"]),
                         [("A", 4), ("B", 2)])

    def test_parse_items_invalid(self):
        for bad in (["A"], ["A:0"], ["A:x"], [":2"]):
            with self.assertRaises(ssl.ShopError):
                ssl.parse_sale_items(bad)

    def test_full_payment_sale(self):
        invoice = ssl.create_sale(self.conn, [("MILK1", 2), ("BREAD", 1)])
        self.assertEqual(invoice["total_cents"], 2800)
        self.assertEqual(invoice["due_cents"], 0)
        self.assertEqual(ssl.get_product(self.conn, "MILK1")["stock"], 18)

    def test_credit_sale_and_balance(self):
        invoice = ssl.create_sale(self.conn, [("MILK1", 4)],
                                  customer="Sara", paid="20.00")
        self.assertEqual(invoice["due_cents"], 3000)
        self.assertEqual(ssl.customer_balance(self.conn, "Sara"), 3000)

    def test_credit_requires_customer(self):
        with self.assertRaises(ssl.ShopError):
            ssl.create_sale(self.conn, [("MILK1", 1)], paid="1.00")

    def test_overpayment_rejected(self):
        with self.assertRaises(ssl.ShopError):
            ssl.create_sale(self.conn, [("BREAD", 1)], paid="99.00")

    def test_insufficient_stock_rejected_and_unchanged(self):
        with self.assertRaises(ssl.ShopError):
            ssl.create_sale(self.conn, [("BREAD", 99)])
        self.assertEqual(ssl.get_product(self.conn, "BREAD")["stock"], 4)

    def test_payment_reduces_balance(self):
        ssl.create_sale(self.conn, [("MILK1", 4)], customer="Sara", paid="20.00")
        self.assertEqual(ssl.record_payment(self.conn, "Sara", "30.00"), 0)

    def test_payment_above_balance_rejected(self):
        with self.assertRaises(ssl.ShopError):
            ssl.record_payment(self.conn, "Ghost", "1.00")

    def test_unknown_invoice(self):
        with self.assertRaises(ssl.ShopError):
            ssl.get_invoice(self.conn, 999)


class ReportAndIoTests(ShopTestCase):
    def test_daily_report(self):
        ssl.create_sale(self.conn, [("MILK1", 2)], customer="Omar", paid="10.00")
        report = ssl.daily_report(self.conn)
        self.assertEqual(report["invoices"], 1)
        self.assertEqual(report["sales_cents"], 2500)
        self.assertEqual(report["credit_cents"], 1500)
        self.assertEqual(report["gross_profit_cents"], 700)
        self.assertIn("BREAD", report["low_stock"])

    def test_daily_report_bad_date(self):
        with self.assertRaises(ssl.ShopError):
            ssl.daily_report(self.conn, "19/12/2026")

    def test_import_export_csv_round_trip(self):
        source = Path(self.tmp.name) / "in.csv"
        source.write_text(
            "sku,name,price,cost,stock,unit,low_stock\n"
            "EGGS,Eggs 12,18.00,13.50,30,box,6\n", encoding="utf-8")
        self.assertEqual(ssl.import_csv(self.conn, source), 1)
        out = Path(self.tmp.name) / "out.csv"
        self.assertEqual(ssl.export_csv(self.conn, out), 3)
        with out.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        eggs = [r for r in rows if r["sku"] == "EGGS"][0]
        self.assertEqual(eggs["price"], "18.00")
        self.assertEqual(eggs["stock"], "30")

    def test_import_bad_header(self):
        bad = Path(self.tmp.name) / "bad.csv"
        bad.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
        with self.assertRaises(ssl.ShopError):
            ssl.import_csv(self.conn, bad)

    def test_invoice_html_escapes_and_totals(self):
        ssl.add_product(self.conn, "XSS", "<script>alert(1)</script>", "5.00", stock=2)
        invoice = ssl.create_sale(self.conn, [("XSS", 1)], customer="<b>Eve</b>")
        page = ssl.invoice_html(invoice, shop_name="Corner & Co", currency="MAD")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("Total: 5.00 MAD", page)
        self.assertIn("Zeraig Amine", page)

    def test_cli_end_to_end(self):
        db = str(Path(self.tmp.name) / "cli.db")
        self.assertEqual(ssl.main(["--db", db, "add-product", "TEA", "Tea 250g",
                                   "25.00", "--cost", "18.00", "--stock", "10"]), 0)
        self.assertEqual(ssl.main(["--db", db, "sell", "TEA:2",
                                   "--customer", "Yassine", "--paid", "30.00"]), 0)
        self.assertEqual(ssl.main(["--db", db, "balances"]), 0)
        self.assertEqual(ssl.main(["--db", db, "sell", "TEA:99"]), 1)


if __name__ == "__main__":
    unittest.main()
