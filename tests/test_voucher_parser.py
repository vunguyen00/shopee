import unittest

from voucher_parser import parse_vouchers


class VoucherParserTests(unittest.TestCase):
    def test_requested_example(self):
        text = "Mã JUN2040100 giảm 20% tối đa 40K cho đơn hàng hợp lệ từ 100K"
        result = parse_vouchers(text, "https://shopee.vn/example")
        self.assertEqual(result[0]["code"], "JUN2040100")
        self.assertEqual(result[0]["title"], "Giảm 20% cho đơn từ 100K: JUN2040100")

    def test_requires_space_after_ma(self):
        self.assertEqual(parse_vouchers("MãABC giảm 10% từ 20K"), [])

    def test_deduplicates_code(self):
        text = "Mã ABC giảm 10% từ 20K\nMã ABC giảm 10% từ 20K"
        self.assertEqual(len(parse_vouchers(text)), 1)

    def test_parses_content_split_across_html_lines(self):
        text = "Mã JUN2040100\ngiảm 20% tối đa 40K\ncho đơn hàng hợp lệ từ 100K"
        result = parse_vouchers(text)
        self.assertEqual(result[0]["title"], "Giảm 20% cho đơn từ 100K: JUN2040100")


if __name__ == "__main__":
    unittest.main()
