"""Modul 8 (mobile): JSON versions of the cashier endpoints in verification.py.

The HTMX cashier answers with HTML fragments, which Flutter cannot use. These views
reuse the same rules, throttle and VerificationLog rows, and only change the response
to JSON, so web and mobile cashiers stay consistent.

Endpoints (prefix /api/):
    POST partner/verify/check             {"code": "H7K49"}  -> outcome of the code
    POST partner/verify/<id>/pickup       mark a paid order as picked up
    POST partner/verify/<id>/undo         reverse a pickup within 60 seconds
    GET  partner/verify/recent            the partner's last 5 verifications

Every success answers {"outcome", "message", "code", "order", "waiting"};
errors answer {"detail": "..."} like the rest of the API.
"""
from functools import wraps
from django.db import transaction
from django.utils import timezone
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response
from .listing_services import lock_listing
from .models import Reservation, VerificationLog
from .serializers import UserSerializer
from .templatetags.kasir import buyer_short
from .verification import CODE_PATTERN, STATUS_OUTCOME, UNDO_WINDOW, VerifyThrottle, recent_logs, waiting_count

# Same wording as the HTMX cashier (templates/main/kasir/_result.html).
MESSAGES = {
    "match": "Kode cocok. Serahkan isi pesanan ini, lalu tandai sudah diambil.",
    "handed_over": "Pesanan diserahkan. Salah tandai? Urungkan dalam 60 detik.",
    "not_found": "Tidak ditemukan. Jangan serahkan dulu; cocokkan lagi dengan tiket pembeli atau pindai QR-nya.",
    "other_store": "Milik toko lain. Jangan serahkan; tiket ini bukan untuk tokomu.",
    "used": "Sudah dipakai. Jangan serahkan lagi; pesanan ini sudah diambil.",
    "cancelled": "Pesanan sudah dibatalkan dan porsinya sudah kembali ke stok listing.",
    "expired": "Kode kedaluwarsa. Batas ambil sudah lewat dan porsinya sudah kembali ke stok.",
    "unpaid": "Belum dibayar. Minta pembeli menyelesaikan pembayaran, lalu cek kodenya lagi.",
}


def partner_only(view):
    """Signed-in non-partners get JSON 403; anonymous users are already stopped by IsAuthenticated."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if UserSerializer(request.user).data["role"] != "partner":
            return Response({"detail": "Verifikasi kode hanya tersedia untuk akun mitra."}, status=403)
        return view(request, *args, **kwargs)
    return wrapper


def owned_order(view):
    """Pass the partner's own order, locked like verification.partner_owns_reservation; others answer 404."""
    @wraps(view)
    def wrapper(request, pk, *args, **kwargs):
        Reservation.expire_overdue()
        with transaction.atomic():
            before = Reservation.objects.filter(pk=pk, listing__owner=request.user).only("listing_id").first()
            if before is None:
                return Response({"detail": "Pesanan tidak ditemukan di toko ini."}, status=404)
            lock_listing(before.listing_id)
            order = Reservation.objects.select_for_update(of=("self",)).select_related("listing", "user").get(pk=pk)
            return view(request, order, *args, **kwargs)
    return wrapper


def order_data(order):
    """What the cashier needs to hand an order over: buyer name is shortened, never the account."""
    listing = order.listing
    return {
        "id": order.pk,
        "number": f"HBS-{order.pk}",
        "code": order.code,
        "status": order.status,
        "status_label": order.get_status_display(),
        "listing": {"id": listing.pk, "name": listing.name, "stock": listing.stock},
        "quantity": order.quantity,
        "total": order.total,
        "buyer": buyer_short(order.user),
        "note": order.note,
        "pickup_start": listing.pickup_start,
        "deadline": order.deadline,
        "paid_at": order.paid_at,
        "picked_up_at": order.picked_up_at,
        "undo_until": order.picked_up_at + UNDO_WINDOW if order.picked_up_at else None,
        "cancelled_at": order.cancelled_at,
        "cancelled_by": order.cancelled_by,
    }


def result(request, outcome, order, code, status=200):
    return Response({
        "outcome": outcome,
        "message": MESSAGES[outcome],
        "code": code,
        "order": order_data(order) if order else None,
        "waiting": waiting_count(request.user),
    }, status=status)


@api_view(["POST"])
@throttle_classes([VerifyThrottle])
@partner_only
def check(request):
    # Accept "H7K 49" or "h7k49" as typed from the ticket.
    code = "".join(str(request.data.get("code", "")).split()).upper()
    if not CODE_PATTERN.fullmatch(code):
        return Response({"detail": "Kode terdiri dari 5 karakter yang ada di tiket pembeli."}, status=400)
    Reservation.expire_overdue()
    order = Reservation.objects.select_related("listing", "user").filter(code=code).first()
    if order is None:
        outcome = "not_found"
    elif order.listing.owner_id != request.user.pk:
        # Another store's order: never reveal its details.
        outcome, order = "other_store", None
    else:
        outcome = STATUS_OUTCOME[order.status]
    if outcome != "match":
        VerificationLog.objects.create(partner=request.user, reservation=order, code=code, outcome=outcome)
    return result(request, outcome, order, code)


@api_view(["POST"])
@partner_only
@owned_order
def pickup(request, order):
    if order.status != "paid":
        return result(request, STATUS_OUTCOME[order.status], order, order.code, status=409)
    order.status, order.picked_up_at = "picked_up", timezone.now()
    order.save(update_fields=["status", "picked_up_at"])
    VerificationLog.objects.create(partner=request.user, reservation=order, code=order.code, outcome="picked_up")
    return result(request, "handed_over", order, order.code)


@api_view(["POST"])
@partner_only
@owned_order
def undo(request, order):
    if order.status != "picked_up" or timezone.now() - order.picked_up_at > UNDO_WINDOW:
        return Response({"detail": "Batas urungkan 60 detik sudah lewat."}, status=409)
    if order.listing.deleted_at or order.listing.moderated_at or order.listing.taken_down:
        return Response({"detail": "Listing diarsipkan atau diturunkan admin; pesanan tidak dapat diaktifkan kembali."}, status=409)
    order.status, order.picked_up_at = "paid", None
    order.buyer_archived_at = None
    order.save(update_fields=["status", "picked_up_at", "buyer_archived_at"])
    VerificationLog.objects.filter(reservation=order, outcome="picked_up").delete()
    return result(request, "match", order, order.code)


@api_view(["GET"])
@partner_only
def recent(request):
    logs = [{
        "id": log.pk,
        "code": log.code,
        "outcome": log.outcome,
        "outcome_label": log.get_outcome_display(),
        "created_at": log.created_at,
        "buyer": buyer_short(log.reservation.user) if log.reservation else None,
        "listing_name": log.reservation.listing.name if log.reservation else None,
        "quantity": log.reservation.quantity if log.reservation else None,
    } for log in recent_logs(request.user)]
    return Response({"results": logs, "waiting": waiting_count(request.user)})
