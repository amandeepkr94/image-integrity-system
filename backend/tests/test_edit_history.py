import io
import unittest

from PIL import Image, PngImagePlugin

from app.services.integrity import analyze_metadata_integrity
from app.services.metadata import extract_metadata


class EditHistoryTests(unittest.TestCase):
    def test_recorded_changes_and_clean_control(self):
        packet = """<x xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
            xmlns:mm="http://ns.adobe.com/xap/1.0/mm/"
            xmlns:e="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#">
            <mm:History><rdf:Seq><rdf:li e:changed="/metadata/exif;/content"/>
            </rdf:Seq></mm:History></x>"""
        for value, expected in [(packet, ["metadata", "content"]), ("<x/>", [])]:
            info = PngImagePlugin.PngInfo()
            info.add_itxt("XML:com.adobe.xmp", value)
            data = io.BytesIO()
            Image.new("RGB", (16, 16)).save(data, format="PNG", pnginfo=info)
            metadata = extract_metadata(data.getvalue(), "sample.png", "PNG")
            self.assertEqual(metadata["xmp_history_changes"], expected)
            checks = analyze_metadata_integrity(metadata)["checks"]
            self.assertEqual(sum(c.get("source") == "XMP History" for c in checks), len(expected))
