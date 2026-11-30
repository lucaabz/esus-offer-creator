import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from test_checks import valid_invoice, rounding_invoice
from bridge import dispatch
from zugferd import build_cii, export_zugferd
from pypdf import PdfReader
from unittest.mock import patch
from zugferd import ZugferdResult

ROOT = Path(__file__).resolve().parent


class BridgeTests(unittest.TestCase):
    def test_rounding_exports_require_one_off_confirmation_and_keep_data(self):
        for target, extension in [("XRechnung", "xml"), ("ZUGFeRD EN16931", "pdf")]:
            with self.subTest(target=target), tempfile.TemporaryDirectory(dir=ROOT) as directory:
                inv = rounding_invoice("-0.06")
                before = inv.to_dict()
                destination = Path(directory) / ("rounding." + extension)
                request = {"action":"export", "dataDir":directory, "invoice":before,
                           "path":str(destination), "target":target}
                blocked = dispatch(request)
                self.assertFalse(blocked["valid"])
                self.assertEqual("-0.06", blocked["rounding_confirmation"]["difference"])
                self.assertFalse(destination.exists())
                accepted = dispatch({**request, "allow_rounding":True})
                self.assertTrue(accepted["valid"], accepted)
                self.assertTrue(destination.exists())
                self.assertTrue(accepted["warnings"])
                report = json.loads(destination.with_suffix(".validation.json").read_text(encoding="utf-8"))
                self.assertEqual(accepted["warnings"], report["warnings"])
                if extension == "pdf":
                    xml = list(PdfReader(destination).attachments["factur-x.xml"])[0]
                else:
                    xml = destination.read_bytes()
                self.assertIn(b"112.52", xml)
                self.assertIn(b"705.06", xml)
                self.assertEqual(before, inv.to_dict())
                self.assertFalse(dispatch(request)["valid"], "Confirmation must not persist")

    def test_rounding_confirmation_does_not_disable_other_or_official_checks(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            request = {"action":"export", "dataDir":directory, "target":"ZUGFeRD EN16931",
                       "path":str(Path(directory)/"blocked.pdf"), "allow_rounding":True}
            inv = rounding_invoice()
            inv.buyer.name = ""
            blocked = dispatch({**request,"invoice":inv.to_dict()})
            self.assertFalse(blocked["valid"])
            self.assertNotIn("rounding_confirmation", blocked)
            inv = rounding_invoice("5.00")
            self.assertFalse(dispatch({**request,"invoice":inv.to_dict()})["valid"])
            with patch("zugferd.validate_cii", return_value=ZugferdResult(errors=["Official rule failure"])) as validator:
                result = dispatch({**request,"invoice":rounding_invoice().to_dict()})
                validator.assert_called_once()
                self.assertFalse(result["valid"])
                self.assertIn("Official rule failure", result["errors"])
            self.assertFalse(Path(request["path"]).exists())

    def test_portable_process_defaults_and_preview_missing_file(self):
        request = {"action": "defaults", "dataDir": str(ROOT / "test-data")}
        process = subprocess.run([str(ROOT.parent / "runtime/python/python.exe"), "-I", str(ROOT / "bridge.py")], input=json.dumps(request).encode(), capture_output=True, check=True)
        result = json.loads(process.stdout)
        self.assertTrue(result["ok"], result)
        self.assertEqual("verkauf@esus-it.de", result["result"]["seller"]["endpoint"])

    def test_saved_seller_profile_is_local_and_reloaded(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            inv = valid_invoice().to_dict()
            inv["contact_name"] = "Test Contact"
            dispatch({"action": "saveSeller", "dataDir": directory, "invoice": inv})
            result = dispatch({"action": "defaults", "dataDir": directory})
            self.assertEqual("Test Contact", result["contact_name"])

    def test_languages_keep_same_embedded_xml_and_pass_pdfa(self):
        inv = valid_invoice()
        inv.lines[0].description = "Originaltext bleibt unverändert: Arbeitsspeicher"
        expected = build_cii(inv)
        samples = ROOT.parent / "tests/pdf-samples"
        samples.mkdir(exist_ok=True)
        for language, title in [("de", "RECHNUNG"), ("en", "INVOICE"), ("pl", "FAKTURA"), ("hu", "SZÁMLA")]:
            with self.subTest(language=language):
                target = samples / (language + ".pdf")
                result = export_zugferd(inv, target, language=language)
                self.assertTrue(result.valid, result.summary())
                reader = PdfReader(target)
                self.assertEqual(expected, list(reader.attachments["factur-x.xml"])[0])
                text = "\n".join(page.extract_text() for page in reader.pages)
                self.assertIn(title, text.upper())
                self.assertIn(inv.lines[0].description, " ".join(text.split()))
                self.assertNotIn("\x00", text)

    def test_invalid_export_does_not_write_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            inv = valid_invoice().to_dict(); inv["net_total"] = "1.00"
            target = Path(directory)/"blocked.xml"
            result = dispatch({"action": "export", "dataDir": directory, "invoice": inv, "path": str(target)})
            self.assertFalse(result["valid"])
            self.assertFalse(target.exists())
