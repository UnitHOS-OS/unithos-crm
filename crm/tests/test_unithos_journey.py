import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import MagicMock


def _build_frappe_stub():
    frappe_mod = types.ModuleType("frappe")
    frappe_mod.whitelist = lambda *a, **k: (lambda fn: fn)
    frappe_mod._ = lambda s: s
    frappe_mod.MandatoryError = type("MandatoryError", (Exception,), {})
    frappe_mod.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    frappe_mod.throw = lambda msg, exc=Exception: (_ for _ in ()).throw(exc(msg))
    frappe_mod.conf = {}
    frappe_mod.flags = types.SimpleNamespace(from_unithos_sync=False)
    frappe_mod.local = types.SimpleNamespace(site="hotel-test.pms.unithos.com.br")
    frappe_mod.request = None
    frappe_mod.logger = lambda *a, **k: MagicMock()
    frappe_mod.publish_realtime = MagicMock()
    frappe_mod.enqueue = MagicMock()
    frappe_mod.get_all = MagicMock(return_value=[])
    frappe_mod.get_doc = MagicMock()
    frappe_mod.new_doc = MagicMock()
    frappe_mod.delete_doc = MagicMock()

    db = MagicMock()
    db.exists = MagicMock(return_value=False)
    db.has_column = MagicMock(return_value=True)
    db.get_value = MagicMock(return_value=None)
    db.set_value = MagicMock()
    db.count = MagicMock(return_value=0)
    frappe_mod.db = db

    return frappe_mod


def _load_module(name: str, rel_path: str, frappe_stub):
    root = pathlib.Path(__file__).resolve().parents[2]
    path = root / rel_path
    sys.modules["frappe"] = frappe_stub
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestUnithosJourney(unittest.TestCase):
    def setUp(self):
        self.frappe = _build_frappe_stub()
        self.unithos = _load_module("crm.api.unithos", "crm/api/unithos.py", self.frappe)

    def test_phone_variants_brazil(self):
        v13 = self.unithos._phone_variants("+55 85 98765-4321")
        self.assertIn("5585987654321", v13)
        self.assertIn("+5585987654321", v13)
        self.assertIn("005585987654321", v13)
        self.assertIn("558587654321", v13)
        self.assertIn("+558587654321", v13)

        v12 = self.unithos._phone_variants("558587654321")
        self.assertIn("5585987654321", v12)

    def test_phone_variants_international_tourists(self):
        # Germany (+49 and European 0049 exit prefix -> symmetric match)
        de_plus = self.unithos._phone_variants("+49 170 1234567")
        de_00 = self.unithos._phone_variants("0049 170 1234567")
        self.assertIn("491701234567", de_plus)
        self.assertIn("+491701234567", de_plus)
        self.assertIn("00491701234567", de_plus)
        self.assertIn("491701234567", de_00)
        self.assertIn("+491701234567", de_00)
        self.assertIn("00491701234567", de_00)

        # USA (+1)
        us = self.unithos._phone_variants("+1 (305) 555-0199")
        self.assertIn("13055550199", us)
        self.assertIn("+13055550199", us)
        self.assertIn("0013055550199", us)

        # Argentina (+54 9 mobile toggle)
        ar_with_9 = self.unithos._phone_variants("+54 9 11 5555-1234")
        ar_no_9 = self.unithos._phone_variants("+54 11 5555-1234")
        self.assertIn("541155551234", ar_with_9)
        self.assertIn("+541155551234", ar_with_9)
        self.assertIn("5491155551234", ar_no_9)
        self.assertIn("+5491155551234", ar_no_9)

        # Mexico (+52 1 legacy WhatsApp toggle)
        mx_with_1 = self.unithos._phone_variants("+52 1 55 1234 5678")
        mx_no_1 = self.unithos._phone_variants("+52 55 1234 5678")
        self.assertIn("525512345678", mx_with_1)
        self.assertIn("+525512345678", mx_with_1)
        self.assertIn("5215512345678", mx_no_1)
        self.assertIn("+5215512345678", mx_no_1)

        # Edge cases: empty, whitespace, non-digits, short digits
        self.assertEqual(self.unithos._phone_variants(""), [])
        self.assertEqual(self.unithos._phone_variants(None), [])
        self.assertEqual(self.unithos._phone_variants("   "), [])
        self.assertEqual(self.unithos._phone_variants("abc"), ["abc"])
        self.assertEqual(self.unithos._phone_variants("1234"), ["1234", "+1234"])

    def test_sync_reservation_deal_promotes_international_german_tourist(self):
        fake_deal = types.SimpleNamespace(
            name="CRM-DEAL-2026-DE01",
            status="Lead",
            booking_id="",
            hotel_reservation=None,
            deal_value=0.0,
            check_in=None,
            check_out=None,
            room_type=None,
            guests_count=2,
            property=None,
            tax_id="C01X00T47",
            first_name="Hans",
            last_name="Müller",
            lead_name="Hans Müller",
            email="hans.mueller@berlin.de",
            mobile_no="+49 170 1234567",
            contacts=[],
            flags=types.SimpleNamespace(),
            append=lambda field, row: fake_deal.contacts.append(types.SimpleNamespace(**row)),
            save=MagicMock(),
            add_comment=MagicMock(),
        )
        self.frappe.db.exists = lambda dt, name=None: (
            (dt == "DocType" and name == "CRM Contacts")
            or (dt == "Reservation" and name == "RES-2026-DE01")
        )
        captured_filters = []

        def fake_get_all(doctype, filters=None, **kwargs):
            captured_filters.append((doctype, filters))
            if doctype == "CRM Deal" and filters and "mobile_no" in filters:
                op, vals = filters["mobile_no"]
                if op == "in" and "+491701234567" in vals and "491701234567" in vals:
                    return [
                        {
                            "name": "CRM-DEAL-2026-DE01",
                            "status": "Lead",
                            "booking_id": "",
                            "hotel_reservation": "",
                        }
                    ]
            return []

        self.frappe.get_all = fake_get_all
        self.frappe.get_doc = lambda dt, name: fake_deal

        res = self.unithos.sync_reservation_deal(
            booking_id="RES-2026-DE01",
            hotel_reservation="RES-2026-DE01",
            guest_name="Hans Müller",
            email="hans.mueller@berlin.de",
            phone="0049 170 1234567",
            tax_id="C01X00T47",
            total_amount=2400.0,
            status="Aguardando Comprovante",
            property="Pousada Teste",
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["promoted"])
        self.assertEqual(res["deal_name"], "CRM-DEAL-2026-DE01")
        self.assertEqual(fake_deal.tax_id, "C01X00T47")
        self.assertEqual(fake_deal.status, "Aguardando Comprovante")
        fake_deal.save.assert_called_once()

    def test_sync_reservation_deal_promotes_us_tourist_by_passport(self):
        fake_deal = types.SimpleNamespace(
            name="CRM-DEAL-2026-US01",
            status="Em Andamento",
            booking_id="",
            hotel_reservation=None,
            deal_value=0.0,
            check_in=None,
            check_out=None,
            room_type=None,
            guests_count=1,
            property=None,
            tax_id="US987654321",
            first_name="Emily",
            last_name="Clark",
            lead_name="Emily Clark",
            email="emily.clark@miami.us",
            mobile_no="+1 (305) 555-0199",
            contacts=[],
            flags=types.SimpleNamespace(),
            append=lambda field, row: fake_deal.contacts.append(types.SimpleNamespace(**row)),
            save=MagicMock(),
            add_comment=MagicMock(),
        )
        self.frappe.db.exists = lambda dt, name=None: (
            (dt == "DocType" and name == "CRM Contacts")
            or (dt == "Reservation" and name == "RES-2026-US01")
        )

        def fake_get_all(doctype, filters=None, **kwargs):
            if doctype == "CRM Deal" and filters and filters.get("tax_id") == "US987654321":
                return [
                    {
                        "name": "CRM-DEAL-2026-US01",
                        "status": "Em Andamento",
                        "booking_id": "",
                        "hotel_reservation": "",
                    }
                ]
            return []

        self.frappe.get_all = fake_get_all
        self.frappe.get_doc = lambda dt, name: fake_deal

        res = self.unithos.sync_reservation_deal(
            booking_id="RES-2026-US01",
            hotel_reservation="RES-2026-US01",
            guest_name="Emily Clark",
            email="emily.clark@miami.us",
            phone="+1 305 555 0199",
            tax_id="US987654321",
            total_amount=1800.0,
            status="Aguardando Comprovante",
            property="Pousada Teste",
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["promoted"])
        self.assertEqual(res["deal_name"], "CRM-DEAL-2026-US01")
        self.assertEqual(fake_deal.tax_id, "US987654321")

    def test_sync_reservation_deal_promotes_active_lead_deal(self):
        fake_deal = types.SimpleNamespace(
            name="CRM-DEAL-2026-0001",
            status="Em Andamento",
            booking_id="",
            hotel_reservation=None,
            deal_value=0.0,
            check_in=None,
            check_out=None,
            room_type=None,
            guests_count=1,
            property=None,
            tax_id=None,
            first_name="Maria",
            last_name="Silva",
            lead_name="Maria Silva",
            email="maria@test.com",
            mobile_no="+5585987654321",
            contacts=[],
            flags=types.SimpleNamespace(),
            append=lambda field, row: fake_deal.contacts.append(types.SimpleNamespace(**row)),
            save=MagicMock(),
            add_comment=MagicMock(),
        )

        self.frappe.db.exists = lambda dt, name=None: (
            (dt == "Contact" and name == "CNT-1")
            or (dt == "DocType" and name == "CRM Contacts")
            or (dt == "Reservation" and name == "RES-2026-0009")
        )

        def fake_get_all(doctype, filters=None, **kwargs):
            if doctype == "CRM Deal" and filters and "booking_id" in filters:
                return []
            if doctype == "CRM Deal" and filters and "hotel_reservation" in filters:
                return []
            if doctype == "CRM Contacts":
                return [{"parent": "CRM-DEAL-2026-0001"}]
            if doctype == "CRM Deal" and filters and "name" in filters:
                return [
                    {
                        "name": "CRM-DEAL-2026-0001",
                        "status": "Em Andamento",
                        "booking_id": "",
                        "hotel_reservation": "",
                    }
                ]
            return []

        self.frappe.get_all = fake_get_all
        self.frappe.get_doc = lambda dt, name: fake_deal

        res = self.unithos.sync_reservation_deal(
            booking_id="RES-2026-0009",
            hotel_reservation="RES-2026-0009",
            guest_name="Maria Silva",
            email="maria@test.com",
            phone="+5585987654321",
            total_amount=900.0,
            status="Aguardando Comprovante",
            property="Pousada Teste",
            contact_id="CNT-1",
        )

        self.assertTrue(res["success"])
        self.assertFalse(res["is_new"])
        self.assertTrue(res["promoted"])
        self.assertEqual(res["previous_status"], "Em Andamento")
        self.assertEqual(fake_deal.status, "Aguardando Comprovante")
        self.assertEqual(fake_deal.booking_id, "RES-2026-0009")
        self.assertEqual(fake_deal.hotel_reservation, "RES-2026-0009")
        self.assertTrue(fake_deal.flags.from_unithos_sync)
        fake_deal.save.assert_called_once()

    def test_update_deal_stage_cancelada_sets_lost_defaults_and_flag(self):
        fake_deal = types.SimpleNamespace(
            name="CRM-DEAL-2026-0002",
            status="Aguardando Comprovante",
            lost_reason=None,
            lost_notes=None,
            flags=types.SimpleNamespace(),
            save=MagicMock(),
            add_comment=MagicMock(),
        )
        self.frappe.db.exists = lambda dt, name: dt == "CRM Deal" and name == "CRM-DEAL-2026-0002"
        self.frappe.db.get_value = lambda dt, name, field: "Lost" if dt == "CRM Deal Status" and name == "Cancelada" else None
        self.frappe.get_doc = lambda dt, name: fake_deal

        res = self.unithos.update_deal_stage("CRM-DEAL-2026-0002", "Cancelada", notes="Desistência")
        self.assertTrue(res["success"])
        self.assertEqual(fake_deal.lost_reason, "Other")
        self.assertEqual(fake_deal.lost_notes, "Desistência")
        self.assertTrue(fake_deal.flags.from_unithos_sync)

    def test_on_deal_stage_change_anti_loop(self):
        self.frappe.conf["unithos_webhook_url"] = "http://unithos-mcp-business:3004/api/v1/webhooks/frappe/deal-stage"
        prev = types.SimpleNamespace(status="Aguardando Comprovante")
        doc = types.SimpleNamespace(
            name="CRM-DEAL-2026-0003",
            status="Reserva Confirmada",
            booking_id="RES-1",
            hotel_reservation="RES-1",
            deal_value=500.0,
            property="Prop",
            tax_id=None,
            lost_reason=None,
            lost_notes=None,
            flags=types.SimpleNamespace(from_unithos_sync=True),
            get_doc_before_save=lambda: prev,
        )
        self.unithos.on_deal_stage_change(doc, "on_update")
        self.frappe.enqueue.assert_not_called()

        # Without sync flag -> should enqueue with enqueue_after_commit
        doc.flags.from_unithos_sync = False
        self.unithos.on_deal_stage_change(doc, "on_update")
        self.frappe.enqueue.assert_called_once()
        kwargs = self.frappe.enqueue.call_args.kwargs
        self.assertTrue(kwargs["enqueue_after_commit"])
        self.assertEqual(kwargs["payload"]["source"], "frappe_crm")
        self.assertEqual(kwargs["payload"]["new_status"], "Reserva Confirmada")

    def test_on_reservation_status_change_dispatches_and_blocks_loop(self):
        self.frappe.conf["unithos_webhook_url"] = "http://unithos-mcp-business:3004/api/v1/webhooks/frappe/deal-stage"
        prev = types.SimpleNamespace(status="Confirmed")
        doc = types.SimpleNamespace(
            name="RES-2026-0042",
            status="Checked In",
            property="Pousada Teste",
            guest="GUEST-1",
            guest_name="Ana Costa",
            check_in_date="2026-12-28",
            check_out_date="2026-12-30",
            room_type="Suite",
            room="101",
            amount_after_tax=800.0,
            cancellation_reason=None,
            flags=types.SimpleNamespace(from_unithos_sync=False),
            get_doc_before_save=lambda: prev,
        )
        self.frappe.db.get_value = lambda dt, name, fields, as_dict=False: {
            "phone": "+5585999998888",
            "email": "ana@test.com",
            "id_number": "12345678901",
        } if dt == "Guest" else None

        self.unithos.on_reservation_status_change(doc, "on_update")
        self.frappe.enqueue.assert_called_once()
        kwargs = self.frappe.enqueue.call_args.kwargs
        self.assertEqual(kwargs["webhook_url"], "http://unithos-mcp-business:3004/api/v1/webhooks/kamra")
        self.assertTrue(kwargs["enqueue_after_commit"])
        self.assertEqual(kwargs["payload"]["status"], "Checked In")
        self.assertEqual(kwargs["payload"]["tax_id"], "12345678901")

        # Anti-loop via request header
        self.frappe.enqueue.reset_mock()
        self.frappe.request = types.SimpleNamespace(headers={"X-From-IRCA": "true"})
        self.unithos.on_reservation_status_change(doc, "on_update")
        self.frappe.enqueue.assert_not_called()

    def test_sync_unithos_deal_statuses_migrates_legacy(self):
        # Provide stub submodules imported by crm/install.py
        for mod_name, attr in [
            ("frappe.custom.doctype.custom_field.custom_field", "create_custom_fields"),
            ("frappe.permissions", "add_permission"),
            ("crm.domain_enrichment.install", "seed_default_rules_and_mappings"),
            ("crm.fcrm.doctype.crm_dashboard.crm_dashboard", "create_default_manager_dashboard"),
            ("crm.fcrm.doctype.crm_products.crm_products", "create_product_details_script"),
            ("crm.permissions.data_import", "CRM_IMPORT_DOCTYPES"),
        ]:
            m = types.ModuleType(mod_name)
            setattr(m, attr, [] if attr == "CRM_IMPORT_DOCTYPES" else MagicMock())
            if mod_name == "frappe.permissions":
                setattr(m, "update_permission_property", MagicMock())
            sys.modules[mod_name] = m

        install_mod = _load_module("crm.install", "crm/install.py", self.frappe)
        created = []
        self.frappe.db.exists = lambda dt, name=None: (
            (dt == "CRM Deal Status" and name == "Nova Consulta")
            or (dt == "DocType" and name == "CRM Deal")
        )
        self.frappe.get_all = lambda dt, filters=None, pluck=None: (
            ["DEAL-1"] if dt == "CRM Deal" and filters == {"status": "Nova Consulta"} else []
        )
        self.frappe.db.count = lambda dt, filters=None: 0

        def make_doc(dt):
            d = types.SimpleNamespace(insert=lambda **kw: created.append(d.deal_status))
            return d

        self.frappe.new_doc = make_doc
        install_mod.sync_unithos_deal_statuses()
        self.assertEqual(len(created), 9)
        self.frappe.db.set_value.assert_called_once_with(
            "CRM Deal", "DEAL-1", "status", "Lead", update_modified=False
        )
        self.frappe.delete_doc.assert_called_once_with(
            "CRM Deal Status", "Nova Consulta", ignore_permissions=True, force=True
        )

    def test_crm_deal_json_fetch_from_matches_kamra_reservation_schema(self):
        import json

        deal_json = (
            pathlib.Path(__file__).resolve().parents[1]
            / "fcrm"
            / "doctype"
            / "crm_deal"
            / "crm_deal.json"
        )
        data = json.loads(deal_json.read_text(encoding="utf-8"))
        fields = {f["fieldname"]: f for f in data["fields"]}

        self.assertEqual(fields["check_in"].get("fetch_from"), "hotel_reservation.check_in_date")
        self.assertEqual(fields["check_out"].get("fetch_from"), "hotel_reservation.check_out_date")
        self.assertEqual(fields["room_type"].get("fetch_from"), "hotel_reservation.room_type")
        self.assertIsNone(fields["guests_count"].get("fetch_from"))


if __name__ == "__main__":
    unittest.main()
