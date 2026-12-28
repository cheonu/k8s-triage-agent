"""A second, different app, used to prove nothing is secretly ShopApp.
LedgerApp is an invoicing service: it has card payments, and its logs hold
client and agent chat.
"""
import copy
LEDGER = {
    "app": {
        "name": "LedgerApp",
        "slug": "ledgerapp",
        "description": "an invoicing service with card payments",
        "health_note": "A 401 on /admin is expected and is never a health signal.",
        "conversation_prefixes": ["client:", "agent:"],
    },
    "cluster": {"allowed_api_servers": ["https://10.9.8.7:6443"]},
    "health": {
        "top_level_fields": ["state", "region", "uptime_seconds", "orders_open"],
        "nested_fields": {"payments": ["ok", "provider", "queue"],
                          "search": ["ready", "index_age"]},
        "model_visible_fields": ["state", "uptime_seconds", "payments", "search"],
        "status_field": "state",
        "status_ok": "serving",
        "must_be_true": ["payments.ok", "search.ready"],
    },
    "targets": {
        "live": {"host": "ledger.example.com",
                 "health_url": "https://ledger.example.com/status",
                 "namespace": "billing", "workload": "invoicer",
                 "container_name": "web", "restart_settle_seconds": 900},
    },
}
def ledger():
    """A fresh copy, safe to edit in a test."""
    return copy.deepcopy(LEDGER)
