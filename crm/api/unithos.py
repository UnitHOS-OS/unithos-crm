import frappe
from frappe import _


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
):
    """
    Whitelisted API for UnitHOS OS:
    Syncs a hotel reservation (from Beds24, Kamra PMS, or WhatsApp AI Agent) into Frappe CRM Deal & Contact.
    """
    if not booking_id and not hotel_reservation:
        frappe.throw(_("Debe proporcionar booking_id o hotel_reservation"), frappe.MandatoryError)

    # 1. Resolve or create Contact
    contact_name = find_or_create_guest(
        tax_id=tax_id,
        email=email,
        phone=phone,
        first_name=first_name,
        last_name=last_name,
        guest_name=guest_name,
    )

    # 2. Check if deal already exists for this booking_id or hotel_reservation
    deal_name = None
    if booking_id:
        existing_deals = frappe.get_all(
            "CRM Deal",
            filters={"booking_id": booking_id},
            fields=["name", "status"],
            limit=1,
        )
        if existing_deals:
            deal_name = existing_deals[0].name

    if not deal_name and hotel_reservation:
        existing_deals = frappe.get_all(
            "CRM Deal",
            filters={"hotel_reservation": hotel_reservation},
            fields=["name", "status"],
            limit=1,
        )
        if existing_deals:
            deal_name = existing_deals[0].name

    # 3. Create or Update Deal
    if deal_name:
        deal = frappe.get_doc("CRM Deal", deal_name)
        if status and status != deal.status:
            deal.status = status
        if total_amount:
            deal.deal_value = float(total_amount)
        if check_in:
            deal.check_in = check_in
        if check_out:
            deal.check_out = check_out
        if room_type:
            deal.room_type = room_type
        if property:
            deal.property = property
        if hotel_reservation and not getattr(deal, "hotel_reservation", None):
            deal.hotel_reservation = hotel_reservation
        if notes:
            deal.add_comment("Comment", f"[UnitHOS Sync]: {notes}")
        deal.save(ignore_permissions=True)
        is_new = False
    else:
        deal = frappe.new_doc("CRM Deal")
        deal.status = status
        deal.deal_value = float(total_amount or 0.0)
        deal.currency = "BRL"
        deal.booking_id = str(booking_id) if booking_id else ""
        deal.hotel_reservation = hotel_reservation
        deal.check_in = check_in
        deal.check_out = check_out
        deal.room_type = room_type
        deal.guests_count = int(guests_count or 1)
        deal.property = property
        deal.tax_id = tax_id

        # Guest fields on Deal
        f_name = first_name or (guest_name.split()[0] if guest_name else "Huésped")
        l_name = last_name or (" ".join(guest_name.split()[1:]) if guest_name and len(guest_name.split()) > 1 else "")
        deal.first_name = f_name
        deal.last_name = l_name
        deal.lead_name = f"{f_name} {l_name}".strip()
        deal.email = email
        deal.mobile_no = phone

        if contact_name:
            deal.append("contacts", {
                "contact": contact_name,
                "is_primary": 1,
            })

        deal.insert(ignore_permissions=True)
        if notes:
            deal.add_comment("Comment", f"[UnitHOS Sync]: {notes}")
        is_new = True

    return {
        "success": True,
        "is_new": is_new,
        "deal_name": deal.name,
        "status": deal.status,
        "booking_id": getattr(deal, "booking_id", booking_id),
        "hotel_reservation": getattr(deal, "hotel_reservation", hotel_reservation),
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
    Finds or creates a Frappe Contact matching CPF (tax_id), email, or mobile.
    """
    contact_name = None

    # Search by CPF/tax_id if available
    if tax_id and tax_id not in ["PENDIENTE", "UNKNOWN", ""]:
        has_tax_id = frappe.db.has_column("Contact", "tax_id")
        if has_tax_id:
            res = frappe.db.get_value("Contact", {"tax_id": tax_id.strip()}, "name")
            if res:
                contact_name = res

    # Search by email
    if not contact_name and email and "@" in email:
        res = frappe.db.get_value("Contact", {"email_id": email.strip()}, "name")
        if res:
            contact_name = res

    # Search by mobile_no or phone
    if not contact_name and phone:
        clean_phone = phone.strip()
        res = frappe.db.get_value("Contact", {"mobile_no": clean_phone}, "name")
        if not res:
            res = frappe.db.get_value("Contact", {"phone": clean_phone}, "name")
        if res:
            contact_name = res

    if contact_name:
        # Update missing fields if needed
        contact_doc = frappe.get_doc("Contact", contact_name)
        updated = False
        if tax_id and frappe.db.has_column("Contact", "tax_id") and not getattr(contact_doc, "tax_id", None):
            contact_doc.tax_id = tax_id.strip()
            updated = True
        if email and not getattr(contact_doc, "email_id", None):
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
    if tax_id and frappe.db.has_column("Contact", "tax_id"):
        doc.tax_id = tax_id.strip()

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
    Updates the stage of a CRM Deal.
    """
    if not frappe.db.exists("CRM Deal", deal_id):
        frappe.throw(_(f"CRM Deal {deal_id} no encontrado"), frappe.DoesNotExistError)

    deal = frappe.get_doc("CRM Deal", deal_id)
    old_status = deal.status
    deal.status = status
    if lost_reason:
        deal.lost_reason = lost_reason
    if lost_notes:
        deal.lost_notes = lost_notes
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
    Fast lookup of a CRM Deal by its Beds24 / Kamra booking_id.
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


def on_deal_stage_change(doc, method):
    """
    Hook called on CRM Deal on_update.
    Detects if status changed and triggers event notification.
    """
    prev_doc = doc.get_doc_before_save()
    if not prev_doc:
        return

    old_status = prev_doc.status
    new_status = doc.status

    if old_status != new_status:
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

        # 2. Dispatch async webhook if unithos_webhook_url is configured in site_config.json
        webhook_url = frappe.conf.get("unithos_webhook_url")
        if webhook_url:
            frappe.enqueue(
                "crm.api.unithos._dispatch_webhook",
                queue="short",
                webhook_url=webhook_url,
                payload={
                    "event": "deal_stage_changed",
                    "deal_name": doc.name,
                    "booking_id": getattr(doc, "booking_id", None),
                    "hotel_reservation": getattr(doc, "hotel_reservation", None),
                    "old_status": old_status,
                    "new_status": new_status,
                    "property": getattr(doc, "property", None),
                },
            )


def _dispatch_webhook(webhook_url: str, payload: dict):
    """Async background worker for webhook dispatch"""
    try:
        import requests
        requests.post(webhook_url, json=payload, timeout=5)
    except Exception as e:
        frappe.logger("unithos_crm").warning(f"Error dispatching webhook to {webhook_url}: {e}")
