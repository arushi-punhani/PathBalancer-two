import os
import time
import uuid
from flask import Flask, jsonify, request, send_from_directory
from dotenv import load_dotenv
from notif_queue import GeoNotifQueue, Notification
from ai_summary import summarize_notifications
from packet_pipeline import GlobalPacketRegistry, MultiLayerFilter

load_dotenv()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

app = Flask(__name__, static_folder='.', static_url_path='')

queue = GeoNotifQueue()
packet_registry = GlobalPacketRegistry()
packet_filter = MultiLayerFilter(packet_registry)
app_settings = {
    "driving_mode": False,
    "favorite_calls_only": True,
    "keywords": ["help", "emergency"],
}
favorite_contacts = {"Mom"}
registered_phones = {
    "mom-phone": {"id": "mom-phone", "name": "Mom's Phone", "last_seen": int(time.time())},
    "dad-phone": {"id": "dad-phone", "name": "Dad's Phone", "last_seen": int(time.time())},
    "sis-phone": {"id": "sis-phone", "name": "Sister Phone", "last_seen": int(time.time())},
    "bro-phone": {"id": "bro-phone", "name": "Brother Phone", "last_seen": int(time.time())},
    "friend-phone": {"id": "friend-phone", "name": "Best Friend Phone", "last_seen": int(time.time())},
}

for n in [
    Notification("1", "Brake Failure Detected", "Emergency: immediate service required.", "emergency", kind="system", sender="Car Diagnostics"),
    Notification("2", "Spotify", "New playlist ready for you.", "low", kind="message", sender="Spotify"),
    Notification("3", "Traffic Alert", "Accident 2km ahead, rerouting suggested.", "high", kind="system", sender="Maps"),
    Notification("4", "Incoming Call", "Mom is calling. Says she needs help with pickup.", "normal", kind="call", sender="Mom", favorite_contact=True),
    Notification("5", "Airbag System Warning", "Emergency sensor fault detected now!", "emergency", kind="system", sender="Car Diagnostics"),
    Notification("6", "Incoming Call", "Unknown number is calling.", "normal", kind="call", sender="Unknown Caller", favorite_contact=False),
]:
    queue.add(n)


def serialize_notification(notif: Notification) -> dict:
    return {
        "id": notif.id,
        "title": notif.title,
        "body": notif.body,
        "priority": notif.priority,
        "kind": notif.kind,
        "sender": notif.sender,
        "favorite_contact": notif.favorite_contact,
        "delivered": notif.delivered,
        "timestamp": notif.timestamp,
        "delivered_at": notif.delivered_at,
    }


def get_state():
    pending = [serialize_notification(n) for n in queue.pending]
    delivered = [serialize_notification(n) for n in queue.delivered]
    blocked = [serialize_notification(n) for n in queue.blocked]
    emergency_pending = sum(1 for n in queue.pending if n.priority == "emergency")
    return {
        "pending": pending,
        "delivered": delivered,
        "blocked": blocked,
        "favorite_contacts": sorted(favorite_contacts),
        "phones": list(registered_phones.values()),
        "packet_registry_size": len(packet_registry.snapshot()),
        "settings": app_settings,
        "counts": {
            "pending": len(pending),
            "delivered": len(delivered),
            "blocked": len(blocked),
            "emergency_pending": emergency_pending,
        },
    }


@app.route('/')
def index():
    return send_from_directory('.', 'dashboard.html')


@app.route('/api/state', methods=['GET'])
def api_state():
    return jsonify(get_state())


@app.route('/api/health', methods=['GET'])
def api_health():
    return jsonify({
        "ok": True,
        "service": "geo-deferred-notifications",
        "timestamp": int(time.time()),
    })


@app.route('/api/set-zone', methods=['POST'])
def api_set_zone():
    payload = request.get_json(force=True)
    signal = payload.get('signal', 'green')
    emergency_only = bool(payload.get('emergency_only', True))

    released = queue.release_for_zone(
        signal,
        emergency_only=emergency_only,
        driving_mode=app_settings["driving_mode"],
        favorite_calls_only=app_settings["favorite_calls_only"],
        favorite_senders=favorite_contacts,
    )
    return jsonify({
        'released': [serialize_notification(n) for n in released],
        'state': get_state(),
        'signal': signal,
    })


@app.route('/api/settings', methods=['POST'])
def api_settings():
    payload = request.get_json(force=True)
    if "driving_mode" in payload:
        app_settings["driving_mode"] = bool(payload.get("driving_mode"))
    if "favorite_calls_only" in payload:
        app_settings["favorite_calls_only"] = bool(payload.get("favorite_calls_only"))
    return jsonify({"settings": app_settings})


@app.route('/api/phones', methods=['GET', 'POST'])
def api_phones():
    if request.method == 'GET':
        return jsonify({"phones": list(registered_phones.values())})

    payload = request.get_json(force=True)
    name = str(payload.get("name", "")).strip()
    phone_id = str(payload.get("id", "")).strip() or uuid.uuid4().hex[:8]

    if not name:
        return jsonify({"error": "name is required"}), 400

    registered_phones[phone_id] = {
        "id": phone_id,
        "name": name,
        "last_seen": int(time.time()),
    }
    return jsonify({"phone": registered_phones[phone_id], "phones": list(registered_phones.values())}), 201


@app.route('/api/phones/<phone_id>/send', methods=['POST'])
def api_phone_send(phone_id):
    phone = registered_phones.get(phone_id)
    if not phone:
        return jsonify({"error": "phone not registered"}), 404

    payload = request.get_json(force=True)
    body = str(payload.get("body", "")).strip()
    title = str(payload.get("title", "Message")).strip() or "Message"
    priority = str(payload.get("priority", "normal")).lower()
    kind = str(payload.get("kind", "message")).lower()

    if not body:
        return jsonify({"error": "body is required"}), 400
    if priority not in ("emergency", "high", "normal", "low"):
        return jsonify({"error": "invalid priority"}), 400
    if kind not in ("message", "call", "system"):
        return jsonify({"error": "invalid kind"}), 400

    sender = phone["name"]
    notif = Notification(
        id=str(int(time.time() * 1000)),
        title=title,
        body=body,
        priority=priority,
        kind=kind,
        sender=sender,
        favorite_contact=sender in favorite_contacts,
    )
    queue.add(notif)
    phone["last_seen"] = int(time.time())
    return jsonify({"queued": serialize_notification(notif), "state": get_state()}), 201


@app.route('/api/contacts/favorites', methods=['GET', 'POST', 'DELETE'])
def api_favorites():
    payload = request.get_json(silent=True) or {}
    sender = str(payload.get("sender", "")).strip()

    if request.method == 'GET':
        return jsonify({"favorite_contacts": sorted(favorite_contacts)})

    if not sender:
        return jsonify({"error": "sender is required"}), 400

    if request.method == 'POST':
        favorite_contacts.add(sender)
        return jsonify({"favorite_contacts": sorted(favorite_contacts)})

    favorite_contacts.discard(sender)
    return jsonify({"favorite_contacts": sorted(favorite_contacts)})


@app.route('/api/notifications', methods=['GET', 'POST'])
def api_notifications():
    if request.method == 'GET':
        bucket = request.args.get("bucket", "pending")
        if bucket == "delivered":
            return jsonify({"notifications": [serialize_notification(n) for n in queue.delivered]})
        if bucket == "blocked":
            return jsonify({"notifications": [serialize_notification(n) for n in queue.blocked]})
        return jsonify({"notifications": [serialize_notification(n) for n in queue.pending]})

    payload = request.get_json(force=True)
    title = str(payload.get("title", "")).strip()
    body = str(payload.get("body", "")).strip()
    priority = str(payload.get("priority", "normal")).lower()
    kind = str(payload.get("kind", "message")).lower()
    sender = str(payload.get("sender", "Unknown")).strip() or "Unknown"
    phone_id = str(payload.get("phone_id", "")).strip()

    if phone_id and phone_id in registered_phones:
        phone = registered_phones[phone_id]
        sender = phone["name"]
        phone["last_seen"] = int(time.time())

    if not title or not body:
        return jsonify({"error": "title and body are required"}), 400
    if priority not in ("emergency", "high", "normal", "low"):
        return jsonify({"error": "invalid priority"}), 400
    if kind not in ("message", "call", "system"):
        return jsonify({"error": "invalid kind"}), 400

    notif = Notification(
        id=str(int(time.time() * 1000)),
        title=title,
        body=body,
        priority=priority,
        kind=kind,
        sender=sender,
        favorite_contact=sender in favorite_contacts,
    )
    queue.add(notif)
    return jsonify({"queued": serialize_notification(notif), "state": get_state()}), 201


@app.route('/api/ingest/network-packet', methods=['POST'])
def api_ingest_network_packet():
    """
    Multilayer filtering endpoint:
    1) network-layer classification (urgent, dsrc/app)
    2) application-layer pruning by signal policy
    3) global hash registry update for traceability
    """
    payload = request.get_json(force=True)
    decision = packet_filter.classify_raw_message(payload)
    emergency_only = bool(payload.get("emergency_only", True))
    signal = str(payload.get("signal", "red")).lower()
    final_decision = packet_filter.app_prune(decision, signal, emergency_only)

    if final_decision.action == "discard":
        return jsonify({
            "result": "discarded",
            "reason": final_decision.reason,
            "packet_hash": final_decision.packet_hash,
            "registry": packet_registry.get(final_decision.packet_hash),
        }), 202

    notif = Notification(
        id=str(int(time.time() * 1000)),
        title=final_decision.title,
        body=final_decision.body,
        priority=final_decision.priority,
        kind=final_decision.kind,
        sender=final_decision.sender,
        favorite_contact=final_decision.sender in favorite_contacts,
    )
    queue.add(notif)
    packet_registry.record(final_decision.packet_hash, "queued", {"notif_id": notif.id})
    return jsonify({
        "result": "queued",
        "packet_hash": final_decision.packet_hash,
        "queued": serialize_notification(notif),
        "registry": packet_registry.get(final_decision.packet_hash),
    }), 201


@app.route('/api/ingest/registry', methods=['GET'])
def api_ingest_registry():
    return jsonify({"registry": packet_registry.snapshot()})


@app.route('/api/summary', methods=['POST'])
def api_summary():
    summary = summarize_notifications(queue.delivered, GEMINI_API_KEY)
    return jsonify({'summary': summary})


@app.route('/<path:path>')
def serve_static(path):
    return send_from_directory('.', path)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
