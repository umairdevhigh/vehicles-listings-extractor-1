import unittest

from bs4 import BeautifulSoup

from worker.parser import (
    _extract_operating_hours,
    _na_if_empty,
    parse_beforward,
    parse_guazi,
    parse_japan_partner,
    parse_jaftim,
)
from worker.utils import classify_listing_category


class ParserRegressionTests(unittest.TestCase):
    def test_zero_is_a_valid_value(self):
        self.assertEqual(_na_if_empty("0"), "0")
        self.assertEqual(_extract_operating_hours("Hour Meter: 0", True), "0")

    def test_beforward_two_label_value_pairs_are_read_without_shifting(self):
        html = """
        <html><head><title>2012 Toyota Harrier</title></head><body>
          <h1>2012 TOYOTA HARRIER HYBRID L</h1>
          <div>SPECS</div>
          <table><tr>
            <td>Ref. No.</td><td>CF960715</td>
            <td>Mileage</td><td>111,267 km</td>
          </tr><tr>
            <td>Engine Size</td><td>3,310cc</td>
            <td>Engine Code</td><td>3MZ-1JM-2FM</td>
          </tr><tr>
            <td>Dimension</td><td>4.75×1.84×1.69 m</td>
            <td>M3</td><td>14.771</td>
          </tr></table>
        </body></html>
        """
        row = parse_beforward(BeautifulSoup(html, "lxml"), "https://www.beforward.jp/toyota/harrier/id/17917978/")
        self.assertEqual(row["specs"]["mileage_km"], "111267")
        self.assertEqual(row["specs"]["engine_size_cc"], "3310")
        self.assertEqual(row["specs"]["engine_code"], "3MZ-1JM-2FM")
        self.assertEqual(row["specs"]["dimension"], "4.75×1.84×1.69 m")
        self.assertEqual(row["specs"]["volume_m3"], "14.771")

    def test_guazi_key_detail_grid_is_extracted(self):
        items = [
            ("Model Year", "2019"), ("Mileage (km)", "81,600"),
            ("Fuel Type", "Gasoline"), ("Transmission", "AT"),
            ("Engine", "1.5T"), ("Horsepower (ps)", "136"),
            ("Drive Train", "Front-engine FWD"), ("Body Style", "SUV"),
            ("Seats", "5"), ("Doors", "5"), ("Exterior Color", "Brown"),
            ("Dimension (mm)", "4565*1821*1624"),
            ("Curb Weight (kg)", "1555"), ("Steering", "Left"),
            ("Location", "Chongqing, China"),
        ]
        html_items = "".join(
            f'<div class="itemText"><span class="label">{label}</span>'
            f'<span class="value"><span class="valueText">{value}</span></span></div>'
            for label, value in items
        )
        html = f"<html><body><h1>BMW X1</h1>{html_items}</body></html>"
        row = parse_guazi(BeautifulSoup(html, "lxml"), "https://en.guazi.com/detail/bmw-x1-2019.html")
        specs = row["specs"]
        self.assertEqual(specs["year"], "2019")
        self.assertEqual(specs["mileage_km"], "81600")
        self.assertEqual(specs["engine_size_cc"], "1500")
        self.assertEqual(specs["horsepower"], "136")
        self.assertEqual(specs["body_type"], "SUV")
        self.assertEqual(specs["body_length"], "4.565")
        self.assertEqual(specs["width"], "1.821")
        self.assertEqual(specs["height"], "1.624")
        self.assertEqual(specs["curb_weight_kg"], "1555")
        self.assertEqual(row["location"], "Chongqing, China")

    def test_japan_partner_hours_are_not_mileage(self):
        html = """
        <html><body><h1>SAKAI TS-30</h1>
        <div>GENERAL CHARACTERISTICS</div>
        <div>Mileage</div><div>801Hr</div>
        <div>Fuel</div><div>Diesel</div>
        <div>Vehicle Type</div><div>Roller</div>
        <div>CONDITION OF VEHICLE</div><div>Used</div>
        </body></html>
        """
        row = parse_japan_partner(BeautifulSoup(html, "lxml"), "https://www.japan-partner.com/Auto/123/Sakai/TS-30/")
        self.assertEqual(row["specs"]["operating_hours"], "801")
        self.assertNotIn("mileage_km", row["specs"])

    def test_jaftim_fuel_type_and_cc_aliases(self):
        html = """
        <html><body><h1>MAN TGX 26 500 2019</h1>
        <table><tr><td>BODY</td><td>Truck</td></tr>
        <tr><td>FUEL TYPE</td><td>Diesel</td></tr>
        <tr><td>CC</td><td>12400</td></tr></table>
        </body></html>
        """
        row = parse_jaftim(BeautifulSoup(html, "lxml"), "https://www.jaftim.com/used-man/tgx-26-500/")
        self.assertEqual(row["specs"]["fuel"], "Diesel")
        self.assertEqual(row["specs"]["engine_size_cc"], "12400")

    def test_machinery_classification_precedes_default_car(self):
        self.assertEqual(classify_listing_category("BOMAG BW 100ADM-5"), "machinery")
        self.assertEqual(classify_listing_category("Sakai TS-30", "Roller"), "machinery")


if __name__ == "__main__":
    unittest.main()
