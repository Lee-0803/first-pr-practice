import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import matcha_monitor as mm

# Trimmed copy of the real catalog markup (Dec 2026).
CATALOG_HTML = """
<html><head><title>Matcha</title></head><body>
<ul class="products">
<li class="navi navi-products"><a href="/x">nav</a></li>
<li class="product product-type-variable status-publish first" id="item-352">
 <a class="woocommerce-loop-product__link" href="https://www.marukyu-koyamaen.co.jp/english/shop/products/1141020c1" title="Unkaku">
 <span class="product-flashs"><span class="product-flash">Principal matcha</span></span>
 <div class="product-image"><img src="a.jpg" alt="" /></div>
 <div class="product-name"><h4>Unkaku</h4></div>
 <div class="product-price price"><span>&yen;3,700</span></div> </a></li>
<li class="product product-type-variable status-publish " id="item-379">
 <a class="woocommerce-loop-product__link" href="/english/shop/products/1171020c1" title="Yugen">
 <div class="product-name"><h4>Yugen</h4></div> </a></li>
</ul></body></html>
"""

PRICE = ('<span class="woocs_price_code woocs_price_JPY" data-product-id="1">'
         '<span class="woocommerce-Price-amount amount"><bdi>&yen;3,700</bdi></span></span>')


def row(vid, sku, size, extra=""):
    return (f'<div class="product-form-row product-form-row-{vid}" data-variation_id="{vid}">'
            '<div class="woocommerce-variation single_variation product-form-info-block">'
            f'<div class="product-attributes"><dl class="pa pa-sku"><dt>SKU</dt><dd>{sku}</dd></dl>'
            f'<dl class="pa pa-size"><dt>Size</dt><dd>{size}</dd></dl></div>'
            f'<div class="price">{PRICE}</div></div>{extra}</div>')


TAIL = '<label class="woocs_auto_switcher"><p>Select currency</p></label><p>Sold out notice elsewhere</p>'

# Real guest-view markup: no stock info, login notice instead.
GUEST_PRODUCT_HTML = (
    '<div class="variations_form cart" >' + row(16920, "1141020C1", "20g can")
    + '<p class="notice"><strong>You must <a href="https://example/account">register and login</a>'
    ' to shop.</strong></p></div>' + TAIL
)

# Logged-in view (markers assumed: standard WooCommerce stock / cart markup).
MEMBER_PRODUCT_HTML = (
    '<div class="variations_form cart" >'
    + row(16920, "1141020C1", "20g can", '<p class="stock out-of-stock">Out of stock</p>')
    + row(16921, "1141040C1", "40g can",
          '<input type="number" name="quantity" value="1"><button class="add_to_cart">Add to cart</button>')
    + row(16922, "1141100C1", "100g can")
    + '</div>' + TAIL
)


# Trimmed copy of the real logged-in product page (Unkaku, Dec 2026): 40g in stock, rest sold out.
def real_row(vid, sku, size, in_stock):
    if in_stock:
        block = ('<p class="stock in-stock">In stock</p><div class="quantity quantity-select-wrap">'
                 '<select name="quantity[size]" class="qty quantity-select"><option value="1">1</option>'
                 '</select></div> <button type="submit" class="single_add_to_cart_button button">Add to cart</button>')
    else:
        block = ('<p class="stock out-of-stock">Out of stock</p> <button type="submit" '
                 'class="single_add_to_cart_button button" disabled="">Add to cart</button>')
    return (f'<div class="product-form-row woocommerce-variation woocommerce-variation-{vid}" '
            f'data-variation_id="{vid}"><div class="product-form-info-block"><div class="product-attributes">'
            f'<dl class="pa pa-sku"><dt>SKU</dt><dd>{sku}</dd></dl><dl class="pa pa-size"><dt>Size</dt>'
            f'<dd>{size}</dd></dl></div><div class="price">{PRICE}</div></div>'
            '<div class="product-form-input-block woocommerce-variation-add-to-cart variations_button">'
            f'{block}</div></div>')


REAL_MEMBER_HTML = (
    '<div class="woocommerce-info">Some Matcha products maybe temporarily marked as sold out.</div>'
    '<form class="variations_form cart" method="post" data-product_id="352" data-product_title="Unkaku">'
    '<div class="product-form-rows">'
    + real_row(16920, "1141020C1", "20g can", False)
    + real_row(16921, "1141040C1", "40g can", True)
    + real_row(16922, "1141100C1", "100g can", False)
    + real_row(16923, "1141100C6", "100g bag", False)
    + '</div> <input type="hidden" class="quantity" name="quantity" value="0">'
    '<input type="hidden" class="add-to-cart" name="add-to-cart" value="352"></form>' + TAIL
)


def ship_dropdown(codes):
    """Real 'Calculate Shipping & Handling Fee' dropdown markup (Dec 2026)."""
    names = {"CH": "Switzerland", "TW": "Taiwan", "TH": "Thailand", "US": "United States (US)"}
    opts = "".join(f'<option value="{c}" >{names[c]}</option>' for c in codes)
    return ('<section class="shipping-calculator-form" id="shipping-calculator-form">'
            '<p class="form-row" id="calc_shipping_country_field"><label for="calc_shipping_country">'
            'Country / region</label> <select name="calc_shipping_country" id="calc_shipping_country" '
            'class="country_to_state country_select" rel="calc_shipping_state">'
            '<option value="default">Select a country / region&hellip;</option>'
            f'{opts}</select></p></section>')


NO_TAIWAN = ["CH", "TH", "US"]       # what the shop showed on 2026-12-02
WITH_TAIWAN = ["CH", "TW", "TH", "US"]


class ShippingTests(unittest.TestCase):
    def test_parse_dropdown(self):
        self.assertEqual(mm.parse_ship_countries(ship_dropdown(WITH_TAIWAN))["TW"], "Taiwan")
        self.assertNotIn("TW", mm.parse_ship_countries(ship_dropdown(NO_TAIWAN)))
        self.assertIsNone(mm.parse_ship_countries("<html>no dropdown</html>"))

    def test_taiwan_matched_by_code_or_full_name(self):
        self.assertTrue(mm.ships_to({"TW": "Taiwan"}, "TW"))
        self.assertTrue(mm.ships_to({"XX": "Taiwan, Republic of China"}, "TW"))
        self.assertFalse(mm.ships_to({"TH": "Thailand", "CH": "Switzerland"}, "TW"))

    def _run(self, state, codes, quiet=False, product_html=None, notify_anyway=False):
        url = "https://www.marukyu-koyamaen.co.jp/english/shop/products/1141020c1"
        page = "<title>Unkaku | Matcha</title>" + (product_html or REAL_MEMBER_HTML) + ship_dropdown(codes)
        args = argparse.Namespace(url=mm.DEFAULT_URL, keyword=[], product=[url], delay=0,
                                  state=str(state), dry_run=False, quiet_first_run=quiet,
                                  broadcast=False, country="TW",
                                  notify_without_shipping=notify_anyway)
        with mock.patch.object(mm, "fetch", return_value=page), \
             mock.patch.object(mm, "send_line_push") as push, \
             mock.patch.object(mm, "log"):
            mm.check_once(args, "token", "Uxxx", "cookie", sleep=lambda s: None)
        return [c.args[2] for c in push.call_args_list]

    ALL_OUT = REAL_MEMBER_HTML.replace('stock in-stock">In stock', 'stock out-of-stock">Out of stock')

    def test_restock_while_taiwan_closed_is_silent_then_sent_when_it_opens(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "s.json"
            self.assertEqual(self._run(state, NO_TAIWAN), [])        # 40g in stock, can't ship
            self.assertEqual(self._run(state, NO_TAIWAN), [])        # still closed
            msgs = self._run(state, WITH_TAIWAN)                     # Taiwan opens
            self.assertEqual(len(msgs), 1)
            self.assertIn("開放寄送台灣", msgs[0])
            self.assertIn("雲鶴 Unkaku 40g can", msgs[0])
            self.assertNotIn("20g", msgs[0])
            self.assertEqual(self._run(state, WITH_TAIWAN), [])      # nothing new

    def test_restock_while_taiwan_open_is_sent(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "s.json"
            self.assertEqual(self._run(state, WITH_TAIWAN, product_html=self.ALL_OUT), [])
            msgs = self._run(state, WITH_TAIWAN)                     # 40g restocks
            self.assertEqual(len(msgs), 1)
            self.assertIn("抹茶到貨通知", msgs[0])
            self.assertIn("✅ 目前可以寄送", msgs[0])

    def test_taiwan_opening_with_nothing_in_stock_is_silent(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "s.json"
            self.assertEqual(self._run(state, NO_TAIWAN, product_html=self.ALL_OUT), [])
            self.assertEqual(self._run(state, WITH_TAIWAN, product_html=self.ALL_OUT), [])

    def test_reopening_resends_items_still_in_stock(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "s.json"
            self.assertEqual(len(self._run(state, WITH_TAIWAN)), 1)
            self.assertEqual(self._run(state, NO_TAIWAN), [])
            self.assertEqual(len(self._run(state, WITH_TAIWAN)), 1)

    def test_notify_without_shipping_flag_keeps_old_behaviour(self):
        with tempfile.TemporaryDirectory() as d:
            msgs = self._run(Path(d) / "s.json", NO_TAIWAN, notify_anyway=True)
            self.assertEqual(len(msgs), 1)
            self.assertIn("❌ 目前不開放", msgs[0])

    def test_quiet_first_run_skips_shipping_alert(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self._run(Path(d) / "s.json", WITH_TAIWAN, quiet=True), [])


class CatalogTests(unittest.TestCase):
    def test_parses_product_cards(self):
        products = mm.parse_catalog(CATALOG_HTML)
        self.assertEqual([p.name for p in products], ["Unkaku", "Yugen"])
        self.assertEqual(products[1].url,
                         "https://www.marukyu-koyamaen.co.jp/english/shop/products/1171020c1")

    def test_cloudflare_page_raises_blocked(self):
        with self.assertRaises(mm.BlockedError):
            mm.parse_catalog("<html><head><title>Just a moment...</title></head></html>")

    def test_empty_page_raises_parse_error(self):
        with self.assertRaises(mm.ParseError):
            mm.parse_catalog("<html><body><p>nothing</p></body></html>")

    def test_keyword_filter(self):
        products = mm.filter_products(mm.parse_catalog(CATALOG_HTML), ["yuGEN"])
        self.assertEqual([p.name for p in products], ["Yugen"])


class ProductPageTests(unittest.TestCase):
    product = mm.Product("Unkaku", "https://x/products/1141020c1")

    def test_guest_page_requires_login(self):
        with self.assertRaises(mm.LoginRequiredError):
            mm.parse_product_page(GUEST_PRODUCT_HTML, self.product)

    def test_member_page_per_size_status(self):
        vs = mm.parse_product_page(MEMBER_PRODUCT_HTML, self.product)
        self.assertEqual([(v.sku, v.size, v.status) for v in vs], [
            ("1141020C1", "20g can", mm.OUT_OF_STOCK),
            ("1141040C1", "40g can", mm.IN_STOCK),
            ("1141100C1", "100g can", mm.UNKNOWN),  # page text after the rows is ignored
        ])

    def test_real_member_page(self):
        vs = mm.parse_product_page(REAL_MEMBER_HTML, self.product)
        self.assertEqual([(v.size, v.status) for v in vs], [
            ("20g can", mm.OUT_OF_STOCK),
            ("40g can", mm.IN_STOCK),
            ("100g can", mm.OUT_OF_STOCK),
            ("100g bag", mm.OUT_OF_STOCK),
        ])

    def test_hidden_form_fields_do_not_mark_last_row_in_stock(self):
        html = ('<form class="variations_form cart">' + row(1, "A", "20g")
                + '<input type="hidden" name="quantity" value="0">'
                '<input type="hidden" class="add-to-cart" name="add-to-cart" value="352"></form>')
        self.assertEqual(mm.parse_product_page(html, self.product)[0].status, mm.UNKNOWN)

    def test_disabled_button_is_out_of_stock(self):
        self.assertEqual(mm.detect_stock('<button class="x" disabled>Add</button>'), mm.OUT_OF_STOCK)

    def test_price_markup_is_not_a_marker(self):
        self.assertEqual(mm.detect_stock(row(1, "A", "20g")), mm.UNKNOWN)


class ChineseNameTests(unittest.TestCase):
    def test_label_includes_chinese_name(self):
        for en, zh in [("Unkaku", "雲鶴"), ("Wako", "和光"), ("Yugen", "又玄"),
                       ("Isuzu", "五十嵐"), ("Aoarashi", "青嵐")]:
            v = mm.Variation(en, "u", "s", "20g can", mm.IN_STOCK)
            self.assertEqual(v.label, f"{zh} {en} 20g can")

    def test_unknown_product_keeps_english_name(self):
        self.assertEqual(mm.Variation("Kinrin", "u", "s", "40g can", mm.IN_STOCK).label, "Kinrin 40g can")


class LogicTests(unittest.TestCase):
    def v(self, sku, status):
        return mm.Variation("Wako", "https://x/wako", sku, sku, status)

    def test_restock_detection_and_no_repeat(self):
        now = [self.v("A", mm.IN_STOCK), self.v("B", mm.OUT_OF_STOCK), self.v("C", mm.IN_STOCK)]
        prev = {"A": mm.OUT_OF_STOCK, "C": mm.IN_STOCK}
        self.assertEqual([v.sku for v in mm.find_restocked(now, prev)], ["A"])

    def test_quiet_first_run(self):
        self.assertEqual(mm.find_restocked([self.v("A", mm.IN_STOCK)], {}, notify_first_run=False), [])

    def test_message_groups_links(self):
        msg = mm.build_message([self.v("20g", mm.IN_STOCK), self.v("40g", mm.IN_STOCK)])
        self.assertIn("Wako 20g", msg)
        self.assertEqual(msg.count("https://x/wako"), 1)

    def test_state_keeps_unchecked_entries(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "s.json"
            mm.save_state(path, [self.v("A", mm.IN_STOCK)], {"Z": mm.OUT_OF_STOCK})
            self.assertEqual(mm.load_state(path), {"Z": mm.OUT_OF_STOCK, "A": mm.IN_STOCK})


class LinePushTests(unittest.TestCase):
    def _send(self, to):
        with mock.patch.object(mm.urllib.request, "urlopen") as urlopen:
            mm.send_line_push("tok", to, "hi")
            return urlopen.call_args.args[0]

    def test_push_to_one_user(self):
        req = self._send("Uabc")
        self.assertEqual(req.full_url, mm.LINE_PUSH_URL)
        self.assertEqual(json.loads(req.data)["to"], "Uabc")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")

    def test_broadcast_to_all_friends(self):
        req = self._send(None)
        self.assertEqual(req.full_url, mm.LINE_BROADCAST_URL)
        self.assertNotIn("to", json.loads(req.data))


class CheckOnceTests(unittest.TestCase):
    def test_sends_line_push_once_on_restock(self):
        pages = {
            mm.DEFAULT_URL: CATALOG_HTML,
            "https://www.marukyu-koyamaen.co.jp/english/shop/products/1141020c1": MEMBER_PRODUCT_HTML,
        }
        with tempfile.TemporaryDirectory() as d:
            args = argparse.Namespace(url=mm.DEFAULT_URL, keyword=["Unkaku"], delay=0,
                                      state=str(Path(d) / "s.json"), dry_run=False,
                                      quiet_first_run=False, broadcast=False)
            with mock.patch.object(mm, "fetch", side_effect=lambda url, cookie=None: pages[url]), \
                 mock.patch.object(mm, "send_line_push") as push, \
                 mock.patch.object(mm, "log"):
                mm.check_once(args, "token", "Uxxx", "cookie", sleep=lambda s: None)
                push.assert_called_once()
                self.assertIn("Unkaku 40g can", push.call_args.args[2])
                self.assertNotIn("20g", push.call_args.args[2])
                push.reset_mock()
                mm.check_once(args, "token", "Uxxx", "cookie", sleep=lambda s: None)
                push.assert_not_called()

    def test_product_urls_skip_catalog_and_use_page_title(self):
        url = "https://www.marukyu-koyamaen.co.jp/english/shop/products/1141020c1"
        page = "<html><head><title>Unkaku | Matcha | Marukyu Koyamaen Online Shop</title></head>" + REAL_MEMBER_HTML
        with tempfile.TemporaryDirectory() as d:
            args = argparse.Namespace(url=mm.DEFAULT_URL, keyword=[], product=[url], delay=0,
                                      state=str(Path(d) / "s.json"), dry_run=True,
                                      quiet_first_run=False, broadcast=False)
            fetched = []
            def fake_fetch(u, cookie=None):
                fetched.append(u)
                return page
            with mock.patch.object(mm, "fetch", side_effect=fake_fetch), mock.patch.object(mm, "log"):
                vs = mm.check_once(args, None, None, "cookie", sleep=lambda s: None)
            self.assertEqual(fetched, [url])  # catalog not fetched
            self.assertEqual([v.label for v in vs if v.status == mm.IN_STOCK], ["雲鶴 Unkaku 40g can"])

    def test_broadcast_mode_works_without_user_id(self):
        pages = {
            mm.DEFAULT_URL: CATALOG_HTML,
            "https://www.marukyu-koyamaen.co.jp/english/shop/products/1141020c1": REAL_MEMBER_HTML,
        }
        with tempfile.TemporaryDirectory() as d:
            args = argparse.Namespace(url=mm.DEFAULT_URL, keyword=["Unkaku"], delay=0,
                                      state=str(Path(d) / "s.json"), dry_run=False,
                                      quiet_first_run=False, broadcast=True)
            with mock.patch.object(mm, "fetch", side_effect=lambda url, cookie=None: pages[url]), \
                 mock.patch.object(mm, "send_line_push") as push, \
                 mock.patch.object(mm, "log"):
                mm.check_once(args, "token", None, "cookie", sleep=lambda s: None)
                push.assert_called_once()
                self.assertIsNone(push.call_args.args[1])  # None -> broadcast


if __name__ == "__main__":
    unittest.main()
