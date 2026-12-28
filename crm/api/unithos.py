from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

import frappe
from frappe import _

PRE_RESERVATION_STAGES = ("Lead", "Em Andamento")
SYNCED_RESERVATION_STATUSES = ("Confirmed", "Checked In", "Checked Out", "Cancelled", "No Show")
_INVALID_TAX_IDS = {"PENDIENTE", "UNKNOWN", "N/A", "-", "NONE", "NULL", ""}


def _phone_variants(phone: str = None) -> list[str]:
    """
    Generate canonical international phone variants (E.164, digits-only, `00` prefix)
    plus WhatsApp mobile variants for Brazil (+55), Argentina (+54), and Mexico (+52).
    """
    if not phone:
        return []
    raw = str(phone).strip()
    if not raw:
        return []

    variants: list[str] = [raw]

    def _add(cand: str) -> None:
        if cand and cand not in variants:
            variants.append(cand)

    digits = re.sub(r"[^0-9]", "", raw)
    if digits:
        if digits.startswith("00") and len(digits) > 4:
            canonical = digits[2:]
            _add(digits)
            _add(canonical)
            _add(f"+{canonical}")
        else:
            canonical = digits
            _add(digits)
            _add(f"+{digits}")
            if len(canonical) > 4:
                _add(f"00{canonical}")

        # Brazil (+55): 8/9-digit mobile toggle (55 + DD + [9] + 8 digits)
        m_br13 = re.match(r"^55(\d{2})9(\d{8})$", canonical)
        if m_br13:
            alt = f"55{m_br13.group(1)}{m_br13.group(2)}"
            _add(alt)
            _add(f"+{alt}")
        m_br12 = re.match(r"^55(\d{2})(\d{8})$", canonical)
        if m_br12:
            alt = f"55{m_br12.group(1)}9{m_br12.group(2)}"
            _add(alt)
            _add(f"+{alt}")

        # Argentina (+54): WhatsApp mobile '9' toggle (54 + [9] + 10 digits)
        m_ar13 = re.match(r"^549(\d{10})$", canonical)
        if m_ar13:
            alt = f"54{m_ar13.group(1)}"
            _add(alt)
            _add(f"+{alt}")
        m_ar12 = re.match(r"^54(\d{10})$", canonical)
        if m_ar12:
            alt = f"549{m_ar12.group(1)}"
            _add(alt)
            _add(f"+{alt}")

        # Mexico (+52): legacy WhatsApp mobile '1' toggle (52 + [1] + 10 digits)
        m_mx13 = re.match(r"^521(\d{10})$", canonical)
        if m_mx13:
            alt = f"52{m_mx13.group(1)}"
            _add(alt)
            _add(f"+{alt}")
        m_mx12 = re.match(r"^52(\d{10})$", canonical)
        if m_mx12:
            alt = f"521{m_mx12.group(1)}"
            _add(alt)
            _add(f"+{alt}")

    return variants


def _is_from_unithos_request() -> bool:
    """Detect whether the current HTTP request originated from UnitHOS BusinessLogic."""
    try:
        req = getattr(frappe, "request", None)
        headers = getattr(req, "headers", None) if req is not None else None
        if not headers:
            return False
        val = headers.get("X-From-IRCA") or headers.get("x-from-irca")
        return str(val or "").strip().lower() in ("true", "1", "yes")
    except Exception:
        return False


def _derive_pms_webhook_url() -> str | None:
    """Resolve the UnitHOS PMS webhook URL from site/common config."""
    explicit = frappe.conf.get("unithos_pms_webhook_url")
    if explicit:
        return str(explicit).strip()
    crm_hook = frappe.conf.get("unithos_webhook_url")
    if not crm_hook:
        return None
    try:
        parts = urlsplit(str(crm_hook).strip())
        if not parts.scheme or not parts.netloc:
            return None
        return urlunsplit((parts.scheme, parts.netloc, "/api/v1/webhooks/kamra", "", ""))
    except Exception:
        return None


def _valid_tax_id(tax_id: str = None) -> str | None:
    if not tax_id:
        return None
    clean = str(tax_id).strip()
    if clean.upper() in _INVALID_TAX_IDS:
        return None
    return clean


def _find_active_lead_deal(
    contact_name: str = None,
    tax_id: str = None,
    phone: str = None,
    email: str = None,
) -> str | None:
    """Find the most recent open pre-reservation CRM Deal (Lead / Em Andamento) with no booking linked."""
    def _is_unlinked_active(row: dict) -> bool:
        return (
            row.get("status") in PRE_RESERVATION_STAGES
            and not (row.get("booking_id") or "").strip()
            and not (row.get("hotel_reservation") or "").strip()
        )

    fields = ["name", "status", "booking_id", "hotel_reservation", "modified"]

    # 1. Linked Contact (child table CRM Contacts or direct `contact` field)
    if contact_name:
        if frappe.db.exists("DocType", "CRM Contacts"):
            try:
                child_rows = frappe.get_all(
                    "CRM Contacts",
                    filters={"contact": contact_name, "parenttype": "CRM Deal"},
                    fields=["parent"],
                    limit=10,
                )
                parents = [r.get("parent") for r in child_rows if r.get("parent")]
                if parents:
                    deals = frappe.get_all(
                        "CRM Deal",
                        filters={
                            "name": ["in", parents],
                            "status": ["in", list(PRE_RESERVATION_STAGES)],
                        },
                        fields=fields,
                        order_by="modified desc",
                        limit=10,
                    )
                    for d in deals:
                        if _is_unlinked_active(d):
                            return d["name"]
            except Exception as exc:
                frappe.logger("unithos_crm").warning(
                    f"Error searching active CRM Deal via CRM Contacts for '{contact_name}': {exc}"
                )

        try:
            deals = frappe.get_all(
                "CRM Deal",
                filters={
                    "contact": contact_name,
                    "status": ["in", list(PRE_RESERVATION_STAGES)],
                },
                fields=fields,
                order_by="modified desc",
                limit=10,
            )
            for d in deals:
                if _is_unlinked_active(d):
                    return d["name"]
        except Exception as exc:
            frappe.logger("unithos_crm").warning(
                f"Error searching active CRM Deal via contact field for '{contact_name}': {exc}"
            )

    # 2. CPF / tax_id
    clean_tax = _valid_tax_id(tax_id)
    if clean_tax:
        try:
            deals = frappe.get_all(
                "CRM Deal",
                filters={
                    "tax_id": clean_tax,
                    "status": ["in", list(PRE_RESERVATION_STAGES)],
                },
                fields=fields,
                order_by="modified desc",
                limit=10,
            )
            for d in deals:
                if _is_unlinked_active(d):
                    return d["name"]
        except Exception as exc:
            frappe.logger("unithos_crm").warning(
                f"Error searching active CRM Deal by tax_id '{clean_tax}': {exc}"
            )

    # 3. Phone variants (mobile_no / phone)
    variants = _phone_variants(phone)
    if variants:
        for field_name in ("mobile_no", "phone"):
            try:
                deals = frappe.get_all(
                    "CRM Deal",
                    filters={
                        field_name: ["in", variants],
                        "status": ["in", list(PRE_RESERVATION_STAGES)],
                    },
                    fields=fields,
                    order_by="modified desc",
                    limit=10,
                )
                for d in deals:
                    if _is_unlinked_active(d):
                        return d["name"]
            except Exception as exc:
                frappe.logger("unithos_crm").warning(
                    f"Error searching active CRM Deal by {field_name}: {exc}"
                )

    # 4. Email
    if email and "@" in str(email):
        clean_email = str(email).strip().lower()
        try:
            deals = frappe.get_all(
                "CRM Deal",
                filters={
                    "email": clean_email,
                    "status": ["in", list(PRE_RESERVATION_STAGES)],
                },
                fields=fields,
                order_by="modified desc",
                limit=10,
            )
            for d in deals:
                if _is_unlinked_active(d):
                    return d["name"]
        except Exception as exc:
            frappe.logger("unithos_crm").warning(
                f"Error searching active CRM Deal by email '{clean_email}': {exc}"
            )

    return None


@frappe.whitelist()
def sync_reservation_deal(
    booking_id: str,
    hotel_reservation: str = None,
    guest_name: str = None,
    first_name: str = None,
    last_name: str = None,
    email: str = None,
    phone: str = None,
    tax_id: str = None,
    check_in: str = None,
    check_out: str = None,
    room_type: str = None,
    guests_count: int = 1,
    total_amount: float = 0.0,
    status: str = "Aguardando Comprovante",
    property: str = None,
    notes: str = None,
    contact_id: str = None,
):
    """
    Whitelisted API for UnitHOS OS:
    Syncs a hotel reservation (from Kamra PMS or WhatsApp AI Agent) into Frappe CRM Deal & Contact.
    Promotes any active pre-reservation Deal (Lead / Em Andamento) for the same guest instead of duplicating.
    """
    if not booking_id and not hotel_reservation:
        frappe.throw(_("Debe proporcionar booking_id o hotel_reservation"), frappe.MandatoryError)

    # 1. Resolve or create Contact
    contact_name = None
    if contact_id and frappe.db.exists("Contact", contact_id):
        contact_name = contact_id
    else:
        contact_name = find_or_create_guest(
            tax_id=tax_id,
            email=email,
            phone=phone,
            first_name=first_name,
            last_name=last_name,
            guest_name=guest_name,
        )

    # 2. Check if deal already exists for this booking_id, hotel_reservation, or active pre-reservation lead
    deal_name = None
    promoted = False
    previous_status = None

    if booking_id:
        existing_deals = frappe.get_all(
            "CRM Deal",
            filters={"booking_id": str(booking_id)},
            fields=["name", "status"],
            limit=1,
        )
        if existing_deals:
            deal_name = existing_deals[0].name
            previous_status = existing_deals[0].status

    if not deal_name and hotel_reservation:
        existing_deals = frappe.get_all(
            "CRM Deal",
            filters={"hotel_reservation": hotel_reservation},
            fields=["name", "status"],
            limit=1,
        )
        if existing_deals:
            deal_name = existing_deals[0].name
            previous_status = existing_deals[0].status

    if not deal_name:
        lead_deal = _find_active_lead_deal(
            contact_name=contact_name,
            tax_id=tax_id,
            phone=phone,
            email=email,
        )
        if lead_deal:
            deal_name = lead_deal
            promoted = True

    safe_hotel_res = (
        hotel_reservation
        if hotel_reservation and frappe.db.exists("Reservation", hotel_reservation)
        else None
    )
    clean_tax = _valid_tax_id(tax_id)
    clean_email = str(email).strip().lower() if email and "@" in str(email) else None
    clean_phone = str(phone).strip() if phone else None
    f_name = first_name or (guest_name.split()[0] if guest_name else "Huésped")
    l_name = last_name or (
        " ".join(guest_name.split()[1:]) if guest_name and len(guest_name.split()) > 1 else ""
    )
    full_name = f"{f_name} {l_name}".strip()

    # 3. Create or Update / Promote Deal
    if deal_name:
        deal = frappe.get_doc("CRM Deal", deal_name)
        previous_status = previous_status or deal.status
        if status and status != deal.status:
            deal.status = status
        if booking_id:
            deal.booking_id = str(booking_id)
        if total_amount:
            deal.deal_value = float(total_amount)
        if check_in:
            deal.check_in = check_in
        if check_out:
            deal.check_out = check_out
        if room_type:
            deal.room_type = room_type
        if guests_count:
            deal.guests_count = int(guests_count or 1)
        if property:
            deal.property = property
        if clean_tax and not getattr(deal, "tax_id", None):
            deal.tax_id = clean_tax
        if safe_hotel_res and not getattr(deal, "hotel_reservation", None):
            deal.hotel_reservation = safe_hotel_res
        if f_name and not getattr(deal, "first_name", None):
            deal.first_name = f_name
        if l_name and not getattr(deal, "last_name", None):
            deal.last_name = l_name
        if full_name and not getattr(deal, "lead_name", None):
            deal.lead_name = full_name
        if clean_email and not getattr(deal, "email", None):
            deal.email = clean_email
        if clean_phone and not getattr(deal, "mobile_no", None):
            deal.mobile_no = clean_phone

        if contact_name:
            existing_contacts = {
                row.contact for row in (getattr(deal, "contacts", None) or []) if getattr(row, "contact", None)
            }
            if contact_name not in existing_contacts:
                deal.append(
                    "contacts",
                    {
                        "contact": contact_name,
                        "is_primary": 1 if not existing_contacts else 0,
                    },
                )

        deal.flags.from_unithos_sync = True
        deal.save(ignore_permissions=True)
        if notes:
            prefix = "[UnitHOS Promote]" if promoted else "[UnitHOS Sync]"
            deal.add_comment("Comment", f"{prefix}: {notes}")
        is_new = False
    else:
        deal = frappe.new_doc("CRM Deal")
        deal.status = status
        deal.deal_value = float(total_amount or 0.0)
        deal.currency = "BRL"
        deal.booking_id = str(booking_id) if booking_id else ""
        if safe_hotel_res:
            deal.hotel_reservation = safe_hotel_res
        deal.check_in = check_in
        deal.check_out = check_out
        deal.room_type = room_type
        deal.guests_count = int(guests_count or 1)
        deal.property = property
        deal.tax_id = clean_tax

        deal.first_name = f_name
        deal.last_name = l_name
        deal.lead_name = full_name
        deal.email = clean_email
        deal.mobile_no = clean_phone

        if contact_name:
            deal.append(
                "contacts",
                {
                    "contact": contact_name,
                    "is_primary": 1,
                },
            )

        deal.flags.from_unithos_sync = True
        deal.insert(ignore_permissions=True)
        if notes:
            deal.add_comment("Comment", f"[UnitHOS Sync]: {notes}")
        is_new = True

    return {
        "success": True,
        "is_new": is_new,
        "promoted": promoted,
        "previous_status": previous_status,
        "deal_name": deal.name,
        "status": deal.status,
        "booking_id": getattr(deal, "booking_id", booking_id),
        "hotel_reservation": getattr(deal, "hotel_reservation", safe_hotel_res),
        "contact": contact_name,
        "total_amount": deal.deal_value,
    }


@frappe.whitelist()
def find_or_create_guest(
    tax_id: str = None,
    email: str = None,
    phone: str = None,
    first_name: str = None,
    last_name: str = None,
    guest_name: str = None,
):
    """
    Finds or creates a Frappe Contact matching CPF (tax_id), email, or mobile (with BR 8/9-digit variants).
    """
    contact_name = None

    # Search by CPF/tax_id if available
    clean_tax = _valid_tax_id(tax_id)
    if clean_tax:
        has_tax_id = frappe.db.has_column("Contact", "tax_id")
        if has_tax_id:
            res = frappe.db.get_value("Contact", {"tax_id": clean_tax}, "name")
            if res:
                contact_name = res

    # Search by email
    if not contact_name and email and "@" in email:
        res = frappe.db.get_value("Contact", {"email_id": email.strip()}, "name")
        if res:
            contact_name = res

    # Search by mobile_no or phone across canonical variants
    if not contact_name and phone:
        variants = _phone_variants(phone)
        for cand in variants:
            res = frappe.db.get_value("Contact", {"mobile_no": cand}, "name")
            if not res:
                res = frappe.db.get_value("Contact", {"phone": cand}, "name")
            if res:
                contact_name = res
                break

    if contact_name:
        contact_doc = frappe.get_doc("Contact", contact_name)
        updated = False
        if clean_tax and frappe.db.has_column("Contact", "tax_id") and not getattr(contact_doc, "tax_id", None):
            contact_doc.tax_id = clean_tax
            updated = True
        if email and "@" in email and not getattr(contact_doc, "email_id", None):
            contact_doc.email_id = email.strip()
            updated = True
        if phone and not getattr(contact_doc, "mobile_no", None):
            contact_doc.mobile_no = phone.strip()
            updated = True
        if updated:
            contact_doc.save(ignore_permissions=True)
        return contact_name

    # Create new Contact
    f_name = first_name or (guest_name.split()[0] if guest_name else "Huésped")
    l_name = last_name or (" ".join(guest_name.split()[1:]) if guest_name and len(guest_name.split()) > 1 else "Guest")

    doc = frappe.new_doc("Contact")
    doc.first_name = f_name
    doc.last_name = l_name
    if email:
        doc.email_id = email.strip()
    if phone:
        doc.mobile_no = phone.strip()
        doc.phone = phone.strip()
    if clean_tax and frappe.db.has_column("Contact", "tax_id"):
        doc.tax_id = clean_tax

    doc.insert(ignore_permissions=True)
    return doc.name


@frappe.whitelist()
def update_deal_stage(
    deal_id: str,
    status: str,
    notes: str = None,
    lost_reason: str = None,
    lost_notes: str = None,
):
    """
    Updates the stage of a CRM Deal with anti-loop flag and Lost validation defaults.
    """
    if not frappe.db.exists("CRM Deal", deal_id):
        frappe.throw(_(f"CRM Deal {deal_id} no encontrado"), frappe.DoesNotExistError)

    deal = frappe.get_doc("CRM Deal", deal_id)
    old_status = deal.status
    deal.status = status

    status_type = frappe.db.get_value("CRM Deal Status", status, "type")
    if status_type == "Lost":
        deal.lost_reason = (lost_reason or "Other").strip()
        if deal.lost_reason == "Other":
            deal.lost_notes = (lost_notes or notes or "Cancelada via UnitHOS").strip()
        elif lost_notes:
            deal.lost_notes = lost_notes.strip()
    else:
        if lost_reason:
            deal.lost_reason = lost_reason
        if lost_notes:
            deal.lost_notes = lost_notes

    deal.flags.from_unithos_sync = True
    deal.save(ignore_permissions=True)

    if notes:
        deal.add_comment("Comment", f"Cambio de etapa ({old_status} -> {status}): {notes}")

    return {
        "success": True,
        "deal_name": deal.name,
        "old_status": old_status,
        "new_status": deal.status,
    }


@frappe.whitelist()
def get_deal_by_booking_id(booking_id: str):
    """
    Fast lookup of a CRM Deal by its Kamra PMS / OTA booking_id.
    """
    deals = frappe.get_all(
        "CRM Deal",
        filters={"booking_id": booking_id},
        fields=[
            "name",
            "status",
            "deal_value",
            "booking_id",
            "hotel_reservation",
            "check_in",
            "check_out",
            "room_type",
            "property",
            "first_name",
            "last_name",
            "email",
            "mobile_no",
            "tax_id",
        ],
        limit=1,
    )
    if not deals:
        return None
    return deals[0]


@frappe.whitelist()
def ensure_hospitality_setup():
    """Ensure the 9 canonical CRM Deal Status stages exist and report webhook configuration state."""
    from crm.install import UNITHOS_DEAL_STATUSES, sync_unithos_deal_statuses

    try:
        sync_unithos_deal_statuses()
        statuses = frappe.get_all(
            "CRM Deal Status",
            fields=["name", "type", "probability", "position"],
            order_by="position asc",
        )
        crm_webhook_url = frappe.conf.get("unithos_webhook_url")
        pms_webhook_url = _derive_pms_webhook_url()
        return {
            "success": True,
            "deal_statuses_count": len(statuses),
            "expected_count": len(UNITHOS_DEAL_STATUSES),
            "deal_statuses": [s["name"] for s in statuses],
            "webhook_configured": bool(crm_webhook_url),
            "pms_webhook_configured": bool(pms_webhook_url),
        }
    except Exception as exc:
        frappe.logger("unithos_crm").error(f"ensure_hospitality_setup failed: {exc}")
        return {
            "success": False,
            "error": str(exc),
        }


def on_deal_stage_change(doc, method):
    """
    Hook called on CRM Deal on_update.
    Detects if status changed and triggers event notification (with anti-loop guard).
    """
    try:
        prev_doc = doc.get_doc_before_save()
        if not prev_doc:
            return

        old_status = prev_doc.status
        new_status = doc.status

        if old_status == new_status:
            return

        frappe.logger("unithos_crm").info(
            f"CRM Deal {doc.name} (Booking #{getattr(doc, 'booking_id', 'N/A')}) status changed: '{old_status}' -> '{new_status}'"
        )

        # 1. Publish realtime socketio event for connected agents / frontends
        frappe.publish_realtime(
            "unithos_deal_stage_changed",
            {
                "deal_name": doc.name,
                "booking_id": getattr(doc, "booking_id", None),
                "hotel_reservation": getattr(doc, "hotel_reservation", None),
                "old_status": old_status,
                "new_status": new_status,
                "deal_value": doc.deal_value,
                "property": getattr(doc, "property", None),
            },
            after_commit=True,
        )

        # 2. Anti-loop: skip outbound webhook if change came from UnitHOS BusinessLogic
        if (
            getattr(getattr(doc, "flags", None), "from_unithos_sync", False)
            or getattr(getattr(frappe, "flags", None), "from_unithos_sync", False)
            or _is_from_unithos_request()
        ):
            return

        # 3. Dispatch async webhook if unithos_webhook_url is configured in site_config/common_site_config
        webhook_url = frappe.conf.get("unithos_webhook_url")
        if webhook_url:
            frappe.enqueue(
                "crm.api.unithos._dispatch_webhook",
                queue="short",
                enqueue_after_commit=True,
                webhook_url=webhook_url,
                payload={
                    "event": "deal_stage_changed",
                    "source": "frappe_crm",
                    "site_name": getattr(frappe.local, "site", None),
                    "deal_name": doc.name,
                    "booking_id": getattr(doc, "booking_id", None),
                    "hotel_reservation": getattr(doc, "hotel_reservation", None),
                    "old_status": old_status,
                    "new_status": new_status,
                    "property": getattr(doc, "property", None),
                    "tax_id": getattr(doc, "tax_id", None),
                    "lost_reason": getattr(doc, "lost_reason", None),
                    "lost_notes": getattr(doc, "lost_notes", None),
                },
            )
    except Exception as exc:
        frappe.logger("unithos_crm").error(
            f"on_deal_stage_change error for Deal '{getattr(doc, 'name', None)}': {exc}"
        )


def on_reservation_status_change(doc, method=None):
    """
    Hook called on Kamra PMS Reservation on_update.
    Dispatches async status transition webhook to UnitHOS BusinessLogic (with anti-loop guard).
    Never raises so PMS saves are never blocked.
    """
    try:
        prev_doc = doc.get_doc_before_save()
        if not prev_doc:
            return

        old_status = prev_doc.status
        new_status = doc.status
        if old_status == new_status or new_status not in SYNCED_RESERVATION_STATUSES:
            return

        if (
            getattr(getattr(doc, "flags", None), "from_unithos_sync", False)
            or getattr(getattr(frappe, "flags", None), "from_unithos_sync", False)
            or _is_from_unithos_request()
        ):
            return

        webhook_url = _derive_pms_webhook_url()
        if not webhook_url:
            return

        guest_phone = None
        guest_email = None
        tax_id = None
        guest_id = getattr(doc, "guest", None)
        if guest_id:
            try:
                guest_row = frappe.db.get_value(
                    "Guest",
                    guest_id,
                    ["phone", "email", "id_number"],
                    as_dict=True,
                )
                if guest_row:
                    guest_phone = guest_row.get("phone")
                    guest_email = guest_row.get("email")
                    tax_id = guest_row.get("id_number")
            except Exception as guest_exc:
                frappe.logger("unithos_crm").warning(
                    f"Could not read Guest '{guest_id}' for reservation webhook '{doc.name}': {guest_exc}"
                )

        frappe.enqueue(
            "crm.api.unithos._dispatch_webhook",
            queue="short",
            enqueue_after_commit=True,
            webhook_url=webhook_url,
            payload={
                "event": "reservation_status_changed",
                "source": "kamra_pms",
                "site_name": getattr(frappe.local, "site", None),
                "booking_id": doc.name,
                "hotel_reservation": doc.name,
                "property": getattr(doc, "property", None),
                "old_status": old_status,
                "status": new_status,
                "guest_name": getattr(doc, "guest_name", None),
                "guest_phone": guest_phone,
                "guest_email": guest_email,
                "tax_id": tax_id,
                "check_in": str(getattr(doc, "check_in_date", "") or "") or None,
                "check_out": str(getattr(doc, "check_out_date", "") or "") or None,
                "room_type": getattr(doc, "room_type", None),
                "room": getattr(doc, "room", None),
                "total_amount": float(getattr(doc, "amount_after_tax", 0) or 0),
                "cancellation_reason": getattr(doc, "cancellation_reason", None),
            },
        )
    except Exception as exc:
        frappe.logger("unithos_crm").error(
            f"on_reservation_status_change error for Reservation '{getattr(doc, 'name', None)}': {exc}"
        )


def _dispatch_webhook(webhook_url: str, payload: dict):
    """Async background worker for webhook dispatch."""
    try:
        import requests

        resp = requests.post(webhook_url, json=payload, timeout=10)
        if resp.status_code >= 400:
            frappe.logger("unithos_crm").warning(
                f"Webhook to {webhook_url} returned HTTP {resp.status_code}: {(resp.text or '')[:200]}"
            )
    except Exception as e:
        frappe.logger("unithos_crm").warning(f"Error dispatching webhook to {webhook_url}: {e}")
